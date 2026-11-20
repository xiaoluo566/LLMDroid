"""Test Activity capture and event timing without an Android connection."""
import logging
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot'))

from droidbot.device import Device
from droidbot.input_manager import InputManager


ACTIVITY_COMMAND = 'dumpsys activity activities'
ACTIVITY_DUMP = """RootTask
  Task{a1b2 #12 type=standard}
    * Hist #1: ActivityRecord{3d4 u0 com.example/.Details t12}
    * Hist #0: ActivityRecord{4f5 u0 com.example/.Main t12}
  Task id #5
    * Hist #0: ActivityRecord{5a6 u0 app.home/.Launcher t5}
"""


def capture_device():
    device = Device.__new__(Device)
    device.logger = Mock(spec=logging.Logger)
    device.adb = Mock()
    device.adb.shell.return_value = ACTIVITY_DUMP
    device.get_views = Mock(return_value=['live views'])
    device.get_service_names = Mock(return_value=['service'])
    device.take_screenshot = Mock(return_value='screen.png')
    return device


def test_state_reads_activity_once_and_captures_each_snapshot_fresh():
    device = capture_device()
    changed_dump = ACTIVITY_DUMP.replace('com.example/.Details', 'com.example/.Dialog')
    device.adb.shell.side_effect = [ACTIVITY_DUMP, changed_dump]
    with patch('droidbot.device.DeviceState', side_effect=lambda _, **data: SimpleNamespace(**data)):
        before = device.get_current_state()
        after = device.get_current_state()

    assert before.foreground_activity == 'com.example/.Details'
    assert before.activity_stack == ['com.example/.Details', 'com.example/.Main']
    assert after.foreground_activity == 'com.example/.Dialog'
    assert after.activity_stack[0] == after.foreground_activity
    assert device.adb.shell.call_args_list == [call(ACTIVITY_COMMAND)] * 2
    assert device.get_views.call_count == device.take_screenshot.call_count == 2
    assert device.get_last_known_state() is after


def test_standalone_activity_stack_shares_dump_and_preserves_empty_result():
    device = capture_device()
    device.adb.shell.side_effect = [ACTIVITY_DUMP, 'No Activity records']

    assert device.get_current_activity_stack() == ['com.example/.Details', 'com.example/.Main']
    assert device.get_current_activity_stack() is None
    assert device.adb.shell.call_args_list == [call(ACTIVITY_COMMAND)] * 2


def test_standalone_activity_queries_preserve_native_output():
    device = capture_device()

    assert device.get_top_activity_name() == 'com.example/.Details'
    assert device.get_task_activities() == {
        '12': ['com.example/.Details', 'com.example/.Main'],
        '5': ['app.home/.Launcher'],
    }


def test_unmatched_task_stack_keeps_the_top_activity():
    device = capture_device()
    device.adb.shell.return_value = 'prefix * Hist #0: ActivityRecord{3d4 u0 com.example/.Details t12}'

    assert device.get_current_activity_stack() == ['com.example/.Details']
    device.logger.warning.assert_called_once_with('Unable to get current activity stack.')


def test_device_logs_opt_in_capture_phases(monkeypatch):
    monkeypatch.setenv('DROIDBOT_TIMING', '1')
    device = capture_device()
    with patch('droidbot.device.DeviceState'), patch(
        'droidbot.phase_timing.perf_counter', side_effect=range(10),
    ):
        device.get_current_state()

    details = str(device.logger.info.call_args)
    for phase in ('views', 'activity_dump', 'services', 'screenshot', 'construct_state'):
        assert f'{phase}=1000.000ms' in details
    assert 'DroidBotTiming' in details


def test_native_dispatch_logs_phases_without_changing_order(monkeypatch):
    monkeypatch.setenv('DROIDBOT_TIMING', '1')
    event = Mock()
    manager = InputManager.__new__(InputManager)
    manager.events = []
    manager.logger = Mock(spec=logging.Logger)
    manager.device = SimpleNamespace(pause_sending_event=False)
    manager.app = Mock()
    manager.event_interval = 3
    manager.profiling_method = None
    runtime = Mock()
    runtime.owns_event.return_value = True
    manager.policy = SimpleNamespace(maestro_runtime=runtime)
    log = Mock(dispatched=True)
    recorder = manager.exploration_recorder = Mock()
    order = []
    log.start.side_effect = lambda **_: order.append('dispatch')
    log.stop.side_effect = lambda: order.append('save')
    recorder.record.side_effect = lambda *_, **__: order.append('record')
    runtime.on_event_result.side_effect = lambda *_: order.append('callback')

    with patch('droidbot.input_manager.EventLog', return_value=log), patch('droidbot.input_manager.time.sleep') as sleep:
        manager.add_event(event)

    assert order == ['dispatch', 'save', 'record', 'callback']
    sleep.assert_called_once_with(3)
    log.start.assert_called_once_with(before_send=runtime.preflight)
    details = str(manager.logger.info.call_args)
    for phase in ('dispatch', 'wait', 'collect_result', 'record_before', 'record_after', 'callback'):
        assert f'{phase}=' in details
    assert 'DroidBotTiming' in details


def test_capture_timing_is_silent_by_default(monkeypatch):
    monkeypatch.delenv('DROIDBOT_TIMING', raising=False)
    device = capture_device()
    with patch('droidbot.device.DeviceState'):
        device.get_current_state()
    device.logger.info.assert_not_called()
