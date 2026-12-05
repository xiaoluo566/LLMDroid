"""Compact guidance can continue within one shared guidance window."""
import re
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from . import test_android_arrival_runtime as fixture
from . import test_guidance_follow_up_runtime as follow_up
from . import test_maestro_navigation_arrival as navigation
from maestro.android_arrival import candidate_origin
from maestro.android_bridge import CandidatePool, GuidanceSource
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
        case.runtime._guidance_budget = Budget(events_left=6, model_calls_left=2, replans_left=1)
        yield case, completed_candidate, destination
    finally:
        case.teardown_method()


def test_window_chain_caps_five_goals():
    from maestro.android_runtime import MAX_WINDOW_GOALS

    assert MAX_WINDOW_GOALS == 5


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


@pytest.mark.parametrize('condition', ['events', 'model_calls', 'uncertain', 'retry_pending'])
def test_window_chain_requires_safe_budget_and_no_failure_retry(window, condition):
    case, _, _ = window
    runtime = case.runtime
    if condition == 'events':
        runtime._guidance_budget = replace(runtime._guidance_budget, events_left=5)
    elif condition == 'model_calls':
        runtime._guidance_budget = replace(runtime._guidance_budget, model_calls_left=1)
    elif condition == 'uncertain':
        runtime.uncertain_write = True
    else:
        runtime._guidance_retry_reason = 'goal_anchor_missing'
    assert runtime.claim_window_chain() is False


def test_window_chain_can_only_be_claimed_once_at_minimum_budget(window):
    case, _, _ = window
    assert case.runtime.claim_window_chain() is True
    assert case.runtime.claim_window_chain() is False
    assert getattr(case.runtime, '_window_chain_pending', False) is True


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


def complete_window_navigation(case, monkeypatch, name, *, index, retry=False, chain=False):
    live = follow_up.native_page(f'{name}-unselected', 'tabs', fixture.view(name, name.title()), index=index)
    selected = follow_up.native_page(f'{name}-selected', 'tabs',
                                     fixture.view(name, name.title(), selected=True), index=index + 1)
    candidate = case.case.candidate(live, name, f'navigate to {name.title()}', cluster=str(index))
    chain_pool(case, monkeypatch, (candidate,), route_costs={index: 0})
    case.backend.responses['goal_selection'] = {'candidate_id': name}
    runtime = case.runtime

    assert runtime.select(case.case.utg, current_state=live, retry=retry, chain=chain) == candidate
    event = runtime.prepare(live)
    assert event is not None and runtime.preflight(event, live)
    case.report(event, live, selected, name)
    assert case.records('goal_finished')[-1]['status'] == 'PASS'
    assert runtime.prepare(selected) is None


def test_window_chain_allows_second_goal_after_retry_passes(monkeypatch):
    case = follow_up.TestGuidanceFollowUp()
    case.setup_method()
    try:
        case.select(monkeypatch, first_entry=True)
        runtime = case.runtime
        runtime.block_navigation('utg_paths_exhausted')
        assert runtime.claim_guidance_retry() is True
        complete_window_navigation(case, monkeypatch, 'statistics', index=4, retry=True)

        assert [row['status'] for row in case.records('goal_finished')] == ['BLOCKED', 'PASS']
        assert len(case.records('guidance_retry')) == 1
        assert runtime._window_goals_completed == 1
        runtime._guidance_budget = replace(runtime._guidance_budget, events_left=12, model_calls_left=6)
        assert runtime.claim_window_chain() is True
        complete_window_navigation(case, monkeypatch, 'log', index=6, chain=True)
        assert [row['status'] for row in case.records('goal_finished')] == ['BLOCKED', 'PASS', 'PASS']
        assert runtime._window_goals_completed == 2
        assert runtime.claim_window_chain() is True
    finally:
        case.teardown_method()


def test_window_chain_runs_up_to_five_goals(window, monkeypatch):
    case, _, _ = window
    runtime = case.runtime
    runtime._guidance_budget = replace(runtime._guidance_budget, events_left=12, model_calls_left=6)

    for index, name in enumerate(('index', 'history', 'archive', 'profile'), start=2):
        assert runtime.claim_window_chain() is True
        assert runtime.claim_window_chain() is False
        complete_window_navigation(case, monkeypatch, name, index=index * 2, chain=True)

    assert [row['status'] for row in case.records('goal_finished')] == ['PASS'] * 5
    assert [row['candidate_id'] for row in case.records('window_chain_started')] == [
        'index', 'history', 'archive', 'profile',
    ]
    assert runtime._window_goals_completed == 5
    assert (runtime._guidance_budget.events_left, runtime._guidance_budget.model_calls_left) == (8, 2)
    assert runtime.claim_window_chain() is False


