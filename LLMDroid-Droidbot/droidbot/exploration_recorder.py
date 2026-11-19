"""Write browser-viewable evidence from the normal DroidBot event observations."""

import hashlib
import json
import os
import threading
from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image


ENV_FLAG = "LLMDROID_EXPLORATION_VIEW"
CONTROL_FLAGS = (
    ("editable", "input"), ("checkable", "check"),
    ("clickable", "button"), ("long_clickable", "long_press"), ("scrollable", "scroll"),
)


@dataclass(frozen=True)
class Observation:
    page: dict
    controls: tuple


def _digest(value):
    return hashlib.sha256(value).hexdigest()


def _view_bounds(view, width, height):
    try:
        (left, top), (right, bottom) = view["bounds"]
    except (KeyError, TypeError, ValueError):
        return None
    if not all(type(value) is int for value in (left, top, right, bottom)):
        return None
    left, top = max(0, left), max(0, top)
    right = min(width, right) if width else right
    bottom = min(height, bottom) if height else bottom
    return [left, top, right, bottom] if left < right and top < bottom else None


def _short_text(value):
    return " ".join(value.split())[:200] if isinstance(value, str) else ""


def _control(view, page, package):
    if (not view.get("visible", True) or not view.get("enabled", True)
            or view.get("is_password") or view.get("password")
            or view.get("package") not in (None, "", package)):
        return None
    kind = next((kind for flag, kind in CONTROL_FLAGS if view.get(flag)), None)
    bounds = _view_bounds(view, page["width"], page["height"])
    if not kind or not bounds:
        return None
    resource = _short_text(view.get("resource_id"))
    class_name = _short_text(view.get("class"))
    description = _short_text(view.get("content_description"))
    label = ("" if kind == "input" else _short_text(view.get("text"))) or description
    # Common navigation controls persist across state hashes. Text distinguishes
    # repeated list items that share a resource; anonymous controls use position.
    identity = (page["activity"], resource, class_name, kind, label,
                bounds if not resource and not label else None)
    key = _digest(json.dumps(identity, ensure_ascii=False).encode("utf-8"))
    return {
        "_identity": key, "page_id": page["id"], "kind": kind, "bounds": bounds,
        "label": label or resource.rsplit("/", 1)[-1] or class_name.rsplit(".", 1)[-1] or kind,
    }


def _named_context(view, by_id):
    parent_id = view.get("parent")
    for _ in range(12):
        parent = by_id.get(parent_id)
        if parent is None:
            break
        resource = _short_text(parent.get("resource_id"))
        if resource and not resource.startswith("android:id/"):
            return resource
        parent_id = parent.get("parent")
    return ""


def _visible_controls(views, page, package):
    by_id = {v["temp_id"]: v for v in views if type(v.get("temp_id")) is int}
    occurrences = Counter()
    controls = []
    for view in views:
        control = _control(view, page, package)
        if control is None:
            continue
        key = (control["_identity"], _named_context(view, by_id))
        occurrence = occurrences[key]
        occurrences[key] += 1
        identifier = _digest(json.dumps([*key, occurrence]).encode("utf-8"))
        controls.append({**control, "id": identifier[:24]})
    return tuple(controls)


