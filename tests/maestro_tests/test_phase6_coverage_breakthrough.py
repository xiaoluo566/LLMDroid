"""Stage A contracts for generic coverage-oriented guidance and frontier recovery."""

from dataclasses import replace
import json
from types import SimpleNamespace
from unittest.mock import Mock

import networkx as nx
import pytest

from . import test_phase5_frontier_runtime as phase5
from . import test_reactive_form as forms
from .test_android_arrival_runtime import view
from .test_phase5_frontier_runtime import case, fire, open_hub, screen, search
from .test_window_chain import destination_with_live_work, frontier_shortlist
from maestro import android_runtime, creation_workflow, guidance_evidence, reactive_form, subtree_frontier
from maestro.android_bridge import CandidatePool, GuidanceSource, snapshot_from_device
from maestro.decision_backend import ModelResponse
from maestro.goal_selection import navigation_action_key
from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence, attach_navigation_identities
from maestro.model_data import ModelDataAgent
from maestro.planner import FixedGoalPlanner
from maestro.schemas import ActionKind, Budget, GoalState, WidgetSnapshot


def snapshot(runtime, state):
    return snapshot_from_device(runtime.run_id, runtime.version, state)


@pytest.mark.parametrize('resource,label,risk,hub', [
    ('data', 'Data', False, False),
    ('export_tasks', 'Export tasks', False, False),
    ('backup', '', True, False),
    ('forgot_password', '', True, False),
    ('folder_settings', 'Share', True, False),
    (None, 'Rate app', True, False),
    (None, 'Donate', True, False),
    (None, '创建备份', True, False),
    (None, 'Login', False, False),
    (None, 'Sign up', False, False),
    ('settings', '', False, True),
    ('openCategory', '', False, True),
    (None, 'Tools', False, True),
    (None, '应用设置', False, True),
    ('settings', 'Dismiss', False, False),
    (None, 'Concatenate', False, False),
])
def test_generic_control_classifiers(resource, label, risk, hub):
    resource = view(resource, '')['resource_id'] if resource else None
    assert guidance_evidence.is_external_risk_control(resource, label) is risk
    assert guidance_evidence.is_structural_hub_control(resource, label) is hub


@pytest.mark.parametrize('resource,label', [
    ('pref_lang', ''), ('appLanguage', 'Default'), ('locale_picker', ''),
    (None, 'Language (Default)'), (None, 'Display language'), (None, '应用语言'),
    (None, 'Deutsch'), (None, 'Español'), (None, '日本語'), (None, 'हिन्दी'),
    (None, 'Tiếng Việt'), (None, 'العربية'),
])
def test_locale_mutation_is_external_risk(resource, label):
    resource_id = view(resource, '')['resource_id'] if resource else None
    assert guidance_evidence.is_external_risk_control(resource_id, label)


@pytest.mark.parametrize('only_risky', [True, False])
def test_frontier_discovers_risk_without_dispatching_it(case, monkeypatch, only_risky):
    risky = [view('privacy', 'Privacy Policy'), view('share', 'Share'), view('backup', 'Backup')]
    safe = [] if only_risky else [view('details', 'Details')]
    hub = screen('hub', *risky, *safe)
    page = snapshot(case.runtime, hub)
    discovered = subtree_frontier.discover_frontier_actions(hub, page, case.case.utg, frozenset())
    assert [action.external_risk for action in discovered] == [False] * len(safe) + [True] * len(risky)

    runtime = open_hub(case, monkeypatch, hub)
    if safe:
        fire(case, hub, hub, 'details')
    assert runtime.prepare(hub) is None
    assert len(case.records('follow_up_planned')) == len(safe)


def test_live_frontier_rejects_page_with_only_external_risk(case):
    runtime = case.runtime
    runtime.utg = case.case.utg
    runtime._guidance_budget = Budget(events_left=3, model_calls_left=0)
    hub = screen('hub', view('share', 'Share'))
    assert runtime._activate_live_frontier(hub, snapshot(runtime, hub), hub.get_id()) is None
    assert not case.records('live_frontier_fallback_activated')


@pytest.mark.parametrize('classify', [reactive_form._is_submit_control, creation_workflow._is_safe_submit])
@pytest.mark.parametrize('resource,label,expected', [
    ('apply_button', 'Stoor', True),
    ('apply_button', '保存类别', True),
    ('primary', '保存类别', True),
    ('primary', 'Register account', True),
    ('primary', 'Find open ports', True),
    ('primary', '找到开放端口', True),
    ('positive_button', '', True),
    ('submit_button', 'Reset form', False),
    ('submit_button', 'Sign in with Google', False),
    ('submit_button', 'Login Facebook', False),
    ('submit_button', 'Log in with Google', False),
    ('submit_button', 'Sign up with Facebook', False),
    ('clear_button', 'Apply changes', False),
    ('scan_options', 'Back', False),
])
def test_form_submit_semantics_are_shared(classify, resource, label, expected):
    submit = WidgetSnapshot('submit', 'button', label, view(resource, '')['resource_id'])
    assert classify(submit) is expected


