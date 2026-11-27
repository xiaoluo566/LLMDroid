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
