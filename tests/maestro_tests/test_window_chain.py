"""Compact guidance can claim and spend one shared window continuation."""
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest

from . import test_android_arrival_runtime as fixture
from . import test_guidance_follow_up_runtime as follow_up
from . import test_maestro_navigation_arrival as navigation
from maestro.android_arrival import candidate_origin
from maestro.android_bridge import CandidatePool
from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence, verification_key
from maestro.schemas import ActionKind, Budget


@pytest.fixture
def window(monkeypatch):
    case = follow_up.TestGuidanceFollowUp()
    case.setup_method()
    try:
        event = case.select(monkeypatch, first_entry=True)
        completed_candidate = case.runtime.candidate
        destination = case.destination('opened-schedule')
        case.report(event, case.origin, destination, 'window-primary')
        assert [row['status'] for row in case.records('goal_finished')] == ['PASS']
        assert case.runtime.prepare(destination) is None
        case.runtime._guidance_budget = Budget(events_left=10, model_calls_left=4, replans_left=1)
        yield case, completed_candidate, destination
    finally:
        case.teardown_method()


def test_window_chain_caps_two_goals():
    from maestro.android_runtime import MAX_WINDOW_GOALS

    assert MAX_WINDOW_GOALS == 2


def test_window_chain_rejects_compact_window_without_pass(monkeypatch):
    case = follow_up.TestGuidanceFollowUp()
    case.setup_method()
    try:
        case.select(monkeypatch, first_entry=True)
        case.runtime.finish('UNKNOWN', 'No verified result')
        assert [row['status'] for row in case.records('goal_finished')] == ['UNKNOWN']
        assert case.runtime.claim_window_chain() is False
    finally:
        case.teardown_method()


@pytest.mark.parametrize('condition', ['events', 'model_calls', 'uncertain', 'retry_pending', 'retried'])
def test_window_chain_requires_safe_budget_and_no_failure_retry(window, condition):
    case, _, _ = window
    runtime = case.runtime
    if condition == 'events':
        runtime._guidance_budget = replace(runtime._guidance_budget, events_left=9)
    elif condition == 'model_calls':
        runtime._guidance_budget = replace(runtime._guidance_budget, model_calls_left=3)
    elif condition == 'uncertain':
        runtime.uncertain_write = True
    elif condition == 'retry_pending':
        runtime._guidance_retry_reason = 'goal_anchor_missing'
    else:
        runtime._guidance_retry_used = True
    assert runtime.claim_window_chain() is False


def test_window_chain_can_only_be_claimed_once_at_minimum_budget(window):
    case, _, _ = window
    assert case.runtime.claim_window_chain() is True
    assert case.runtime.claim_window_chain() is False


def chain_candidate(case, kind, index):
    raw = fixture.view(kind, kind.title())
    function = f'open {kind}'
    if kind == 'dismiss':
        function = 'dismiss panel'
    if kind == 'scroll':
        raw = dict(raw, clickable=False, scrollable=True)
        function = 'swipe up through entries'
    state = fixture.page(raw, index=index, fingerprint=kind)
    return case.case.candidate(state, kind, function, cluster=str(index))


def chain_pool(case, monkeypatch, candidates, *, route_costs):
    # Supply equally useful historical options so each exclusion is exercised
    # even when the candidate would otherwise qualify for the second goal.
    option = FollowUpAction(ActionKind.CLICK, 'next', 'app:id/next_entry', 'Next entry')
    evidence = {c.candidate_id: GuidanceEvidence('observed_transition', 1, follow_up_actions=(option,))
                for c in candidates}
    monkeypatch.setattr('maestro.android_runtime.read_candidate_pool',
                        lambda *args, **kwargs: CandidatePool((), candidates))
    monkeypatch.setattr('maestro.android_runtime.read_guidance_evidence', lambda *args: evidence)
    monkeypatch.setattr('maestro.android_runtime.stale_ephemeral_anchor',
                        lambda candidate, *args: candidate.candidate_id == 'stale')
    case.case.utg.maestro_route_costs = lambda: route_costs