def test_form_detection_preserves_unique_submit_contract(case):
    before = snapshot(case.runtime, screen('before'))
    field = view('name', '', editable=True)
    submit = view('apply_button', 'Stoor')
    oauth = view('secondary_login', 'Sign in with Google')
    page = snapshot(case.runtime, screen('form', field, submit, oauth))
    form = reactive_form.detect_reactive_form(before, page)
    assert form is not None and form.submit.resource_id == submit['resource_id']
    ambiguous = snapshot(case.runtime, screen('form', field, submit, view('run', 'Run task')))
    assert reactive_form.detect_reactive_form(before, ambiguous) is None


@pytest.mark.parametrize('depth,launcher', [(0, 'details'), (1, 'more')])
def test_only_root_menu_launchers_are_remembered(case, monkeypatch, depth, launcher):
    hub = screen('hub', view(launcher if depth == 0 else 'branch', 'Entry'))
    submenu = screen('submenu', view('more', 'More options'), index=3)
    child = screen('child', view('first', 'First'), view('second', 'Second'), index=4)
    runtime = open_hub(case, monkeypatch, hub)
    if depth:
        fire(case, hub, submenu, 'branch')
        hub = submenu
    fire(case, hub, child, launcher)
    frame = runtime._frontier_session.frames[-1]
    assert frame.depth == depth + 1
    assert frame.launcher_action is None


def test_phase61_frontier_limits():
    assert subtree_frontier.MAX_SIBLINGS_BY_DEPTH == (10, 4, 2)
    assert subtree_frontier.MAX_SUBTREE_ACTIONS == 20


@pytest.mark.parametrize('width,height,children,occluded', [
    (1000, 1600, [4], True), (None, None, [4], True),
    (1002, 1600, [4], False), (1000, 1600, 4, False),
])
def test_later_clickable_sibling_occludes_only_earlier_subtree(case, width, height, children, occluded):
    root = dict(view('root', ''), temp_id=0, parent=-1, children=[7, 2, 3], clickable=False)
    content = dict(view('content', ''), temp_id=7, parent=0, children=[5, 6], clickable=False)
    covered = dict(view('item', 'Item'), temp_id=5, parent=7, bounds=[[150, 150], [250, 250]])
    outside = dict(view('outside', 'Outside'), temp_id=6, parent=7, bounds=[[0, 0], [80, 80]])
    overlay = dict(view('panel', ''), temp_id=2, parent=0, children=children, bounds=[[100, 100], [600, 950]])
    foreground = dict(view('confirm', 'Confirm'), temp_id=4, parent=2, bounds=covered['bounds'])
    later = dict(view('later', 'Later'), temp_id=3, parent=0, bounds=covered['bounds'])
    state = screen('overlay', root, content, covered, outside, overlay, foreground, later)
    state.width, state.height = width, height

    widgets = {w.resource_id: w for w in snapshot(case.runtime, state).widgets}
    assert widgets[covered['resource_id']].input_occluded is occluded
    assert widgets[covered['resource_id']].supports(ActionKind.CLICK) is not occluded
    for control in (outside, overlay, foreground, later):
        assert widgets[control['resource_id']].supports(ActionKind.CLICK)


@pytest.mark.parametrize('limit', ['window', 'subtree'])
def test_final_frontier_event_returns_to_hub(case, monkeypatch, limit):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    child = screen('child', view('first', 'First'), view('second', 'Second'), index=3)
    runtime = open_hub(case, monkeypatch, hub)
    if limit == 'window':
        runtime.state = replace(runtime.state, budget=Budget(events_left=2, model_calls_left=0))
    else:
        runtime._frontier_session = replace(
            runtime._frontier_session, total_actions=subtree_frontier.MAX_SUBTREE_ACTIONS - 2)
    fire(case, hub, child, 'branch')
    assert isinstance(runtime.prepare(child), phase5.Key)
    assert case.records('follow_up_planned')[-1]['frontier_category'] == 'back'


