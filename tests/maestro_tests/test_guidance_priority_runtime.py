"""Runtime integration of generic guidance evidence with the planner trace."""

from dataclasses import replace
from unittest.mock import patch

from . import test_android_arrival_runtime as fixture
from maestro.android_bridge import CandidatePool, GuidanceFunction
from maestro.guidance_evidence import GuidanceEvidence


def test_runtime_marks_stagnation_unreached_and_dismiss_in_summary_and_trace():
    case = fixture.AndroidArrivalRuntimeTests()
    case.setUp()
    try:
        local_page = fixture.page(fixture.view('close', 'Close'), index=1, fingerprint='a')
        navigation_page = fixture.page(fixture.view('area', 'Area'), index=2, fingerprint='b')
        local = case.candidate(local_page, 'c1', 'close dialog')
        navigation = replace(case.candidate(navigation_page, 'c2', 'navigate to Area'),
                             navigation_identity=('app/.Main', 'app:id/area', ('native',)))
        pool = CandidatePool(tuple(GuidanceFunction(c.candidate_id, c.target_cluster_id, c.function)
                                   for c in (local, navigation)), (local, navigation), ())
        case.utg.maestro_route_costs = lambda: {2: 1}
        case.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
        evidence = {'c1': GuidanceEvidence('untried'),
                    'c2': GuidanceEvidence('attempted', navigation_success_origins=0)}
        with patch('maestro.android_runtime.read_candidate_pool', return_value=pool), \
             patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch('maestro.android_runtime.stagnant_clusters', return_value=frozenset({local.target_cluster_id})):
            assert case.runtime.select(case.utg, current_state=local_page) == navigation
        summaries = {item['candidate_id']: item for item in case.backend.requests[0].payload['candidates']}
        assert summaries['c1']['in_stagnant_cluster'] is True
        assert summaries['c1']['dismiss_action'] is True
        assert summaries['c2']['unreached_navigation'] is True
        low_growth = next(row for row in case.trace() if row['event'] == 'low_growth')
        assert low_growth['stagnant_clusters'] == [local.target_cluster_id]
    finally:
        case.doCleanups()


def test_runtime_retry_marks_anchor_missing_cluster_promotes_unreached_nav_and_resets():
    case = fixture.AndroidArrivalRuntimeTests()
    case.setUp()
    try:
        tut_a = fixture.page(fixture.view('tut_ok', '确认'), index=1, fingerprint='s1')
        tut_b = fixture.page(fixture.view('tut_box', '提示容器'), index=2, fingerprint='s2')
        other_page = fixture.page(fixture.view('misc_btn', 'Misc'), index=3, fingerprint='s3')
        nav_page = fixture.page(fixture.view('nav_btn', 'Control'), index=4, fingerprint='s4')

        c1 = case.candidate(tut_a, 'c1', 'confirm tutorial', cluster='1')
        c2 = case.candidate(tut_b, 'c2', 'tap tutorial container', cluster='1')
        c3 = replace(case.candidate(other_page, 'c3', 'navigate to Misc', cluster='3'),
                     navigation_identity=('app/.Main', 'app:id/misc_btn', ('native',)))
        c4 = replace(case.candidate(nav_page, 'c4', 'navigate to Control', cluster='1'),
                     navigation_identity=('app/.Main', 'app:id/nav_btn', ('native',)))

        all_candidates = (c1, c2, c3, c4)
        pool = CandidatePool(tuple(GuidanceFunction(c.candidate_id, c.target_cluster_id, c.function)
                                   for c in all_candidates), all_candidates, ())
        case.utg.maestro_route_costs = lambda: {1: 1, 2: 1, 4: 2}
        evidence = {
            'c1': GuidanceEvidence('untried'),
            'c2': GuidanceEvidence('untried'),
            'c3': GuidanceEvidence('attempted', navigation_success_origins=0),
            'c4': GuidanceEvidence('attempted', navigation_success_origins=0),
        }
        with patch('maestro.android_runtime.read_candidate_pool', return_value=pool), \
             patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch('maestro.android_runtime.stagnant_clusters', return_value=frozenset({'9'})):
            case.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
            assert case.runtime.select(case.utg, current_state=other_page) == c1
            case.runtime.block_navigation('goal_anchor_missing')
            assert case.runtime.claim_guidance_retry() is True

            case.backend.responses['goal_selection'] = {'candidate_id': 'c3'}
            assert case.runtime.select(case.utg, current_state=other_page, retry=True) == c3

            retry_req = case.backend.requests[-1].payload
            retry_ids = [item['candidate_id'] for item in retry_req['candidates']]
            retry_map = {item['candidate_id']: item for item in retry_req['candidates']}
            assert retry_ids[0] == 'c3'
            assert retry_ids[-1] == 'c2'
            assert retry_map['c2']['anchor_missing_cluster'] is True
            assert retry_map['c3']['anchor_missing_cluster'] is False
            assert retry_map['c4']['anchor_missing_cluster'] is False
            for token in ('unreached_navigation', 'anchor_missing_cluster', 'dismiss_action'):
                assert token in retry_req['instruction']

            case.runtime.finish('UNKNOWN', 'end retry cycle', mark_attempted=False)
            case.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
            case.runtime.select(case.utg, current_state=other_page)
            fresh_map = {item['candidate_id']: item
                         for item in case.backend.requests[-1].payload['candidates']}
            assert fresh_map['c2']['anchor_missing_cluster'] is False
    finally:
        case.doCleanups()