def test_chain_excludes_local_non_navigation_action_in_stagnant_cluster(window, monkeypatch):
    case, _, _ = window
    runtime = case.runtime
    runtime._guidance_budget = replace(runtime._guidance_budget, events_left=12, model_calls_left=6)
    stagnant_page = follow_up.native_page('picker', 'picker', fixture.view('day', 'Select day'), index=7)
    stagnant_page.structure_str = 'picker-family'
    stagnant_page.get_cluster = lambda: SimpleNamespace(get_id=lambda: 7, get_states=lambda: (stagnant_page,))
    case.case.utg.app = SimpleNamespace(package_name='app')
    tab_event = SimpleNamespace(view=stagnant_page.views[0], get_action_type=lambda: SimpleNamespace(name='CLICK'))
    case.case.utg.transitions = [(stagnant_page, tab_event, stagnant_page)] * 12
    stagnant_local = case.case.candidate(stagnant_page, 'day', 'select day item', cluster='7')
    remote_nav = replace(chain_candidate(case, 'stats', 4), function='navigate to Statistics')
    chain_pool(case, monkeypatch, (stagnant_local, remote_nav), route_costs={4: 2, 7: 0})
    case.backend.responses['goal_selection'] = {'candidate_id': remote_nav.candidate_id}

    selected = runtime.select(case.case.utg, current_state=stagnant_page, chain=True)

    assert selected == remote_nav
    offered = case.backend.requests[-1].payload['candidates']
    assert [row['candidate_id'] for row in offered] == [remote_nav.candidate_id]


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


def destination_with_live_work(case, *, visits=3, stagnant=False):
    from maestro.android_bridge import snapshot_from_device
    from maestro.guidance_evidence import cluster_state_counts, stagnant_clusters
    from maestro.guidance_follow_up import live_follow_up_actions

    current = case.destination('fresh-schedule', fixture.view('details', 'Details'))
    members = (current, *(case.destination(f'earlier-{i}') for i in range(visits - 1)))
    cluster = SimpleNamespace(get_id=lambda: 2, get_states=lambda: members)
    current.get_cluster = lambda: cluster
    utg = case.case.utg
    utg.clusters = (*utg.clusters, cluster)
    utg.app = SimpleNamespace(package_name='app')
    if stagnant:
        tab, _ = current.get_possible_input()
        utg.transitions = [(current, tab, current)] * 12
    page = snapshot_from_device(case.runtime.run_id, case.runtime.version, current)
    assert cluster_state_counts(utg)['2'] == visits
    assert ('2' in stagnant_clusters(utg)) is stagnant
    assert [action.resource_id for action in live_follow_up_actions(current, page, utg, frozenset())] == [
        'app:id/details',
    ]
    return current


def test_chain_preserves_fresh_destination_without_spending_a_model_call(window, monkeypatch):
    case, _, _ = window
    current = destination_with_live_work(case)
    remote = chain_candidate(case, 'statistics', 4)
    chain_pool(case, monkeypatch, (remote,), route_costs={4: 2})
    case.backend.responses['goal_selection'] = {'candidate_id': remote.candidate_id}
    budget = case.runtime._guidance_budget
    requests = tuple(case.backend.requests)

    assert case.runtime.select(case.case.utg, current_state=current, chain=True) is None
    assert [row['reason'] for row in case.records('window_chain_skipped')] == ['fresh_destination_preserved']
    assert not case.records('window_chain_started')
    assert tuple(case.backend.requests) == requests
    assert case.runtime._guidance_budget == budget