@pytest.mark.parametrize('overlay', ['search', 'edit', 'occluded_search'])
def test_overlay_preserves_historical_route_for_navigation(case, monkeypatch, overlay):
    runtime = case.runtime
    runtime.utg = case.case.utg
    candidate, source = navigation_candidate(case)
    runtime.candidate = candidate
    controls = {
        'search': (search(),),
        'edit': (view('field', '', editable=True), view('save', 'Save')),
        'occluded_search': (search(),),
    }
    current = screen('current', view('schedule', 'Schedule'), *controls[overlay], index=7)
    page = snapshot(runtime, current)
    if overlay == 'occluded_search':
        page = replace(page, widgets=(page.widgets[0], replace(page.widgets[1], input_occluded=True)))
    monkeypatch.setattr(android_runtime, 'snapshot_from_device', lambda *_: page)
    available = runtime.live_navigation_available(current)
    ranked = []
    for state_id in (7, int(candidate.state_id)):
        _, summaries, _ = runtime._rank_guidance(
            (candidate,), page, state_id, {int(candidate.state_id): 2},
            {candidate.candidate_id: 0}, {}, current, sources=(source,),
        )
        summary = summaries[candidate.candidate_id]
        ranked.append((summary['current_page'], summary['route_actions']))
    live = overlay == 'occluded_search'
    assert (available, ranked) == (live, [(live, 0 if live else 2), (True, 0)])


@pytest.mark.parametrize('outcome,events_left', [('step', 3), ('step', 2), ('goal', 3)])
def test_unknown_live_goal_keeps_verdict_and_explores_siblings(case, monkeypatch, outcome, events_left):
    runtime = case.runtime
    runtime.utg = case.case.utg
    runtime._guidance_budget = Budget(events_left=events_left, model_calls_left=0)
    monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (phase5.follow_up.Touch, None))
    hub = screen('hub', view('entry', 'Entry'), view('sibling', 'Sibling'))
    assert runtime._activate_live_frontier(hub, snapshot(runtime, hub), hub.get_id()) is not None
    live_action = runtime._live_frontier_action
    event = runtime.prepare(hub)
    assert event.view is hub.views[0] and runtime.preflight(event, hub)
    after = hub
    if outcome == 'goal':
        runtime.goal_contract = replace(runtime.goal_contract, kind='target_selected')
        after = screen('changed', *hub.views)
    case.report(event, hub, after, 'live-unknown')
    assert [row['status'] for row in case.records('goal_finished')] == ['UNKNOWN']
    assert live_action.family_action in runtime._attempted_follow_ups
    if events_left >= 3:
        continued = runtime.prepare(after)
        assert continued is not None and continued.view is hub.views[1]
        assert case.records('follow_up_planned')[-1]['frontier_depth'] == 0
    else:
        assert runtime.prepare(after) is None


def test_retry_reserves_short_routes_without_a_long_observation():
    entries = (
        ('observed', {'route_actions': 5, 'coverage_score': 10}),
        ('nearby', {'route_actions': 2, 'coverage_score': 0, 'exploration_priority': 3}),
        ('too_far', {'route_actions': 3, 'coverage_score': 0, 'exploration_priority': 3}),
        ('risky', {'route_actions': 1, 'coverage_score': 0, 'exploration_priority': 3,
                   'external_risk': True}),
    )
    assert frontier_shortlist(*entries, limit=4) == ('observed',)
    assert frontier_shortlist(*entries, limit=4, prefer_current_page=True) == ('nearby', 'observed')


@pytest.mark.parametrize('flags', [
    {'anchor_history': 'untried'}, {'unreached_navigation': True}, {'coverage_score': 1},
])
def test_live_candidate_reservation_uses_positive_evidence(case, flags):
    good = (replace(case.candidate, candidate_id='live'), {'current_page': True, **flags})
    risky = (replace(case.candidate, candidate_id='risky'),
             {'current_page': True, 'anchor_history': 'untried', 'external_risk': True})
    assert guidance_evidence._live_untried_candidate((risky, good), (risky,)) == good