class ExplorationRecorder:
    @classmethod
    def from_env(cls, output_dir, package):
        if output_dir is None or os.environ.get(ENV_FLAG) != "1":
            return None
        return cls(output_dir, package)

    def __init__(self, output_dir, package):
        self.package = package
        self.root = Path(output_dir) / "exploration"
        self.root.mkdir()
        (self.root / "screenshots").mkdir()
        self._write_lock = threading.Lock()
        self._seen_pages = set()
        self._seen_controls = set()
        self._used_controls = set()
        self._seq = 0
        self._active_events = 0
        self._closing = False
        self._finished = False
        self._status("live")

    def _status(self, mode):
        temporary = self.root / "status.tmp"
        temporary.write_text(json.dumps({"mode": mode}), encoding="utf-8")
        temporary.replace(self.root / "status.json")

    def _preserve_image(self, state):
        path = getattr(state, "screenshot_path", None)
        if not path:
            return None, None
        try:
            data = Path(path).read_bytes()
            with Image.open(BytesIO(data)) as image:
                size = image.size
                suffix = {"JPEG": "jpg", "PNG": "png"}.get(image.format)
            if not suffix:
                return None, None
        except (OSError, ValueError):
            return None, None
        name = f"{_digest(data)}.{suffix}"
        destination = self.root / "screenshots" / name
        if not destination.is_file():
            temporary = destination.with_suffix(".tmp")
            temporary.write_bytes(data)
            temporary.replace(destination)
        return f"exploration/screenshots/{name}", size

    def snapshot(self, state):
        if state is None:
            return None
        activity = getattr(state, "foreground_activity", None) or ""
        state_id = getattr(state, "state_str", None)
        if not state_id or activity.partition("/")[0] != self.package:
            return None
        image, size = self._preserve_image(state)
        width, height = size or (getattr(state, "width", 0), getattr(state, "height", 0))
        page = {"id": state_id, "activity": activity, "width": width or 0,
                "height": height or 0, "image": image}
        controls = _visible_controls(getattr(state, "views", ()) or (), page, self.package)
        return Observation(page, controls)

    def _describe_action(self, event, before):
        kind = _short_text(getattr(event, "event_type", None)) or "unknown"
        view = next(iter(event.get_views() or ()), None)
        control = _control(view, before.page, self.package) if before and view else None
        if control:
            matches = [v for v in before.controls
                       if v["_identity"] == control["_identity"] and v["bounds"] == control["bounds"]]
            control = matches[0] if len(matches) == 1 else None
        control_id = control["id"] if control else None
        return {
            "kind": kind, "label": control["label"] if control else kind,
            "bounds": control["bounds"] if control else None,
            "control_id": control_id,
            "first_operated": control_id is not None and control_id not in self._used_controls,
        }

    def record(self, event_log, before, *, guided=False):
        if not event_log.dispatched:
            return
        with self._write_lock:
            if self._finished:
                return
            after = self.snapshot(event_log.to_state)
            observations = [("before", before), ("after", after)]
            pages, controls = {}, {}
            for side, observation in observations:
                if observation is None:
                    continue
                page = observation.page
                if page["image"] or page["id"] not in pages:
                    pages[page["id"]] = page
                for control in observation.controls:
                    if control["id"] not in self._seen_controls:
                        public = {key: value for key, value in control.items() if key != "_identity"}
                        controls.setdefault(control["id"], {**public, "observation": side})
            action = self._describe_action(event_log.event, before)
            row = {
                "seq": self._seq + 1, "tag": event_log.tag, "phase": "maestro" if guided else "explore",
                "before": before.page["id"] if before else None, "after": after.page["id"] if after else None,
                "before_view": before.page if before else None, "after_view": after.page if after else None,
                "action": action, "pages": pages, "new_pages": [p for p in pages if p not in self._seen_pages],
                "new_controls": list(controls.values()),
            }
            with (self.root / "timeline.jsonl").open("a", encoding="utf-8", newline="\n") as timeline:
                timeline.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
            self._seq = row["seq"]
            self._seen_pages.update(pages)
            self._seen_controls.update(controls)
            if action["control_id"]:
                self._used_controls.add(action["control_id"])

    def begin_event(self):
        with self._write_lock:
            if self._closing:
                return False
            self._active_events += 1
            return True

    def end_event(self):
        with self._write_lock:
            self._active_events -= 1
            self._finish_if_ready()

    def _finish_if_ready(self):
        if self._closing and not self._active_events and not self._finished:
            self._status("finished")
            self._finished = True

    def finish(self):
        with self._write_lock:
            self._closing = True
            self._finish_if_ready()
