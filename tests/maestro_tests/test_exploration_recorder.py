"""Contract tests for optional DroidBot exploration recording."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "LLMDroid-Droidbot"))
from droidbot.exploration_recorder import ExplorationRecorder
from droidbot.input_manager import InputManager


def button(name, label=None, **overrides):
    return {
        "class": "android.widget.Button", "package": "test.app",
        "resource_id": f"test.app:id/{name}", "text": label or name,
        "bounds": [[5, 10], [40, 50]], "visible": True,
        "enabled": True, "clickable": True, **overrides,
    }


class ExplorationRecorderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.recorder = ExplorationRecorder(self.root, "test.app")

    def state(self, state_id, controls, image="capture.png", color="blue",
              activity="test.app/.Main"):
        screenshot = self.root / image
        if color is not None:
            Image.new("RGB", (100, 200), color).save(screenshot)
        return SimpleNamespace(state_str=state_id, foreground_activity=activity,
                               screenshot_path=screenshot, views=controls,
                               width=100, height=200)

    def event(self, before, after, target=None, event_type="touch", dispatched=True):
        action = SimpleNamespace(event_type=event_type,
                                 get_views=lambda: [target] if target else [])
        return SimpleNamespace(from_state=before, to_state=after, event=action,
                               tag="2026-11-19_123456", dispatched=dispatched)

    def record(self, before, after, target=None, guided=False, **kwargs):
        self.recorder.record(self.event(before, after, target, **kwargs),
                             self.recorder.snapshot(before), guided=guided)
        return self.rows()[-1]

    def rows(self):
        timeline = self.root / "exploration" / "timeline.jsonl"
        return [json.loads(line) for line in timeline.read_text(encoding="utf-8").splitlines()]

    def test_first_seen_is_separate_from_first_action_and_revisits(self):
        first, second = button("first"), button("second")
        initial = self.state("a", [first, second])
        next_page = self.state("b", [first, second, button("third")])
        first_row = self.record(initial, next_page, first)
        second_row = self.record(next_page, next_page, first, guided=True)
        third_row = self.record(next_page, next_page, second)
        self.assertEqual(["a", "b"], first_row["new_pages"])
        self.assertEqual(["first", "second", "third"],
                         [w["label"] for w in first_row["new_controls"]])
        self.assertEqual("a", first_row["new_controls"][1]["page_id"])
        self.assertTrue(first_row["action"]["first_operated"])
        self.assertFalse(second_row["action"]["first_operated"])
        self.assertTrue(third_row["action"]["first_operated"])
        self.assertEqual(first_row["new_controls"][1]["id"], third_row["action"]["control_id"])
        self.assertEqual("maestro", second_row["phase"])
        self.assertEqual([], second_row["new_pages"])
        self.assertEqual([], third_row["new_controls"])
        self.assertEqual([1, 2, 3], [r["seq"] for r in self.rows()])

    def test_preserves_both_frames_even_if_droidbot_overwrites_the_path(self):
        before = self.state("a", [button("first")], color="red")
        captured_before = self.recorder.snapshot(before)
        after = self.state("a", [button("first")], color="blue")
        self.recorder.record(self.event(before, after, button("first")), captured_before)
        row = self.rows()[-1]
        for name, expected in (("before_view", (255, 0, 0)), ("after_view", (0, 0, 255))):
            with Image.open(self.root / row[name]["image"]) as image:
                self.assertEqual(expected, image.getpixel((0, 0)))
        self.record(after, after, button("first"))
        self.assertEqual(2, len(list((self.root / "exploration/screenshots").glob("*.png"))))

    def test_passive_password_foreign_hidden_controls_and_input_values_are_excluded(self):
        first = [
            button("submit"),
            button("password", "SECRET", is_password=True, editable=True),
            button("obscured", visible=False),
            button("disabled", enabled=False),
            button("other", package="other.app"),
            button("invalid", bounds=[[0, 0], [0, 0]]),
            button("text", clickable=False),
            button("field", "PRIVATE VALUE", editable=True),
        ]
        page = self.state("a", first, color=None)
        row = self.record(page, page, first[1], event_type="set_text")
        self.assertEqual(["submit", "field"], [w["label"] for w in row["new_controls"]])
        self.assertIsNone(row["before_view"]["image"])
        self.assertIsNone(row["action"]["bounds"])
        self.assertNotIn("SECRET", json.dumps(row))
        self.assertNotIn("PRIVATE VALUE", json.dumps(row))

    def test_opt_in_and_finished_status(self):
        with patch.dict("os.environ", {"LLMDROID_EXPLORATION_VIEW": "0"}):
            self.assertIsNone(ExplorationRecorder.from_env(self.root, "test.app"))
        status = self.root / "exploration" / "status.json"
        self.assertEqual("live", json.loads(status.read_text())["mode"])
        self.recorder.finish()
        self.assertEqual("finished", json.loads(status.read_text())["mode"])

    def test_stop_waits_to_finish_status_for_active_event(self):
        page = self.state("a", [button("one")])
        before = self.recorder.snapshot(page)
        self.assertTrue(self.recorder.begin_event())
        self.recorder.finish()
        status = self.root / "exploration" / "status.json"
        self.assertEqual("live", json.loads(status.read_text())["mode"])
        self.assertFalse(self.recorder.begin_event())
        self.recorder.record(self.event(page, page, button("one")), before)
        self.recorder.end_event()
        self.assertEqual("finished", json.loads(status.read_text())["mode"])
        self.assertEqual(1, len(self.rows()))

    def test_identical_label_context_and_sibling_occurrences_are_distinct(self):
        wrapper = button("card_actions", temp_id=10, clickable=False)
        left = button("save", temp_id=11, parent=10)
        right = button("save", temp_id=12, parent=10, bounds=[[50, 10], [90, 50]])
        first = self.state("a", [wrapper, left, right])
        second = self.state("b", [button("dialog_actions", temp_id=10, clickable=False), left])
        row = self.record(first, second, right)
        self.assertEqual(3, len(row["new_controls"]))
        self.assertEqual(3, len({control["id"] for control in row["new_controls"]}))
        self.assertEqual(row["action"]["control_id"], row["new_controls"][1]["id"])
        self.assertEqual([], self.record(first, first, right)["new_controls"])

    def test_foreign_pages_are_not_captured(self):
        foreign = self.state("other", [button("test")], activity="other.app/.Home")
        row = self.record(None, foreign)
        self.assertIsNone(row["after"])
        self.assertEqual({}, row["pages"])

    def test_stale_target_does_not_claim_first_operation_of_visible_control(self):
        page = self.state("a", [button("current")])
        row = self.record(page, page, button("old"))
        self.assertIsNone(row["action"]["control_id"])
        self.assertFalse(row["action"]["first_operated"])

    def test_camera_frame_is_recorded_before_oracle_reads_more_observations(self):
        manager = InputManager.__new__(InputManager)
        manager.device = SimpleNamespace(pause_sending_event=False)
        manager.app = Mock()
        manager.events = []
        manager.event_interval = 0
        manager.profiling_method = None
        runtime = Mock()
        runtime.owns_event.return_value = True
        manager.policy = SimpleNamespace(maestro_runtime=runtime)
        manager.exploration_recorder = Mock()
        event_log = Mock(dispatched=True)
        sequence = []
        event_log.stop.side_effect = lambda: sequence.append("observe")
        manager.exploration_recorder.record.side_effect = lambda *a, **kw: sequence.append("record")
        runtime.on_event_result.side_effect = lambda *args: sequence.append("oracle")
        with patch("droidbot.input_manager.EventLog", return_value=event_log):
            manager.add_event(Mock())
        self.assertEqual(["observe", "record", "oracle"], sequence)

    def test_recording_hooks_use_existing_eventlog_and_fail_independently(self):
        manager = InputManager.__new__(InputManager)
        manager.device = SimpleNamespace(pause_sending_event=False)
        manager.app = Mock()
        manager.events = []
        manager.event_interval = 0
        manager.profiling_method = None
        manager.policy = None
        manager.logger = Mock()
        manager.exploration_recorder = Mock()
        event_log = Mock(dispatched=True)
        manager.exploration_recorder.record.side_effect = OSError("disk unavailable")
        with patch("droidbot.input_manager.EventLog", return_value=event_log):
            manager.add_event(Mock())
        event_log.start.assert_called_once_with()
        event_log.stop.assert_called_once_with()
        manager.exploration_recorder.snapshot.assert_called_once_with(event_log.from_state)
        manager.exploration_recorder.record.assert_called_once_with(
            event_log, manager.exploration_recorder.snapshot.return_value, guided=False)
        manager.logger.warning.assert_called_once()