@pytest.mark.parametrize('graph_type', [nx.DiGraph, nx.MultiDiGraph])
def test_restart_prunes_seed_route_beyond_replay_limit(case, graph_type):
    first = screen('start')
    initial = screen('initial')
    landing = screen('landing')
    target = screen('target')
    via_landing = [screen(f'live-{index}') for index in range(4)]
    detours = [screen(f'early-{index}') for index in range(2)]
    graph = graph_type()
    graph.add_nodes_from((node.state_str, {'state': node})
                         for node in [first, initial, landing, target, *via_landing, *detours])
    graph.add_edges_from([
        ('start', 'initial'), ('initial', 'target'),
        ('start', 'early-0'), ('early-0', 'target'),
        ('start', 'early-1'), ('early-1', 'target'),
        ('start', 'landing'), ('landing', 'live-0'),
        ('live-0', 'live-1'), ('live-1', 'live-2'), ('live-2', 'live-3'), ('live-3', 'target'),
    ])
    start_event = SimpleNamespace(is_start_event=lambda: True)
    utg = SimpleNamespace(G=graph, first_state=first,
                          transitions=[(first, start_event, initial), (landing, start_event, landing)])
    unreachable = guidance_evidence.post_restart_unreachable_states(
        utg, {landing.state_str}, case.runtime.app.package_name)
    assert target.state_str in unreachable
    assert landing.state_str not in unreachable
    graph.remove_edge('start', 'early-1')
    assert target.state_str not in guidance_evidence.post_restart_unreachable_states(
        utg, {landing.state_str}, case.runtime.app.package_name)


def navigation_candidate(case):
    native = case.origin
    source = GuidanceSource(case.candidate.candidate_id, native, native.views[0]['widget'])
    return attach_navigation_identities((case.candidate,), (source,))[0], source


def test_articles_quotes_and_view_nouns_share_navigation_key(case):
    candidate, _ = navigation_candidate(case)
    names = ("navigate to 'Schedule'", 'navigate to the schedule tab',
             "go to the 'Schedule' screen", 'switch to a Schedule bottom navigation tab')
    keys = {navigation_action_key(replace(candidate, function=name)) for name in names}
    assert len(keys) == 1 and None not in keys


def test_data_payload_binds_widget_and_variable_and_explains_transport(case):
    page = snapshot(case.runtime, screen('search', search()))
    widget_id = page.widgets[0].widget_id
    step = f'generate:{widget_id}=search_query'
    state = GoalState(page.run_id, 'goal', page.state_version, subgoals=(step,),
                      input_constraints=((step, 'ascii_only', 'true'),))
    state = state.with_plan(FixedGoalPlanner().plan(state, page))
    payload = ModelDataAgent._payload(state, page, None)
    assert payload['target_widget_id'] == widget_id
    assert payload['target_variable_name'] == 'search_query'
    assert payload['constraints']['ascii_only'] == 'true'
    assert all(word in payload['instruction'] for word in
               ('action.widget_id', 'variable.name', 'resource_id', '0x20', '0x7E', 'search_query'))


@pytest.mark.parametrize('repair_succeeds', [True, False])
def test_prepare_repairs_rejected_data_once(case, monkeypatch, repair_succeeds):
    hub = screen('hub', search())
    runtime = open_hub(case, monkeypatch, hub)
    phase5.configure_search(case, monkeypatch)
    complete = case.backend.complete
    attempts = []
    calls_left = runtime.state.budget.model_calls_left

    def reply(request):
        if request.role != 'data':
            return complete(request)
        attempts.append(request.payload)
        if len(attempts) == 1 or not repair_succeeds:
            return ModelResponse(request.request_id, {
                'action': {'kind': 'TEXT', 'widget_id': 'wrong', 'value': 'Example'},
                'variable': {'name': 'wrong', 'value': 'Example'},
            })
        return complete(request)

    monkeypatch.setattr(case.backend, 'complete', reply)
    event = runtime.prepare(hub)
    assert len(attempts) == 2
    budget = runtime.state.budget if runtime.state is not None else runtime._guidance_budget
    assert budget.model_calls_left == calls_left - 2
    assert (getattr(event, 'text', None) == 'Example') is repair_succeeds
    feedback = attempts[1]['feedback']['reason']
    assert f"action.widget_id={attempts[1]['target_widget_id']}" in feedback
    assert 'variable.name=search_query' in feedback
    assert len(case.records('proposal_repair_retry')) == 1


def test_direct_liveness_keeps_non_winning_long_press(case):
    overflow = dict(view('unused', '', long_clickable=True), resource_id=None,
                    content_description='更多选项', clickable=False)
    fab = dict(view('fab', 'Actions', long_clickable=True), clickable=False)
    single = screen('hub', overflow)
    both = screen('hub', overflow, fab)
    utg = case.case.utg
    discover = subtree_frontier.discover_frontier_actions
    target, = discover(single, snapshot(case.runtime, single), utg, frozenset())
    winner, = discover(both, snapshot(case.runtime, both), utg, frozenset())
    assert winner != target and winner.kind == ActionKind.LONG_PRESS
    live = subtree_frontier.is_frontier_action_live
    page = snapshot(case.runtime, both)
    assert live(both, page, utg, frozenset(), target)
    assert not live(both, page, utg, {target.family_action}, target)
    assert not live(single, replace(page, state_id='stale'), utg, frozenset(), target)


