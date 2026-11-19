"""Replay the relevant view branches and bounds from TimePlanner state 11."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from . import test_android_arrival_runtime as arrival_tests
from .test_android_bridge import Cluster, page, view
from maestro.android_bridge import candidates_from_utg, snapshot_from_device
from maestro.schemas import ActionKind


PACKAGE = 'com.albul.timeplanner'


def timeplanner_page(*, panel=True, package=PACKAGE, height=2280, visible=True):
    def node(name, index, parent, bounds, **attrs):
        return view(f'{package}:id/{name}', package=package, temp_id=index, parent=parent,
                    bounds=bounds, view_str=name, **attrs)

    rows = [
        node('action_bar_root', 5, -1, [[0, 66], [1080, 2280]]),
        node('toolbar', 9, 5, [[0, 66], [1080, 198]]),
        node('search_multi_auto_complete_close_btn', 12, 9, [[0, 66], [154, 198]],
             clickable=True),
        node('search_multi_auto_complete_input_field', 13, 9, [[154, 99], [915, 164]],
             editable=True, focused=True),
        node('apply_button', 15, 9, [[915, 66], [1080, 198]], clickable=True),
        node('drawer_layout', 21, 5, [[0, 198], [1080, 2280]]),
        node('bottom_bar', 35, 21, [[0, 2142], [1080, 2280]]),
        node('log_button', 36, 35, [[158, 2142], [415, 2280]], clickable=True),
        node('control_button', 40, 35, [[415, 2142], [580, 2280]],
             clickable=True, long_clickable=True, widget=object()),
        node('schedule_button', 44, 35, [[580, 2142], [745, 2280]], clickable=True),
    ]
    if panel:
        rows.extend([
            node('form_content_container', 57, 5, [[0, 198], [1080, 2280]], visible=visible),
            node('filter_scroll', 58, 57, [[0, 198], [1080, height]], visible=visible),
            node('one_time_button', 64, 58, [[42, 375], [337, 473]], checkable=True),
        ])
    result = page(*rows, activity=f'{package}/.view.activities.MainActivity',
                  fingerprint='ba3741d6086171babb980b15d688485b', index=11)
    result.width, result.height = 1080, 2280
    result.activity_short_name = 'MainActivity'
    return result


def widget(snapshot, name):
    return next(item for item in snapshot.widgets if item.resource_id.endswith(f':id/{name}'))


class TestAndroidInputOcclusion:
    def test_live_panel_disables_covered_controls_preserving_panel_and_toolbar_actions(self):
        snapshot = snapshot_from_device('run', 0, timeplanner_page())
        for name in ('log_button', 'control_button', 'schedule_button'):
            assert not widget(snapshot, name).allowed_actions, name
        for name in ('one_time_button', 'search_multi_auto_complete_close_btn', 'apply_button'):
            assert widget(snapshot, name).supports(ActionKind.CLICK), name
        assert widget(snapshot, 'search_multi_auto_complete_input_field').supports(ActionKind.TEXT)

    def test_closed_partial_or_foreign_panel_does_not_mask_the_bottom_bar(self):
        for state in (timeplanner_page(panel=False), timeplanner_page(visible=False),
                      timeplanner_page(height=1500), timeplanner_page(package='another.app')):
            snapshot = snapshot_from_device('run', 0, state)
            assert widget(snapshot, 'control_button').supports(ActionKind.CLICK)

    def test_historical_covered_function_still_binds_to_original_native_control(self):
        state = timeplanner_page()
        cluster = Cluster(5, {"navigate to 'Control'": state})
        (candidate,) = candidates_from_utg('run', SimpleNamespace(clusters=(cluster,)), PACKAGE)
        control = next(w for w in candidate.widgets if w.widget_id == candidate.target_widget_id)
        assert control.resource_id.endswith(':id/control_button')
        assert control.supports(ActionKind.CLICK)


class TestAndroidInputOcclusionRuntime:
    def setup_method(self):
        self.case = arrival_tests.AndroidArrivalRuntimeTests()
        self.case.setUp()
        self.runtime = self.case.runtime
        self.runtime.app.package_name = PACKAGE
        self.open = timeplanner_page()
        self.closed = timeplanner_page(panel=False)
        self.candidate = self.case.candidate(self.closed, 'c5-f2', "navigate to 'Control'", widget=8)
        self.case.select(self.candidate)

    def teardown_method(self):
        self.case.doCleanups()

    def test_arrival_blocks_before_agents_and_candidate_returns_after_panel_closes(self):
        assert self.runtime.arrival_problem(self.open) == 'goal_anchor_occluded'
        assert self.runtime.prepare(self.open) is None
        assert [r.role for r in self.case.backend.requests] == ['goal_selection']
        finished = next(row for row in self.case.trace() if row['event'] == 'goal_finished')
        assert (finished['status'], finished['reason']) == ('BLOCKED', 'goal_anchor_occluded')
        assert self.case.select(self.candidate, current=self.open) is None
        assert self.case.select(self.candidate, current=self.closed) == self.candidate
        self.case.cluster.update_tested_function.assert_not_called()

    def test_panel_appearing_between_prepare_and_send_is_blocked_even_with_same_page_hash(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))
        from droidbot.input_event import EventLog, TouchEvent

        control = widget(snapshot_from_device(self.runtime.run_id, 0, self.closed), 'control_button')
        self.case.backend.responses['oracle'] = {'kind': 'ui_change', 'widget_id': control.widget_id}
        device = Mock()
        device.get_current_state.return_value = self.open
        log = EventLog.__new__(EventLog)
        with patch('maestro.android_bridge._event_classes', return_value=(TouchEvent, None)):
            event = self.runtime.prepare(self.closed)
            assert event is not None
            log.device, log.event, log.start_profiling = device, event, Mock()
            log.start(before_send=self.runtime.preflight)
        self.runtime.on_event_result(event, log)
        device.send_event.assert_not_called()
        self.case.cluster.update_tested_function.assert_not_called()
        rows = self.case.trace()
        assert any(row['event'] == 'action_preflight_rejected' and row['reason'] == 'action_target_occluded'
                   for row in rows)
        assert next(row for row in rows if row['event'] == 'execution_record')['record']['execution_status'] == 'NOT_DISPATCHED'
        assert next(row for row in rows if row['event'] == 'goal_finished')['status'] == 'BLOCKED'
        assert self.runtime.pending is None
        assert self.runtime.uncertain_write is False