@pytest.mark.parametrize('kind,route_cost', [('far', 4), ('dismiss', 1), ('scroll', 1), ('stale', 1)])
def test_chain_skips_when_only_ineligible_candidates_remain(window, monkeypatch, kind, route_cost):
    case, _, destination = window
    runtime = case.runtime
    candidate = chain_candidate(case, kind, 4)
    chain_pool(case, monkeypatch, (candidate,), route_costs={4: route_cost})
    case.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}
    budget = runtime._guidance_budget
    requests = tuple(case.backend.requests)

    assert runtime.select(case.case.utg, current_state=destination, chain=True) is None

    assert len(case.records('window_chain_skipped')) == 1
    assert not case.records('window_chain_started')
    assert tuple(case.backend.requests) == requests
    assert runtime._guidance_budget == budget


def test_chain_selects_short_reach_candidate_with_shared_budget_and_exclusions(window, monkeypatch):
    case, completed, destination = window
    runtime = case.runtime
    excluded_candidate = chain_candidate(case, 'excluded', 4)
    short = chain_candidate(case, 'short', 5)
    far = chain_candidate(case, 'far', 6)
    prior_exclusions = runtime._guidance_excluded | {candidate_origin(excluded_candidate)}
    runtime._guidance_excluded = prior_exclusions
    budget = runtime._guidance_budget
    chain_pool(case, monkeypatch, (completed, excluded_candidate, short, far),
               route_costs={1: 1, 4: 1, 5: 3, 6: 4})
    case.backend.responses['goal_selection'] = {'candidate_id': short.candidate_id}

    assert runtime.select(case.case.utg, current_state=destination, chain=True) == short

    assert len(case.records('window_chain_started')) == 1
    assert not case.records('window_chain_skipped')
    offered = case.backend.requests[-1].payload['candidates']
    assert [(row['candidate_id'], row['route_actions']) for row in offered] == [('short', 3)]
    assert offered[0]['coverage_score'] > 0
    assert runtime._guidance_budget == budget.consume_model_call()
    assert runtime.state.budget == runtime._guidance_budget
    assert prior_exclusions | {verification_key(completed)} <= runtime._guidance_excluded


@pytest.mark.skipif(navigation.UtgBasedInputPolicy is None, reason='Native DroidBot dependencies unavailable')
@pytest.mark.parametrize('has_candidate', [True, False])
@pytest.mark.parametrize('entry', ['prepare', 'switch_mode'])
def test_policy_chains_after_pass_or_returns_to_explore(window, has_candidate, entry):
    case, _, destination = window
    arrival = navigation.NavigationArrivalTests()
    arrival.setUp()
    policy = arrival.policy
    runtime = policy.maestro_runtime = case.runtime
    policy._live_state = destination
    policy._UtgBasedInputPolicy__current_mode = navigation.Mode.TEST_FUNCTION
    monitor = policy._UtgBasedInputPolicy__cv_monitor = Mock()
    candidate = chain_candidate(case, 'next', 9) if has_candidate else None
    path = navigation.UtgPath(1, 0, [navigation.Step(9, Mock(), 0)])
    policy.utg.get_paths = Mock(return_value=[path])
    method = '_UtgBasedInputPolicy__chain_maestro_guidance'
    with patch.object(runtime, 'select', return_value=candidate) as select, \
         patch.object(runtime, 'claim_window_chain', create=True, side_effect=[True, False]), \
         patch.object(runtime, 'early_guidance_ready', return_value=False), \
         patch.object(policy, '_UtgBasedInputPolicy__check_should_wait', return_value=False), \
         patch.object(policy, method, create=True, wraps=getattr(policy, method, None)) as chain:
        if entry == 'prepare':
            policy._UtgBasedInputPolicy__prepare_test_function()
        else:
            arrival.evolve()

    chain.assert_called_once_with()
    assert select.call_count == 1
    assert select.call_args.kwargs['chain'] is True
    assert select.call_args.kwargs['current_state'] is destination
    if has_candidate:
        assert arrival.mode() == navigation.Mode.NAVIGATE
        assert policy._UtgBasedInputPolicy__cv_monitor is monitor
        monitor.clear.assert_not_called()
        policy.utg.get_paths.assert_called_once_with(target_state_id=9)
    else:
        assert arrival.mode() == navigation.Mode.EXPLORE