def test_runtime_marks_anchor_missing_state_and_scroll_only_on_retry():
    from maestro.goal_selection import GoalCandidate
    from maestro.schemas import ActionKind, WidgetSnapshot

    case = fixture.AndroidArrivalRuntimeTests()
    case.setUp()
    try:
        tut_a = fixture.page(fixture.view('tut_ok', '确认'), index=1, fingerprint='s1')
        tut_same_state = fixture.page(fixture.view('tut_box', '提示容器'), index=1, fingerprint='s1b')
        timer_other_state = fixture.page(fixture.view('fab_timer', 'Timer'), index=2, fingerprint='s2')
        other_page = fixture.page(fixture.view('misc_btn', 'Misc'), index=9, fingerprint='s9')

        c1 = case.candidate(tut_a, 'c1', 'confirm tutorial', cluster='1')
        c1_other = case.candidate(tut_same_state, 'c1_other', 'tap tutorial container', cluster='1')
        c2 = case.candidate(timer_other_state, 'c2', 'open timer', cluster='1')
        scroller_widget = WidgetSnapshot(
            'wscroll', 'scroller', '', 'app:id/pager', scroll_axis='horizontal',
            supported_actions=(ActionKind.SWIPE_LEFT, ActionKind.SWIPE_RIGHT),
        )
        c3 = GoalCandidate(case.runtime.run_id, 'c3', '3', 'swipe through statistics pages',
                           'states/state_3.json', '20', (scroller_widget,), 'wscroll')

        all_candidates = (c1, c1_other, c2, c3)
        pool = CandidatePool(tuple(GuidanceFunction(c.candidate_id, c.target_cluster_id, c.function)
                                   for c in all_candidates), all_candidates, ())
        case.utg.maestro_route_costs = lambda: {1: 2, 2: 4, 3: 3}
        evidence = {
            'c1': GuidanceEvidence('untried'),
            'c1_other': GuidanceEvidence('untried'),
            'c2': GuidanceEvidence('untried'),
            'c3': GuidanceEvidence('unknown'),
        }
        with patch('maestro.android_runtime.read_candidate_pool', return_value=pool), \
             patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch('maestro.android_runtime.stagnant_clusters', return_value=frozenset()):
            case.backend.responses['goal_selection'] = {'candidate_id': 'c1'}
            assert case.runtime.select(case.utg, current_state=other_page) == c1
            case.runtime.block_navigation('goal_anchor_missing')
            assert case.runtime.claim_guidance_retry() is True

            case.backend.responses['goal_selection'] = {'candidate_id': 'c2'}
            assert case.runtime.select(case.utg, current_state=other_page, retry=True) == c2

            offered = case.backend.requests[-1].payload['candidates']
            ids = [item['candidate_id'] for item in offered]
            by_id = {item['candidate_id']: item for item in offered}
            assert ids.index('c2') < ids.index('c3')
            assert ids[-1] == 'c1_other'
            assert by_id['c1_other']['anchor_missing_state'] is True
            assert by_id['c2']['anchor_missing_state'] is False
            assert by_id['c2']['anchor_missing_cluster'] is True
            assert by_id['c2']['scroll_only'] is False
            assert by_id['c3']['scroll_only'] is True
    finally:
        case.doCleanups()


def test_runtime_reports_stale_and_low_visit_cluster_to_planner():
    from types import SimpleNamespace
    from maestro.android_bridge import GuidanceSource
    case = fixture.AndroidArrivalRuntimeTests()
    case.setUp()
    try:
        overlay = fixture.page(fixture.view('overlay', 'Welcome'), index=1, fingerprint='s1')
        later = [fixture.page(fixture.view('other', 'Other'), index=i, fingerprint=f's{i}') for i in (2, 3)]
        low = fixture.page(fixture.view('deep', 'Deep'), index=4, fingerprint='s4')
        high = fixture.page(fixture.view('shallow', 'Shallow'), index=5, fingerprint='s5')
        live = fixture.page(fixture.view('live', 'Live'), index=20, fingerprint='live')
        candidates = (case.candidate(overlay, 'stale', 'open tutorial', cluster='1'),
                      case.candidate(low, 'low', 'open deep', cluster='2'),
                      case.candidate(high, 'high', 'open shallow', cluster='3'))
        sources = tuple(GuidanceSource(c.candidate_id, page, None) for c, page in zip(candidates, (overlay, low, high)))
        case.utg.clusters = tuple(SimpleNamespace(get_id=lambda i=i: i, get_states=lambda states=states: states)
                                  for i, states in ((1, [overlay, *later]), (2, [low]),
                                                    (3, [high, *later, overlay])))
        case.utg.maestro_route_costs = lambda: {1: 1, 4: 1, 5: 1}
        pool = CandidatePool(tuple(GuidanceFunction(c.candidate_id, c.target_cluster_id, c.function)
                                   for c in candidates), candidates, sources)
        evidence = {c.candidate_id: GuidanceEvidence('untried') for c in candidates}
        case.backend.responses['goal_selection'] = {'candidate_id': 'low'}
        with patch('maestro.android_runtime.read_candidate_pool', return_value=pool), \
             patch('maestro.android_runtime.read_guidance_evidence', return_value=evidence), \
             patch('maestro.android_runtime.stagnant_clusters', return_value=frozenset()):
            assert case.runtime.select(case.utg, current_state=live) == candidates[1]
        payload = case.backend.requests[0].payload
        summaries = {item['candidate_id']: item for item in payload['candidates']}
        assert summaries['stale']['stale_ephemeral_anchor'] is True
        assert summaries['low']['low_visit_cluster'] is True
        assert summaries['high']['low_visit_cluster'] is False
        assert all(key in payload['instruction'] for key in ('stale_ephemeral_anchor', 'low_visit_cluster'))
    finally:
        case.doCleanups()
