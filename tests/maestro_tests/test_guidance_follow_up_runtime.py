"""Compact guidance must exercise its announced click on the observed destination."""

import json
from types import SimpleNamespace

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
        view['view_str'] = view['resource_id']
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
            assert summary['first_entry'] and summary['follow_up_actions'] == []
        else:
            assert any(item['resource_id'] == self.history.views[1]['resource_id']
                       for item in summary['follow_up_actions'])
        event = self.runtime.prepare(self.origin)
        assert event.view['resource_id'] == 'app:id/schedule'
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

    def test_first_entry_discovers_real_untried_control_after_parent_pass(self, monkeypatch):
        parent = self.select(monkeypatch, first_entry=True)
        destination = self.destination('actual', fixture.view('add_note', 'Add note'))
        self.report(parent, self.origin, destination, 'parent')
        assert self.records('goal_finished')[0]['status'] == 'PASS'
        child = self.runtime.prepare(destination)
        assert child is not None and child.view['resource_id'] == 'app:id/add_note'
        assert self.records('follow_up_planned')[0]['follow_up_step'] == 1

    def test_unavailable_historical_option_falls_back_to_other_live_business_control(self, monkeypatch):
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('create_note', 'Create note'))
        self.report(parent, self.origin, destination, 'parent')
        child = self.runtime.prepare(destination)
        assert child is not None and child.view['resource_id'] == 'app:id/create_note'

    def test_two_steps_only_explore_new_controls_and_preserve_parent(self, monkeypatch):
        self.history = self.destination('historical', fixture.view('fab_expand_menu_button', 'Expand menu'))
        parent = self.select(monkeypatch)
        destination = self.destination('actual', fixture.view('fab_expand_menu_button', 'Expand menu'))
        self.report(parent, self.origin, destination, 'parent')
        first = self.runtime.prepare(destination)
        assert first is not None and self.runtime.preflight(first, destination)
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
        assert self.runtime.prepare(opened) is None
        plans = self.records('follow_up_planned')
        finishes = self.records('follow_up_finished')
        assert [row['follow_up_step'] for row in plans] == [1, 2]
        assert [row['follow_up_step'] for row in finishes] == [1, 2]
        assert [row['status'] for row in finishes] == ['PASS', 'PASS']
        parent_id = self.records('goal_finished')[0]['goal_id']
        assert all(row['parent_goal_id'] == parent_id for row in plans + finishes)
        assert plans[1]['goal_id'] == f'{parent_id}:follow-up-2'
        assert [row['evidence_ref'] for row in self.records('execution_record')] == [
            'events/event_parent.json', 'events/event_first.json', 'events/event_second.json']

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
        assert [request.role for request in self.backend.requests] == ['goal_selection', 'oracle']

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