def test_chain_preserves_fresh_destination_but_keeps_local_candidate(window, monkeypatch):
    case, _, _ = window
    current = destination_with_live_work(case)
    local = case.case.candidate(current, 'local', 'open details', widget=1, cluster='2')
    remote = chain_candidate(case, 'statistics', 4)
    chain_pool(case, monkeypatch, (remote, local), route_costs={4: 2})
    case.backend.responses['goal_selection'] = {'candidate_id': local.candidate_id}

    assert case.runtime.select(case.case.utg, current_state=current, chain=True) == local
    offered = case.backend.requests[-1].payload['candidates']
    assert [(row['candidate_id'], row['route_actions']) for row in offered] == [('local', 0)]
    assert [row['candidate_id'] for row in case.records('window_chain_started')] == ['local']


@pytest.mark.parametrize('visits,stagnant', [(4, False), (3, True)], ids=['high-visit', 'stagnant'])
def test_chain_can_leave_a_high_visit_or_stagnant_destination(window, monkeypatch, visits, stagnant):
    case, _, _ = window
    current = destination_with_live_work(case, visits=visits, stagnant=stagnant)
    remote = chain_candidate(case, 'statistics', 4)
    chain_pool(case, monkeypatch, (remote,), route_costs={4: 2})
    case.backend.responses['goal_selection'] = {'candidate_id': remote.candidate_id}

    assert case.runtime.select(case.case.utg, current_state=current, chain=True) == remote
    offered, = case.backend.requests[-1].payload['candidates']
    assert offered['route_actions'] == 2
    assert [row['candidate_id'] for row in case.records('window_chain_started')] == [remote.candidate_id]
    assert not case.records('window_chain_skipped')


@pytest.mark.parametrize('with_local', [False, True], ids=['navigation-only', 'with-low-visit-local'])
def test_chain_offers_short_unreached_navigation_without_positive_coverage(window, monkeypatch, with_local):
    case, _, destination = window
    utg = case.case.utg
    stats = follow_up.native_page('module-tabs', 'tabs', fixture.view('stats', 'Statistics'), index=4)
    nav = case.case.candidate(stats, 'nav', 'navigate to Statistics', cluster='4')
    candidates = [nav]
    sources = [GuidanceSource(nav.candidate_id, stats, stats.views[0]['widget'])]
    utg.G.add_node(stats.state_str, state=stats)
    utg.is_event_explored = lambda _, source: source is stats
    utg.maestro_route_costs = lambda: {4: 3, 5: 1}
    if with_local:
        panel = follow_up.native_page('local-panel', 'panel', fixture.view('details', 'Details'), index=5)
        local = case.case.candidate(panel, 'local', 'open details', cluster='5')
        candidates.append(local)
        sources.append(GuidanceSource(local.candidate_id, panel, panel.views[0]['widget']))
        utg.G.add_node(panel.state_str, state=panel)
        utg.clusters = (*utg.clusters, SimpleNamespace(get_id=lambda: 5, get_states=lambda: (panel,)))

    pool = CandidatePool((), tuple(candidates), tuple(sources))
    monkeypatch.setattr('maestro.android_runtime.read_candidate_pool', lambda *_: pool)
    case.backend.responses['goal_selection'] = {'candidate_id': nav.candidate_id}
    before = len(case.backend.requests)

    selected = case.runtime.select(utg, current_state=destination, chain=True)

    requests = case.backend.requests[before:]
    assert len(requests) == 1, 'The zero-coverage navigation should reach the planner'
    offered = requests[0].payload['candidates']
    assert [row['candidate_id'] for row in offered] == ['nav']
    assert offered[0]['unreached_navigation'] is True
    assert offered[0]['coverage_score'] == 0
    assert offered[0]['route_actions'] == 3
    assert selected is not None and selected.candidate_id == nav.candidate_id


