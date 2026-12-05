"""Low-growth guidance and recovery through the Android runtime."""
from types import SimpleNamespace
from unittest.mock import Mock, patch
import pytest

from . import test_android_arrival_runtime as fixture
from maestro.android_bridge import CandidatePool, GuidanceFunction
from maestro.schemas import GoalStatus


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

    def select(self, candidates, current, *, retry=False, sources=()):
        pool = CandidatePool(tuple(GuidanceFunction(c.candidate_id, c.target_cluster_id, c.function)
                                   for c in candidates), tuple(candidates), sources)
        with patch('maestro.android_runtime.read_candidate_pool', return_value=pool):
            return self.runtime.select(self.utg, current_state=current, retry=retry)

    @pytest.mark.parametrize('alias_label', ("navigate to 'Schedule' tab",
                                            "navigate to 'Schedule' via bottom bar",
                                            'navigate to Schedule bottom tab'))
    def test_actual_source_aliases_keep_viable_route_then_switch_to_distinct_goal(self, alias_label):
        from dataclasses import replace
        from maestro.android_bridge import GuidanceSource
        import networkx as nx

        first, source = self.candidate(1, 'schedule', 'navigate to schedule')
        original = object()
        source.views[0].update(widget=original, view_str='stable-schedule-native')
        event = SimpleNamespace(
            view=source.views[0], get_action_type=lambda: SimpleNamespace(name='CLICK'),
            get_event_str=lambda _: 'schedule:click')
        source.get_possible_input = lambda: (event,)
        source.find_events_by_widget = lambda _: (event,)
        alias = replace(first, candidate_id='c2', state_id='2', target_cluster_id='2',
                        function=alias_label)
        other, live = self.candidate(3, 'search', 'Open search')
        sources = (GuidanceSource('c1', source, original), GuidanceSource('c2', source, original))
        self.utg.maestro_route_costs = lambda: {1: 4, 2: 1}
        self.utg.transitions = ()
        self.utg.G = nx.DiGraph()
        self.utg.G.add_node(source.state_str, state=source)
        self.utg.is_event_explored = lambda *_: False
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        picked = self.select((first, alias, other), live, sources=sources)
        assert picked.candidate_id == 'c2'
        assert picked.navigation_identity is not None
        trigger = next(row for row in self.case.trace() if row['event'] == 'low_growth')
        assert trigger['duplicate_candidates'] == [{'discarded_candidate_id': 'c1',
                                                     'kept_candidate_id': 'c2'}]
        self.runtime.block_navigation('utg_paths_exhausted')
        assert self.runtime.claim_guidance_retry()
        self.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
        assert self.select((first, alias, other), live, retry=True, sources=sources) == other
        assert [item['candidate_id'] for item in self.backend.requests[-1].payload['candidates']] == ['c3']

    def test_failed_navigation_aliases_do_not_consume_the_backup_slot(self):
        from dataclasses import replace

        first, _ = self.candidate(1, 'schedule', 'navigate to schedule')
        identity = ('example.app/.Main', 'example.app:id/schedule', ('native',))
        first = replace(first, navigation_identity=identity)
        alias = replace(first, candidate_id='c2', state_id='2', target_cluster_id='2',
                        function="navigate to 'Schedule' tab")
        other, live = self.candidate(3, 'search', 'Open search')
        self.utg.maestro_route_costs = lambda: {1: 1, 2: 2}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        assert self.select((first, alias, other), live) == first
        self.runtime.block_navigation('utg_paths_exhausted')
        assert self.runtime.claim_guidance_retry() is True
        self.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
        assert self.select((first, alias, other), live, retry=True) == other
        assert [c['candidate_id'] for c in self.backend.requests[-1].payload['candidates']] == ['c3']

    def test_verified_navigation_alias_with_37_native_actions_yields_to_unverified_goal(self):
        from dataclasses import replace
        from maestro.guidance_evidence import GuidanceEvidence

        first, live = self.candidate(1, 'schedule', 'navigate to schedule')
        identity = ('example.app/.Main', 'example.app:id/schedule', ('native',))
        first = replace(first, navigation_identity=identity)
        self.utg.maestro_route_costs = lambda: {1: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        assert self.select((first,), live) == first
        self.runtime.state = self.runtime.state._updated(status=GoalStatus.PASS)
        self.runtime.finish('PASS', 'verified by test fixture')
        alias = replace(first, candidate_id='c2', state_id='2', target_cluster_id='2',
                        function="navigate to 'Schedule' tab")
        other, live = self.candidate(3, 'search', 'Open search')
        self.utg.maestro_route_costs = lambda: {2: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
        evidence = {'c2': GuidanceEvidence('observed_transition', 37), 'c3': GuidanceEvidence('untried')}
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((alias, other), live) == other
        assert [c['candidate_id'] for c in self.backend.requests[-1].payload['candidates']] == ['c3']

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
        assert self.runtime.state.budget.model_calls_left == 14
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
        assert self.runtime.state.budget.model_calls_left == 14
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

    def test_untried_function_is_offered_ahead_of_short_repeated_navigation(self):
        from maestro.guidance_evidence import GuidanceEvidence

        repeated = [self.candidate(i, f'tab{i}', f'navigate to Tab {i}')[0]
                    for i in range(1, 7)]
        new, _ = self.candidate(7, 'search', 'Search records')
        _, live = self.candidate(8, 'other', 'Other')
        self.utg.maestro_route_costs = lambda: {i: i for i in range(1, 8)}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c7'}
        evidence = {c.candidate_id: GuidanceEvidence('observed_transition', 0) for c in repeated}
        evidence['c7'] = GuidanceEvidence('untried')
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((*repeated, new), live) == new
        candidates = self.backend.requests[0].payload['candidates']
        assert [c['candidate_id'] for c in candidates] == ['c7']
        assert candidates[0]['anchor_history'] == 'untried'

    def test_raw_action_count_alone_does_not_displace_untried_function(self):
        from maestro.guidance_evidence import GuidanceEvidence

        old, live = self.candidate(1, 'schedule', 'Navigate to Schedule')
        new, _ = self.candidate(2, 'tag', 'Create tag')
        self.utg.maestro_route_costs = lambda: {2: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        evidence = {'c1': GuidanceEvidence('observed_transition', 37),
                    'c2': GuidanceEvidence('untried')}

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((old, new), live) == new

        assert [item['candidate_id'] for item in self.backend.requests[-1].payload['candidates']] == ['c2']

    @pytest.mark.parametrize('near_route', [1, 2])
    def test_observed_follow_ups_are_ranked_without_hiding_a_different_destination(self, near_route):
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        shallow, live = self.candidate(1, 'schedule', 'Navigate to Schedule')
        near, _ = self.candidate(2, 'log', 'Navigate to Log')
        far, _ = self.candidate(3, 'records', 'Navigate to Records')
        self.utg.maestro_route_costs = lambda: {2: near_route, 3: 5}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        create = FollowUpAction(kind=ActionKind.CLICK, widget_id='w1',
                                resource_id='example.app:id/create_tag', label='Create tag')
        search = FollowUpAction(kind=ActionKind.TEXT, widget_id='w2',
                                resource_id='example.app:id/tag_search', label='Search tags')
        evidence = {'c1': GuidanceEvidence('observed_transition', 37),
                    'c2': GuidanceEvidence('observed_transition', 1, follow_up_actions=(create,)),
                    'c3': GuidanceEvidence('observed_transition', 2, cross_state_history=True,
                                           follow_up_actions=(create, search))}

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((shallow, near, far), live) == near

        items = self.backend.requests[-1].payload['candidates']
        assert [item['candidate_id'] for item in items] == ['c2', 'c3']
        trigger = next(row for row in self.case.trace() if row['event'] == 'low_growth')
        assert trigger['coverage_candidate_count'] == 2
        assert items[0]['coverage_score'] == 1 / (near_route + 1)
        assert items[0]['follow_up_actions'] == [
            {'kind': 'CLICK', 'resource_id': create.resource_id, 'label': create.label}]
        if near_route == 1:
            with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
                self.runtime.block_navigation('utg_paths_exhausted')
                assert self.runtime.claim_guidance_retry()
                self.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
                assert self.select((shallow, near, far), live, retry=True) == far
            assert [item['candidate_id'] for item in self.backend.requests[-1].payload['candidates']] == ['c3']

    def test_due_to_route_evidence_a_different_native_navigation_remains_a_choice(self):
        from dataclasses import replace
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        schedule, live = self.candidate(1, 'schedule', 'Navigate to Schedule')
        alias = replace(schedule, candidate_id='c2', function='Navigate to Schedule bottom tab')
        log, _ = self.candidate(3, 'log', 'Navigate to Log')
        tutorial, _ = self.candidate(4, 'confirm', 'Confirm tutorial')
        schedule, alias, log = tuple(
            replace(c, navigation_identity=('app/.Main', c.widgets[0].resource_id, ('native',)))
            for c in (schedule, alias, log))
        self.utg.maestro_route_costs = lambda: {3: 2, 4: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
        follow_up = (FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/plan', 'Plan activity'),)
        evidence = {
            'c1': GuidanceEvidence('observed_transition', 1, follow_up_actions=follow_up),
            'c2': GuidanceEvidence('observed_transition', 1, follow_up_actions=follow_up),
            'c3': GuidanceEvidence('observed_transition', 0),
            'c4': GuidanceEvidence('untried'),
        }

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((schedule, alias, log, tutorial), live) == log

        items = self.backend.requests[-1].payload['candidates']
        assert [item['candidate_id'] for item in items] == ['c1', 'c3']
        trigger = next(row for row in self.case.trace() if row['event'] == 'low_growth')
        assert trigger['coverage_candidate_count'] == 1
        assert trigger['duplicate_candidates'] == [{'discarded_candidate_id': 'c2', 'kept_candidate_id': 'c1'}]

    def test_planner_distinguishes_an_unknown_destination_from_exhausted_known_destination(self):
        from maestro.guidance_evidence import GuidanceEvidence

        exhausted, _ = self.candidate(1, 'short', 'navigate to Short')
        unknown, _ = self.candidate(2, 'longer', 'navigate to Longer')
        _, live = self.candidate(3, 'other', 'Other')
        self.utg.maestro_route_costs = lambda: {1: 1, 2: 4}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        evidence = {'c1': GuidanceEvidence('observed_transition', 0),
                    'c2': GuidanceEvidence('attempted', cross_state_history=True)}
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((exhausted, unknown), live) == unknown

        offered = self.backend.requests[-1].payload['candidates']
        assert [c['candidate_id'] for c in offered] == ['c2', 'c1']
        assert [c['untried_destination_actions'] for c in offered] == [None, 0]
        assert [c['cross_state_history'] for c in offered] == [True, False]
        assert 'null' in self.backend.requests[-1].payload['instruction']

    @pytest.mark.parametrize('has_observed', [True, False])
    def test_one_grounded_first_entry_with_unknown_destination_gets_a_slot(self, has_observed):
        from dataclasses import replace
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        observed, live = self.candidate(1, 'schedule', 'Navigate to Schedule')
        near, _ = self.candidate(2, 'timer', 'Navigate to Timer')
        far, _ = self.candidate(3, 'note', 'Navigate to Note')
        attempted, _ = self.candidate(4, 'misc', 'Navigate to Misc')
        transient, _ = self.candidate(5, 'dismiss', 'Dismiss tutorial')
        near, far, attempted = tuple(
            replace(c, navigation_identity=('app/.Main', f'app:id/{name}', ('native',)))
            for c, name in ((near, 'timer'), (far, 'note'), (attempted, 'misc')))
        self.utg.maestro_route_costs = lambda: {2: 2, 3: 4, 4: 1, 5: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        later = FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/plan', 'Plan activity')
        evidence = {'c1': GuidanceEvidence('observed_transition', 9,
                                           follow_up_actions=(later,) if has_observed else ()),
                    'c2': GuidanceEvidence('untried'), 'c3': GuidanceEvidence('untried'),
                    'c4': GuidanceEvidence('attempted'), 'c5': GuidanceEvidence('untried')}

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((observed, near, far, attempted, transient), live) == near

        items = self.backend.requests[-1].payload['candidates']
        offered = [item['candidate_id'] for item in items]
        assert offered == (['c1', 'c2'] if has_observed else ['c2', 'c3', 'c4', 'c5'])
        assert [item['candidate_id'] for item in items if item['first_entry']] == (
            ['c2'] if has_observed else ['c2', 'c3'])
        first_entry = next(item for item in items if item['candidate_id'] == 'c2')
        assert first_entry['untried_destination_actions'] is None
        assert first_entry['coverage_score'] == 0 and first_entry['follow_up_actions'] == []
        trigger = next(row for row in self.case.trace() if row['event'] == 'low_growth')
        assert trigger['first_entry_candidate_count'] == 2
        assert trigger['coverage_candidate_count'] == int(has_observed)

    def test_mixed_history_stays_available_behind_equally_scored_consistent_history(self):
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        mixed, _ = self.candidate(1, 'schedule', 'Navigate to Schedule')
        consistent, _ = self.candidate(2, 'log', 'Navigate to Log')
        _, live = self.candidate(3, 'other', 'Other')
        self.utg.maestro_route_costs = lambda: {1: 2, 2: 2}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        follow_up = (FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/plan', 'Plan activity'),)
        evidence = {
            'c1': GuidanceEvidence('observed_transition', 1, cross_state_history=True,
                                  follow_up_actions=follow_up, navigation_success_origins=1,
                                  navigation_no_transition_origins=3),
            'c2': GuidanceEvidence('observed_transition', 1, cross_state_history=True,
                                  follow_up_actions=follow_up, navigation_success_origins=1),
        }

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((mixed, consistent), live) == consistent

        items = self.backend.requests[-1].payload['candidates']
        assert [item['candidate_id'] for item in items] == ['c2', 'c1']
        assert items[1]['navigation_success_origins'] == 1
        assert items[1]['navigation_no_transition_origins'] == 3

    @pytest.mark.parametrize('arrived', (False, True))
    def test_failed_best_route_yields_in_next_window_unless_anchor_is_live(self, arrived):
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        first, first_page = self.candidate(1, 'log', 'Navigate to Log')
        backup, current = self.candidate(2, 'search', 'Search records')
        self.utg.maestro_route_costs = lambda: {1: 1, 2: 2}
        action = FollowUpAction(ActionKind.CLICK, 'w1', 'example.app:id/create_tag', 'Create tag')
        evidence = {'c1': GuidanceEvidence('observed_transition', 1, follow_up_actions=(action,)),
                    'c2': GuidanceEvidence('untried')}

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
            assert self.select((first, backup), current) == first
            self.runtime.block_navigation('utg_paths_exhausted')

            expected = first if arrived else backup
            self.backend.responses['goal_selection'] = {'candidate_id': expected.candidate_id}
            assert self.select((first, backup), first_page if arrived else current) == expected
            assert [item['candidate_id'] for item in self.backend.requests[-1].payload['candidates']] == (
                ['c1', 'c2'] if arrived else ['c2'])

            self.runtime.finish('UNKNOWN', 'test fixture ended', mark_attempted=False)
            self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
            assert self.select((first, backup), current) == first

    def test_navigation_quota_preserves_distinct_function_and_cluster_slots(self):
        from dataclasses import replace
        from maestro.guidance_evidence import GuidanceEvidence

        navigation = [self.candidate(i, f'tab{i}', f'navigate to Tab {i}')[0]
                      for i in range(1, 6)]
        first, _ = self.candidate(6, 'search', 'Search records')
        second, _ = self.candidate(7, 'sort', 'Sort records')
        second = replace(second, target_cluster_id='2')
        _, live = self.candidate(8, 'other', 'Other')
        self.utg.maestro_route_costs = lambda: {i: i for i in range(1, 8)}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c7'}
        all_candidates = (*navigation, first, second)
        evidence = {c.candidate_id: GuidanceEvidence('untried') for c in all_candidates}
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select(all_candidates, live) == second
        offered = [c['candidate_id'] for c in self.backend.requests[0].payload['candidates']]
        assert offered[:2] == ['c1', 'c7']
        assert set(offered) == {'c1', 'c2', 'c3', 'c6', 'c7'}

    def test_verified_tab_with_untried_destination_remains_available(self):
        from maestro.guidance_evidence import GuidanceEvidence

        tab, live = self.candidate(1, 'log', 'navigate to Log')
        self.utg.maestro_route_costs = lambda: {1: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        assert self.select((tab,), live) == tab
        self.runtime.state = self.runtime.state._updated(status=GoalStatus.PASS)
        self.runtime.finish('PASS', 'verified by test fixture')
        revisit, live = self.candidate(2, 'log', 'navigate to Log')
        self.utg.maestro_route_costs = lambda: {2: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        observed = {'c2': GuidanceEvidence('observed_transition', 2)}
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=observed):
            assert self.select((revisit,), live) == revisit
        item = self.backend.requests[-1].payload['candidates'][0]
        assert item['goal_verified'] is True
        assert item['untried_destination_actions'] == 2

    def test_verified_navigation_does_not_reappear_as_first_entry_across_fragments(self):
        from dataclasses import replace
        from maestro.guidance_evidence import GuidanceEvidence

        misc_a, live = self.candidate(1, 'misc_button', "navigate to 'Misc'")
        misc_a = replace(misc_a, navigation_identity=('app/.Main', 'app:id/misc_button',
                                                      ('hash-a', 'android.widget.LinearLayout', '', None)))
        self.utg.maestro_route_costs = lambda: {1: 1, 2: 1, 3: 3}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        assert self.select((misc_a,), live) == misc_a
        self.runtime.state = self.runtime.state._updated(status=GoalStatus.PASS)
        self.runtime.finish('PASS', 'verified by test fixture')

        misc_b = replace(self.candidate(2, 'misc_button', "navigate to 'Misc'")[0],
                         navigation_identity=('app/.Main', 'app:id/misc_button',
                                              ('hash-b', 'android.widget.LinearLayout', '', None)))
        control = replace(self.candidate(3, 'control_button', "navigate to 'Control'")[0],
                          navigation_identity=('app/.Main', 'app:id/control_button',
                                               ('hash-c', 'android.widget.LinearLayout', '', None)))
        self.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
        evidence = {'c2': GuidanceEvidence('untried'), 'c3': GuidanceEvidence('untried')}
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((misc_b, control), live) == control
        offered = self.backend.requests[-1].payload['candidates']
        assert [item['candidate_id'] for item in offered] == ['c3']
        assert offered[0]['first_entry'] is True

        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        with patch('maestro.android_runtime.read_guidance_evidence',
                   return_value={'c2': GuidanceEvidence('observed_transition', 2)}):
            assert self.select((misc_b,), live) == misc_b
        revisit_summary = self.backend.requests[-1].payload['candidates'][0]
        assert revisit_summary['candidate_id'] == 'c2'
        assert revisit_summary['goal_verified'] is True
        assert revisit_summary['first_entry'] is False
        assert revisit_summary['exploration_priority'] == 5

    def test_choose_guidance_retries_once_on_timeout_even_during_guidance_retry(self):
        from maestro.decision_backend import ModelResponse
        from maestro.guidance_evidence import GuidanceEvidence

        first, live = self.candidate(1, 'missing', 'confirm tutorial')
        backup, _ = self.candidate(2, 'timer', 'open timer')
        self.utg.maestro_route_costs = lambda: {1: 1, 2: 2}
        evidence = {'c1': GuidanceEvidence('untried'), 'c2': GuidanceEvidence('untried')}

        class APITimeoutError(Exception):
            pass

        self.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((first, backup), live) == first
        self.runtime.block_navigation('goal_anchor_missing')
        assert self.runtime.claim_guidance_retry() is True

        calls = []

        def flaky_complete(request):
            calls.append(request)
            if len(calls) == 1:
                raise APITimeoutError('Request timed out')
            return ModelResponse(request_id=request.request_id, data={'candidate_id': 'c2'})

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch.object(self.backend, 'complete', side_effect=flaky_complete):
            picked = self.select((first, backup), live, retry=True)
        assert picked == backup
        assert len(calls) == 2
        assert self.runtime._guidance_budget.model_calls_left == 13
        assert any(row['event'] == 'guidance_choice_timeout_retry' for row in self.case.trace())

        non_timeout_calls = []

        def broken_complete(request):
            non_timeout_calls.append(request)
            raise RuntimeError('invalid schema')

        self.runtime.finish('UNKNOWN', 'reset', mark_attempted=False)
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch.object(self.backend, 'complete', side_effect=broken_complete):
            assert self.select((first, backup), live) is None
        assert len(non_timeout_calls) == 1

        double_timeout_calls = []

        def always_timeout(request):
            double_timeout_calls.append(request)
            raise APITimeoutError('still timed out')

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch.object(self.backend, 'complete', side_effect=always_timeout):
            assert self.select((first, backup), live) is None
        assert len(double_timeout_calls) == 2
        assert [row['event'] for row in self.case.trace() if row['event'] == 'guidance_choice_rejected']


    def test_compact_multistep_uses_rule_without_oracle_request(self):
        candidate, _ = self.candidate(2, 'save', 'Save report')
        _, elsewhere = self.candidate(1, 'other', 'Open other', fingerprint='elsewhere')
        live = fixture.page(fixture.view('save', 'save'), fixture.view('field', '', editable=True),
                            fingerprint='arrival', index=2)
        self.utg.maestro_route_costs = lambda: {2: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        assert self.select((candidate,), elsewhere) == candidate
        field = fixture.snapshot_from_device(self.runtime.run_id, 0, live).widgets[1]
        self.backend.responses['planner_stage'] = {'candidate_id': 'c2', 'subgoals': [
            f'text:{field.widget_id}=Report', f'click:{candidate.target_widget_id}']}
        self.backend.responses['oracle'] = {'kind': 'text_equals', 'widget_id': field.widget_id}
        with patch('maestro.android_bridge._event_classes', return_value=(Mock(), Mock())), \
             patch('maestro.android_runtime.propose_rule', wraps=__import__(
                 'maestro.android_runtime', fromlist=['propose_rule']).propose_rule) as rule:
            assert self.runtime.prepare(live) is not None
        assert rule.call_count == 1
        assert [r.role for r in self.backend.requests] == ['goal_selection', 'planner_stage']

    @pytest.mark.parametrize('timeout_type', [TimeoutError, type('APITimeoutError', (Exception,), {})])
    def test_arrival_plan_retries_transient_timeout(self, timeout_type):
        from maestro.decision_backend import ModelResponse
        candidate, live = self.candidate(2, 'save', 'Save report')
        self.utg.maestro_route_costs = lambda: {2: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        assert self.select((candidate,), live) == candidate
        calls = []
        def complete(request):
            calls.append(request)
            if len(calls) == 1:
                raise timeout_type('timeout')
            return ModelResponse(request.request_id, {'candidate_id': 'c2',
                                 'subgoals': [f'click:{candidate.target_widget_id}']})
        snapshot = fixture.snapshot_from_device(self.runtime.run_id, 0, live)
        with patch.object(self.backend, 'complete', side_effect=complete):
            assert self.runtime._plan_at_arrival(snapshot) is True
        assert len(calls) == 2
        assert any(row['event'] == 'arrival_plan_timeout_retry' for row in self.case.trace())

    @pytest.mark.parametrize('timeout_type', [TimeoutError, type('APITimeoutError', (Exception,), {})])
    def test_goal_verdict_retries_transient_timeout(self, timeout_type):
        candidate, live = self.candidate(2, 'open', 'Open report')
        self.utg.maestro_route_costs = lambda: {2: 1}
        self.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        assert self.select((candidate,), live) == candidate
        result = object()
        with patch.object(self.runtime.goal_agent, 'assess', side_effect=[timeout_type('timeout'), result]) as assess:
            assert self.runtime._request_goal_verdict(False) is result
        assert assess.call_count == 2
        assert any(row['event'] == 'goal_verdict_timeout_retry' for row in self.case.trace())

    def test_goal_verdict_retries_response_format_error_once(self):
        from maestro.decision_backend import ResponseFormatError

        candidate, live = self.candidate(2, 'open', 'Open report')
        self.utg.maestro_route_costs = lambda: {2: 0}
        self.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}
        assert self.select((candidate,), live) == candidate
        before = self.runtime.state.budget.model_calls_left
        result = object()

        with patch.object(self.runtime.goal_agent, 'assess',
                          side_effect=[ResponseFormatError('invalid verdict'), result]) as assess:
            assert self.runtime._request_goal_verdict(False) is result

        assert assess.call_count == 2
        assert self.runtime.state.budget.model_calls_left == before - 2
        retry, = [row for row in self.case.trace() if row['event'] == 'goal_verdict_format_retry']
        assert retry['error_type'] == 'ResponseFormatError'

    def test_navigation_menu_goal_uses_model_only_after_it_opens_a_new_page(self, monkeypatch):
        import json

        from .test_guidance_follow_up_runtime import Touch, native_page
        from maestro.decision_backend import ModelResponse
        from maestro.goal_selection import is_navigation_function

        target = fixture.view('menu_settings', 'Settings')
        status = dict(fixture.view('menu_status', 'Ready'), clickable=False)
        before = native_page('menu', 'menu', target, status, index=1)
        same_page = native_page('menu', 'menu', dict(target), dict(status, text='Tap recorded'), index=1)
        option = fixture.view('display_options', 'Display options')
        destination = native_page('settings', 'settings', option, index=2)
        candidate = self.case.candidate(before, 'settings-menu', 'navigate to Settings')
        assert is_navigation_function(candidate.function)
        self.utg.maestro_route_costs = lambda: {1: 0}
        events = self.case.output / 'events'
        events.mkdir()
        monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (Touch, None))
        complete = self.backend.complete

        def respond(request):
            if request.role != 'goal_oracle':
                return complete(request)
            self.backend.requests.append(request)
            facts = request.payload['observations'][-1]['after']
            added, = [fact for fact in facts if fact['resource_id'] == option['resource_id']]
            assert added['change'] == 'added'
            return ModelResponse(request.request_id, {
                'status': 'PASS', 'reason': 'Settings opened',
                'evidence_ids': [added['id']], 'recapture': False,
            })

        monkeypatch.setattr(self.backend, 'complete', respond)

        def dispatch(after, tag):
            assert self.case.select(candidate, current=before) == candidate
            click = self.runtime.prepare(before)
            assert click is not None and click.view is target
            assert self.runtime.goal_contract.kind == 'target_selected'
            assert self.runtime.preflight(click, before)
            (events / f'event_{tag}.json').write_text(json.dumps({
                'start_state': before.state_str, 'stop_state': after.state_str,
            }), encoding='utf-8')
            self.runtime.on_event_result(click, SimpleNamespace(
                tag=tag, from_state=before, to_state=after, dispatched=True, device=None,
            ))
            trace = self.case.trace()
            step = [row for row in trace if row['event'] == 'step_assessed'][-1]
            assert step['assessment']['status'] == 'PASS'
            assessed = [row for row in trace if row['event'] == 'goal_assessed'][-1]
            return assessed['assessment']['status'], assessed['verdict_source']

        assert dispatch(same_page, 'menu-same-page') == ('UNKNOWN', 'deterministic')
        assert [request.role for request in self.backend.requests] == ['goal_selection']
        assert self.runtime.prepare(same_page) is None

        assert dispatch(destination, 'menu-open-settings') == ('PASS', 'model')
        assert [request.role for request in self.backend.requests].count('goal_oracle') == 1
        plan, = [row for row in self.case.trace() if row['event'] == 'follow_up_planned']
        assert (plan['state_id'], plan['target']['resource_id']) == (
            destination.state_str, option['resource_id'],
        )
        follow_up = self.runtime.prepare(destination)
        assert follow_up is not None and follow_up.view is option

    @pytest.mark.parametrize('limit,creation_count', [(3, 1), (4, 2), (5, 2)])
    def test_shortlist_reserves_bounded_slots_for_creation_and_form_submission(self, limit, creation_count):
        from maestro.guidance_evidence import guidance_shortlist

        observed = tuple(self.candidate(i, f'report_{i}', f'open report {i}')[0] for i in range(1, 7))
        note, _ = self.candidate(7, 'new_note', 'create note')
        category, _ = self.candidate(8, 'new_category', 'create category')
        submit, _ = self.candidate(9, 'save_category', 'save category')
        candidates = (*observed, note, category, submit)
        summaries = {
            c.candidate_id: {
                'first_entry': False, 'goal_verified': False, 'recent_route_failure': False,
                'coverage_score': 1 if c in observed else 0,
                'exploration_priority': 1 if c in observed else 3,
                'navigation_no_transition_origins': 0, 'source_rank': rank,
                'route_actions': 0 if c is note else 2,
                'current_page': c is note,
                'unverified_creation': c in (note, category),
                'container_creation': c is category, 'open_form_submit': c is submit,
            } for rank, c in enumerate(candidates, 1)
        }

        def shortlist(pool, size):
            return [c for c, _ in guidance_shortlist(pool, summaries, limit=size)]

        assert shortlist(observed, limit) == list(observed[:limit])
        assert shortlist(candidates, 2) == list(observed[:2])
        offered = shortlist(candidates, limit)
        assert len(offered) == limit
        assert [c for c in offered if c not in observed] == [category, submit][:creation_count]
        assert len({c.candidate_id for c in offered if c in observed}) == limit - creation_count

    def test_rank_guidance_clears_unverified_category_after_verified_creation(self, monkeypatch):
        import json
        from maestro.decision_backend import ModelResponse
        from maestro.guidance_evidence import GuidanceEvidence

        category, before = self.candidate(1, 'new_category', 'create category', fingerprint='categories')
        alias, _ = self.candidate(5, 'other_category_entry', 'create category')
        note, _ = self.candidate(6, 'new_note', 'create note')
        closed, _ = self.candidate(7, 'save_outside_form', 'save category')
        self.utg.maestro_route_costs = lambda: {i: 1 for i in (1, 4, 5, 6, 7)}

        def creation_page(fingerprint, value):
            title = dict(fixture.view('title', 'Create category'), clickable=False)
            return fixture.page(title, fixture.view('name', value, editable=True),
                                fixture.view('save', 'Save'), fixture.view('cancel', 'Cancel'),
                                fingerprint=fingerprint, index=4)

        opened = creation_page('category-editor', '')
        filled = creation_page('category-filled', 'Trips')
        submit = self.case.candidate(opened, 'c4', 'save category', widget=2)
        candidates = (alias, note, submit, closed)
        evidence = {c.candidate_id: GuidanceEvidence('untried') for c in candidates}
        source_ranks = {c.candidate_id: n for n, c in enumerate(candidates, 1)}

        def rank():
            return self.runtime._rank_guidance(candidates, None, None, self.utg.maestro_route_costs(),
                                               source_ranks, evidence)[1]

        prior = rank()
        self.backend.responses['goal_selection'] = {'candidate_id': category.candidate_id}
        self.backend.responses['planner_stage'] = {
            'candidate_id': category.candidate_id, 'subgoals': [f'click:{category.target_widget_id}'],
        }
        complete = self.backend.complete

        def respond(request):
            if request.role != 'data':
                return complete(request)
            self.backend.requests.append(request)
            field, name = request.payload['current_subgoal'].removeprefix('generate:').split('=')
            return ModelResponse(request.request_id, {
                'variable': {'name': name, 'value': 'Trips'},
                'action': {'kind': 'TEXT', 'widget_id': field, 'value': 'Trips'},
            })

        def text_event(view, text):
            return SimpleNamespace(get_views=lambda: [view], text=text)

        monkeypatch.setattr(self.backend, 'complete', respond)
        monkeypatch.setattr('maestro.android_bridge._event_classes',
                            lambda: (lambda view: SimpleNamespace(get_views=lambda: [view]), text_event))
        assert self.select((category,), before) == category
        event_dir = self.case.output / 'events'
        event_dir.mkdir()
        result = fixture.page(dict(fixture.view('saved_category', 'Trips'), clickable=False),
                              fingerprint='categories-saved', index=8)
        for start, end, tag in ((before, opened, 'open'), (opened, filled, 'type'), (filled, result, 'save')):
            event = self.runtime.prepare(start)
            assert event is not None and self.runtime.preflight(event, start)
            (event_dir / f'event_{tag}.json').write_text(
                json.dumps({'start_state': start.state_str, 'stop_state': end.state_str}), encoding='utf-8')
            self.runtime.on_event_result(event, SimpleNamespace(
                from_state=start, to_state=end, tag=tag, dispatched=True, device=None))
        assert [row['status'] for row in self.case.trace() if row['event'] == 'goal_finished'] == ['PASS']
        after = rank()

        assert prior[alias.candidate_id]['unverified_creation'] is True
        assert prior[alias.candidate_id]['container_creation'] is True
        assert prior[note.candidate_id]['unverified_creation'] is True
        assert prior[note.candidate_id]['container_creation'] is False
        assert prior[submit.candidate_id]['open_form_submit'] is True
        assert prior[closed.candidate_id]['open_form_submit'] is False
        assert 'category' in self.runtime._verified_entities
        assert after[alias.candidate_id]['unverified_creation'] is False
        assert after[alias.candidate_id]['container_creation'] is False
        assert after[note.candidate_id]['unverified_creation'] is True

    @pytest.mark.parametrize('function,flag', [('create category', 'container_creation'),
                                             ('save category', 'open_form_submit')])
    def test_chain_includes_zero_coverage_creation_and_form_submission(self, function, flag):
        from maestro.guidance_evidence import GuidanceEvidence

        primary, live = self.candidate(1, 'primary', 'navigate to Primary')
        self.backend.responses['goal_selection'] = {'candidate_id': primary.candidate_id}
        self.utg.maestro_route_costs = lambda: {2: 3, 3: 1}
        assert self.select((primary,), live) == primary
        self.runtime.state = self.runtime.state._updated(status=GoalStatus.PASS)
        self.runtime.finish('PASS', 'verified primary')
        assert self.runtime.claim_window_chain()

        widgets = ((fixture.view('create_category', 'Create category'),) if function.startswith('create')
                   else (fixture.view('apply_button', 'Save'), fixture.view('name', '', editable=True)))
        source = fixture.page(*widgets, index=2, fingerprint='category')
        business = self.case.candidate(source, 'business', function, cluster='2')
        other_page = fixture.page(fixture.view('details', 'Details'), index=3, fingerprint='details')
        local = self.case.candidate(other_page, 'local', 'open details', cluster='3')
        self.utg.clusters = (*self.utg.clusters, SimpleNamespace(get_id=lambda: 3, get_states=lambda: (other_page,)))
        pool = CandidatePool((), (local, business))
        evidence = {c.candidate_id: GuidanceEvidence('untried') for c in pool.candidates}
        self.backend.responses['goal_selection'] = {'candidate_id': business.candidate_id}

        with patch('maestro.android_runtime.read_candidate_pool', return_value=pool), \
             patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            selected = self.runtime.select(self.utg, current_state=live, chain=True)

        offered = self.backend.requests[-1].payload['candidates']
        assert [row['candidate_id'] for row in offered] == [business.candidate_id]
        assert offered[0][flag] is True
        assert (offered[0]['route_actions'], offered[0]['coverage_score']) == (3, 0)
        assert selected == business
        assert [row['candidate_id'] for row in self.case.trace() if row['event'] == 'window_chain_started'] == [
            business.candidate_id,
        ]

    def test_choose_guidance_describes_creation_and_open_form_submission(self):
        candidate, live = self.candidate(1, 'details', 'open details')
        self.utg.maestro_route_costs = lambda: {1: 0}
        self.backend.responses['goal_selection'] = {'candidate_id': candidate.candidate_id}
        assert self.select((candidate,), live) == candidate
        instruction = self.backend.requests[-1].payload['instruction']
        assert all(flag in instruction for flag in ('container_creation', 'open_form_submit'))

    @pytest.mark.parametrize('recovery', ['cluster-grew', 'anchor-live'])
    def test_exhausted_route_deprioritizes_same_cluster_across_windows_until_recovery(self, recovery):
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        entry = fixture.page(fixture.view('setup', 'Setup'), index=4, fingerprint='setup')
        alternate_page = fixture.page(fixture.view('details', 'Details'), index=5, fingerprint='details')
        live = fixture.page(fixture.view('home', 'Home'), index=1, fingerprint='home')
        healthy_page = fixture.page(fixture.view('archive', 'Archive'), index=8, fingerprint='archive')
        failed = self.case.candidate(entry, 'failed', 'open setup', cluster='4')
        sibling = self.case.candidate(alternate_page, 'sibling', 'open details', cluster='4')
        healthy = self.case.candidate(healthy_page, 'healthy', 'open archive', cluster='8')
        members = (entry, alternate_page)
        cluster = SimpleNamespace(get_id=lambda: 4, get_states=lambda: members)
        self.utg.clusters = (*self.utg.clusters, cluster)
        self.utg.maestro_route_costs = lambda: {4: 1, 5: 1, 8: 2}
        actions = tuple(FollowUpAction(ActionKind.CLICK, f'w{i}', f'app:id/option_{i}', f'Option {i}')
                        for i in range(2))
        evidence = {
            'failed': GuidanceEvidence('untried'),
            'sibling': GuidanceEvidence('observed_transition', 2, follow_up_actions=actions),
            'healthy': GuidanceEvidence('observed_transition', 1, follow_up_actions=actions[:1]),
        }
        rankings = []
        rank_guidance = self.runtime._rank_guidance

        def record_rankings(*args, **kwargs):
            result = rank_guidance(*args, **kwargs)
            rankings.append(result[1])
            return result

        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch.object(self.runtime, '_rank_guidance', side_effect=record_rankings):
            self.backend.responses['goal_selection'] = {'candidate_id': 'failed'}
            assert self.select((failed,), live) == failed
            self.runtime.block_navigation('utg_paths_exhausted')
            assert getattr(self.runtime, '_route_failed_clusters', {}).get('4') == 2

            for _ in range(2):
                self.backend.responses['goal_selection'] = {'candidate_id': 'healthy'}
                assert self.select((sibling, healthy), live) == healthy
                summary = rankings[-1]['sibling']
                assert summary['current_page'] is False
                assert (summary['route_failed_cluster'], summary['coverage_score'],
                        summary['exploration_priority']) == (True, 0, 5)
                assert self.backend.requests[-1].payload['candidates'][0]['candidate_id'] == 'healthy'
                assert self.runtime._route_failed_clusters['4'] == 2
                self.runtime.finish('UNKNOWN', 'test fixture ended', mark_attempted=False)

            current = alternate_page if recovery == 'anchor-live' else live
            if recovery == 'cluster-grew':
                members = (*members, fixture.page(fixture.view('report', 'Report'),
                                                 index=6, fingerprint='setup-new-state'))
            self.backend.responses['goal_selection'] = {'candidate_id': 'sibling'}
            assert self.select((sibling, healthy), current) == sibling
            recovered = rankings[-1]['sibling']
            assert recovered['current_page'] is (recovery == 'anchor-live')
            assert recovered['route_failed_cluster'] is False
            assert recovered['coverage_score'] > 0
            assert recovered['exploration_priority'] < 5

    def test_utg_exhaustion_retry_ranks_live_untried_tab_ahead_of_multistep_routes(self):
        from dataclasses import replace
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        local, live = self.candidate(1, 'tab_tools', 'navigate to Tools', fingerprint='tabs')
        local = replace(local, navigation_identity=('app/.Main', 'app:id/tab_tools', ('native',)))
        failed_page = fixture.page(fixture.view('setup', 'Setup'), index=2, fingerprint='setup')
        remote_page = fixture.page(fixture.view('reports', 'Reports'), index=5, fingerprint='reports')
        skip_page = fixture.page(fixture.view('skip_button', 'Skip'), index=6, fingerprint='onboarding')
        failed = self.case.candidate(failed_page, 'failed', 'open setup', cluster='2')
        remote = self.case.candidate(remote_page, 'remote', 'open reports', cluster='5')
        skip = self.case.candidate(skip_page, 'skip', 'skip onboarding', cluster='6')
        self.utg.clusters = (*self.utg.clusters,
                             SimpleNamespace(get_id=lambda: 2, get_states=lambda: (failed_page,)))
        self.utg.maestro_route_costs = lambda: {2: 2, 5: 6, 6: 5}
        option = FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/details', 'Details')
        evidence = {
            'failed': GuidanceEvidence('untried'), local.candidate_id: GuidanceEvidence('untried'),
            'remote': GuidanceEvidence('observed_transition', 1, follow_up_actions=(option,)),
            'skip': GuidanceEvidence('observed_transition', 1, follow_up_actions=(option,)),
        }
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch('maestro.android_runtime.stagnant_clusters', return_value=frozenset({'1'})):
            self.backend.responses['goal_selection'] = {'candidate_id': 'failed'}
            assert self.select((failed,), live) == failed
            self.runtime.block_navigation('utg_paths_exhausted')
            assert self.runtime.claim_guidance_retry() is True
            self.backend.responses['goal_selection'] = {'candidate_id': local.candidate_id}
            assert self.select((remote, skip, local), live, retry=True) == local

        offered = self.backend.requests[-1].payload['candidates']
        assert any(row['candidate_id'] == 'remote' and row['route_actions'] == 6 for row in offered)
        assert offered[0]['candidate_id'] == local.candidate_id
        assert offered[0]['current_page'] is True
        assert offered[0]['route_actions'] == 0
        assert offered[0]['anchor_history'] == 'untried'
        assert offered[0]['in_stagnant_cluster'] is True
        retry, = [row for row in self.case.trace() if row['event'] == 'guidance_retry']
        assert retry['retry_reason'] == 'utg_paths_exhausted'

    def test_selection_failed_retry_ranks_current_page_ahead_of_observed_remote_route(self):
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        local, live = self.candidate(1, 'tools', 'navigate to Tools', fingerprint='home')
        remote, _ = self.candidate(5, 'reports', 'open reports', fingerprint='reports')
        self.utg.maestro_route_costs = lambda: {5: 6}
        option = FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/details', 'Details')
        evidence = {
            local.candidate_id: GuidanceEvidence('untried'),
            remote.candidate_id: GuidanceEvidence('observed_transition', 1, follow_up_actions=(option,)),
        }
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            self.backend.responses['goal_selection'] = {'candidate_id': 'not-in-request'}
            assert self.select((remote, local), live) is None
            assert self.runtime.claim_guidance_retry() is True

            self.backend.responses['goal_selection'] = {'candidate_id': local.candidate_id}
            assert self.select((remote, local), live, retry=True) == local

        retry, = [row for row in self.case.trace() if row['event'] == 'guidance_retry']
        assert retry['retry_reason'] == 'selection_failed'
        offered = self.backend.requests[-1].payload['candidates']
        by_id = {row['candidate_id']: row for row in offered}
        assert by_id[local.candidate_id]['current_page'] is True
        assert by_id[local.candidate_id]['route_actions'] == 0
        assert by_id[remote.candidate_id]['coverage_score'] > 0
        assert by_id[remote.candidate_id]['route_actions'] == 6
        assert [row['candidate_id'] for row in offered] == [local.candidate_id, remote.candidate_id]

    def test_navigation_dismiss_action_is_deprioritized_and_never_first_entry(self):
        from dataclasses import replace
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        back_nav, live = self.candidate(1, 'back', 'navigate to previous page', fingerprint='home')
        back_nav = replace(back_nav, navigation_identity=('app/.Main', 'app:id/back', ('native',)))
        details, _ = self.candidate(2, 'details', 'open details', fingerprint='details')
        self.utg.maestro_route_costs = lambda: {2: 1}
        option = FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/more', 'More')
        with patch('maestro.android_runtime.read_guidance_evidence', return_value={
            back_nav.candidate_id: GuidanceEvidence('untried'),
            details.candidate_id: GuidanceEvidence('untried'),
        }):
            self.backend.responses['goal_selection'] = {'candidate_id': details.candidate_id}
            assert self.select((back_nav, details), live) == details

        offered = self.backend.requests[-1].payload['candidates']
        assert [row['candidate_id'] for row in offered] == [details.candidate_id, back_nav.candidate_id]
        by_id = {row['candidate_id']: row for row in offered}
        back_summary = by_id[back_nav.candidate_id]
        assert back_summary['dismiss_action'] is True
        assert back_summary['coverage_score'] == 0
        assert back_summary['first_entry'] is False
        assert back_summary['unreached_navigation'] is False

        self.runtime.finish('UNKNOWN', 'reset', mark_attempted=False)
        with patch('maestro.android_runtime.read_guidance_evidence', return_value={
            back_nav.candidate_id: GuidanceEvidence('observed_transition', 3, follow_up_actions=(option,)),
            details.candidate_id: GuidanceEvidence('untried'),
        }):
            self.backend.responses['goal_selection'] = {'candidate_id': details.candidate_id}
            assert self.select((back_nav, details), live) == details
        second_offered = self.backend.requests[-1].payload['candidates']
        assert [row['candidate_id'] for row in second_offered] == [
            details.candidate_id, back_nav.candidate_id,
        ]
        second_back = {row['candidate_id']: row for row in second_offered}[back_nav.candidate_id]
        assert second_back['dismiss_action'] is True
        assert second_back['coverage_score'] == 0
        assert second_back['first_entry'] is False
        assert second_back['unreached_navigation'] is False

    def test_post_restart_unreachable_prefix_prunes_sibling_onboarding_clusters_in_retry_and_later_windows(self):
        import networkx as nx

        from .test_guidance_follow_up_runtime import native_page
        from maestro.android_bridge import GuidanceSource

        launcher = native_page('s0', 'launcher', index=0)
        launcher.foreground_activity = 'launcher/.Home'
        onboard1 = native_page('s1', 'intro', fixture.view('intro', 'Introduction'), index=1)
        onboard2 = native_page('s2', 'setup', fixture.view('setup', 'Network setup'),
                               fixture.view('setup_help', 'Setup help'), index=2)
        main_a = native_page('s3', 'main', fixture.view('details', 'Details'),
                             fixture.view('reports', 'Reports'), index=3)
        details = native_page('s4', 'details', index=4)
        main_b = native_page('s5', 'main', fixture.view('live_tab', 'Tools'), index=5)
        first = self.case.candidate(onboard1, 'onboard1', 'open introduction', cluster='1')
        sibling = self.case.candidate(onboard2, 'onboard2', 'open network setup', cluster='2')
        live_tab = self.case.candidate(main_b, 'live_tab', 'open tools', cluster='3')
        sources = tuple(GuidanceSource(candidate.candidate_id, page, page.views[0]['widget'])
                        for candidate, page in ((first, onboard1), (sibling, onboard2), (live_tab, main_b)))

        def cluster(index, *members):
            return SimpleNamespace(get_id=lambda: index, get_states=lambda: members)

        utg = self.utg
        utg.clusters = (cluster(1, onboard1), cluster(2, onboard2), cluster(3, main_a, main_b), cluster(4, details))
        utg.G = nx.DiGraph()
        utg.G.add_nodes_from((page.state_str, {'state': page}) for page in
                             (launcher, onboard1, onboard2, main_a, details, main_b))
        utg.G.add_edge(launcher.state_str, onboard1.state_str)
        utg.transitions = []
        for before, after in ((onboard1, onboard2), (onboard2, main_a), (main_a, details)):
            event = before.get_possible_input()[0]
            utg.G.add_edge(before.state_str, after.state_str,
                           events={event.get_event_str(before): {'event': event}})
            utg.transitions.append((before, event, after))
        utg.is_event_explored = lambda *_: False
        utg.first_state = utg.last_state = launcher

        def cold_start_costs():
            lengths = nx.single_source_shortest_path_length(utg.G, utg.first_state.state_str)
            return {utg.G.nodes[node]['state'].get_id(): distance + 1 for node, distance in lengths.items()}

        utg.maestro_route_costs = cold_start_costs
        rankings = []
        rank_guidance = self.runtime._rank_guidance

        def record_rankings(*args, **kwargs):
            ranked = rank_guidance(*args, **kwargs)
            rankings.append(ranked[1])
            return ranked

        def shortlist():
            request = self.backend.requests[-1]
            assert request.role == 'goal_selection'
            return [entry['candidate_id'] for entry in request.payload['candidates']]

        with patch.object(self.runtime, '_rank_guidance', side_effect=record_rankings):
            self.backend.responses['goal_selection'] = {'candidate_id': first.candidate_id}
            assert self.select((first, sibling), launcher, sources=sources) == first
            initial = rankings[-1][sibling.candidate_id]
            assert initial['route_failed_cluster'] is False
            assert initial['coverage_score'] > 0
            assert initial['follow_up_actions']

            utg.last_state = main_b
            self.runtime.block_navigation('utg_paths_exhausted')
            assert self.runtime.claim_guidance_retry() is True
            assert sibling.target_cluster_id not in self.runtime._route_failed_clusters

            for retry in (True, False):
                self.backend.responses['goal_selection'] = {'candidate_id': live_tab.candidate_id}
                assert self.select((sibling, live_tab), main_b, retry=retry, sources=sources) == live_tab
                sibling_summary = rankings[-1][sibling.candidate_id]
                assert sibling_summary['route_failed_cluster'] is True
                assert (sibling_summary['coverage_score'], sibling_summary['exploration_priority'],
                        sibling_summary['low_visit_cluster']) == (0, 5, False)
                assert shortlist() == [live_tab.candidate_id]
                self.runtime.finish('UNKNOWN', 'test window ended', mark_attempted=False)

            utg.G.add_edge(main_a.state_str, onboard2.state_str)
            self.backend.responses['goal_selection'] = {'candidate_id': sibling.candidate_id}
            assert self.select((sibling, live_tab), main_b, sources=sources) == sibling
            recovered = rankings[-1][sibling.candidate_id]
            assert recovered['route_failed_cluster'] is False
            assert recovered['coverage_score'] > 0
            assert sibling.candidate_id in shortlist()

    def test_retry_passes_prefer_current_page_constraint_to_selector(self):
        import re

        failed, _ = self.candidate(2, 'archive', 'open archive', fingerprint='archive')
        live_tab, live = self.candidate(1, 'live_tab', 'navigate to Tools', fingerprint='main')
        remote, _ = self.candidate(3, 'reports', 'open reports', fingerprint='reports')
        self.utg.last_state = live
        self.utg.maestro_route_costs = lambda: {2: 1, 3: 5}
        self.backend.responses['goal_selection'] = {'candidate_id': failed.candidate_id}
        assert self.select((failed, live_tab, remote), live) == failed
        first, = self.backend.requests
        assert first.role == 'goal_selection'
        assert first.payload.get('prefer_current_page') is not True

        self.runtime.block_navigation('utg_paths_exhausted')
        assert self.runtime.claim_guidance_retry() is True
        self.backend.responses['goal_selection'] = {'candidate_id': live_tab.candidate_id}
        assert self.select((failed, live_tab, remote), live, retry=True) == live_tab

        _, retry = self.backend.requests
        assert retry.role == 'goal_selection'
        summaries = {entry['candidate_id']: entry for entry in retry.payload['candidates']}
        assert summaries[live_tab.candidate_id]['current_page'] is True
        assert summaries[live_tab.candidate_id]['route_actions'] == 0
        assert summaries[remote.candidate_id]['route_actions'] == 5
        assert retry.payload.get('prefer_current_page') is True
        instruction = retry.payload['instruction']
        assert instruction != first.payload['instruction']
        assert all(name in instruction for name in ('current_page', 'dismiss_action', 'scroll_only'))
        assert re.search(r'route_actions\s*(?:==|=|:|为|等于|is)\s*0\b', instruction)
        assert re.search(r'必须优先|优先选择|must (?:choose|select|prefer)|prioriti[sz]e', instruction, re.I)

    def test_exhausted_origin_stays_deprioritized_across_later_windows_until_utg_gains_new_incoming_edge(self):
        import networkx as nx
        from .test_guidance_follow_up_runtime import native_page
        from maestro.android_bridge import GuidanceSource
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        launcher = native_page('s0', 'launcher', fixture.view('start', 'Start'), index=0)
        main_a = native_page('s1', 'main', fixture.view('live_tab', 'Tools'), index=1)
        dead_origin = native_page('s6', 'category', fixture.view('add_cat', 'Add category'), index=6)
        cat_sibling = native_page('s7', 'category', fixture.view('other_cat', 'Other category'), index=7)
        live_other = native_page('s8', 'stats', fixture.view('stats_tab', 'Statistics'), index=8)

        dead_create = self.case.candidate(dead_origin, 'dead_create', 'add a category', cluster='3')
        live_tab = self.case.candidate(main_a, 'live_tab', 'open tools', cluster='1')
        stats_tab = self.case.candidate(live_other, 'stats_tab', 'open statistics', cluster='8')
        sources = tuple(
            GuidanceSource(candidate.candidate_id, page, page.views[0]['widget'])
            for candidate, page in ((dead_create, dead_origin), (live_tab, main_a), (stats_tab, live_other))
        )

        def cluster(index, *members):
            return SimpleNamespace(get_id=lambda: index, get_states=lambda: members)

        utg = self.utg
        utg.clusters = (cluster(1, main_a), cluster(3, dead_origin), cluster(8, live_other))
        utg.G = nx.DiGraph()
        utg.G.add_nodes_from(
            (page.state_str, {'state': page})
            for page in (launcher, main_a, dead_origin, cat_sibling, live_other)
        )
        utg.G.add_edge(launcher.state_str, dead_origin.state_str)
        utg.G.add_edge(main_a.state_str, launcher.state_str)
        utg.G.add_edge(main_a.state_str, live_other.state_str)
        utg.transitions = []
        utg.is_event_explored = lambda *_: False
        utg.first_state = launcher
        utg.last_state = main_a
        utg.maestro_route_costs = lambda: {1: 0, 6: 3, 8: 2}

        rankings = []
        rank_guidance = self.runtime._rank_guidance

        def record_rankings(*args, **kwargs):
            ranked = rank_guidance(*args, **kwargs)
            rankings.append(ranked[1])
            return ranked

        def shortlist():
            request = self.backend.requests[-1]
            assert request.role == 'goal_selection'
            return [entry['candidate_id'] for entry in request.payload['candidates']]

        evidence = {
            dead_create.candidate_id: GuidanceEvidence(
                'observed_transition', 1, follow_up_actions=(FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/save', 'Save'),),
            ),
            live_tab.candidate_id: GuidanceEvidence('untried'),
            stats_tab.candidate_id: GuidanceEvidence('untried'),
        }
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch.object(self.runtime, '_rank_guidance', side_effect=record_rankings):
            self.backend.responses['goal_selection'] = {'candidate_id': dead_create.candidate_id}
            assert self.select((dead_create, live_tab, stats_tab), main_a, sources=sources) == dead_create
            self.runtime.block_navigation('utg_paths_exhausted')
            assert self.runtime.claim_guidance_retry() is True

            self.backend.responses['goal_selection'] = {'candidate_id': live_tab.candidate_id}
            assert self.select((dead_create, live_tab, stats_tab), main_a, retry=True, sources=sources) == live_tab
            self.runtime.finish('UNKNOWN', 'window 1 done', mark_attempted=False)

            # Another state joins cluster 3, and Window 2 consumes _recent_failed_guidance_routes.
            utg.clusters = (cluster(1, main_a), cluster(3, dead_origin, cat_sibling), cluster(8, live_other))
            self.backend.responses['goal_selection'] = {'candidate_id': stats_tab.candidate_id}
            assert self.select((dead_create, stats_tab), main_a, sources=sources) == stats_tab
            assert rankings[-1][dead_create.candidate_id]['route_failed_cluster'] is True
            assert dead_create.candidate_id not in shortlist()
            self.runtime.finish('UNKNOWN', 'window 2 done', mark_attempted=False)

            # Window 3: still no new incoming edge to dead_origin in utg.G -> still deprioritized.
            self.backend.responses['goal_selection'] = {'candidate_id': live_tab.candidate_id}
            assert self.select((dead_create, live_tab), main_a, sources=sources) == live_tab
            w3_dead = rankings[-1][dead_create.candidate_id]
            assert w3_dead['route_failed_cluster'] is True
            assert (w3_dead['coverage_score'], w3_dead['exploration_priority'],
                    w3_dead['low_visit_cluster']) == (0, 5, False)
            assert dead_create.candidate_id not in shortlist()
            self.runtime.finish('UNKNOWN', 'window 3 done', mark_attempted=False)

            # New incoming edge to dead_origin in utg.G clears the origin failure lock.
            utg.G.add_edge(main_a.state_str, dead_origin.state_str)
            self.backend.responses['goal_selection'] = {'candidate_id': dead_create.candidate_id}
            assert self.select((dead_create, live_tab), main_a, sources=sources) == dead_create
            recovered = rankings[-1][dead_create.candidate_id]
            assert recovered['route_failed_cluster'] is False
            assert recovered['coverage_score'] > 0
            assert dead_create.candidate_id in shortlist()

    def test_verified_singleton_navigation_marks_cross_language_alias_verified(self):
        from dataclasses import replace
        from maestro.guidance_evidence import FollowUpAction, GuidanceEvidence
        from maestro.schemas import ActionKind

        zh_nav, live = self.candidate(1, 'schedule_button', "navigate to '日程' tab", fingerprint='main-zh')
        zh_nav = replace(zh_nav, navigation_identity=(
            'app/.Main', 'app:id/schedule_button', ('h1', 'android.widget.LinearLayout', '', None),
        ))
        self.utg.maestro_route_costs = lambda: {1: 0}
        self.backend.responses['goal_selection'] = {'candidate_id': zh_nav.candidate_id}
        assert self.select((zh_nav,), live) == zh_nav
        self.runtime.state = self.runtime.state._updated(status=GoalStatus.PASS)
        self.runtime.finish('PASS', 'verified by test fixture')

        en_alias, next_live = self.candidate(2, 'schedule_button', "navigate to 'Schedule'", fingerprint='main-en')
        en_alias = replace(en_alias, navigation_identity=(
            'app/.Main', 'app:id/schedule_button', ('h2', 'android.widget.LinearLayout', '', None),
        ))
        other, _ = self.candidate(3, 'settings_btn', 'open settings', fingerprint='settings')
        self.utg.maestro_route_costs = lambda: {2: 0, 3: 2}
        evidence = {
            en_alias.candidate_id: GuidanceEvidence(
                'observed_transition', 12,
                follow_up_actions=(FollowUpAction(ActionKind.CLICK, 'w1', 'app:id/filter', 'Filter'),),
            ),
            other.candidate_id: GuidanceEvidence('untried'),
        }
        self.backend.responses['goal_selection'] = {'candidate_id': other.candidate_id}
        with patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence):
            assert self.select((en_alias, other), next_live) == other

        offered = {row['candidate_id']: row for row in self.backend.requests[-1].payload['candidates']}
        assert en_alias.candidate_id not in offered or (
            offered[en_alias.candidate_id]['goal_verified'] is True
            and offered[en_alias.candidate_id]['coverage_score'] == 0
        )