def test_stale_follow_up_skips_only_its_target_on_same_page(case, monkeypatch):
    hub = screen('hub', view('entry', 'Entry'), view('sibling', 'Sibling'))
    runtime = open_hub(case, monkeypatch, hub)
    stale = runtime._frontier_session.active_action
    fresh = screen('hub', view('sibling', 'Sibling'))
    assert runtime.prepare(fresh).view is fresh.views[0]
    assert stale.family_action in runtime._attempted_follow_ups
    assert runtime._frontier_session is not None
    assert case.records('follow_up_finished')[-1]['status'] == 'BLOCKED'


@pytest.mark.parametrize('tab_group', ['bottom_navigation', 'tabs', None])
def test_peer_tabs_reanchor_without_backtracking(case, monkeypatch, tab_group):
    selected = view('overview', 'Overview', selected=True)
    other = view('summary', 'Summary')
    if tab_group:
        other = {**other, 'resource_id': view(f'{tab_group}_item', '')['resource_id']}
    hub = screen('hub', selected, other)
    next_tab = screen('peer', dict(selected, selected=False), dict(other, selected=True),
                      view('entry', 'Entry'))
    runtime = open_hub(case, monkeypatch, hub)
    before, after = snapshot(runtime, hub), snapshot(runtime, next_tab)
    action = runtime._frontier_session.active_action
    assert subtree_frontier.is_peer_tab_switch(hub, before, action, next_tab, after)
    assert not subtree_frontier.is_peer_tab_switch(
        hub, before, action, next_tab, after, modal_opened=True)
    fire(case, hub, next_tab, other['resource_id'].partition('/')[2])
    frames = runtime._frontier_session.frames
    assert [(frame.depth, frame.hub_state_id) for frame in frames] == [(0, next_tab.state_str)]
    assert runtime.prepare(next_tab).view is next_tab.views[-1]
    assert all(row['frontier_category'] != 'back' for row in case.records('follow_up_planned'))


def test_peer_tab_can_share_a_tab_bar_introduced_by_the_new_layout(case):
    target = view('summary', 'Summary')
    prior = screen('prior', target)
    bar = dict(view('container', '', **{'class': 'android.widget.TabLayout'}), clickable=False, temp_id=0)
    current = screen('current', bar, dict(target, selected=True, temp_id=1, parent=0),
                     dict(view('peer', 'Overview'), temp_id=2, parent=0))
    prior_page = snapshot(case.runtime, prior)
    action, = subtree_frontier.discover_frontier_actions(prior, prior_page, case.case.utg, frozenset())
    assert subtree_frontier.is_peer_tab_switch(prior, prior_page, action, current, snapshot(case.runtime, current))


@pytest.mark.parametrize('returns_in_app', [True, False])
def test_backtrack_reanchors_or_stops_after_two_noops(case, monkeypatch, returns_in_app):
    hub = screen('hub', view('branch', 'Branch'), view('sibling', 'Sibling'))
    leaf = screen('leaf', index=3)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, leaf, 'branch')
    if returns_in_app:
        returned = screen('returned', view('sibling', 'Sibling'))
        fire(case, leaf, returned, 'BACK')
        assert runtime._frontier_session.frames[-1].hub_state_id == returned.state_str
        assert runtime.prepare(returned).view is returned.views[0]
    else:
        fire(case, leaf, leaf, 'BACK', 'first-noop')
        fire(case, leaf, leaf, 'BACK', 'second-noop')
        assert runtime._frontier_session is None
        assert runtime.prepare(leaf) is None


@pytest.mark.parametrize('with_resource', [True, False])
def test_list_exemplars_preserve_scroll_and_other_controls(case, with_resource):
    container = dict(phase5.scroll_view(), temp_id=20, parent=-1)
    rows = [dict(view('row', f'Entry {index}'), temp_id=index, parent=20)
            for index in range(5)]
    if not with_resource:
        rows = [dict(row, resource_id=None) for row in rows]
    other = view('settings', 'Settings')
    state = screen('list', container, *rows, other, search())
    actions = subtree_frontier.discover_frontier_actions(
        state, snapshot(case.runtime, state), case.case.utg, frozenset())
    assert subtree_frontier.MAX_EXEMPLARS_PER_LIST_FAMILY == 2
    assert [action.label for action in actions if action.category == 'click'] == [
        'Settings', 'Entry 0', 'Entry 1',
    ]
    assert {action.category for action in actions} == {'click', 'search', 'scroll'}


