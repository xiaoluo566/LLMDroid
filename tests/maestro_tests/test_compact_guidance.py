"""Low-growth guidance and recovery through the Android runtime."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from . import test_android_arrival_runtime as fixture
from maestro.android_bridge import CandidatePool, GuidanceFunction


class TestCompactGuidance:
    def setup_method(self):
        self.case = fixture.AndroidArrivalRuntimeTests()
        self.case.setUp()
        self.runtime = self.case.runtime
        self.backend = self.case.backend
        self.utg = self.case.utg

    def teardown_method(self):
        self.case.doCleanups()

    def candidate(self, index, name, function, *, count=0, fingerprint='page'):
        raw = fixture.page(fixture.view(name, name),
                           *(fixture.view(f'extra_{k}', f'Extra {k}') for k in range(count)),
                           index=index, fingerprint=fingerprint)
        return self.case.candidate(raw, f'c{index}', function), raw

    def select(self, candidates, current, *, retry=False):
        pool = CandidatePool(tuple(GuidanceFunction(c.candidate_id, c.target_cluster_id, c.function)
                                   for c in candidates), tuple(candidates))
        with patch('maestro.android_runtime.read_candidate_pool', return_value=pool):
            return self.runtime.select(self.utg, current_state=current, retry=retry)

    def test_sends_only_five_ranked_anchors_with_real_route_costs(self):
        candidates = [self.candidate(i, f'tab{i}', f'navigate to Tab {i}', count=24)[0]
                      for i in range(1, 9)]
        _, current = self.candidate(8, 'tab8', 'navigate to Tab 8')
        self.utg.maestro_route_costs = lambda: {i: 8-i for i in range(1, 8)}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c8'}
        selected = self.select(candidates, current)
        assert selected.candidate_id == 'c8'
        request = self.backend.requests[0].payload
        assert [c['candidate_id'] for c in request['candidates']] == ['c8', 'c7', 'c6', 'c5', 'c4']
        assert [c['route_actions'] for c in request['candidates']] == [0, 1, 2, 3, 4]
        assert all('widgets' not in c for c in request['candidates'])
        assert request['candidates'][0]['source_rank'] == 8
        assert self.runtime.state is not None
        assert self.runtime.state.subgoals == (f'click:{selected.target_widget_id}',)

    def test_complex_goal_plans_from_the_arrival_page_only(self):
        candidate, historical = self.candidate(2, 'save', 'Save report', count=10)
        _, elsewhere = self.candidate(1, 'other', 'Open something', fingerprint='elsewhere')
        arrival = fixture.page(fixture.view('save', 'save'),
                               fixture.view('field', '', editable=True),
                               fingerprint='different', index=2)
        self.utg.maestro_route_costs = lambda: {2: 2}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        assert self.select((candidate,), elsewhere) == candidate
        assert [r.role for r in self.backend.requests] == ['goal_selection']
        assert self.runtime.state is None
        assert self.runtime.arrival_problem(arrival) is None
        field = fixture.snapshot_from_device(self.runtime.run_id, 0, arrival).widgets[1]
        self.backend.responses['planner_stage'] = {
            'candidate_id': 'c2',
            'subgoals': [f'text:{field.widget_id}=Report', f'click:{candidate.target_widget_id}']}
        self.backend.responses['oracle'] = {'kind': 'text_equals', 'widget_id': field.widget_id}
        with patch('maestro.android_bridge._event_classes', return_value=(None, Mock())):
            assert self.runtime.prepare(arrival) is not None
        request = self.backend.requests[1]
        assert request.role == 'planner_stage'
        assert request.request_id != self.backend.requests[0].request_id
        batch = request.payload['candidates']
        assert len(batch) == 1
        assert [w['id'] for w in batch[0]['widgets']] == [candidate.target_widget_id, field.widget_id]
        assert dict(self.runtime.state.goal_source)['observation_ref'] == candidate.observation_ref
        assert dict(self.runtime.state.goal_source)['request_id'] == self.backend.requests[0].request_id

    def test_route_failure_allows_one_backup_with_shared_budget(self):
        first, _ = self.candidate(1, 'first', 'navigate to First')
        next_, live = self.candidate(2, 'second', 'navigate to Second')
        self.utg.maestro_route_costs = lambda: {1: 2, 2: 3}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        assert self.select((first, next_), live) == first
        self.runtime.block_navigation('utg_paths_exhausted')
        assert self.runtime.claim_guidance_retry() is True
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        assert self.select((first, next_), live, retry=True) == next_
        assert [c['candidate_id'] for c in self.backend.requests[-1].payload['candidates']] == ['c2']
        assert self.runtime.state.budget.model_calls_left == 10
        self.runtime.block_navigation('utg_paths_exhausted')
        assert self.runtime.claim_guidance_retry() is False
        triggers = [row for row in self.case.trace() if row['event'] in ('low_growth', 'guidance_retry')]
        assert [row['event'] for row in triggers] == ['low_growth', 'guidance_retry']

    def test_stale_current_and_disconnected_history_are_not_presented(self):
        missing, _ = self.candidate(1, 'gone', 'navigate to Gone')
        disconnected, _ = self.candidate(2, 'dead', 'navigate to Dead')
        valid, _ = self.candidate(3, 'tab', 'navigate to Valid')
        _, live = self.candidate(1, 'live', 'navigate to Live')
        self.utg.maestro_route_costs = lambda: {1: 2, 3: 4}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
        assert self.select((missing, disconnected, valid), live) == valid
        assert [c['candidate_id'] for c in self.backend.requests[-1].payload['candidates']] == ['c3']
        trigger = next(row for row in self.case.trace() if row['event'] == 'low_growth')
        assert {row['reason'] for row in trigger['route_rejections']} == {
            'goal_anchor_missing', 'no_known_utg_path'}

    def test_uncertain_write_blocks_retry(self):
        first, live = self.candidate(1, 'first', 'navigate to First')
        self.utg.maestro_route_costs = lambda: {1: 2}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        self.select((first,), live)
        self.runtime.uncertain_write = True
        self.runtime.block_navigation('utg_paths_exhausted')
        assert self.runtime.claim_guidance_retry() is False

    def test_failed_selection_can_retry_once_without_consuming_another_trigger(self):
        first, live = self.candidate(1, 'first', 'navigate to First')
        self.utg.maestro_route_costs = lambda: {1: 2}
        self.backend.responses['goal_selection'] = {'candidate_id': 'not-in-request'}
        assert self.select((first,), live) is None
        assert self.runtime.claim_guidance_retry() is True
        assert self.runtime.claim_guidance_retry() is False
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        assert self.select((first,), live, retry=True) == first
        assert self.runtime.state.budget.model_calls_left == 10
        assert [row['event'] for row in self.case.trace()].count('low_growth') == 1

    def test_conflicting_candidate_identity_cannot_be_hidden_by_shortlist(self):
        from dataclasses import replace

        candidates = [self.candidate(i, f'button{i}', f'navigate to Tab {i}')[0] for i in range(1, 8)]
        candidates[-1] = replace(candidates[-1], candidate_id='c1')
        _, live = self.candidate(1, 'button1', 'navigate to Tab 1')
        self.utg.maestro_route_costs = lambda: {i: i for i in range(1, 8)}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        assert self.select(candidates, live) is None
        assert self.backend.requests == []

    def test_dispatched_goal_action_blocks_automatic_backup(self):
        first, live = self.candidate(1, 'first', 'navigate to First')
        self.utg.maestro_route_costs = lambda: {1: 2}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        self.select((first,), live)
        self.runtime.state = self.runtime.state._updated(
            completed_action_ids=('executed',), observed_action_ids=('executed',))
        self.runtime.block_navigation('goal_anchor_occluded')
        assert self.runtime.claim_guidance_retry() is False

    def test_proven_no_dispatch_can_switch_to_backup(self):
        candidate, live = self.candidate(1, 'first', 'navigate to First')
        self.utg.maestro_route_costs = lambda: {1: 2}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        self.backend.responses['oracle'] = {'kind': 'ui_change', 'widget_id': candidate.target_widget_id}
        self.select((candidate,), live)
        with patch('maestro.android_bridge._event_classes', return_value=(Mock(), None)):
            event = self.runtime.prepare(live)
            assert event is not None
        self.runtime.on_event_result(event, SimpleNamespace(to_state=live, dispatched=False))
        assert self.runtime.claim_guidance_retry() is True
        finished = next(row for row in self.case.trace() if row['event'] == 'goal_finished')
        assert finished['reason'] == 'action_not_dispatched'
