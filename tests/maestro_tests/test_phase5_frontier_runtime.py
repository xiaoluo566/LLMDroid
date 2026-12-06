"""Synthetic EventLog coverage for compact frontier orchestration."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from . import test_guidance_follow_up_runtime as follow_up
from . import test_reactive_form as forms
from .test_android_arrival_runtime import view
from maestro.android_bridge import CandidatePool
from maestro.decision_backend import ModelResponse
from maestro.schemas import Budget


@pytest.fixture
def case(monkeypatch):
    scenario = follow_up.TestGuidanceFollowUp()
    scenario.setup_method()
    scenario.runtime._to_state_recapture_delay = 0
    monkeypatch.setattr('maestro.android_bridge._key_event_class', lambda: Key)
    monkeypatch.setattr('maestro.android_bridge._gesture_event', gesture)
    try:
        yield scenario
    finally:
        scenario.teardown_method()


class Key:
    def __init__(self, name):
        self.name = name

    def get_views(self):
        return []


def gesture(kind, native_view):
    event = follow_up.Touch(native_view)
    event.kind = kind.value
    return event


def screen(state, *widgets, family=None, index=2, activity=None):
    page = follow_up.native_page(state, family or state, *widgets, index=index)
    if activity:
        page.foreground_activity = activity
    events = []
    for widget in widgets:
        if widget.get('clickable') and not widget.get('editable'):
            events.append(follow_up.Touch(widget))
        kinds = []
        if widget.get('scrollable'):
            widget['widget'] = SimpleNamespace(get_scroll_type=lambda: SimpleNamespace(name='Vertical'))
            kinds.append('SCROLL_BOTTOM_UP')
        if widget.get('long_clickable'):
            kinds.append('LONG_CLICK')
        if widget.get('editable'):
            kinds.append('INPUT')
        events.extend(SimpleNamespace(view=widget, get_action_type=lambda kind=kind: SimpleNamespace(name=kind))
                      for kind in kinds)
    page.get_possible_input = lambda: tuple(events)
    page.find_events_by_widget = lambda widget: tuple(
        event for event in events if event.view['widget'] is widget)
    return page


def open_hub(case, monkeypatch, hub):
    event = case.select(monkeypatch, first_entry=True)
    selected = view('schedule', 'Schedule', selected=True)
    observed = screen(hub.state_str, selected, *hub.views, family=hub.structure_str, index=hub.get_id())
    hub.views = observed.views
    hub.get_possible_input = observed.get_possible_input
    hub.find_events_by_widget = observed.find_events_by_widget
    case.report(event, case.origin, hub, 'open-hub')
    assert [row['status'] for row in case.records('goal_finished')] == ['PASS']
    return case.runtime


def fire(case, before, after, expected, tag=None):
    event = case.runtime.prepare(before)
    assert event is not None
    assert case.runtime.preflight(event, before)
    if isinstance(event, Key):
        assert event.name == expected
    else:
        assert event.view['resource_id'] == f'app:id/{expected}'
    case.report(event, before, after, tag or expected)
    return event


def test_deep_spoke_backtracks_to_live_sibling(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    first = screen('first', view('detail', 'Detail'), index=3)
    second = screen('second', view('row', 'Open row'), index=4)
    leaf = screen('leaf', view('too_deep', 'Another item'), index=5)
    runtime = open_hub(case, monkeypatch, hub)

    fire(case, hub, first, 'branch')
    fire(case, first, second, 'detail')
    fire(case, second, leaf, 'row')
    fire(case, leaf, second, 'BACK', 'back-to-second')
    fire(case, second, first, 'BACK', 'back-to-first')
    fire(case, first, hub, 'BACK', 'back-to-root')
    event = runtime.prepare(hub)
    assert event is not None and event.view['resource_id'] == 'app:id/sibling'
    plans = case.records('follow_up_planned')
    assert [row['frontier_depth'] for row in plans[:3]] == [0, 1, 2]
    assert [row['frontier_category'] for row in plans[:3]] == ['click'] * 3
    assert all(row['frontier_category'] == 'back' for row in plans[3:6])


def test_back_preflight_rejects_stale_page_and_stops_after_two_noops(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    leaf = screen('leaf', index=3)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, leaf, 'branch')
    back = runtime.prepare(leaf)
    assert back.name == 'BACK' and runtime.preflight(back, leaf)
    assert not runtime.preflight(back, hub)
    case.report(back, leaf, leaf, 'noop-back-one')
    fire(case, leaf, leaf, 'BACK', 'noop-back-two')
    assert runtime.prepare(leaf) is None
    assert runtime._frontier_session is None
    assert not runtime.uncertain_write


def test_same_structure_modal_gets_its_own_spoke(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    dialog = dict(view('dialog_surface', '', **{'class': 'android.app.Dialog'}), clickable=False)
    modal = screen('modal', dialog, view('details', 'Details'), family='hub')
    runtime = open_hub(case, monkeypatch, hub)

    fire(case, hub, modal, 'branch')
    assert case.records('follow_up_planned')[-1]['frontier_depth'] == 1
    fire(case, modal, modal, 'details')
    fire(case, modal, hub, 'BACK')
    assert runtime.prepare(hub).view['resource_id'] == 'app:id/sibling'


def scroll_view():
    return dict(view('list', '', scrollable=True, **{'class': 'android.widget.ScrollView'}),
                clickable=False, bounds=[[0, 0], [200, 400]])


def test_two_scrolls_rescan_and_prioritize_revealed_clicks(case, monkeypatch):
    hub = screen('hub', scroll_view(), family='list')
    revealed = screen('revealed', scroll_view(), view('entry', 'Entry'), family='scrolled-list')
    after_entry = screen('after-entry', scroll_view(), family='scrolled-list')
    deepest = screen('deepest', scroll_view(), family='scrolled-list')
    runtime = open_hub(case, monkeypatch, hub)

    assert fire(case, hub, revealed, 'list', 'scroll-one').kind == 'SWIPE_UP'
    fire(case, revealed, after_entry, 'entry')
    assert fire(case, after_entry, deepest, 'list', 'scroll-two').kind == 'SWIPE_UP'
    assert runtime.prepare(deepest) is None
    assert [row['frontier_category'] for row in case.records('follow_up_planned')] == [
        'scroll', 'click', 'scroll'
    ]


def test_scroll_recovers_hidden_sibling_and_reveals_row_with_reused_resource(case, monkeypatch):
    hub = screen('hub', view('branch', 'Branch'), view('entry', 'First entry'),
                 view('sibling', 'Sibling'), scroll_view())
    hidden = screen('hidden', scroll_view(), family='hub')
    visible = screen('visible', view('entry', 'Second entry'), view('sibling', 'Sibling'), scroll_view(),
                     family='hub')
    stayed = screen('stayed', view('sibling', 'Sibling'), family='hub')
    runtime = open_hub(case, monkeypatch, hub)

    fire(case, hub, hidden, 'branch')
    fire(case, hidden, visible, 'list', 'scroll')
    event = fire(case, visible, stayed, 'entry', 'second-entry')
    assert event.view['text'] == 'Second entry'
    assert runtime.prepare(stayed).view['resource_id'] == 'app:id/sibling'


def search(text='', *, focused=True):
    return view('search_query', text, editable=True, focused=focused)


def configure_search(case, monkeypatch):
    complete = case.backend.complete

    def reply(request):
        if request.role != 'data':
            return complete(request)
        case.backend.requests.append(request)
        widget_id, name = request.payload['current_subgoal'].removeprefix('generate:').split('=')
        assert name == 'search_query'
        return ModelResponse(request.request_id, {
            'action': {'kind': 'TEXT', 'widget_id': widget_id, 'value': 'Example'},
            'variable': {'name': name, 'value': 'Example'},
        })

    def text_event(view, text):
        return SimpleNamespace(view=view, text=text, get_views=lambda: [view])

    monkeypatch.setattr(case.backend, 'complete', reply)
    monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (follow_up.Touch, text_event))


def test_search_types_then_enters_before_opening_results(case, monkeypatch):
    hub = screen('hub', search())
    typed = screen('typed', search('Example'), view('result', 'First result'), family='hub')
    results = screen('results', view('result', 'First result'))
    runtime = open_hub(case, monkeypatch, hub)
    configure_search(case, monkeypatch)

    assert fire(case, hub, typed, 'search_query').text == 'Example'
    fire(case, typed, results, 'ENTER')
    event = runtime.prepare(results)
    assert event is not None and event.view['resource_id'] == 'app:id/result'
    assert case.records('follow_up_planned')[-1]['frontier_depth'] == 1


def test_frontier_suspends_for_form_then_resumes_parent_sibling(case, monkeypatch):
    hub = screen('hub', view('editor', 'Editor'), view('sibling', 'Sibling'))
    opened = forms.editor('editor', '')
    filled = forms.editor('filled', 'Example')
    runtime = open_hub(case, monkeypatch, hub)
    forms.configure_data(case, monkeypatch, ('Example',))

    fire(case, hub, opened, 'editor')
    assert runtime._frontier_session.suspended_for_form
    assert fire(case, opened, filled, 'detail_1').text == 'Example'
    fire(case, filled, hub, 'save_details')
    assert not runtime._frontier_session.suspended_for_form
    assert case.records('reactive_form_finished')[-1]['status'] == 'PASS'
    event = runtime.prepare(hub)
    assert event is not None and event.view['resource_id'] == 'app:id/sibling'


@pytest.mark.parametrize('kind', ['SWIPE_UP', 'LONG_PRESS', 'BACK'])
def test_missing_read_only_post_state_does_not_mark_uncertain_write(case, monkeypatch, kind):
    widget = (scroll_view() if kind == 'SWIPE_UP'
              else dict(view('entry', 'Entry', long_clickable=True), clickable=kind == 'BACK'))
    hub = screen('hub', widget)
    runtime = open_hub(case, monkeypatch, hub)
    current = hub
    if kind == 'BACK':
        current = screen('leaf', index=3)
        fire(case, hub, current, 'entry')
    event = runtime.prepare(current)
    assert event is not None and runtime.preflight(event, current)
    assert getattr(event, 'kind', getattr(event, 'name', None)) == kind

    device = SimpleNamespace(get_current_state=Mock(return_value=None))
    runtime.on_event_result(event, SimpleNamespace(
        tag='missing', from_state=current, to_state=None, dispatched=True, device=device,
    ))

    assert not runtime.uncertain_write
    assert device.get_current_state.call_count == 3
    assert runtime.prepare(current) is None
    assert case.records('follow_up_finished')[-1]['status'] == 'UNKNOWN'


def test_frontier_stops_after_three_noop_siblings(case, monkeypatch):
    hub = screen('hub', *(view(name, name.title()) for name in ('a', 'b', 'c', 'd')))
    runtime = open_hub(case, monkeypatch, hub)
    for name in ('a', 'b', 'c'):
        fire(case, hub, hub, name)
    assert runtime.prepare(hub) is None
    assert runtime._frontier_session is None
    assert all(row['frontier_category'] == 'click' for row in case.records('follow_up_planned'))


@pytest.mark.parametrize('counter', ['total_actions', 'backtracks'])
def test_frontier_hard_counter_stops_with_work_remaining(case, monkeypatch, counter):
    from maestro.subtree_frontier import MAX_BACKTRACKS, MAX_SUBTREE_ACTIONS

    limit = MAX_SUBTREE_ACTIONS if counter == 'total_actions' else MAX_BACKTRACKS
    hub = screen('hub', view('entry', 'Entry'), view('sibling', 'Sibling'))
    runtime = open_hub(case, monkeypatch, hub)
    runtime._frontier_session = replace(runtime._frontier_session, **{counter: limit - 1})
    if counter == 'total_actions':
        fire(case, hub, hub, 'entry')
    else:
        leaf = screen('leaf', index=3)
        fire(case, hub, leaf, 'entry')
        fire(case, leaf, hub, 'BACK')
    assert runtime.prepare(hub) is None
    assert runtime._frontier_session is None


@pytest.mark.parametrize('kind', ['CLICK', 'SWIPE_UP', 'LONG_PRESS', 'TEXT'])
def test_live_fallback_is_grounded_and_spends_no_selection_calls(case, monkeypatch, kind):
    widget = {
        'CLICK': view('entry', 'Entry'),
        'SWIPE_UP': scroll_view(),
        'LONG_PRESS': dict(view('entry', 'Entry', long_clickable=True), clickable=False),
        'TEXT': search(),
    }[kind]
    current = screen('current', widget)
    runtime, utg = case.runtime, case.case.utg
    utg.maestro_route_costs = lambda: {2: 0}
    monkeypatch.setattr('maestro.android_runtime.read_candidate_pool', lambda *_: CandidatePool((), ()))
    monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (follow_up.Touch, None))
    if kind == 'TEXT':
        configure_search(case, monkeypatch)

    candidate = runtime.select(utg, current_state=current)
    assert candidate is not None and candidate.state_id == '2'
    assert runtime._guidance_budget == Budget(events_left=40, model_calls_left=16)
    assert not case.backend.requests
    event = runtime.prepare(current)
    assert event is not None and runtime.preflight(event, current)
    assert runtime.state.last_action.kind.value == kind
    assert case.records('live_frontier_fallback_activated')[-1]['live_action_count'] == 1
    assert not any(request.role == 'goal_selection' for request in case.backend.requests)
    if kind == 'CLICK':
        destination = screen('destination', view('sibling', 'Sibling'), index=3)
        case.report(event, current, destination, 'fallback-click')
        assert [row['status'] for row in case.records('goal_finished')] == ['PASS']
        assert runtime.prepare(destination).view['resource_id'] == 'app:id/sibling'


def test_window_chain_claim_after_dispatch_is_bounded_by_novelty_and_cap(case):
    runtime = case.runtime
    runtime._guidance_budget = Budget(events_left=6, model_calls_left=2)
    runtime._window_dispatched_any = True
    runtime._window_goals_completed = 4
    runtime._window_zero_novelty_goals = 1
    assert runtime.claim_window_chain()
    runtime._window_chain_pending = False
    runtime._window_goals_completed = 5
    assert not runtime.claim_window_chain()
    runtime._window_goals_completed = 4
    runtime._window_zero_novelty_goals = 2
    assert not runtime.claim_window_chain()
    runtime._window_zero_novelty_goals = 1
    runtime._guidance_budget = replace(runtime._guidance_budget, events_left=5)
    assert not runtime.claim_window_chain()


def test_retry_fallback_uses_grounded_click_even_if_label_names_a_gesture(case, monkeypatch):
    current = screen('current', view('guide', 'Swipe up help'))
    runtime, utg = case.runtime, case.case.utg
    utg.maestro_route_costs = lambda: {2: 0}
    runtime._guidance_budget = Budget(model_calls_left=5)
    runtime._guidance_retry_reason = 'utg_paths_exhausted'
    assert runtime.claim_guidance_retry()
    monkeypatch.setattr('maestro.android_runtime.read_candidate_pool', lambda *_: CandidatePool((), ()))
    monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (follow_up.Touch, None))

    selected = runtime.select(utg, current_state=current, retry=True)
    assert selected is not None and runtime._guidance_budget.model_calls_left == 5
    assert not case.backend.requests
    event = runtime.prepare(current)
    assert event is not None and runtime.preflight(event, current)
    assert event.view is current.views[0]