@pytest.mark.parametrize('destination_kind', ['click', 'search'])
def test_transit_reopens_historical_gateway_only_with_untried_destination(case, destination_kind):
    start = screen('start', view('gateway', 'Gateway'), view('share', 'Share'))
    destination = screen('destination', view('leaf', 'Leaf') if destination_kind == 'click' else search())
    destination.get_cluster = lambda: SimpleNamespace(get_id=lambda: 8)
    gateway = start.get_possible_input()[0]
    graph = nx.DiGraph()
    graph.add_nodes_from((state.state_str, {'state': state}) for state in (start, destination))
    graph.add_edge(start.state_str, destination.state_str, events={gateway.get_event_str(start): {}})
    utg = SimpleNamespace(G=graph, transitions=[(start, gateway, destination)])
    discover = subtree_frontier.discover_frontier_actions
    page = snapshot(case.runtime, start)
    assert {action.category for action in discover(start, page, utg, frozenset())} == {'click'}
    actions = discover(start, page, utg, frozenset(), allow_transit=True)
    transit = actions[0]
    assert (transit.category, transit.label, transit.external_risk) == ('transit', 'Gateway', False)
    assert actions[1].external_risk
    assert subtree_frontier.is_frontier_action_live(start, page, utg, frozenset(), transit)
    assert not subtree_frontier.is_frontier_action_live(start, page, utg, {transit.family_action}, transit)
    assert all(action.category != 'transit' for action in discover(
        start, page, utg, frozenset(), allow_transit=True, exhausted_hubs={'8'}))


def test_normal_click_does_not_consume_one_of_two_transit_slots(case):
    start = screen('start', view('available', 'Available'), view('gateway_one', 'First'),
                   view('gateway_two', 'Second'))
    destination = screen('destination', view('leaf', 'Leaf'))
    events = start.get_possible_input()
    graph = nx.DiGraph()
    graph.add_nodes_from((state.state_str, {'state': state}) for state in (start, destination))
    graph.add_edge(start.state_str, destination.state_str, events={
        event.get_event_str(start): {'event': event} for event in events
    })
    utg = SimpleNamespace(G=graph, transitions=[(start, event, destination) for event in events[1:]])
    actions = subtree_frontier.discover_frontier_actions(
        start, snapshot(case.runtime, start), utg, frozenset(), allow_transit=True)
    assert [(action.category, action.label) for action in actions] == [
        ('click', 'Available'), ('transit', 'First'), ('transit', 'Second'),
    ]


@pytest.mark.parametrize('close_with_back', [True, False])
def test_menu_launcher_reopens_once(case, monkeypatch, close_with_back):
    hub = screen('hub', view('fab', 'Actions'), view('sibling', 'Sibling'))
    menu = screen('menu', view('first', 'First'), view('second', 'Second'), index=3)
    leaf = screen('leaf', index=4)
    runtime = open_hub(case, monkeypatch, hub)
    fire(case, hub, menu, 'fab', 'launcher')
    runtime.utg.transitions.append((hub, hub.get_possible_input()[1], menu))
    if close_with_back:
        fire(case, menu, leaf, 'first', 'menu-leaf')
        fire(case, leaf, hub, 'BACK', 'menu-back')
    else:
        fire(case, menu, hub, 'first', 'menu-dismiss')
    frame = runtime._frontier_session.frames[-1]
    launcher_id = snapshot(runtime, hub).widgets[1].widget_id
    assert launcher_id in frame.reopened_widget_ids
    fire(case, hub, menu, 'fab', 'reopen')
    fire(case, menu, hub, 'second', 'second-dismiss')
    assert runtime.prepare(hub).view['text'] == 'Sibling'


def test_same_cluster_click_ranks_live_without_replay(case, monkeypatch):
    runtime = case.runtime
    source_state = screen('historical', view('detail', 'Details'), index=6)
    current = screen('current', view('detail', 'Details'), index=7)
    current.get_cluster = lambda: SimpleNamespace(get_id=lambda: 1)
    candidate = case.case.candidate(source_state, 'details', 'Open details')
    source = GuidanceSource(candidate.candidate_id, source_state, source_state.views[0]['widget'])
    utg = case.case.utg
    utg.maestro_route_costs = lambda: {}
    utg.transitions = []
    utg.G = nx.DiGraph()
    monkeypatch.setattr(android_runtime, 'read_candidate_pool',
                        lambda *_: CandidatePool((), (candidate,), (source,)))
    case.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}
    assert runtime.select(utg, current_state=current) == candidate
    summary = case.backend.requests[-1].payload['candidates'][0]
    assert summary['route_actions'] == 0 and summary['current_page']
    assert runtime.live_navigation_available(current)
    duplicate = screen('duplicate', view('detail', 'Details'), view('detail', 'Other'))
    duplicate.get_cluster = current.get_cluster
    assert not runtime.live_navigation_available(duplicate)