def test_choose_guidance_explains_unreached_navigation_priority_without_positive_coverage(window):
    from maestro.decision_backend import FakeDecisionBackend
    from maestro.goal_selection import ModelGoalSelector

    case, _, _ = window
    nav = replace(chain_candidate(case, 'stats', 4), function='navigate to Statistics')
    local = chain_candidate(case, 'details', 5)
    backend = FakeDecisionBackend({'goal_selection': {'candidate_id': nav.candidate_id}})
    summaries = (
        (local, {'candidate_id': local.candidate_id, 'coverage_score': 0, 'low_visit_cluster': True,
                 'unreached_navigation': False, 'exploration_priority': 1}),
        (nav, {'candidate_id': nav.candidate_id, 'coverage_score': 0, 'low_visit_cluster': False,
               'unreached_navigation': True, 'exploration_priority': 3}),
    )
    ModelGoalSelector(backend).choose_guidance(case.runtime.run_id, summaries, Budget(), 'choose')

    request, = backend.requests
    no_positive_score = (
        r'(?:没有|不存在|不含|无)[^，。；]*(?:正(?:值|分|的)?\s*coverage_score'
        r'|coverage_score\s*(?:>\s*0|大于\s*0|为正))'
        r'|coverage_score\s*(?:(?:均|都)(?:为|是)\s*[0零]|(?:没有|无)正[值分]|不为正)'
    )
    priority = (
        r'unreached_navigation\s*(?:[（(][^）)]*[）)]\s*)?(?:应|要)?\s*'
        r'(?:优先于|优先级高于)[^。；]*?low_visit_cluster'
        r'|(?:优先|先)(?:选择|考虑)?\s*unreached_navigation[^。；]*?'
        r'(?:再(?:选择|考虑)|而非)[^。；]*?low_visit_cluster'
    )
    assert any(re.search(no_positive_score, sentence) and re.search(priority, sentence)
               for sentence in re.split(r'[。！？]', request.payload['instruction'])), (
        'The instruction should prioritize unreached_navigation over low_visit_cluster '
        'when no candidate has a positive coverage_score'
    )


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


def test_chain_fresh_destination_excludes_visited_live_navigation_but_keeps_unreached_tab(window, monkeypatch):
    case, _, _ = window
    runtime = case.runtime
    runtime._guidance_budget = replace(runtime._guidance_budget, events_left=12, model_calls_left=6)
    current = destination_with_live_work(case)
    visited_nav = replace(
        chain_candidate(case, 'schedule_tab', 4),
        function="navigate to 'Schedule'",
        target_cluster_id='2',
        navigation_identity=('app/.Main', 'app:id/schedule_tab', ('native',)),
    )
    unreached_nav = replace(
        chain_candidate(case, 'misc', 5),
        function="navigate to 'Miscellaneous'",
        target_cluster_id='2',
        navigation_identity=('app/.Main', 'app:id/misc', ('native',)),
    )
    option = FollowUpAction(ActionKind.CLICK, 'next', 'app:id/next_entry', 'Next entry')
    evidence = {
        visited_nav.candidate_id: GuidanceEvidence(
            'observed_transition', 10, follow_up_actions=(option,), navigation_success_origins=1,
        ),
        unreached_nav.candidate_id: GuidanceEvidence('attempted', navigation_success_origins=0),
    }
    monkeypatch.setattr(
        'maestro.android_runtime.read_candidate_pool',
        lambda *args, **kwargs: CandidatePool((), (visited_nav, unreached_nav)),
    )
    monkeypatch.setattr('maestro.android_runtime.read_guidance_evidence', lambda *args: evidence)
    case.case.utg.maestro_route_costs = lambda: {4: 0, 5: 0}
    case.backend.responses['goal_selection'] = {'candidate_id': unreached_nav.candidate_id}

    assert runtime.select(case.case.utg, current_state=current, chain=True) == unreached_nav
    offered = case.backend.requests[-1].payload['candidates']
    assert [row['candidate_id'] for row in offered] == [unreached_nav.candidate_id]

    monkeypatch.setattr(
        'maestro.android_runtime.read_candidate_pool',
        lambda *args, **kwargs: CandidatePool((), (visited_nav,)),
    )
    assert runtime.select(case.case.utg, current_state=current, chain=True) is None
    assert case.records('window_chain_skipped')[-1]['reason'] == 'fresh_destination_preserved'


