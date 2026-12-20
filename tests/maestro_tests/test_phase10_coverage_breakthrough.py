"""Regression coverage for the Phase 10 Android exploration contracts."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from maestro import android_runtime, subtree_frontier
from maestro.android_arrival import candidate_origin
from maestro.android_bridge import CandidatePool, GuidanceSource, snapshot_from_device
from maestro.goal_oracle import GoalAssessment, freeze_goal_contract
from maestro.goal_selection import step_binding
from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence, verification_key
from maestro.schemas import ActionKind, ActionProposal, Budget, GoalState, GoalStatus
from maestro.subtree_frontier import discover_frontier_actions

from .test_phase5_frontier_runtime import Key, case, fire, open_hub, screen, scroll_view, view


def test_ordinary_rescan_does_not_dispatch_back_outside_the_app(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    runtime = open_hub(case, monkeypatch, hub)
    event = runtime.prepare(hub)
    changed = screen('changed', view('sibling', 'Sibling'))
    assert not runtime.preflight(event, changed)
    case.report(event, changed, changed, 'regular-rescan', dispatched=False)
    assert runtime._frontier_session.pending_rescan

    monkeypatch.setattr(android_runtime, '_key_event_class', lambda: Key)
    outside = screen('outside', activity='outside/.Chooser')
    assert runtime.prepare(outside) is None
    assert runtime._frontier_session is None


def open_external_spoke(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    external = screen('external', activity='outside/.Chooser')
    runtime = open_hub(case, monkeypatch, hub)
    monkeypatch.setattr(android_runtime, '_key_event_class', lambda: Key, raising=False)
    fire(case, hub, external, 'branch')
    return runtime, hub, external


@pytest.mark.parametrize('backs', [1, 2])
def test_external_spoke_recovers_into_original_hub(case, monkeypatch, backs):
    runtime, hub, external = open_external_spoke(case, monkeypatch)
    session = runtime._frontier_session
    source_budget = runtime.state.budget
    assert session.pending_rescan and session.external_back_steps == 0
    trigger_keys = runtime._external_exit_controls.copy()
    assert trigger_keys

    for step in range(1, backs + 1):
        initial_budget = runtime.state.budget
        recovery = runtime.prepare(external)
        assert isinstance(recovery, Key) and recovery.name == 'BACK'
        assert runtime.state.budget.events_left == initial_budget.events_left - 1
        assert runtime.state.budget.model_calls_left == source_budget.model_calls_left
        assert runtime._frontier_session.external_back_steps == step
        assert runtime.preflight(recovery, external)
        assert not runtime.preflight(recovery, None)
        observed = hub if step == backs else external
        case.report(recovery, external, observed, f'external-return-{step}')

    resumed = runtime._frontier_session
    assert resumed.parent_goal_id == session.parent_goal_id
    assert resumed.total_actions == session.total_actions + backs
    assert not resumed.pending_rescan and resumed.external_back_steps == 0
    assert runtime._external_exit_controls == trigger_keys
    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'
    assert [row['status'] for row in case.records('goal_finished')] == ['PASS']
    assert not runtime.uncertain_write


def test_external_recovery_stops_after_two_backs(case, monkeypatch):
    runtime, _, external = open_external_spoke(case, monkeypatch)
    for step in range(2):
        fire(case, external, external, 'BACK', f'outside-no-return-{step}')
    assert runtime._frontier_session is None
    assert runtime.prepare(external) is None
    assert not runtime.uncertain_write


def test_external_recovery_preserves_last_event_when_second_back_is_unaffordable(case, monkeypatch):
    runtime, _, external = open_external_spoke(case, monkeypatch)
    budget = replace(runtime.state.budget, events_left=2)
    runtime.state = replace(runtime.state, budget=budget)
    runtime._guidance_budget = budget
    fire(case, external, external, 'BACK', 'outside-low-budget')
    assert runtime._frontier_session is None
    assert runtime.prepare(external) is None


def test_external_recovery_back_is_cancelled_when_app_already_returned(case, monkeypatch):
    runtime, hub, external = open_external_spoke(case, monkeypatch)
    before = runtime._frontier_session
    recovery = runtime.prepare(external)

    assert isinstance(recovery, Key) and not runtime.preflight(recovery, hub)
    # EventLog reports its own start state when preflight prevented a dispatch.
    case.report(recovery, external, external, 'external-cancelled', dispatched=False)

    resumed = runtime._frontier_session
    assert resumed.pending_rescan and resumed.external_back_steps == 0
    assert resumed.total_actions == before.total_actions
    assert resumed.backtracks == before.backtracks
    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'
    assert not runtime.uncertain_write


@pytest.mark.parametrize('origin', ['primary', 'follow-up'])
def test_external_exit_control_memory_excludes_alias_across_guidance_windows(case, monkeypatch, origin):
    runtime = case.runtime
    external = screen('external', activity='outside/.Chooser')
    if origin == 'primary':
        dispatched = case.select(monkeypatch, first_entry=True)
        source = case.origin
        original = runtime.candidate
        case.report(dispatched, source, external, 'primary-exit')
        assert {candidate_origin(original), verification_key(original)} <= runtime._external_exit_controls
    else:
        _, source, _ = open_external_spoke(case, monkeypatch)
    resource = 'schedule' if origin == 'primary' else 'branch'
    label = 'Schedule' if origin == 'primary' else 'Branch'
    alias_page = screen('alias', view(resource, label), index=3, activity=source.foreground_activity)
    alias = case.case.candidate(alias_page, 'alias', 'navigate to Alternate', cluster='2')
    widget = alias.widgets[0]
    assert {
        ('wid', source.foreground_activity, widget.widget_id),
        ('res', source.foreground_activity, widget.resource_id, widget.text),
    } <= runtime._external_exit_controls

    alias_source = GuidanceSource(alias.candidate_id, alias_page, alias_page.views[0]['widget'])
    case.case.utg.maestro_route_costs = lambda: {3: 0}
    pool = CandidatePool((), (alias,), (alias_source,))
    discovery = FollowUpAction(ActionKind.CLICK, 'child', 'app:id/detail', 'Detail')
    evidence = {alias.candidate_id: GuidanceEvidence(follow_up_actions=(discovery,))}
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: pool)
    monkeypatch.setattr(android_runtime, 'read_guidance_evidence', lambda *_: evidence)
    case.backend.responses['goal_selection'] = {'candidate_id': alias.candidate_id}

    live_page = snapshot_from_device(runtime.run_id, runtime.version, alias_page)
    _, summaries, _ = runtime._rank_guidance(
        (alias,), live_page, alias_page.get_id(), {}, {alias.candidate_id: 0}, evidence,
        alias_page, sources=(alias_source,),
    )

    assert summaries['alias']['external_risk']
    assert summaries['alias']['coverage_score'] == 0
    assert runtime.select(case.case.utg, current_state=alias_page, chain=True) is None


def test_chain_excludes_generic_system_settings_even_without_exit_history(case, monkeypatch):
    entry = screen('home', view('android_settings', 'Android settings'), index=1)
    runtime = case.runtime
    runtime._guidance_budget = Budget()
    runtime._window_live_fallback_states.add(entry.state_str)
    candidate = case.case.candidate(entry, 'settings', 'go to Android settings')
    discovery = FollowUpAction(ActionKind.CLICK, 'child', 'app:id/detail', 'Detail')
    observed = GuidanceEvidence(anchor_history='untried', follow_up_actions=(discovery,))
    case.case.utg.maestro_route_costs = lambda: {1: 0}
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), (candidate,)))
    monkeypatch.setattr(android_runtime, 'read_guidance_evidence', lambda *_: {'settings': observed})
    case.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}

    assert runtime.select(case.case.utg, current_state=entry, chain=True) is None
    assert not case.backend.requests


@pytest.mark.parametrize('arrival', ['child-tick', 'original-hub', 'hub-tick'])
def test_frontier_back_preparation_accepts_child_drift_and_resumes_returned_hub(case, monkeypatch, arrival):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    child = screen('child', activity='app/.Child', index=3)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, child, 'branch')
    before = {
        'child-tick': screen('child-tick', family='child-new-shape', activity=child.foreground_activity),
        'original-hub': hub,
        'hub-tick': screen('hub-tick', *(dict(row) for row in hub.views), family=hub.structure_str),
    }[arrival]
    event = runtime.prepare(before)
    assert event is not None and runtime.preflight(event, before)
    if arrival == 'child-tick':
        assert isinstance(event, Key) and event.name == 'BACK'
        case.report(event, before, hub, 'back-from-tick')
        event = runtime.prepare(hub)
    assert event.view['resource_id'] == 'app:id/sibling'
    assert not case.records('frontier_finished')


@pytest.mark.parametrize('shape', ['clock-tick', 'singleton-shift', 'labeled-shift', 'scroll'])
def test_follow_up_preflight_rebinds_same_live_target_after_hash_drift(case, monkeypatch, shape):
    listed = dict(view('same', 'Edit row'))
    peer = dict(view('same', 'Inspect row'), bounds=[[60, 0], [110, 50]])
    if shape == 'scroll':
        controls = (scroll_view(),)
    elif shape == 'labeled-shift':
        controls = (listed, peer)
    else:
        controls = (listed,)
    if shape == 'clock-tick':
        controls += (dict(view('clock', '12:01'), clickable=False),)
    hub = screen('hub', *controls, family='prior-shape')
    runtime = open_hub(case, monkeypatch, hub)
    event = runtime.prepare(hub)
    budget = runtime.state.budget
    assert event is not None
    rows = [dict(row) for row in hub.views]
    if shape == 'clock-tick':
        rows[-1]['text'] = '12:02'
    fresh = screen('updated', *rows, family=hub.structure_str if shape == 'clock-tick' else 'different-shape')

    assert runtime.preflight(event, fresh)
    assert runtime.before.state_id == runtime._active_follow_up.page_id == 'updated'
    assert runtime.state.budget == budget
    refreshed, = case.records('follow_up_preflight_refreshed')
    assert (refreshed['previous_page'], refreshed['observed_page']) == ('hub', 'updated')
    assert runtime.preflight(event, fresh)
    assert len(case.records('follow_up_preflight_refreshed')) == 1
    case.report(event, fresh, fresh, 'rebound-no-op')
    assert case.records('follow_up_finished')[-1]['status'] == 'UNKNOWN'


def test_frontier_back_preflight_routes_to_ancestor_without_dispatch(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    child = screen('child', activity='app/.Child', index=3)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, child, 'branch')
    back = runtime.prepare(child)
    assert isinstance(back, Key)

    assert not runtime.preflight(back, hub)
    case.report(back, hub, hub, 'already-at-parent', dispatched=False)

    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'
    assert not case.records('frontier_finished')


@pytest.mark.parametrize('retry_after_noop', [False, True])
def test_frontier_back_preflight_stays_live_when_child_hub_drifts_again(case, monkeypatch, retry_after_noop):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    child = screen('child', view('detail', 'Detail'), activity='app/.Child', index=3)
    first_tick = screen('child-first-tick', *child.views, family=child.structure_str,
                        activity=child.foreground_activity, index=4)
    second_tick = screen('child-second-tick', *child.views, family=child.structure_str,
                         activity=child.foreground_activity, index=5)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, child, 'branch')
    fire(case, child, first_tick, 'detail')

    back = runtime.prepare(first_tick)
    assert isinstance(back, Key) and back.name == 'BACK'
    if retry_after_noop:
        case.report(back, first_tick, first_tick, 'back-noop-on-drifted-child')
        back = runtime.prepare(first_tick)
        assert isinstance(back, Key) and back.name == 'BACK'
    assert runtime.preflight(back, second_tick)
    case.report(back, second_tick, hub, 'back-from-drifted-child')

    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'


def test_frontier_back_preflight_cancels_when_subpage_has_returned_to_child_hub(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'))
    child = screen('child', view('detail', 'Detail'), view('next', 'Next'), activity='app/.Child', index=3)
    subpage = screen('subpage', activity=child.foreground_activity, index=4)
    returned = screen('child-tick', *child.views, family=child.structure_str,
                      activity=child.foreground_activity, index=5)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, child, 'branch')
    fire(case, child, subpage, 'detail')

    back = runtime.prepare(subpage)
    assert isinstance(back, Key) and back.name == 'BACK'
    assert not runtime.preflight(back, returned)
    case.report(back, returned, returned, 'already-at-child-hub', dispatched=False)

    assert runtime.prepare(returned).view['resource_id'] == 'app:id/next'


@pytest.mark.parametrize('change', ['removed', 'moved', 'text', 'class', 'disabled', 'activity', 'occluded'])
def test_follow_up_preflight_rejects_unsafe_dynamic_target(case, monkeypatch, change):
    root = dict(view('root', '', temp_id=0, parent=-1), clickable=False)
    group = dict(view('group', '', temp_id=1, parent=0, children=[2]), clickable=False)
    target = dict(view('row', 'Inspect row', temp_id=2, parent=1), bounds=[[40, 40], [60, 60]])
    hub = screen('hub', root, group, target)
    hub.width = hub.height = 100
    runtime = open_hub(case, monkeypatch, hub)
    event = runtime.prepare(hub)
    assert event.view is target
    fresh_rows = [dict(row) for row in hub.views]
    live_target = fresh_rows[-1]
    if change == 'removed':
        fresh_rows.pop()
    elif change == 'occluded':
        fresh_rows.extend((
            dict(view('overlay', '', temp_id=3, parent=0, children=[4]), bounds=[[0, 0], [100, 100]]),
            dict(view('message', 'Dialog', temp_id=4, parent=3), clickable=False),
        ))
    elif change != 'activity':
        live_target.update({
            'moved': {'bounds': [[60, 40], [80, 60]]},
            'text': {'text': 'Another row'},
            'class': {'class': 'android.widget.ImageButton'},
            'disabled': {'enabled': False},
        }[change])
    fresh = screen('updated', *fresh_rows, activity='app/.Other' if change == 'activity' else None)
    fresh.width = fresh.height = 100
    if change == 'occluded':
        fresh_page = snapshot_from_device(runtime.run_id, runtime.version, fresh)
        assert next(widget for widget in fresh_page.widgets if widget.resource_id == 'app:id/row').input_occluded

    assert not runtime.preflight(event, fresh)
    assert runtime.before.state_id == runtime._active_follow_up.page_id == 'hub'
    assert not case.records('follow_up_preflight_refreshed')


@pytest.mark.parametrize('limit', ['available', 'root-frame', 'events', 'backtracks', 'actions'])
def test_child_stall_backtracks_only_when_frontier_has_capacity(case, monkeypatch, limit):
    items = (
        view('a_first', 'First row'), view('b_second', 'Second row'),
        view('c_third', 'Third row'), view('d_untried', 'Untried row'),
    )
    hub = screen('hub', *(items if limit == 'root-frame' else (
        view('branch', 'Branch'), view('sibling', 'Sibling'),
    )))
    runtime = open_hub(case, monkeypatch, hub)
    current = hub
    if limit != 'root-frame':
        current = screen('child', *items, activity='app/.Child', index=3)
        fire(case, hub, current, 'branch')
    for target in ('a_first', 'b_second'):
        fire(case, current, current, target)
    if limit == 'events':
        budget = replace(runtime.state.budget, events_left=2)
        runtime.state = replace(runtime.state, budget=budget)
        runtime._guidance_budget = budget
    elif limit == 'backtracks':
        runtime._frontier_session = replace(
            runtime._frontier_session, backtracks=subtree_frontier.MAX_BACKTRACKS,
        )
    elif limit == 'actions':
        runtime._frontier_session = replace(
            runtime._frontier_session, total_actions=subtree_frontier.MAX_SUBTREE_ACTIONS - 1,
        )

    fire(case, current, current, 'c_third')
    if limit != 'available':
        assert runtime._frontier_session is None
        assert runtime.prepare(current) is None
        return

    stalled = runtime._frontier_session
    assert stalled.stall_streak == 0 and stalled.pending_backtrack
    assert not stalled.frames[-1].queue
    fire(case, current, hub, 'BACK', 'back-from-stalled-spoke')
    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'


def _phase10_snapshot(runtime, native):
    return snapshot_from_device(runtime.run_id, runtime.version, native)


def _phase10_summaries(runtime, candidates, *, costs=None, evidence=None, current=None, sources=()):
    _, summaries, _ = runtime._rank_guidance(
        candidates, _phase10_snapshot(runtime, current) if current is not None else None,
        current.get_id() if current is not None else None, costs or {},
        {candidate.candidate_id: rank for rank, candidate in enumerate(candidates, start=1)},
        evidence or {}, current, sources=sources,
    )
    return summaries


def test_phase10_anchor_miss_persists_by_state_until_its_cluster_grows(case, monkeypatch):
    runtime = case.runtime
    utg = case.case.utg
    first = screen('historical', view('first', 'First'), index=4)
    second = screen('sibling', view('second', 'Second'), index=5)
    current = screen('current', view('visible', 'Visible'), index=9)
    known = [first, second]
    case.case.cluster.get_states = lambda: known
    utg.maestro_route_costs = lambda: {4: 1, 5: 1}
    prior = case.case.candidate(first, 'initial', 'switch to First')
    repeat = replace(prior, candidate_id='alternative', function='switch to Alternative')
    sibling = case.case.candidate(second, 'sibling', 'switch to Second')
    unique = replace(repeat, candidate_id='unique', function='navigate to First',
                     navigation_identity=('app/.Main', 'app:id/first', ('native',)))

    runtime.utg = utg
    runtime.candidate, runtime._guidance_budget = prior, Budget()
    runtime.block_navigation('goal_anchor_missing')
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), ()))
    runtime.select(utg)
    candidates = (repeat, sibling, unique)

    summaries = _phase10_summaries(runtime, candidates, costs=utg.maestro_route_costs(), current=current)
    assert summaries['alternative']['anchor_missing_state']
    assert summaries['alternative']['anchor_missing_cluster']
    assert not summaries['sibling']['anchor_missing_cluster']
    assert not summaries['unique']['anchor_missing_state']
    assert not summaries['unique']['anchor_missing_cluster']

    live = _phase10_summaries(runtime, (repeat,), current=first)['alternative']
    assert live['current_page'] and not live['anchor_missing_state']

    known.append(current)
    recovered = _phase10_summaries(runtime, candidates, costs=utg.maestro_route_costs(), current=current)
    assert not recovered['alternative']['anchor_missing_state']
    assert not recovered['alternative']['anchor_missing_cluster']


@pytest.mark.parametrize('known_count', [0, 3])
def test_phase10_two_anchor_misses_deprioritize_known_cluster_until_growth(case, known_count):
    runtime = case.runtime
    runtime.utg = case.case.utg
    first = screen('first', view('first', 'First'), index=4)
    second = screen('second', view('second', 'Second'), index=5)
    sibling = screen('third', view('third', 'Third'), index=6)
    known = [first, second, sibling][:known_count]
    case.case.cluster.get_states = lambda: known
    runtime._guidance_budget = Budget()

    for native in (first, second):
        runtime.candidate = case.case.candidate(native, native.state_str, 'switch to layout')
        runtime.block_navigation('goal_anchor_missing')
    unrelated = case.case.candidate(sibling, 'third', 'open overview')

    def route_failed():
        return _phase10_summaries(runtime, (unrelated,), costs={6: 1})['third']['route_failed_cluster']

    assert route_failed() is bool(known_count)
    known.append(screen('newly-recorded', index=7))
    assert not route_failed()


@pytest.mark.parametrize('route_cost', [1, 4])
def test_phase10_window_chain_skips_missing_cluster_in_both_route_pools(case, monkeypatch, route_cost):
    runtime = case.runtime
    historical = screen('historical', view('field', 'Field'), index=4)
    distant = screen('distant', view('category', 'Category'), index=5)
    missing = case.case.candidate(historical, 'missing', 'confirm field')
    next_goal = case.case.candidate(distant, 'next', 'create category')
    utg = case.case.utg
    utg.maestro_route_costs = lambda: {5: route_cost}
    runtime.utg = utg
    runtime.candidate, runtime._guidance_budget = missing, Budget()
    runtime.block_navigation('goal_anchor_missing')
    evidence = GuidanceEvidence(
        anchor_history='untried',
        follow_up_actions=(FollowUpAction(ActionKind.CLICK, 'detail', 'app:id/detail', 'Detail'),),
    )
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), (next_goal,)))
    monkeypatch.setattr(android_runtime, 'read_guidance_evidence', lambda *_: {'next': evidence})
    case.backend.responses['goal_selection'] = {'candidate_id': 'next'}

    assert runtime.select(utg, chain=True) is None
    assert not case.backend.requests


def test_phase10_retry_falls_back_when_only_current_page_goal_is_verified(case, monkeypatch):
    runtime = case.runtime
    current = screen('current', view('completed', 'Completed'), view('fresh', 'Fresh'), index=9)
    historical = screen('historical', view('missing', 'Missing'), index=4)
    completed = case.case.candidate(current, 'completed', 'open completed')
    missing = case.case.candidate(historical, 'missing', 'select missing')
    utg = case.case.utg
    utg.maestro_route_costs = lambda: {4: 1, 9: 0}
    runtime.utg = utg
    runtime._verified_functions |= {verification_key(completed)}
    runtime.candidate, runtime._guidance_budget = missing, Budget()
    runtime.block_navigation('goal_anchor_missing')
    assert runtime.claim_guidance_retry()
    before = _phase10_snapshot(runtime, current)
    tried = next(action for action in discover_frontier_actions(current, before, utg, ())
                 if action.widget_id == completed.target_widget_id)
    runtime._attempted_follow_ups |= {tried.family_action}
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), (completed,)))
    monkeypatch.setattr(android_runtime, 'read_guidance_evidence', lambda *_: {})
    case.backend.responses['goal_selection'] = {'candidate_id': 'completed'}

    selected = runtime.select(utg, current_state=current, retry=True)

    assert selected.candidate_id == 'live-frontier-9'
    assert runtime._live_frontier_action.resource_id == 'app:id/fresh'
    assert not case.backend.requests


@pytest.mark.parametrize(('source', 'same_activity', 'has_follow_ups', 'status', 'verified'), [
    ('primary', True, False, 'PASS', True),
    ('live', True, False, 'PASS', True),
    ('primary', False, False, 'PASS', False),
    ('primary', True, True, 'PASS', False),
    ('primary', True, False, 'UNKNOWN', False),
    ('multi_step', True, False, 'PASS', False),
])
def test_phase10_only_verified_leaf_clicks_deduplicate_across_states(
        case, source, same_activity, has_follow_ups, status, verified):
    runtime = case.runtime
    origin = screen('origin', view('panel', 'Panel'), index=4, activity='app/.Main')
    alias = screen('alias', view('panel', 'Panel'), index=5,
                   activity='app/.Main' if same_activity else 'app/.Other')
    candidate = case.case.candidate(origin, 'original', 'open panel')
    later = case.case.candidate(alias, 'alias', 'open options', cluster='2')
    if not same_activity:
        # Native IDs normally incorporate activity. Force an overlapping ID to exercise its scope.
        later = replace(later, target_widget_id=candidate.target_widget_id,
                        widgets=(replace(later.widgets[0], widget_id=candidate.target_widget_id),))
    click = f'click:{candidate.target_widget_id}'
    subgoals = (f'back:android:back', click) if source == 'multi_step' else (click,)
    runtime._before_activity = origin.foreground_activity
    runtime.state = GoalState(runtime.run_id, 'goal', 0, status=GoalStatus(status), subgoals=subgoals)
    if source == 'live':
        runtime._live_frontier_action, = discover_frontier_actions(
            origin, _phase10_snapshot(runtime, origin), None, ())
    else:
        runtime.candidate = candidate
    runtime.finish(status, 'Observed goal outcome', mark_attempted=False)
    anchor_source = GuidanceSource(later.candidate_id, alias, None)
    follow_ups = (FollowUpAction(ActionKind.CLICK, 'detail', 'app:id/detail', 'Detail'),)
    evidence = GuidanceEvidence(follow_up_actions=follow_ups if has_follow_ups else ())

    summary = _phase10_summaries(runtime, (later,), costs={5: 1}, evidence={'alias': evidence},
                                 sources=(anchor_source,))['alias']

    assert candidate.target_widget_id == later.target_widget_id
    assert summary['goal_verified'] is verified


@pytest.mark.parametrize(('shape', 'status', 'change', 'budget_events', 'explore'), [
    ('search', 'PASS', 'state', 8, True),
    ('clicks', 'PASS', 'activity', 8, True),
    ('search', 'PASS', 'none', 8, False),
    ('clicks', 'PASS', 'state', 8, False),
    ('search', 'UNKNOWN', 'state', 8, False),
    ('search', 'FAIL', 'state', 8, False),
    ('search', 'PASS', 'state', None, False),
    ('search', 'PASS', 'state', 0, False),
])
def test_phase10_observed_multi_step_pass_unlocks_full_destination_frontier(
        case, monkeypatch, shape, status, change, budget_events, explore):
    runtime = case.runtime
    search = view('query_field', '', editable=True, **{'class': 'android.widget.EditText'})
    origin = screen('origin', view('shared', 'Shared tools'), search, index=4)
    destination = screen('origin' if change == 'none' else 'result', view('shared', 'Shared tools'),
                         index=5, activity='app/.Results' if change == 'activity' else None)
    before, after = _phase10_snapshot(runtime, origin), _phase10_snapshot(runtime, destination)
    widget = next(item for item in before.widgets if item.resource_id == 'app:id/query_field')
    click = f'click:{before.widgets[0].widget_id}'
    subgoals = ((f'generate:{widget.widget_id}=query', f'enter:{widget.widget_id}')
                if shape == 'search' else ('back:android:back', click))
    kind, widget_id = step_binding(subgoals[-1])
    action = ActionProposal('final', kind, widget_id, 0)
    budget = Budget(events_left=budget_events if budget_events is not None else 8)
    runtime.state = GoalState(
        runtime.run_id, 'goal', 0, status=GoalStatus.UNKNOWN, subgoals=subgoals, budget=budget,
        observed_action_ids=('first', 'final'), evaluated_action_ids=('first', 'final'),
        action_subgoals=tuple(zip(('first', 'final'), subgoals)), last_action=action,
    )
    runtime._guidance_budget = budget if budget_events is not None else None
    runtime.before = before
    runtime._before_activity = origin.foreground_activity
    candidate = case.case.candidate(origin, 'multi', 'search for records' if shape == 'search' else 'inspect data',
                                    widget=1)
    runtime.goal_contract = replace(freeze_goal_contract(candidate, 'goal', before), reason='Final oracle result')
    oracle = Mock(return_value=GoalAssessment(runtime.run_id, 'goal', 0, action.action_id, status,
                                             'Final observed result', ('observation',)))
    monkeypatch.setattr(android_runtime, 'evaluate_goal', oracle)

    runtime._finish_goal(after, 'observation', None, destination)

    assert [row['status'] for row in case.records('goal_finished')] == [status]
    planned = case.records('follow_up_planned')
    assert [row['target']['resource_id'] for row in planned] == (['app:id/shared'] if explore else [])


# Pillars 1 and 3: reject external settings and Back furniture without filtering app controls.
@pytest.mark.parametrize('resource, label', [
    (None, 'Go to system settings'),
    ('test.app:id/openAndroidSettings', ''),
    (None, 'Device settings'),
    (None, 'Phone settings'),
    (None, 'Permission settings'),
    (None, 'Permissions settings'),
    (None, 'Notification settings'),
    (None, 'Battery settings'),
    (None, 'Accessibility settings'),
    (None, 'Location settings'),
    (None, '去设置'),
    (None, '前往设置'),
    (None, '系统设置'),
    (None, '权限设置'),
    (None, '打开系统设置'),
    (None, '应用权限'),
])
def test_phase10_settings_escape_is_external_risk(resource, label):
    from maestro.guidance_evidence import is_external_risk_control, is_structural_hub_control

    assert is_external_risk_control(resource, label)
    assert not is_structural_hub_control(resource, label)


@pytest.mark.parametrize('label', ['Settings', 'open Settings', '设置', '应用设置', 'Details', 'Data'])
def test_phase10_ordinary_app_settings_are_still_safe(label):
    from maestro.guidance_evidence import is_external_risk_control, is_structural_hub_control

    assert not is_external_risk_control(None, label)
    if label not in {'Details', 'Data'}:
        assert is_structural_hub_control(None, label)


@pytest.mark.parametrize('name, label, blocked', [
    ('toolbar_back', 'Previous page', True),
    ('image_action', 'img Back', True),
    ('iv_back', '', True),
    ('headerBack', '', True),
    ('editor_panel_back_iv', '', True),
    ('back_arrow', '', True),
    ('icon_return_button', '', True),
    ('navigation_up', '', True),
    ('backup_toolbar_back', 'Backup', False),
    ('view', 'Back up toolbar back', False),
    ('feedback_toolbar_back', 'Feedback', False),
    ('background_toolbar_back', 'Background', False),
    ('playback_toolbar_back', 'Playback', False),
    ('callback_toolbar_back', 'Callback', False),
])
def test_phase10_follow_up_back_furniture_only_filters_navigation(name, label, blocked):
    from types import SimpleNamespace

    from maestro.guidance_evidence import _follow_up
    from maestro.schemas import ActionKind, WidgetSnapshot

    resource = f'test.app:id/{name}'
    widget = WidgetSnapshot('control', 'button', label, resource,
                            supported_actions=(ActionKind.CLICK,))
    view = {'resource_id': resource, 'class': 'android.widget.ImageButton'}
    state = SimpleNamespace(foreground_activity='test.app/.Main')
    assert (_follow_up(state, widget, view, ActionKind.CLICK, {}) is None) is blocked


def test_phase10_retry_prioritizes_unverified_work_over_verified_local_candidate():
    from maestro.goal_selection import GoalCandidate
    from maestro.guidance_evidence import guidance_shortlist
    from maestro.schemas import ActionKind, WidgetSnapshot

    widget = WidgetSnapshot('item', 'button', 'Reports', 'test.app:id/reports',
                            supported_actions=(ActionKind.CLICK,))
    local = GoalCandidate('run', 'local', '1', 'open reports', 'state_1.json', '1',
                          (widget,), widget.widget_id)
    remote = GoalCandidate('run', 'remote', '2', 'open report filters', 'state_2.json', '2',
                           (widget,), widget.widget_id)
    summary = dict(first_entry=False, coverage_score=3, navigation_no_transition_origins=0)
    summaries = {
        'local': dict(summary, current_page=True, goal_verified=True, route_actions=0,
                      in_stagnant_cluster=True, exploration_priority=5),
        'remote': dict(summary, current_page=False, goal_verified=False, route_actions=1,
                       exploration_priority=1),
    }

    assert [candidate.candidate_id for candidate, _ in guidance_shortlist(
        (local, remote), summaries, limit=1, prefer_current_page=True
    )] == ['remote']


# Pillar 5: use named ancestors and live descendant labels for composite tab controls.
def _phase10_tab_state(resource=None, *, view_hash='reports-before', **overrides):
    from types import SimpleNamespace

    rows = [
        dict(temp_id=1, parent=-1, resource_id='test.app:id/bottomNavigationView',
             class_name='android.view.ViewGroup'),
        dict(temp_id=2, parent=1, class_name='test.ui.TabLayout'),
        dict(temp_id=3, parent=2, children=[4], class_name='android.view.ViewGroup',
             resource_id=resource, clickable=True, view_str=view_hash),
        dict(temp_id=4, parent=3, text='  Reports  ', class_name='android.widget.TextView'),
        dict(temp_id=5, parent=2, children=[6], class_name='android.view.ViewGroup',
             resource_id=resource, clickable=True, view_str='other-tab'),
        dict(temp_id=6, parent=5, text='Profile', class_name='android.widget.TextView'),
    ]
    for row in rows:
        row.update(visible=True, enabled=True, package='test.app', bounds=((0, 0), (50, 50)))
        row['class'] = row.pop('class_name')
    rows[2].update(overrides)
    event = SimpleNamespace(view=rows[2], get_action_type=lambda: SimpleNamespace(name='CLICK'))
    state = SimpleNamespace(foreground_activity='test.app/.Main', state_str=view_hash,
                            structure_str='test structure', views=rows,
                            get_possible_input=lambda: (event,))
    return state, event


@pytest.mark.parametrize('resource', [None, 'test.app:id/tab_item'])
def test_phase10_composite_tab_uses_nearest_named_ancestor_and_survives_native_hash_changes(resource):
    from maestro.android_bridge import snapshot_from_device
    from maestro.goal_selection import GoalCandidate, stable_navigation_identity
    from maestro.guidance_evidence import (
        _navigation_anchor, live_navigation_controls, live_navigation_matches, verification_key,
    )

    state, event = _phase10_tab_state(resource)
    fresh, fresh_event = _phase10_tab_state(resource, view_hash='reports-after')
    identity = _navigation_anchor(state, event)
    fresh_identity = _navigation_anchor(fresh, fresh_event)
    assert identity == (state.foreground_activity, 'test.app:tab/tab_layout',
                        ('reports-before', 'android.view.ViewGroup', 'Reports', None))
    assert fresh_identity != identity
    assert stable_navigation_identity(fresh_identity) == stable_navigation_identity(identity)

    def candidate(state, bound_identity):
        page = snapshot_from_device('run', 0, state)
        widget = next(widget for widget in page.widgets if widget.text.strip() == 'Reports'
                      and widget.supported_actions)
        return page, GoalCandidate('run', 'tab', state.state_str, 'switch to Reports',
                                   'state_1.json', '1', (widget,), widget.widget_id,
                                   navigation_identity=bound_identity)

    page, bound = candidate(state, identity)
    fresh_page, rebound = candidate(fresh, fresh_identity)
    assert verification_key(bound) == verification_key(rebound)
    assert live_navigation_matches(bound, page, live_navigation_controls(state, page))
    fresh_controls = live_navigation_controls(fresh, fresh_page)
    assert live_navigation_matches(rebound, fresh_page, fresh_controls)
    assert live_navigation_matches(bound, fresh_page, fresh_controls)


@pytest.mark.parametrize('flags', [
    {'visible': False}, {'enabled': False}, {'editable': True}, {'password': True},
    {'is_password': True}, {'package': 'foreign.app'}, {'view_str': ''}, {'class': ''},
    {'resource_id': 'foreign.app:id/control'}, {'text': 'Cancel'}, {'text': '123'},
    {'text': 'Button'},
])
def test_phase10_composite_tab_rejects_unsafe_or_uninformative_controls(flags):
    from maestro.guidance_evidence import _navigation_anchor

    state, event = _phase10_tab_state(**flags)
    assert _navigation_anchor(state, event) is None


@pytest.mark.parametrize('scenario', [
    'non_tab', 'ambiguous', 'same_label_different_hash', 'missing_label', 'not_click', 'wrong_parent', 'cyclic',
])
def test_phase10_composite_tab_rejects_unproven_tab_identity(scenario):
    from types import SimpleNamespace

    from maestro.guidance_evidence import _navigation_anchor

    state, event = _phase10_tab_state('test.app:id/tab_item')
    if scenario == 'non_tab':
        state.views[0]['resource_id'] = 'test.app:id/layout'
        state.views[1]['class'] = 'android.view.ViewGroup'
    elif scenario == 'ambiguous':
        state.views[4]['view_str'] = event.view['view_str']
        state.views[5]['text'] = state.views[3]['text']
    elif scenario == 'same_label_different_hash':
        state.views[5]['text'] = 'reports'
    elif scenario == 'missing_label':
        state.views[3]['visible'] = False
    elif scenario == 'not_click':
        event.get_action_type = lambda: SimpleNamespace(name='LONG_CLICK')
    elif scenario == 'wrong_parent':
        event.view['parent'] = 99
    else:
        state.views[1]['class'] = 'android.view.ViewGroup'
        state.views[1]['parent'] = 3
    assert _navigation_anchor(state, event) is None


def test_phase10_composite_tab_preserves_unique_resource_anchor_before_fallback():
    from maestro.guidance_evidence import _navigation_anchor

    state, event = _phase10_tab_state()
    event.view['resource_id'] = 'test.app:id/unique_tab'
    assert _navigation_anchor(state, event) == (
        state.foreground_activity, 'test.app:id/unique_tab',
        ('reports-before', 'android.view.ViewGroup', None, None),
    )