def test_guidance_penalizes_external_risk_and_keeps_summary_shape(case):
    runtime = case.runtime
    current = screen('current', view('share', 'Share'), view('details', 'Details'))
    runtime.utg = case.case.utg
    risky = case.case.candidate(current, 'share', 'Share')
    safe = case.case.candidate(current, 'details', 'Open details', widget=1)
    follow_up = FollowUpAction(ActionKind.CLICK, safe.target_widget_id, '', 'Next')
    value = GuidanceEvidence('observed_transition', 1, follow_up_actions=(follow_up,))
    candidates, summaries, _ = runtime._rank_guidance(
        (risky, safe), snapshot(runtime, current), current.get_id(), {}, {'share': 1, 'details': 2},
        {'share': value, 'details': value}, current, stagnant=frozenset())
    assert candidates == (safe, risky)
    assert summaries['share']['external_risk'] and not summaries['details']['external_risk']
    assert summaries['share']['coverage_score'] == summaries['details']['coverage_score'] * 0.25
    risk_action = next(action for action in subtree_frontier.discover_frontier_actions(
        current, snapshot(runtime, current), runtime.utg, frozenset()) if action.external_risk)
    action_summary = subtree_frontier._planner_action_summary(risk_action, set())
    assert set(action_summary) == {'widget_id', 'category', 'label', 'resource_id', 'is_new', 'novelty_hint'}
    assert action_summary['novelty_hint'] == 'external risk'


@pytest.mark.parametrize('dispatches,exhausted,verified', [(1, False, False), (1, True, True), (2, False, True)])
def test_navigation_dispatch_cap_affects_ranking(case, monkeypatch, dispatches, exhausted, verified):
    event = case.select(monkeypatch, first_entry=True)
    runtime = case.runtime
    candidate, source = navigation_candidate(case)
    key = navigation_action_key(candidate)
    if dispatches == 2:
        runtime._navigation_dispatch_counts[key] = 1
    case.report(event, case.origin, case.origin, 'unchanged-navigation')
    assert runtime._navigation_dispatch_counts[key] == dispatches
    if exhausted:
        runtime._frontier_exhausted_hubs.add(candidate.target_cluster_id)
    _, summaries, _ = runtime._rank_guidance(
        (candidate,), snapshot(runtime, case.origin), case.origin.get_id(), {},
        {candidate.candidate_id: 0}, {}, case.origin, sources=(source,))
    assert summaries[candidate.candidate_id]['goal_verified'] is verified


@pytest.mark.parametrize('fresh_work', [True, False])
def test_chain_fallback_uses_live_frontier_at_ten_events(case, monkeypatch, fresh_work):
    event = case.select(monkeypatch, first_entry=True)
    runtime = case.runtime
    case.report(event, case.origin, case.destination('completed'), 'previous-goal')
    runtime._guidance_budget = Budget(events_left=10, model_calls_left=2)
    current = (destination_with_live_work(case) if fresh_work
               else screen('current', view('detail', 'Details')))
    monkeypatch.setattr(android_runtime, 'read_candidate_pool', lambda *_: CandidatePool((), ()))
    assert runtime.claim_window_chain()
    assert runtime.select(case.case.utg, current_state=current, chain=True) is not None
    assert not case.records('window_chain_skipped')
    assert runtime._guidance_budget.events_left == 10
    assert runtime.prepare(current).view['text'] == 'Details'


def test_missing_read_only_observation_keeps_queued_work_for_fresh_tick(case, monkeypatch):
    hub = screen('hub', view('entry', 'Entry'), view('sibling', 'Sibling'))
    runtime = open_hub(case, monkeypatch, hub)
    event = runtime.prepare(hub)
    assert runtime.preflight(event, hub)
    device = SimpleNamespace(get_current_state=Mock(return_value=None))
    runtime.on_event_result(event, SimpleNamespace(
        tag='missing', from_state=hub, to_state=None, dispatched=True, device=device))
    assert not runtime.uncertain_write
    assert runtime._frontier_session.pending_rescan
    assert runtime.state.goal_id.endswith(':rescan')
    fresh = screen('hub', view('sibling', 'Sibling'))
    assert runtime.prepare(fresh).view is fresh.views[0]
    assert not runtime._frontier_session.pending_rescan