def test_choose_guidance_prioritizes_current_page_unreached_or_first_entry_navigation_over_revisiting(window):
    from maestro.decision_backend import FakeDecisionBackend
    from maestro.goal_selection import ModelGoalSelector

    case, _, _ = window
    unreached = replace(chain_candidate(case, 'misc', 2), function="navigate to 'Miscellaneous'")
    visited = replace(chain_candidate(case, 'schedule', 3), function="navigate to 'Schedule'")
    backend = FakeDecisionBackend({'goal_selection': {'candidate_id': unreached.candidate_id}})
    summaries = (
        (visited, {'candidate_id': visited.candidate_id, 'current_page': True, 'coverage_score': 3.0,
                   'unreached_navigation': False, 'first_entry': False, 'navigation_success_origins': 2}),
        (unreached, {'candidate_id': unreached.candidate_id, 'current_page': True, 'coverage_score': 0.0,
                     'unreached_navigation': True, 'first_entry': False, 'navigation_success_origins': 0}),
    )
    ModelGoalSelector(backend).choose_guidance(case.runtime.run_id, summaries, Budget(), 'choose')
    instruction = backend.requests[0].payload['instruction']
    assert 'navigation_success_origins' in instruction
    assert 'first_entry' in instruction and 'unreached_navigation' in instruction
    assert '当前页未达导航' in instruction or '解锁全新' in instruction
    assert all(name in instruction for name in ('saturated_hub', 'unvisited_module', 'route_actions'))


@pytest.mark.parametrize('actions,expected', [(-1, 1), (0, 1), (1, 2), (3, 4), (4, 9), (5, 11), (6, 25)])
def test_effective_route_cost_penalizes_fragile_routes(actions, expected):
    from maestro.guidance_evidence import effective_route_cost

    assert effective_route_cost(actions) == expected


def frontier_shortlist(*entries, limit=5, prefer_current_page=False):
    from maestro.goal_selection import GoalCandidate
    from maestro.guidance_evidence import guidance_shortlist

    candidates = tuple(GoalCandidate('run', name, name, 'Open detail', 'test', name)
                       for name, _ in entries)
    summaries = {name: dict({
        'coverage_score': 1.0, 'first_entry': False, 'exploration_priority': 2,
        'navigation_no_transition_origins': 0, 'source_rank': index, 'route_actions': 1,
        'goal_verified': False, 'recent_route_failure': False,
    }, **flags) for index, (name, flags) in enumerate(entries)}
    return tuple(candidate.candidate_id for candidate, _ in guidance_shortlist(
        candidates, summaries, limit=limit, prefer_current_page=prefer_current_page))


def test_shortlist_prefers_unvisited_modules_and_fresh_hubs():
    assert frontier_shortlist(
        ('saturated', {'saturated_hub': True, 'coverage_score': 12.0}),
        ('visited', {}),
        ('unvisited', {'unvisited_module': True}),
        limit=3,
    ) == ('unvisited', 'visited', 'saturated')
    assert frontier_shortlist(
        ('fresh', {'unvisited_module': True}),
        ('here', {'current_page': True, 'saturated_hub': True}),
        limit=1, prefer_current_page=True,
    ) == ('here',)


def test_shortlist_reserves_healthy_short_routes_even_if_long_routes_score_higher():
    long_routes = tuple((f'long-{i}', {'route_actions': 6, 'coverage_score': 10.0}) for i in range(5))
    short_routes = tuple((f'short-{i}', {'route_actions': i + 1}) for i in range(4))
    choices = frontier_shortlist(*long_routes, *short_routes)
    assert len(choices) == 5
    assert choices[:3] == ('short-0', 'short-1', 'short-2')
    assert frontier_shortlist(*long_routes, *short_routes, limit=2) == ('short-0', 'short-1')


def test_short_route_reservation_admits_unvisited_candidates_without_observed_follow_ups():
    choices = frontier_shortlist(
        ('long', {'route_actions': 6, 'coverage_score': 10.0}),
        ('short', {'route_actions': 4, 'coverage_score': 0, 'exploration_priority': 3,
                   'unvisited_module': True}),
        ('stale', {'route_actions': 1, 'coverage_score': 0, 'exploration_priority': 3,
                   'stale_ephemeral_anchor': True}),
        limit=2,
    )
    assert choices == ('short', 'long')


def test_short_route_reservation_preserves_creation_and_live_comparison_slots():
    choices = frontier_shortlist(
        ('long', {'route_actions': 6, 'coverage_score': 100.0}),
        ('nearby', {'route_actions': 4}),
        ('too_stale', {'route_actions': 1, 'stale_ephemeral_anchor': True, 'coverage_score': 50.0}),
        ('create', {'coverage_score': 0, 'container_creation': True, 'unverified_creation': True}),
        ('live', {'coverage_score': 0, 'current_page': True, 'anchor_history': 'untried'}),
        limit=3, prefer_current_page=True,
    )
    assert choices == ('live', 'nearby', 'create')
