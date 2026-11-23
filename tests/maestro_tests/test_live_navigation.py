"""Reuse a confirmed navigation action on a different current UTG page."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import networkx as nx
import pytest

from .test_compact_guidance import TestCompactGuidance as CompactFixture
from . import test_android_arrival_runtime as fixture
from maestro.android_bridge import GuidanceSource, snapshot_from_device
from maestro.guidance_evidence import attach_navigation_identities


@pytest.fixture
def case():
    context = CompactFixture()
    context.setup_method()
    yield context
    context.teardown_method()


def native_page(index, **changes):
    view = fixture.view('schedule_button', '', view_str='native-schedule', **changes)
    view['widget'] = object()
    event = SimpleNamespace(view=view, get_action_type=lambda: SimpleNamespace(name='CLICK'),
                            get_event_str=lambda _: 'schedule-click')
    page = fixture.page(view, index=index, fingerprint=f'state-{index}')
    page.get_possible_input = lambda: (event,)
    page.find_events_by_widget = lambda _: (event,)
    return page


def trusted_candidate(case):
    source = native_page(6)
    candidate = case.case.candidate(source, 'schedule', "navigate to 'Schedule'")
    source_ref = GuidanceSource(candidate.candidate_id, source, source.views[0]['widget'])
    return attach_navigation_identities((candidate,), (source_ref,))[0]


def test_current_confirmed_navigation_needs_no_route_to_historical_page(case):
    target = trusted_candidate(case)
    current = native_page(67)
    case.utg.maestro_route_costs = lambda: {}
    case.backend.responses['goal_selection'] = {'candidate_id': target.candidate_id}
    selected = case.select((target,), current)
    assert selected == target
    summary = case.backend.requests[0].payload['candidates'][0]
    assert summary['route_actions'] == 0
    assert summary['current_page'] is True
    assert case.runtime.live_navigation_available(current) is True
    assert case.runtime.arrival_problem(current) is None


def test_real_native_state_can_prepare_original_click_from_different_utg_state(case):
    from .test_native_android_actions import native_state, view
    from droidbot.input_event import TouchEvent

    source = native_state(view(1, 'schedule_button', clickable=True))
    source.set_id(6)
    original = source.views[1]['widget']
    historical = case.case.candidate(source, 'schedule', 'navigate to Schedule', widget=1)
    (target,) = attach_navigation_identities(
        (historical,), (GuidanceSource('schedule', source, original),))
    assert target.navigation_identity is not None
    current = native_state(view(1, 'schedule_button', clickable=True))
    current.set_id(67)
    case.utg.maestro_route_costs = lambda: {}
    case.backend.responses['goal_selection'] = {'candidate_id': target.candidate_id}
    assert case.select((target,), current) == target
    assert case.runtime.live_navigation_available(current)
    case.backend.responses['oracle'] = {'kind': 'ui_change', 'widget_id': target.target_widget_id}
    with patch('maestro.android_bridge._event_classes', return_value=(TouchEvent, None)):
        action = case.runtime.prepare(current)
        assert isinstance(action, TouchEvent)
        assert action.view is current.views[1]
        assert case.runtime.preflight(action, current)


@pytest.mark.parametrize('variant', (
    'different_activity', 'other_app', 'different_signature', 'different_stable_id',
    'duplicate_resource', 'disabled', 'selected', 'checked', 'untrusted', 'business', 'occluded'))
def test_live_navigation_shortcut_rejects_unconfirmed_or_unusable_target(case, variant):
    target = trusted_candidate(case)
    current = native_page(67)
    if variant == 'different_activity':
        current.foreground_activity = 'app/.Other'
    elif variant == 'other_app':
        current.foreground_activity = 'other/.Main'
    elif variant == 'different_signature':
        current.views[0]['view_str'] = 'another-native-control'
    elif variant == 'different_stable_id':
        current.views[0]['text'] = 'another control'
    elif variant == 'duplicate_resource':
        current.views = (*current.views, dict(current.views[0]))
    elif variant == 'disabled':
        current.views[0]['enabled'] = False
    elif variant in ('selected', 'checked'):
        current.views[0][variant] = True
    elif variant == 'untrusted':
        target = replace(target, navigation_identity=None)
    elif variant == 'business':
        target = replace(target, function='Save schedule')
    case.runtime.candidate = target
    snapshot = snapshot_from_device(case.runtime.run_id, 0, current)
    if variant == 'occluded':
        snapshot = replace(snapshot, widgets=tuple(replace(w, input_occluded=True)
                                                  for w in snapshot.widgets))
    with patch('maestro.android_runtime.snapshot_from_device', return_value=snapshot):
        assert case.runtime.live_navigation_available(current) is False


def test_already_selected_live_navigation_is_skipped_not_rerouted(case):
    target = trusted_candidate(case)
    current = native_page(67, selected=True)
    case.utg.maestro_route_costs = lambda: {}
    assert case.select((target,), current) is None
    assert case.backend.requests == []
    assert any(row['event'] == 'goal_already_satisfied' for row in case.case.trace())


def historical_schedule(case, source, candidate_id):
    candidate = case.case.candidate(source, candidate_id, 'navigate to Schedule')
    origin = GuidanceSource(candidate_id, source, source.views[0]['widget'])
    case.utg.G.add_node(source.state_str, state=source)
    return candidate, origin


def use_historical_routes(case):
    case.utg.G = nx.DiGraph()
    case.utg.transitions = ()
    case.utg.is_event_explored = lambda *_: False
    case.utg.maestro_route_costs = lambda: {24: 1, 67: 4}


def test_selected_historical_route_cannot_displace_an_actionable_alias(case):
    use_historical_routes(case)
    already, already_source = historical_schedule(case, native_page(24, selected=True), 'already')
    actionable, actionable_source = historical_schedule(case, native_page(67), 'actionable')
    current = fixture.page(fixture.view('search', 'Search'), index=90, fingerprint='current')
    case.backend.responses['goal_selection'] = {'candidate_id': actionable.candidate_id}

    selected = case.select((already, actionable), current, sources=(already_source, actionable_source))

    assert selected is not None and selected.candidate_id == actionable.candidate_id
    offered = case.backend.requests[0].payload['candidates']
    assert [item['candidate_id'] for item in offered] == ['actionable']
    assert not offered[0]['goal_verified']
    assert case.runtime._verified_functions == frozenset()
    trigger = next(row for row in case.case.trace() if row['event'] == 'low_growth')
    assert trigger['route_rejections'] == [
        {'candidate_id': 'already', 'reason': 'historical_anchor_already_selected'}]


def test_historical_noop_only_pool_returns_to_exploration_without_call(case):
    use_historical_routes(case)
    candidate, source = historical_schedule(case, native_page(24, selected=True), 'already')
    current = fixture.page(fixture.view('search', 'Search'), index=90, fingerprint='current')

    assert case.select((candidate,), current, sources=(source,)) is None

    assert not case.backend.requests
    assert case.case.trace()[-1]['reason'] == 'all_bound_historical_navigation_noop'


@pytest.mark.parametrize('current_matches', (True, False))
def test_selected_historical_source_preserves_actual_transition_or_valid_live_anchor(case, current_matches):
    use_historical_routes(case)
    origin_page = native_page(24, selected=True)
    candidate, source = historical_schedule(case, origin_page, 'keep')
    if current_matches:
        current = native_page(67)
    else:
        event, = origin_page.get_possible_input()
        destination = native_page(91)
        case.utg.G.add_node(destination.state_str, state=destination)
        case.utg.G.add_edge(origin_page.state_str, destination.state_str,
                            events={event.get_event_str(origin_page): {'event': event}})
        current = fixture.page(fixture.view('search', 'Search'), index=90, fingerprint='current')
    case.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}

    selected = case.select((candidate,), current, sources=(source,))

    assert selected is not None and selected.candidate_id == candidate.candidate_id
    assert case.backend.requests[0].payload['candidates'][0]['route_actions'] == (0 if current_matches else 1)