def test_live_filter_enter_noop_keeps_successful_search_and_result(case, monkeypatch):
    hub = screen('hub', search())
    result = view('leaf', 'First result')
    filtered = screen('filtered', search('Example'), result, family='hub')
    runtime = open_hub(case, monkeypatch, hub)
    phase5.configure_search(case, monkeypatch)
    identity = runtime._frontier_session.active_action.family_action
    fire(case, hub, filtered, 'search_query')
    fire(case, filtered, filtered, 'ENTER')
    assert runtime._attempted_follow_ups == {identity}
    assert runtime._frontier_session.stall_streak == 0
    assert runtime.prepare(filtered).view is result
    assert case.records('follow_up_finished')[0]['status'] == 'PASS'


def test_reactive_form_failure_resumes_parent_work(case, monkeypatch):
    hub = screen('hub', view('editor', 'Editor'), view('sibling', 'Sibling'))
    opened = forms.editor('editor', '')
    filled = forms.editor('filled', 'Example')
    runtime = open_hub(case, monkeypatch, hub)
    forms.configure_data(case, monkeypatch, ('Example',))
    fire(case, hub, opened, 'editor')
    fire(case, opened, filled, 'detail_1')
    monkeypatch.setattr(android_runtime, 'assess_reactive_form', lambda *_: SimpleNamespace(
        status='FAIL', reason='Form remained open'))
    fire(case, filled, hub, 'save_details')
    assert case.records('reactive_form_finished')[-1]['status'] == 'FAIL'
    assert not runtime._frontier_session.suspended_for_form
    assert runtime.prepare(hub).view['text'] == 'Sibling'


@pytest.mark.parametrize('failure_point', ['prepare', 'bind', 'advance'])
def test_failed_form_can_backtrack_to_queued_parent_work(case, monkeypatch, failure_point):
    hub = screen('hub', view('editor', 'Editor'), view('sibling', 'Sibling'))
    opened = forms.editor('editor', '')
    filled = forms.editor('filled', 'Example')
    runtime = open_hub(case, monkeypatch, hub)
    forms.configure_data(case, monkeypatch, ('Example',))
    fire(case, hub, opened, 'editor')
    if failure_point == 'prepare':
        complete = case.backend.complete
        monkeypatch.setattr(case.backend, 'complete', lambda request: (
            ModelResponse(request.request_id, {}) if request.role == 'data' else complete(request)
        ))
    if failure_point == 'bind':
        bind = android_runtime.bind_event

        def reject_text(action, *args):
            if action.kind == ActionKind.TEXT:
                raise ValueError('Input binding changed')
            return bind(action, *args)

        monkeypatch.setattr(android_runtime, 'bind_event', reject_text)
    if failure_point == 'advance':
        monkeypatch.setattr(android_runtime, 'advance_reactive_form', Mock(side_effect=ValueError('Field disappeared')))
        fire(case, opened, filled, 'detail_1')
        opened = filled
    fire(case, opened, hub, 'BACK', 'form-recovery-back')
    assert case.records('reactive_form_finished')[-1]['status'] == 'UNKNOWN'
    assert runtime.prepare(hub).view['text'] == 'Sibling'


def test_async_progress_recaptures_until_settled_and_saves_observation(case, monkeypatch):
    hub = screen('hub', view('entry', 'Entry'))
    runtime = open_hub(case, monkeypatch, hub)
    event = runtime.prepare(hub)
    assert runtime.preflight(event, hub)
    runtime._to_state_recapture_delay = 0.1
    sleep = Mock()
    monkeypatch.setattr(android_runtime.time, 'sleep', sleep)
    progress = dict(view('loading', '', **{'class': 'android.widget.ProgressBar'}), clickable=False)
    loading = screen('loading', progress)
    settled = screen('settled', view('next', 'Next'))
    collect = Mock(side_effect=(loading, settled))
    event_log = SimpleNamespace(tag='loading', from_state=hub, to_state=loading, dispatched=True,
                                device=SimpleNamespace(get_current_state=collect), save_views=Mock())
    folder = case.case.output / 'events'
    folder.mkdir(exist_ok=True)

    def save():
        (folder / 'event_loading.json').write_text(json.dumps({
            'start_state': hub.state_str, 'stop_state': event_log.to_state.state_str}), encoding='utf-8')

    event_log.save2dir = Mock(side_effect=save)
    save()
    runtime.on_event_result(event, event_log)
    assert collect.call_count == sleep.call_count == 2
    assert event_log.to_state is settled
    assert event_log.save2dir.called and event_log.save_views.called
    assert runtime.prepare(settled).view is settled.views[0]
