"""Stage A contracts for discovering and ordering grounded frontier actions."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from . import test_android_arrival_runtime as fixture
from maestro.android_bridge import snapshot_from_device
from maestro.decision_backend import FakeDecisionBackend, ModelResponse
from maestro.schemas import ActionKind, Budget


def control(resource, label, **attributes):
    return dict(fixture.view(resource, label), **attributes)


def native_page(*rows):
    views = tuple(view for view, _, _ in rows)
    state = fixture.page(*views, fingerprint='hub')
    state.structure_str = 'hub-structure'
    events = []
    for index, (view, actions, axis) in enumerate(rows):
        view['temp_id'] = index
        view['view_str'] = f'control-{index}'
        view['widget'] = SimpleNamespace(get_scroll_type=lambda axis=axis: SimpleNamespace(name=axis))
        events.extend(
            SimpleNamespace(view=view, get_action_type=lambda action=action: SimpleNamespace(name=action))
            for action in actions
        )
    state.get_possible_input = lambda: tuple(events)
    return state, snapshot_from_device('run', 0, state)


@pytest.mark.parametrize('description', ['More options', 'overflow', 'options', 'menu',
                                         '更多选项', '选项', '菜单'])
def test_checked_toggle_and_unlabeled_overflow_are_grounded(description):
    from maestro.subtree_frontier import discover_frontier_actions

    toggle = fixture.view('preference', 'Preference', checkable=True, selected=True, checked=True)
    overflow = dict(fixture.view('unused', ''), resource_id=None, content_description=description)
    year = dict(fixture.view('unused', '2025'), resource_id=None)
    selected = fixture.view('selected', 'Selected tab', selected=True)
    commit = fixture.view('submit', 'Submit')
    dismissed = fixture.view('dismiss', 'Dismiss')
    state, page = native_page(*((view, ('CLICK',), None)
                                for view in (toggle, overflow, year, selected, commit, dismissed)))
    utg = SimpleNamespace(transitions=())

    actions = discover_frontier_actions(state, page, utg, frozenset())
    assert [(action.category, action.label) for action in actions] == [
        ('toggle', 'Preference'), ('click', description),
    ]
    assert actions[0].is_checkable and not actions[1].resource_id

    only_overflow = discover_frontier_actions(state, page, utg, {actions[0].family_action})
    assert only_overflow == actions[1:]
    event = state.get_possible_input()[0]
    utg.transitions = ((state, event, state),)
    assert discover_frontier_actions(state, page, utg, frozenset()) == actions[1:]


def test_rich_actions_are_bounded_live_grounded_and_respect_history():
    from maestro.subtree_frontier import discover_frontier_actions

    query = control('search_input', '', editable=True, clickable=False)
    second_query = control('search_backup', '', editable=True, clickable=False)
    edit = control('title', '', editable=True, clickable=False)
    item = control('entry', 'Open entry', clickable=False, long_clickable=True)
    second_item = control('secondary_entry', 'Open another entry', clickable=False, long_clickable=True)
    delete = control('delete_entry', 'Delete entry', clickable=False, long_clickable=True)
    horizontal = control('horizontal', '', scrollable=True, clickable=False)
    small = control('short_list', '', scrollable=True, clickable=False)
    primary = control('primary_list', '', scrollable=True, clickable=False, bounds=[[0, 0], [350, 420]])
    picker = control('date_picker', '', scrollable=True, clickable=False, bounds=[[0, 0], [390, 450]])
    state, page = native_page(
        (query, ('INPUT',), None), (second_query, ('INPUT',), None), (edit, ('INPUT',), None),
        (item, ('LONG_CLICK',), None), (second_item, ('LONG_CLICK',), None), (delete, ('LONG_CLICK',), None),
        (horizontal, ('SCROLL_BOTTOM_UP',), 'Horizontal'), (small, ('SCROLL_BOTTOM_UP',), 'Vertical'),
        (primary, ('SCROLL_BOTTOM_UP',), 'ALL'), (picker, ('SCROLL_BOTTOM_UP',), 'Vertical'),
    )
    utg = SimpleNamespace(transitions=())
    actions = discover_frontier_actions(state, page, utg, frozenset(),
                                        prior_widget_ids={page.widgets[1].widget_id},
                                        prior_resource_ids={primary['resource_id']})

    assert [(action.category, action.kind, action.resource_id) for action in actions] == [
        ('search', ActionKind.TEXT, query['resource_id']),
        ('long_press', ActionKind.LONG_PRESS, item['resource_id']),
        ('scroll', ActionKind.SWIPE_UP, primary['resource_id']),
    ]
    assert [action.is_new for action in actions] == [True, True, False]
    assert discover_frontier_actions(state, page, utg, set(),
                                     allow_search=False, allow_scroll=False, allow_long_press=False) == ()
    blocked = {actions[0].family_action, actions[1].family_action}
    assert [action.resource_id for action in discover_frontier_actions(state, page, utg, blocked)] == [
        second_query['resource_id'], second_item['resource_id'], primary['resource_id'],
    ]
    events = state.get_possible_input()
    utg.transitions = ((state, events[0], state), (state, events[3], state))
    assert discover_frontier_actions(state, page, utg, frozenset()) == discover_frontier_actions(
        state, page, SimpleNamespace(transitions=()), blocked,
    )


def test_discovery_rejects_stale_and_occluded_controls_and_preserves_labeled_long_press_history():
    from maestro.subtree_frontier import discover_frontier_actions

    first = control('unused', 'First entry', clickable=False, long_clickable=True, resource_id=None)
    second = control('unused', 'Second entry', clickable=False, long_clickable=True, resource_id=None)
    state, page = native_page((first, ('LONG_CLICK',), None), (second, ('LONG_CLICK',), None))
    utg = SimpleNamespace(transitions=())

    assert discover_frontier_actions(state, replace(page, state_id='stale'), utg, set()) == ()
    assert discover_frontier_actions(None, page, utg, set()) == ()
    assert discover_frontier_actions(state, None, utg, set()) == ()
    occluded = replace(page, widgets=(replace(page.widgets[0], input_occluded=True), page.widgets[1]))
    assert [action.label for action in discover_frontier_actions(state, occluded, utg, set())] == [
        'Second entry',
    ]
    utg.transitions = ((state, state.get_possible_input()[0], state),)
    assert [action.label for action in discover_frontier_actions(state, page, utg, set())] == ['Second entry']


@pytest.mark.parametrize('label', ['Continue', '下一步'])
def test_submit_alias_is_only_excluded_when_a_form_is_open(label):
    from maestro.subtree_frontier import discover_frontier_actions

    forward = control('forward', label, long_clickable=True)
    search = control('search', '', editable=True, clickable=False)
    field = control('title', '', editable=True, clickable=False)
    options = ((forward, ('CLICK', 'LONG_CLICK'), None), (search, ('INPUT',), None))
    utg = SimpleNamespace(transitions=())

    state, page = native_page(*options)
    assert [action.category for action in discover_frontier_actions(state, page, utg, set())] == [
        'click', 'search', 'long_press',
    ]
    state, page = native_page(*options, (field, ('INPUT',), None))
    assert [action.category for action in discover_frontier_actions(state, page, utg, set())] == ['search']


def test_heuristic_orders_by_category_novelty_resource_and_label():
    from maestro.subtree_frontier import FrontierAction, rank_frontier_actions_heuristic

    click = FrontierAction(ActionKind.CLICK, 'a', '', 'A', ('a',), True, False, 'click')
    resource = fixture.view('entry', '')['resource_id']
    old = replace(click, widget_id='old', resource_id=resource, is_new=False)
    grounded = replace(click, widget_id='new', label='z', resource_id=resource)
    earlier_label = replace(grounded, widget_id='label', label='B')
    search = replace(click, kind=ActionKind.TEXT, category='search')
    press = replace(click, kind=ActionKind.LONG_PRESS, category='long_press')
    scroll = replace(click, kind=ActionKind.SWIPE_UP, category='scroll')

    ordered = rank_frontier_actions_heuristic((scroll, grounded, old, press, click, search, earlier_label))

    assert ordered == (earlier_label, grounded, click, old, search, press, scroll)


@pytest.fixture
def planner_inputs():
    from maestro.subtree_frontier import FrontierAction

    state, page = native_page((fixture.view('entry', 'Entry'), ('CLICK',), None))
    resource = state.views[0]['resource_id']
    actions = tuple(FrontierAction(ActionKind.CLICK, f'w{i:02}', resource, f'Entry {i:02}',
                                   (i,), True, False, 'click') for i in range(18))
    return page, actions


def test_frontier_planner_spends_one_call_and_keeps_unmentioned_actions(planner_inputs):
    from maestro.subtree_frontier import FrontierPlanner

    page, actions = planner_inputs
    backend = FakeDecisionBackend({'planner_frontier': {'ordered_widget_ids': ['w05', 'w01']}})
    budget = Budget(model_calls_left=2)
    ordered, remaining = FrontierPlanner(backend).plan_hub(
        'run', 'goal', page, actions, budget, 'request', {'previous'}, {actions[0].resource_id},
    )

    assert ordered == (actions[5], actions[1], *(a for a in actions if a not in (actions[5], actions[1])))
    assert remaining == budget.consume_model_call()
    request, = backend.requests
    assert (request.role, request.request_id, request.timeout_seconds) == ('planner_frontier', 'request', 15.0)
    assert len(request.payload['actions']) == 16
    assert request.payload['actions'][0] == {
        'widget_id': 'w00', 'category': 'click', 'label': 'Entry 00',
        'resource_id': actions[0].resource_id, 'is_new': True, 'novelty_hint': 'new widget',
    }


@pytest.mark.parametrize('reply', [
    TimeoutError('timed out'), RuntimeError('failed'), None,
    ModelResponse('other', {'ordered_widget_ids': ['w01']}),
    ModelResponse('request', {'ordered_widget_ids': 'w01'}),
    ModelResponse('request', {'ordered_widget_ids': [1]}),
    ModelResponse('request', {'ordered_widget_ids': ['w01', 'w01']}),
    ModelResponse('request', {'ordered_widget_ids': ['w17']}),
    ModelResponse('request', {'ordered_widget_ids': ['w01'], 'extra': 'invalid'}),
])
def test_frontier_planner_falls_back_after_failed_or_invalid_response(planner_inputs, reply):
    from maestro.subtree_frontier import FrontierPlanner

    page, actions = planner_inputs
    backend = Mock()
    if isinstance(reply, Exception):
        backend.complete.side_effect = reply
    else:
        backend.complete.return_value = reply
    budget = Budget(model_calls_left=1)

    assert FrontierPlanner(backend).plan_hub(
        'run', 'goal', page, actions[::-1], budget, 'request', set(), set(),
    ) == (actions, budget.consume_model_call())
    backend.complete.assert_called_once()


def test_frontier_planner_makes_no_request_without_budget_or_actions(planner_inputs):
    from maestro.subtree_frontier import FrontierPlanner

    page, actions = planner_inputs
    backend = Mock()
    planner = FrontierPlanner(backend)
    exhausted = Budget(model_calls_left=0)
    assert planner.plan_hub('run', 'goal', page, actions, exhausted, 'request', set(), set()) == (
        actions, exhausted,
    )
    available = Budget()
    assert planner.plan_hub('run', 'goal', page, (), available, 'request', set(), set()) == ((), available)
    backend.complete.assert_not_called()
