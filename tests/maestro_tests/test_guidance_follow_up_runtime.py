"""Compact guidance must exercise its announced click on the observed destination."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import networkx as nx
import pytest

from . import test_android_arrival_runtime as fixture
from maestro.android_bridge import CandidatePool, GuidanceFunction, GuidanceSource


class Touch:
    def __init__(self, view):
        self.view = view

    def get_views(self):
        return [self.view]

    def get_event_str(self, _):
        return 'click:' + self.view['view_str']

    def get_action_type(self):
        return SimpleNamespace(name='CLICK')


def native_page(fingerprint, family, *views, index):
    page = fixture.page(*views, fingerprint=fingerprint, index=index)
    page.structure_str = family
    for view in views:
        view['view_str'] = view['resource_id'] or view.get('text', '')
        view['widget'] = object()
    events = tuple(Touch(view) for view in views)
    page.get_possible_input = lambda: events
    page.find_events_by_widget = lambda widget: tuple(
        event for event in events if event.view['widget'] is widget)
    return page


class TestGuidanceFollowUp:
    def setup_method(self):
        self.case = fixture.AndroidArrivalRuntimeTests()
        self.case.setUp()
        self.runtime = self.case.runtime
        self.backend = self.case.backend
        self.origin = native_page('home', 'home', fixture.view('schedule', 'Schedule'), index=1)
        self.history = self.destination('historical', fixture.view('filter', 'Filter'))
        self.candidate = self.case.candidate(self.origin, 'c1', 'navigate to Schedule')
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        self.backend.responses['oracle'] = {'kind': 'ui_change', 'widget_id': self.candidate.target_widget_id}

    def teardown_method(self):
        self.case.doCleanups()

    def destination(self, fingerprint, *widgets):
        return native_page(fingerprint, 'schedule',
                           fixture.view('schedule', 'Schedule', selected=True), *widgets, index=2)

    def select(self, patcher, *, first_entry=False):
        source = GuidanceSource('c1', self.origin, self.origin.views[0]['widget'])
        pool = CandidatePool((GuidanceFunction('c1', '1', self.candidate.function),),
                             (self.candidate,), (source,))
        utg = self.case.utg
        utg.maestro_route_costs = lambda: {1: 0}
        navigation = self.origin.get_possible_input()[0]
        utg.transitions = [] if first_entry else [(self.origin, navigation, self.history)]
        utg.is_event_explored = lambda *_: False
        utg.G = nx.DiGraph()
        for native in (self.origin, self.history):
            utg.G.add_node(native.state_str, state=native)
        if not first_entry:
            utg.G.add_edge(self.origin.state_str, self.history.state_str,
                           events={navigation.get_event_str(self.origin): {'event': navigation}})
        patcher.setattr('maestro.android_runtime.read_candidate_pool', lambda *_: pool)
        patcher.setattr('maestro.android_bridge._event_classes', lambda: (Touch, None))
        assert self.runtime.select(utg, current_state=self.origin).candidate_id == 'c1'
        summary = self.backend.requests[0].payload['candidates'][0]
        if first_entry:
            assert summary['first_entry'] == bool(self.origin.views[0]['resource_id'])
            assert summary['follow_up_actions'] == []
        else:
            assert any(item['resource_id'] == self.history.views[1]['resource_id']
                       for item in summary['follow_up_actions'])
        event = self.runtime.prepare(self.origin)
        assert event.view['resource_id'] == self.origin.views[0]['resource_id']
        assert self.runtime.preflight(event, self.origin)
        return event

    def report(self, event, before, after, tag, *, dispatched=True):
        folder = self.case.output / 'events'
        folder.mkdir(exist_ok=True)
        (folder / f'event_{tag}.json').write_text(json.dumps({
            'start_state': before.state_str, 'stop_state': after.state_str}), encoding='utf-8')
        device = SimpleNamespace(get_current_state=lambda: after)
        self.runtime.on_event_result(event, SimpleNamespace(
            tag=tag, from_state=before, to_state=after, device=device, dispatched=dispatched))

    def records(self, name):
        return [row for row in self.case.trace() if row['event'] == name]

    def test_no_resource_navigation_preserves_historical_follow_up_and_dispatches(self, monkeypatch):
        tab = fixture.view('unused', 'Overview')
        tab['resource_id'] = None
        self.origin = native_page('home', 'home', tab, index=1)
        self.candidate = self.case.candidate(self.origin, 'c1', "switch to 'Overview' tab")
        self.backend.responses['oracle'] = {'kind': 'ui_change', 'widget_id': self.candidate.target_widget_id}
        parent = self.select(monkeypatch)
        assert self.runtime.candidate.navigation_identity is None
        assert 'app:id/filter' in [option.resource_id for option in self.runtime._follow_up_options]
        selected = fixture.view('unused', 'Overview', selected=True)
        selected['resource_id'] = None
        destination = native_page('actual', 'schedule', selected, fixture.view('filter', 'Filter'), index=2)
        self.report(parent, self.origin, destination, 'parent')
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        child = self.runtime.prepare(destination)
        assert child is not None and child.view['resource_id'] == 'app:id/filter'
        assert self.records('follow_up_planned')[0]['follow_up_step'] == 1
        assert self.runtime.preflight(child, destination)
        expanded = native_page('expanded', 'schedule', selected, fixture.view('filter', 'Filter'),
                               fixture.view('create', 'Create'), index=2)
        self.report(child, destination, expanded, 'child')
        second = self.runtime.prepare(expanded)
        assert second is not None and second.view['resource_id'] == 'app:id/create'
        assert [row['follow_up_step'] for row in self.records('follow_up_planned')] == [1, 2]

    def test_no_resource_first_entry_finds_live_business_control(self, monkeypatch):
        tab = fixture.view('unused', 'Overview')
        tab['resource_id'] = None
        self.origin = native_page('home', 'home', tab, index=1)
        self.candidate = self.case.candidate(self.origin, 'c1', "switch to 'Overview' tab")
        self.backend.responses['oracle'] = {'kind': 'ui_change', 'widget_id': self.candidate.target_widget_id}
        parent = self.select(monkeypatch, first_entry=True)
        selected = fixture.view('unused', 'Overview', selected=True)
        selected['resource_id'] = None
        destination = native_page('actual', 'schedule', selected, fixture.view('create', 'Create'), index=2)
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None and child.view['resource_id'] == 'app:id/create'

    def test_non_compact_navigation_does_not_start_follow_up(self, monkeypatch):
        parent = self.select(monkeypatch)
        self.runtime._guidance_budget = None
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        assert not self.records('follow_up_planned')
        assert self.runtime.prepare(destination) is None

    def test_live_follow_up_excludes_widget_identity_even_if_resource_is_present(self):
        from maestro.android_bridge import snapshot_from_device
        from maestro.guidance_follow_up import live_follow_up_actions

        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        snapshot = snapshot_from_device(self.runtime.run_id, 0, destination)
        option = next(widget for widget in snapshot.widgets if widget.resource_id == 'app:id/filter')
        assert not live_follow_up_actions(destination, snapshot, self.case.utg, frozenset(),
                                          exclude_widget_ids=(option.widget_id,))

    def test_live_follow_up_prefers_new_resources_before_sorting_by_id(self):
        from maestro.android_bridge import snapshot_from_device
        from maestro.guidance_follow_up import live_follow_up_actions

        destination = self.destination(
            'opened-menu', fixture.view('zeta_new_entry', 'New entry'),
            fixture.view('beta_toolbar', 'Sort settings'), fixture.view('gamma_new_entry', 'New details'),
            fixture.view('alpha_toolbar', 'Display settings'),
        )
        page = snapshot_from_device(self.runtime.run_id, 0, destination)
        prior_resources = frozenset({'app:id/alpha_toolbar', 'app:id/beta_toolbar'})

        actions = live_follow_up_actions(destination, page, self.case.utg, frozenset(),
                                         prefer_new_from_resource_ids=prior_resources)

        assert [action.resource_id for action in actions] == [
            'app:id/gamma_new_entry', 'app:id/zeta_new_entry', 'app:id/alpha_toolbar', 'app:id/beta_toolbar',
        ]

    def open_unsupported_menu(self, monkeypatch, *revealed):
        from maestro.decision_backend import ModelResponse
        from maestro.goal_oracle import NO_GOAL_RULE

        def menu_page(fingerprint, index, expanded, controls=()):
            icon = fixture.view('add_menu', '', selected=expanded)
            toolbar = fixture.view('alpha_toolbar', 'Display settings')
            return native_page(fingerprint, 'menu', icon, toolbar, *controls, index=index)

        before = menu_page('menu-closed', 1, False)
        destination = menu_page('menu-open', 2, True, revealed)
        candidate = self.case.candidate(before, 'menu', 'open add menu')
        self.case.utg.maestro_route_costs = lambda: {1: 0}
        monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (Touch, None))
        complete = self.backend.complete

        def respond(request):
            if request.role != 'goal_oracle':
                return complete(request)
            self.backend.requests.append(request)
            facts = request.payload['observations'][-1]['after']
            expanded, = [fact for fact in facts if fact['resource_id'] == 'app:id/add_menu']
            assert expanded['selected'] is True and expanded['present_at_goal_start'] is False
            return ModelResponse(request.request_id, {
                'status': 'PASS', 'reason': 'The menu icon is now expanded',
                'evidence_ids': [expanded['id']], 'recapture': False,
            })

        monkeypatch.setattr(self.backend, 'complete', respond)
        assert self.case.select(candidate, current=before) == candidate
        assert self.runtime._guidance_budget is not None
        opener = self.runtime.prepare(before)
        assert opener is not None and opener.view is before.views[0]
        assert self.runtime.preflight(opener, before)
        contract = self.runtime.goal_contract
        assert (contract.kind, contract.reason) == ('unsupported', NO_GOAL_RULE)
        assert self.runtime.state.subgoals == (f'click:{candidate.target_widget_id}',)
        self.report(opener, before, destination, 'open-menu')
        assessed, = self.records('goal_assessed')
        assert (assessed['verdict_source'], assessed['assessment']['status']) == ('model', 'PASS')
        parent, = self.records('goal_finished')
        assert parent['status'] == 'PASS'
        return destination, parent

    def test_unsupported_pass_follows_only_the_new_entry_and_detects_its_form(self, monkeypatch):
        entry = fixture.view('zeta_new_entry', 'Edit entry')
        destination, parent = self.open_unsupported_menu(monkeypatch, entry)

        child = self.runtime.prepare(destination)
        assert child is not None and child.view is entry
        assert self.runtime.preflight(child, destination)
        planned, = self.records('follow_up_planned')
        assert planned['goal_id'] == f"{parent['goal_id']}:follow-up"
        assert planned['target']['resource_id'] == 'app:id/zeta_new_entry'

        form = fixture.page(fixture.view('entry_name', '', editable=True), fixture.view('save_entry', 'Save'),
                            fingerprint='entry-editor', index=3)
        self.report(child, destination, form, 'open-editor')
        detected, = self.records('reactive_form_detected')
        assert detected['parent_goal_id'] == parent['goal_id']
        assert self.runtime.state.current_subgoal.startswith('generate:')
        assert self.records('goal_finished') == [parent]

    def test_unsupported_pass_skips_follow_up_when_only_background_controls_remain(self, monkeypatch):
        destination, parent = self.open_unsupported_menu(monkeypatch)

        assert self.runtime.prepare(destination) is None
        assert not self.records('follow_up_planned')
        skipped, = self.records('follow_up_skipped')
        assert skipped['parent_goal_id'] == parent['goal_id']

    def test_target_selected_uses_goal_agent_only_for_separate_picker(self, monkeypatch):
        from maestro.decision_backend import ModelResponse

        background = fixture.view('alpha_toolbar', 'Display settings')
        target = fixture.view('export_category', 'Export category', selected=False)
        status = dict(fixture.view('export_status', 'Ready', **{'class': 'android.widget.TextView'}),
                      clickable=False)
        before = native_page('export', 'export', target, background, status, index=1)
        same_page = native_page(
            'export', 'export', dict(target), dict(background),
            dict(status, text='Choose an export category'), index=1,
        )
        option = fixture.view('work_option', 'Work')
        picker = native_page('category-picker', 'picker', dict(background), option,
                             fixture.view('home_option', 'Home'), index=2)
        candidate = self.case.candidate(before, 'export-category', 'select export category')
        self.case.utg.maestro_route_costs = lambda: {1: 0}
        self.backend.responses['planner_stage'] = {
            'candidate_id': candidate.candidate_id, 'subgoals': [f'click:{candidate.target_widget_id}'],
        }
        monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (Touch, None))
        complete = self.backend.complete

        def respond(request):
            if request.role != 'goal_oracle':
                return complete(request)
            self.backend.requests.append(request)
            facts = request.payload['observations'][-1]['after']
            work, = [fact for fact in facts if fact['resource_id'] == 'app:id/work_option']
            assert work['change'] == 'added' and not work['present_at_goal_start']
            return ModelResponse(request.request_id, {
                'status': 'PASS', 'reason': 'The separate export category picker is open',
                'evidence_ids': [work['id']], 'recapture': False,
            })

        monkeypatch.setattr(self.backend, 'complete', respond)

        def click_then_report(destination, tag):
            assert self.case.select(candidate, current=before) == candidate
            assert self.runtime._guidance_budget is not None
            click = self.runtime.prepare(before)
            assert click is not None and click.view is target
            assert self.runtime.goal_contract.kind == 'target_selected'
            assert self.runtime.preflight(click, before)
            self.report(click, before, destination, tag)

        # The status changes on the same page, so the click is observed without
        # making the original target selected or removing it.
        click_then_report(same_page, 'same-export-page')
        assert self.records('step_assessed')[-1]['assessment']['status'] == 'PASS'
        assert self.records('goal_assessed')[-1]['assessment']['status'] == 'UNKNOWN'
        assert [row['status'] for row in self.records('goal_finished')] == ['UNKNOWN']
        assert not [request for request in self.backend.requests if request.role == 'goal_oracle']
        assert self.runtime.prepare(same_page) is None

        click_then_report(picker, 'picker-opened')
        assessed = self.records('goal_assessed')[-1]
        assert (assessed['assessment']['status'], assessed['verdict_source']) == ('PASS', 'model')
        assert [row['status'] for row in self.records('goal_finished')] == ['UNKNOWN', 'PASS']
        assert len([request for request in self.backend.requests if request.role == 'goal_oracle']) == 1

        planned, = self.records('follow_up_planned')
        assert planned['state_id'] == picker.state_str
        assert planned['target']['resource_id'] in {'app:id/home_option', 'app:id/work_option'}
        child = self.runtime.prepare(picker)
        assert child is not None and child.view['resource_id'] == planned['target']['resource_id']
        assert self.runtime.preflight(child, picker)

    def test_first_entry_discovers_real_untried_control_after_parent_pass(self, monkeypatch):
        parent = self.select(monkeypatch, first_entry=True)
        destination = self.destination('actual', fixture.view('add_note', 'Add note'))
        self.report(parent, self.origin, destination, 'parent')
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        child = self.runtime.prepare(destination)
        assert child is not None and child.view['resource_id'] == 'app:id/add_note'
        assert self.records('follow_up_planned')[0]['follow_up_step'] == 1

    @pytest.mark.parametrize('has_business_control', [True, False], ids=['mixed', 'placeholder-only'])
    def test_destination_follow_up_skips_clickable_empty_view(self, monkeypatch, has_business_control):
        parent = self.select(monkeypatch, first_entry=True)
        controls = [fixture.view('empty_view', '该时期无统计数据')]
        if has_business_control:
            controls.append(fixture.view('statistics_settings', 'Statistics settings'))
        destination = self.destination('statistics', *controls)
        self.report(parent, self.origin, destination, 'statistics')

        assert [row['status'] for row in self.records('goal_finished')] == ['PASS']
        child = self.runtime.prepare(destination)
        if has_business_control:
            assert child is not None and child.view is controls[1]
            assert self.runtime.preflight(child, destination)
            assert [row['target']['resource_id'] for row in self.records('follow_up_planned')] == [
                'app:id/statistics_settings',
            ]
        else:
            assert child is None
            assert not self.records('follow_up_planned')
            assert len(self.records('follow_up_skipped')) == 1

    def test_unavailable_historical_option_falls_back_to_other_live_business_control(self, monkeypatch):
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('create_note', 'Create note'))
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None and child.view['resource_id'] == 'app:id/create_note'

    def test_frontier_continues_past_three_live_steps_and_preserves_parent(self, monkeypatch):
        from maestro.android_bridge import snapshot_from_device
        from maestro.guidance_follow_up import MAX_FOLLOW_UP_STEPS, live_follow_up_actions

        self.history = self.destination('historical', fixture.view('fab_expand_menu_button', 'Expand menu'))
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('fab_expand_menu_button', 'Expand menu'))
        self.report(parent, self.origin, destination, 'parent')
        first = self.runtime.prepare(destination)
        assert first is not None and first.view is destination.views[1]
        assert self.runtime.preflight(first, destination)
        menu = self.destination('menu', fixture.view('fab_expand_menu_button', 'Expand menu'),
                                fixture.view('fab_menu_scrim', 'Dismiss'),
                                fixture.view('fab_note', 'Note'), fixture.view('save', 'Save'))
        self.report(first, destination, menu, 'first')
        second = self.runtime.prepare(menu)
        assert second is not None and second.view['resource_id'] == 'app:id/fab_note'
        assert self.runtime.preflight(second, menu)
        opened = self.destination('opened', fixture.view('fab_note', 'Note'),
                                  fixture.view('next_action', 'Next action'))
        self.report(second, menu, opened, 'second')
        third = self.runtime.prepare(opened)
        assert third is not None and third.view is opened.views[2]
        assert self.runtime.preflight(third, opened)
        details = self.destination('details', fixture.view('more_information', 'More information'))
        self.report(third, opened, details, 'third')
        page = snapshot_from_device(self.runtime.run_id, 0, details)
        actions = live_follow_up_actions(details, page, self.case.utg, frozenset())
        assert [action.resource_id for action in actions] == ['app:id/more_information']
        fourth = self.runtime.prepare(details)
        assert fourth is not None and fourth.view is details.views[1]
        assert self.runtime.preflight(fourth, details)
        completed = self.destination('completed')
        self.report(fourth, details, completed, 'fourth')
        assert self.runtime.prepare(completed) is None
        assert MAX_FOLLOW_UP_STEPS == 3
        plans = self.records('follow_up_planned')
        finishes = self.records('follow_up_finished')
        assert [row['follow_up_step'] for row in plans] == [1, 2, 3, 4]
        assert [row['follow_up_step'] for row in finishes] == [1, 2, 3, 4]
        assert [row['status'] for row in finishes] == ['PASS'] * 4
        original, = self.records('goal_finished')
        assert original['status'] == 'PASS'
        parent_id = original['goal_id']
        assert all(row['parent_goal_id'] == parent_id for row in plans + finishes)
        assert plans[1]['goal_id'] == f'{parent_id}:follow-up-2'
        assert plans[2]['goal_id'] == f'{parent_id}:follow-up-3'
        assert [row['evidence_ref'] for row in self.records('execution_record')] == [
            'events/event_parent.json', 'events/event_first.json', 'events/event_second.json',
            'events/event_third.json', 'events/event_fourth.json',
        ]

    @pytest.mark.parametrize('resource_id', ['app:id/result_title', None], ids=['shared-resource', 'no-resource'])
    def test_named_result_cards_keep_distinct_clicks_and_respect_utg_history(self, monkeypatch, resource_id):
        from maestro.android_bridge import snapshot_from_device
        from maestro.guidance_follow_up import live_click_identity, live_follow_up_actions, previously_attempted
        from maestro.schemas import ActionKind

        parent = self.select(monkeypatch, first_entry=True)

        def card(text):
            return dict(fixture.view('result_title', text), resource_id=resource_id, package='app')

        tried_card, new_card = card('Featured articles'), card('Popular readings')
        destination = self.destination('results', tried_card, new_card)
        page = snapshot_from_device(self.runtime.run_id, 0, destination)
        widgets = {widget.text: widget for widget in page.widgets if widget.text != 'Schedule'}
        assert len({widget.widget_id for widget in widgets.values()}) == 2
        assert all(widget.allowed_actions == (ActionKind.CLICK,) for widget in widgets.values())

        utg = self.case.utg
        actions = {action.label: action for action in live_follow_up_actions(destination, page, utg, frozenset())}
        assert {label: action.widget_id for label, action in actions.items()} == {
            label: widget.widget_id for label, widget in widgets.items()
        }
        tried = live_click_identity(destination, page, actions['Featured articles'])
        untried = live_click_identity(destination, page, actions['Popular readings'])
        assert tried is not None and untried is not None and tried != untried

        earlier = self.destination('earlier-results', card('Featured articles'))
        details = self.destination('article-opened')
        utg.transitions.append((earlier, earlier.get_possible_input()[1], details))
        assert previously_attempted(utg, tried)
        assert not previously_attempted(utg, untried)
        assert live_follow_up_actions(destination, page, utg, frozenset()) == (actions['Popular readings'],)

        self.report(parent, self.origin, destination, 'results')
        child = self.runtime.prepare(destination)
        assert child is not None and child.view is new_card
        assert self.runtime.preflight(child, destination)
        self.report(child, destination, details, 'article')
        finished, = self.records('follow_up_finished')
        assert finished['status'] == 'PASS'

    @pytest.mark.parametrize(('resource', 'label'), [
        ('search_close_btn', '清除查询'),
        ('clear_history', 'Clear history'),
        ('reset_filters', 'Restore defaults'),
    ], ids=['clear-query', 'clear-history', 'reset-resource'])
    def test_live_follow_up_excludes_clear_and_reset_controls(self, resource, label):
        from maestro.android_bridge import snapshot_from_device
        from maestro.guidance_follow_up import live_follow_up_actions

        destination = self.destination('results', fixture.view(resource, label),
                                       fixture.view('article_details', 'Article details'))
        snapshot = snapshot_from_device(self.runtime.run_id, 0, destination)

        actions = live_follow_up_actions(destination, snapshot, self.case.utg, frozenset())

        assert [action.resource_id for action in actions] == ['app:id/article_details']

    def test_second_follow_up_step_excludes_prior_page_no_resource_tabs_and_clicks_revealed_menu_item(self, monkeypatch):
        parent = self.select(monkeypatch)
        bg_tab = dict(fixture.view('ignored', 'Month view'), resource_id=None, bounds=[[10, 10], [80, 50]])
        fab_expand = dict(fixture.view('fab_expand', 'Expand actions'), bounds=[[100, 100], [180, 180]])
        fab_act_log = dict(fixture.view('fab_act_log', 'Log activity'), bounds=[[100, 200], [180, 260]])
        destination = self.destination('schedule', bg_tab, fab_expand)
        self.report(parent, self.origin, destination, 'parent')

        step1 = self.runtime.prepare(destination)
        assert step1 is not None and step1.view['resource_id'] == 'app:id/fab_expand'
        assert self.runtime.preflight(step1, destination)

        expanded = self.destination('schedule-expanded', bg_tab, fab_expand, fab_act_log)
        self.report(step1, destination, expanded, 'step1')
        step2 = self.runtime.prepare(expanded)
        assert step2 is not None and step2.view['resource_id'] == 'app:id/fab_act_log'

    def test_historical_option_takes_priority_over_new_live_control(self, monkeypatch):
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('add_note', 'Add note'),
                                       fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        event = self.runtime.prepare(destination)
        assert event is not None and event.view['resource_id'] == 'app:id/filter'

    def test_historical_control_is_rechecked_against_current_furniture_ancestor(self, monkeypatch):
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('filter', 'Filter'),
                                       fixture.view('add_note', 'Add note'))
        destination.views[1].update(temp_id=3, parent=2)
        destination.views += ({'temp_id': 2, 'resource_id': 'app:id/bottom_bar'},)
        self.report(parent, self.origin, destination, 'parent')
        event = self.runtime.prepare(destination)
        assert event is not None and event.view['resource_id'] == 'app:id/add_note'

    def test_no_follow_up_when_parent_used_last_event_budget(self, monkeypatch):
        from dataclasses import replace

        parent = self.select(monkeypatch)
        self.runtime.state = replace(self.runtime.state, budget=replace(self.runtime.state.budget, events_left=0))
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        assert self.runtime.prepare(destination) is None
        assert self.records('follow_up_skipped')[0]['reason'] == 'follow_up_event_budget_exhausted'

        # The parent and first follow-up share the original event allowance.
        assert self.records('goal_finished')[0]['status'] == 'PASS'

    def test_second_step_is_blocked_when_budget_is_exhausted(self, monkeypatch):
        from dataclasses import replace

        parent = self.select(monkeypatch)
        self.runtime.state = replace(self.runtime.state, budget=replace(self.runtime.state.budget, events_left=1))
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None and self.runtime.preflight(child, destination)
        result = self.destination('different', fixture.view('new_control', 'New control'))
        self.report(child, destination, result, 'first')
        assert self.runtime.prepare(result) is None
        assert len(self.records('follow_up_planned')) == 1
        assert self.records('follow_up_finished')[0]['status'] == 'PASS'

    def test_verified_navigation_dispatches_one_new_click_on_the_live_destination(self, monkeypatch):
        event = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(event, self.origin, destination, 'parent')
        original, = self.records('goal_finished')
        assert original['status'] == 'PASS'
        child = self.runtime.prepare(destination)
        assert child is not None and child.view is destination.views[1]
        assert self.runtime.preflight(child, destination)
        result = self.destination('open_filter', fixture.view('confirm', 'Apply filter'))
        self.report(child, destination, result, 'child')
        planned, = self.records('follow_up_planned')
        completed, = self.records('follow_up_finished')
        assert planned['parent_goal_id'] == completed['parent_goal_id'] == original['goal_id']
        assert completed['goal_id'] != original['goal_id']
        assert completed['status'] == 'PASS'
        assert self.records('goal_finished') == [original]
        assert self.records('execution_record')[-1]['evidence_ref'] == 'events/event_child.json'
        assert self.runtime.prepare(result) is None
        assert [request.role for request in self.backend.requests] == ['goal_selection']

    def test_verified_open_view_explores_the_opened_settings_page(self, monkeypatch):
        self.origin = native_page('home', 'home', fixture.view('data_settings', 'Data settings'), index=1)
        self.candidate = self.case.candidate(self.origin, 'c1', 'open data settings')

        def settings(fingerprint, *controls):
            title = dict(fixture.view('toolbar_title', 'Data settings',
                                      **{'class': 'android.widget.TextView'}), clickable=False)
            return native_page(fingerprint, 'settings', title, *controls, index=2)

        self.history = settings('settings-historical', fixture.view('display_options', 'Display options'))
        opener = self.select(monkeypatch)
        assert self.runtime.goal_contract.kind == 'open_view'
        opened = settings('settings-open', fixture.view('notifications', 'Notifications'),
                          fixture.view('display_options', 'Display options'))
        self.report(opener, self.origin, opened, 'settings')

        parent, = self.records('goal_finished')
        assert parent['status'] == 'PASS'
        plans = self.records('follow_up_planned')
        assert len(plans) == 1, 'A verified open_view goal should start destination exploration'
        planned, = plans
        assert (planned['parent_goal_id'], planned['state_id']) == (parent['goal_id'], opened.state_str)
        assert planned['target']['resource_id'] == 'app:id/display_options'
        child = self.runtime.prepare(opened)
        assert child is not None and child.view is opened.views[2]
        assert self.runtime.preflight(child, opened)

    @pytest.mark.parametrize('reason', ['missing', 'duplicate', 'already_attempted', 'submit'])
    def test_verified_navigation_skips_an_unusable_follow_up(self, monkeypatch, reason):
        label = 'Apply filter' if reason == 'submit' else 'Filter'
        self.history = self.destination('historical', fixture.view('filter', label))
        event = self.select(monkeypatch)
        count = 0 if reason == 'missing' else 2 if reason == 'duplicate' else 1
        destination = self.destination('actual', *(fixture.view('filter', label) for _ in range(count)))
        if reason == 'already_attempted':
            self.case.utg.transitions.append((destination, destination.get_possible_input()[1], destination))
        self.report(event, self.origin, destination, 'parent')
        assert self.runtime.prepare(destination) is None
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        assert not self.records('follow_up_planned')
        assert self.records('follow_up_skipped')

    def test_changed_before_send_page_rejects_follow_up_without_retrying(self, monkeypatch):
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None
        changed = self.destination('changed', fixture.view('filter', 'Filter'))
        assert not self.runtime.preflight(child, changed)
        self.report(child, changed, changed, 'child', dispatched=False)
        assert self.runtime.prepare(changed) is None
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        assert self.records('follow_up_finished')[0]['status'] == 'BLOCKED'
        assert not self.runtime.claim_guidance_retry()

    @pytest.mark.parametrize('callback_missing', [False, True])
    def test_unverified_follow_up_keeps_parent_pass_and_never_repeats(self, monkeypatch, callback_missing):
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None and self.runtime.preflight(child, destination)
        if callback_missing:
            self.runtime.on_event_result(child, None)
        else:
            self.report(child, destination, destination, 'child')
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        completed, = self.records('follow_up_finished')
        assert completed['status'] == 'UNKNOWN'
        assert self.runtime.uncertain_write is callback_missing
        assert self.runtime.prepare(destination) is None

    def test_follow_up_persistent_missing_to_state_keeps_parent_pass_and_allows_window_chain(self, monkeypatch):
        self.runtime._to_state_recapture_delay = 0.0
        parent = self.select(monkeypatch)
        assert self.runtime._guidance_budget is not None
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None and self.runtime.preflight(child, destination)
        device = SimpleNamespace(get_current_state=Mock(return_value=None))

        self.runtime.on_event_result(child, SimpleNamespace(
            from_state=destination, to_state=None, dispatched=True, tag='child_missing', device=device,
        ))

        assert [row['status'] for row in self.records('goal_finished')] == ['PASS']
        execution = self.records('execution_record')[-1]
        assert execution['record']['execution_status'] == 'EXECUTION_UNKNOWN'
        assert execution['uncertain_write'] is False
        assert device.get_current_state.call_count == 2
        completed, = self.records('follow_up_finished')
        assert (completed['status'], completed['reason']) == (
            'UNKNOWN', 'Post-action UI observation unavailable after read-only action',
        )
        assert self.runtime.uncertain_write is False
        assert self.runtime.prepare(destination) is None
        assert self.runtime.claim_window_chain() is True

    def test_follow_up_transient_missing_to_state_recaptures_and_repairs_event_log(self, monkeypatch):
        self.runtime._to_state_recapture_delay = 0.0
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        self.report(parent, self.origin, destination, 'parent')
        event_path = self.case.output / 'events' / 'event_child.json'
        event_path.write_text('', encoding='utf-8')
        child = self.runtime.prepare(destination)
        assert child is not None and self.runtime.preflight(child, destination)
        open_filter = self.destination('open_filter', fixture.view('confirm', 'Apply filter'))
        device = SimpleNamespace(get_current_state=Mock(side_effect=[None, open_filter]))
        event_log = SimpleNamespace(
            from_state=destination, to_state=None, dispatched=True, tag='child', device=device,
        )
        event_log.save2dir = lambda: event_path.write_text(json.dumps({
            'start_state': destination.state_str, 'stop_state': event_log.to_state.state_str,
        }), encoding='utf-8')
        event_log.save_views = Mock()

        self.runtime.on_event_result(child, event_log)

        recaptured = self.records('to_state_recaptured')
        assert [(row['attempt'], row['state_id']) for row in recaptured] == [(2, open_filter.state_str)]
        assert device.get_current_state.call_count == 2
        execution = self.records('execution_record')[-1]
        assert (execution['record']['execution_status'], execution['evidence_ref']) == (
            'OBSERVED', 'events/event_child.json',
        )
        completed, = self.records('follow_up_finished')
        assert completed['status'] == 'PASS'
        event_log.save_views.assert_called_once()
        assert self.runtime.uncertain_write is False

    def test_follow_up_external_activity_keeps_parent_pass_and_does_not_trip_uncertain_write(self, monkeypatch):
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('filter', 'Filter'))
        external = SimpleNamespace(
            foreground_activity='com.android.documentsui/.picker.PickActivity',
            state_str='picker', views=[],
        )
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None and self.runtime.preflight(child, destination)
        self.report(child, destination, external, 'child_ext')
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        completed, = self.records('follow_up_finished')
        assert completed['status'] == 'UNKNOWN'
        assert completed['reason'] == 'Foreground activity moved outside the tested app'
        assert completed['evidence_ref'] == 'events/event_child_ext.json'
        assert self.runtime.uncertain_write is False
        assert self.records('execution_record')[-1]['record']['execution_status'] == 'OBSERVED'
        assert self.runtime.prepare(destination) is None

    def test_historical_follow_up_options_rank_unique_resource_controls_ahead_of_empty_resource_tabs(self, monkeypatch):
        def nores_tab(index, label):
            view = fixture.view('unused', label)
            view['resource_id'] = None
            view['bounds'] = [[index * 60, 0], [index * 60 + 50, 50]]
            return view

        tabs = [nores_tab(idx, label) for idx, label in enumerate(('Day', 'Month', 'Week'))]
        fab = fixture.view('fab_expand', 'Expand actions')
        self.history = self.destination('historical', fab, *tabs)
        parent = self.select(monkeypatch)
        assert self.runtime._follow_up_options[0].resource_id == 'app:id/fab_expand'
        destination = self.destination('actual', fab, *tabs)
        self.report(parent, self.origin, destination, 'parent')

        assert self.records('goal_finished')[0]['status'] == 'PASS'
        child = self.runtime.prepare(destination)
        assert child is not None
        assert child.view['resource_id'] == 'app:id/fab_expand'
