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

    def select(self, patcher):
        source = GuidanceSource('c1', self.origin, self.origin.views[0]['widget'])
        pool = CandidatePool((GuidanceFunction('c1', '1', self.candidate.function),),
                             (self.candidate,), (source,))
        utg = self.case.utg
        utg.maestro_route_costs = lambda: {1: 0}
        navigation = self.origin.get_possible_input()[0]
        utg.transitions = [(self.origin, navigation, self.history)]
        utg.is_event_explored = lambda *_: False
        utg.G = nx.DiGraph()
        for native in (self.origin, self.history):
            utg.G.add_node(native.state_str, state=native)
        utg.G.add_edge(self.origin.state_str, self.history.state_str,
                       events={navigation.get_event_str(self.origin): {'event': navigation}})
        patcher.setattr('maestro.android_runtime.read_candidate_pool', lambda *_: pool)
        patcher.setattr('maestro.android_bridge._event_classes', lambda: (Touch, None))
        assert self.runtime.select(utg, current_state=self.origin).candidate_id == 'c1'
        assert any(item['resource_id'] == 'app:id/filter'
                   for item in self.backend.requests[0].payload['candidates'][0]['follow_up_actions'])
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
