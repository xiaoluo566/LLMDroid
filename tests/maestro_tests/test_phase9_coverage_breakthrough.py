"""Regression tests for bounded recovery and compact guidance in Phase 9."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from maestro import android_runtime, subtree_frontier
from maestro.android_arrival import candidate_origin
from maestro.android_bridge import CandidatePool, snapshot_from_device
from maestro.goal_selection import GuidanceChoice
from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
from maestro.schemas import ActionKind, Budget, GoalState, GoalStatus

from .test_guidance_follow_up_runtime import Touch
from .test_phase5_frontier_runtime import case, fire, open_hub, screen, view


def snapshot(runtime, native):
    return snapshot_from_device(runtime.run_id, runtime.version, native)


def select_click(case, monkeypatch, native, function):
    candidate = case.case.candidate(native, 'entry', function)
    case.case.utg.maestro_route_costs = lambda: {native.get_id(): 0}
    case.backend.responses['planner_stage'] = {
        'candidate_id': candidate.candidate_id, 'subgoals': [f'click:{candidate.target_widget_id}'],
    }
    monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (Touch, None))
    assert case.case.select(candidate, current=native) is not None
    return candidate


@pytest.mark.parametrize(('label', 'field', 'uncertain'), [
    ('Find open classes', None, False),
    ('找到开放课程', None, False),
    ('Find open classes', 'search_query', False),
    ('Find open classes', 'course_name', True),
    ('Save', None, True),
    ('Delete', None, True),
])
def test_missing_destination_distinguishes_form_submit_from_read_only_entry(
        case, monkeypatch, label, field, uncertain):
    fields = (view(field, '', editable=True, **{'class': 'android.widget.EditText'}),) if field else ()
    native = screen('home', view('entry', label), *fields, index=1)
    select_click(case, monkeypatch, native, 'open class details')
    runtime = case.runtime
    event = runtime.prepare(native)
    assert event is not None and runtime.preflight(event, native)
    device = SimpleNamespace(get_current_state=Mock(return_value=None))

    runtime.on_event_result(event, SimpleNamespace(
        tag='missing', from_state=native, to_state=None, dispatched=True, device=device,
    ))

    assert device.get_current_state.call_count == 3
    assert case.records('execution_record')[-1]['uncertain_write'] is uncertain
    assert runtime.uncertain_write is uncertain
    assert case.records('goal_finished')[-1]['status'] == 'UNKNOWN'


def rich_hub(count=11):
    return screen('hub', *(view(f'feature_{i:02d}', f'Feature {i}') for i in range(count)))


def frame_at(runtime, native, depth, budget):
    return runtime._frontier_frame('goal', depth, native, snapshot(runtime, native), budget, None)


@pytest.mark.parametrize(('depth', 'widgets', 'calls', 'orders'), [
    (0, 11, 3, True), (1, 11, 3, False), (2, 11, 3, False),
    (0, 10, 3, False), (0, 11, 1, False),
])
def test_optional_ordering_is_reserved_for_rich_root_with_spare_budget(case, depth, widgets, calls, orders):
    runtime = case.runtime
    native = rich_hub(widgets)
    budget = Budget(model_calls_left=calls)
    natural = subtree_frontier.discover_frontier_actions(native, snapshot(runtime, native), None, ())
    last = natural[-1]
    case.backend.responses['planner_frontier'] = {'ordered_widget_ids': [last.widget_id]}

    frame, remaining = frame_at(runtime, native, depth, budget)

    assert [request.role for request in case.backend.requests] == (['planner_frontier'] if orders else [])
    assert frame.queue == ((last, *natural[:-1]) if orders else natural)
    assert remaining.model_calls_left == calls - int(orders)


def test_optional_backend_failure_is_reported_for_one_call_only(case):
    native = rich_hub(2)
    runtime = case.runtime
    page = snapshot(runtime, native)
    natural = subtree_frontier.discover_frontier_actions(native, page, None, ())
    backend = Mock()
    backend.complete.side_effect = [TimeoutError('slow ordering'), None]
    planner = subtree_frontier.FrontierPlanner(backend)
    budget = Budget(model_calls_left=3)

    assert planner.last_call_failed is False
    assert planner.plan_hub('run', 'goal', page, natural, budget, 'one', set(), set()) == (
        natural, budget.consume_model_call())
    assert planner.last_call_failed is True
    assert planner.plan_hub('run', 'goal', page, (), budget, 'two', set(), set()) == ((), budget)
    assert planner.last_call_failed is False
    planner.plan_hub('run', 'goal', page, natural, budget, 'three', set(), set())
    assert planner.last_call_failed is False
    assert backend.complete.call_count == 2


def test_optional_timeout_pauses_later_hubs_until_a_new_window(case, monkeypatch):
    runtime = case.runtime
    native = rich_hub()
    complete = case.backend.complete

    def timeout_optional(request):
        if request.role == 'planner_frontier':
            raise TimeoutError('slow ordering')
        return complete(request)

    monkeypatch.setattr(case.backend, 'complete', timeout_optional)
    budget = Budget(model_calls_left=3)
    initial, remaining = frame_at(runtime, native, 0, budget)
    later, unspent = frame_at(runtime, native, 0, remaining)

    assert later.queue == initial.queue
    assert remaining == budget.consume_model_call() and unspent == remaining
    failed, = case.records('request_failed')
    assert failed['role'] == 'Planner'
    assert failed['error_type'] == 'TimeoutError'

    # Reset even if the new window has no candidate for the core Planner.
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), ()))
    assert runtime.select(case.case.utg) is None
    _, after_reset = frame_at(runtime, native, 0, remaining)
    assert after_reset == remaining.consume_model_call()
    assert len(case.records('request_failed')) == 2


@pytest.mark.parametrize('stage', ['choice', 'arrival'])
@pytest.mark.parametrize('success', [False, True])
def test_only_successful_core_plans_unpause_optional_ordering(case, monkeypatch, stage, success):
    runtime = case.runtime
    native = screen('home', view('entry', 'Entry'), index=1)
    candidate = case.case.candidate(native, 'entry', 'select entry')
    budget = runtime._guidance_budget = Budget(model_calls_left=4)
    runtime.utg = case.case.utg
    runtime._frontier_planner_paused = True

    if stage == 'choice':
        if success:
            case.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}
        _, summaries, _ = runtime._rank_guidance((candidate,), snapshot(runtime, native), 1, {}, {'entry': 1}, {})
        selected = runtime._choose_guidance(((candidate, summaries['entry']),), {})
        assert (selected is not None) is success
    else:
        runtime._guidance_pending = GuidanceChoice(budget, 'choice', candidate)
        if success:
            case.backend.responses['planner_stage'] = {
                'candidate_id': candidate.candidate_id, 'subgoals': [f'click:{candidate.target_widget_id}'],
            }
        assert runtime._plan_at_arrival(snapshot(runtime, native)) is success

    _, remaining = frame_at(runtime, rich_hub(), 0, budget)
    assert remaining.model_calls_left == budget.model_calls_left - int(success)


@pytest.mark.parametrize('intermediate_count', [1, 2, 3])
def test_back_crosses_intermediate_pages_and_resumes_sibling_with_a_cap(case, monkeypatch, intermediate_count):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'), activity='app/.Main')
    leaf = screen('leaf', index=3, activity='app/.Details')
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, leaf, 'branch')

    prior = leaf
    for step in range(intermediate_count):
        current = screen(f'intermediate-{step}', index=4 + step, activity='app/.Details')
        fire(case, prior, current, 'BACK', f'intermediate-back-{step}')
        prior = current

    if intermediate_count <= 2:
        assert runtime._frontier_session is not None
        assert runtime._frontier_session.backtrack_steps == intermediate_count
        fire(case, prior, hub, 'BACK', 'return-to-hub')
        assert runtime._frontier_session.backtrack_steps == 0
        assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'
    else:
        assert runtime.prepare(prior) is None
        assert runtime._frontier_session is None
        assert case.records('frontier_finished')[-1]['reason'] == 'frontier_backtrack_did_not_return'


@pytest.mark.parametrize(('activity', 'events', 'continues'), [
    ('app/.Picker', 2, True), ('app/.Main', 2, False), ('app/.Picker', 1, False),
])
def test_unknown_primary_transition_preserves_verdict_and_explores_shared_controls(
        case, monkeypatch, activity, events, continues):
    native = screen('home', view('entry', 'Add an item'), view('browse', 'Browse'), index=1)
    destination = screen('picker', view('browse', 'Browse'), activity=activity)
    select_click(case, monkeypatch, native, 'add an item')
    runtime = case.runtime
    case.backend.responses['goal_oracle'] = {
        'status': 'UNKNOWN', 'reason': 'The picker opened without adding an item',
        'evidence_ids': [], 'recapture': False,
    }
    event = runtime.prepare(native)
    assert event is not None and runtime.preflight(event, native)
    runtime.state = replace(runtime.state, budget=replace(runtime.state.budget, events_left=events))

    case.report(event, native, destination, 'choose-item')

    assessment, = case.records('goal_assessed')
    assert assessment['verdict_source'] == 'model'
    assert case.records('goal_finished')[-1]['status'] == 'UNKNOWN'
    planned = case.records('follow_up_planned')
    assert [row['target']['resource_id'] for row in planned] == (['app:id/browse'] if continues else [])


@pytest.mark.parametrize(('status', 'dispatched', 'observed', 'attempted', 'live', 'function', 'cooled'), [
    ('FAIL', True, False, True, False, 'select theme', True),
    ('UNKNOWN', False, True, True, False, 'select theme', True),
    ('UNKNOWN', False, False, True, False, 'select theme', False),
    ('UNKNOWN', True, False, False, False, 'select theme', False),
    ('UNKNOWN', True, False, True, True, 'select theme', False),
    ('UNKNOWN', True, False, True, False, 'navigate to Themes', False),
])
def test_non_pass_cooldown_survives_window_reset_without_excluding_the_origin(
        case, monkeypatch, status, dispatched, observed, attempted, live, function, cooled):
    native = screen('home', view('entry', 'Theme'), view('other', 'Other'), index=1)
    runtime = case.runtime
    candidate = case.case.candidate(native, 'initial', function)
    runtime.candidate = candidate
    runtime._guidance_budget = Budget()
    runtime._goal_dispatched = dispatched
    if observed:
        runtime.state = GoalState(runtime.run_id, 'goal', 0, observed_action_ids=('click',))
    if live:
        runtime._live_frontier_action = object()
    runtime.finish(status, 'Goal was not verified', mark_attempted=attempted)

    alias = replace(candidate, candidate_id='new-id')
    other = case.case.candidate(native, 'other', 'select accent', widget=1)
    case.case.utg.maestro_route_costs = lambda: {1: 0}
    discovery = FollowUpAction(ActionKind.CLICK, 'detail', 'app:id/detail', 'Detail')
    evidence = {item.candidate_id: GuidanceEvidence(follow_up_actions=(discovery,)) for item in (alias, other)}
    monkeypatch.setattr(android_runtime, 'read_guidance_evidence', lambda *_: evidence)
    case.backend.responses['goal_selection'] = {'candidate_id': alias.candidate_id}

    ranked, summaries, _ = runtime._rank_guidance(
        (alias, other), snapshot(runtime, native), 1, {}, {'new-id': 1, 'other': 2}, evidence)
    assert ranked[0] == (other if cooled else alias)
    assert (summaries['new-id']['coverage_score'] == 0) is cooled

    # An attempted origin remains available when it is the only choice in a fresh window.
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), (alias,)))
    assert runtime.select(case.case.utg, current_state=native).candidate_id == alias.candidate_id
    assert not runtime._window_failed_candidates
    assert (candidate_origin(alias) in runtime._non_pass_attempted_origins) is cooled

    runtime.candidate = alias
    runtime.state = GoalState(runtime.run_id, 'goal', 0, status=GoalStatus.PASS)
    runtime.finish('PASS', 'Verified goal')
    assert candidate_origin(alias) not in runtime._non_pass_attempted_origins


@pytest.mark.parametrize(('function', 'exhausted', 'eligible'), [
    ('select theme', True, False), ('select theme', False, True),
    ('navigate to Themes', True, True), ('create category', True, True),
    ('create item', True, True),
])
def test_window_chain_excludes_exhausted_leaf_with_positive_coverage(
        case, monkeypatch, function, exhausted, eligible):
    native = screen('home', view('entry', 'Theme'), index=1)
    runtime = case.runtime
    utg = case.case.utg
    utg.maestro_route_costs = lambda: {1: 0}
    candidate = case.case.candidate(native, 'entry', function)
    runtime._guidance_budget = Budget()
    if exhausted:
        runtime._frontier_exhausted_hubs.add(candidate.target_cluster_id)
    runtime._window_live_fallback_states = {'already-used', native.state_str}
    evidence = GuidanceEvidence(
        anchor_history='untried',
        follow_up_actions=(FollowUpAction(ActionKind.CLICK, 'detail', 'app:id/detail', 'Detail'),),
    )
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), (candidate,)))
    monkeypatch.setattr(android_runtime, 'read_guidance_evidence', lambda *_: {'entry': evidence})
    case.backend.responses['goal_selection'] = {'candidate_id': 'entry'}

    selected = runtime.select(utg, current_state=native, chain=True)

    assert (selected is not None) is eligible
    assert [request.role for request in case.backend.requests] == (['goal_selection'] if eligible else [])
