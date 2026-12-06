"""Adapt observed DroidBot pages and actions without sending device events."""

import hashlib
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import chain, islice

from .goal_selection import GoalCandidate, is_navigation_function
from .guidance_pool import cluster_function_names, guidance_overview, maestro_cluster_order
from .schemas import ActionKind, GoalStatus, PageSnapshot, WidgetSnapshot


_SWIPE_DIRECTIONS = {
    ActionKind.SWIPE_UP: "up", ActionKind.SWIPE_DOWN: "down",
    ActionKind.SWIPE_LEFT: "left", ActionKind.SWIPE_RIGHT: "right",
}
_HORIZONTAL_SWIPES = {ActionKind.SWIPE_LEFT, ActionKind.SWIPE_RIGHT}
_NATIVE_ACTIONS = {
    "CLICK": ActionKind.CLICK, "LONG_CLICK": ActionKind.LONG_PRESS, "INPUT": ActionKind.TEXT,
    "SCROLL_BOTTOM_UP": ActionKind.SWIPE_UP, "SCROLL_TOP_DOWN": ActionKind.SWIPE_DOWN,
    "SCROLL_RIGHT_LEFT": ActionKind.SWIPE_LEFT, "SCROLL_LEFT_RIGHT": ActionKind.SWIPE_RIGHT,
}
_TIMEPLANNER = "com.albul.timeplanner"


class OccludedActionError(ValueError):
    """The target is still in the accessibility tree behind the known input layer."""


def _package_name(state):
    return (state.foreground_activity or "").partition("/")[0]


def _text(view, key):
    value = view.get(key)
    return value if isinstance(value, str) else ""


def _viewport_dimensions(state):
    screenshot = getattr(state, 'screenshot_path', None)
    if isinstance(screenshot, str) and screenshot:
        from PIL import Image
        with Image.open(screenshot) as image:
            return image.size
    return getattr(state, 'width', None), getattr(state, 'height', None)


def _observed_bounds(view, dimensions):
    try:
        (left, top), (right, bottom) = view["bounds"]
    except (KeyError, TypeError, ValueError):
        return None
    if not (all(type(coordinate) is int for coordinate in (left, top, right, bottom))
            and 0 <= left < right and 0 <= top < bottom):
        return None
    center = ((left + right) // 2, (top + bottom) // 2)
    if any(dimension is not None and coordinate >= dimension
           for coordinate, dimension in zip(center, dimensions)):
        return None
    return left, top, right, bottom


def _widget_kind(view):
    if view.get("editable"):
        return "input"
    if view.get("clickable") or view.get("checkable"):
        return "button"
    if view.get("scrollable"):
        return "scroller"
    return "label"


def _native_events_by_view(state):
    collect = getattr(state, "get_possible_input", None)
    events = collect() if callable(collect) else None
    if not isinstance(events, (list, tuple)):
        return None
    by_view = defaultdict(dict)
    for event in events:
        kind = _NATIVE_ACTIONS.get(event.get_action_type().name)
        if kind is not None and event.view is not None:
            by_view[id(event.view)].setdefault(kind, event)
    return by_view


def _declared_actions(view):
    # Adapter fixtures without a native event inventory expose accessibility flags.
    actions = set()
    if view.get("clickable") or view.get("checkable"):
        actions.add(ActionKind.CLICK)
    if view.get("long_clickable"):
        actions.add(ActionKind.LONG_PRESS)
    if view.get("editable"):
        actions.add(ActionKind.TEXT)
    if view.get("scrollable"):
        actions.update(_SWIPE_DIRECTIONS)
    return actions


def _swipe_fits(kind, event, bounds, dimensions):
    axis = 0 if kind in _HORIZONTAL_SWIPES else 1
    limit = dimensions[axis]
    if limit is None or bounds[axis + 2] <= limit:
        return True
    if event is None:
        return False
    return all(0 <= point[axis] < limit for point in event.get_drag_points())


def _allowed_actions(view, native_events, bounds, dimensions):
    events = {} if native_events is None else native_events.get(id(view), {})
    actions = _declared_actions(view) if native_events is None else set(events)
    if ActionKind.TEXT in actions:
        actions.add(ActionKind.ENTER)
    actions = {kind for kind in actions if kind not in _SWIPE_DIRECTIONS
               or _swipe_fits(kind, events.get(kind), bounds, dimensions)}
    return tuple(sorted(actions, key=lambda item: item.value))


def _scroll_axis(view):
    get_scroll_type = getattr(view.get("widget"), "get_scroll_type", None)
    if not view.get("scrollable") or not callable(get_scroll_type):
        return None
    return {"Horizontal": "horizontal", "Vertical": "vertical", "ALL": "both"}.get(
        get_scroll_type().name)


def _ancestor_ids(view, views_by_id):
    ancestors = set()
    parent = view.get("parent")
    while type(parent) is int and parent in views_by_id and parent not in ancestors:
        ancestors.add(parent)
        parent = views_by_id[parent].get("parent")
    return ancestors


def _timeplanner_occluded_views(views, dimensions):
    # These sibling branches are observed in TimePlanner, not inferred from overlap alone.
    def unique_visible(name):
        found = [view for view in views if view.get("visible") is True
                 and view.get("resource_id") == f"{_TIMEPLANNER}:id/{name}"]
        return found[0] if len(found) == 1 else None

    drawer = unique_visible("drawer_layout")
    form = unique_visible("form_content_container")
    panel = unique_visible("filter_scroll")
    if not (drawer and form and panel):
        return set()
    views_by_id = {view["temp_id"]: view for view in views if type(view.get("temp_id")) is int}
    root = form.get("parent")
    if drawer.get("parent") != root or type(root) is not int or root not in views_by_id:
        return set()
    region = _observed_bounds(panel, dimensions)
    if region is None or form.get("temp_id") not in _ancestor_ids(panel, views_by_id):
        return set()
    covered = set()
    left, top, right, bottom = region
    for view in views:
        if drawer.get("temp_id") not in _ancestor_ids(view, views_by_id):
            continue
        bounds = _observed_bounds(view, dimensions)
        if bounds is not None:
            x, y = (bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2
            if left <= x < right and top <= y < bottom:
                covered.add(id(view))
    return covered


def _descendant_views(view, views_by_id):
    children = view.get("children")
    if not isinstance(children, (list, tuple)):
        return
    pending = list(children)
    seen = {view.get("temp_id")}
    while pending:
        child_id = pending.pop()
        if type(child_id) is not int or child_id in seen or child_id not in views_by_id:
            continue
        seen.add(child_id)
        child = views_by_id[child_id]
        yield child
        children = child.get("children")
        if isinstance(children, (list, tuple)):
            pending.extend(children)


def _covered_sibling_subtree(view, views_by_id, dimensions, region):
    descendants = _descendant_views(view, views_by_id)
    first = next(descendants, None)
    if first is None:
        return
    left, top, right, bottom = region
    for node in chain((view, first), descendants):
        bounds = _observed_bounds(node, dimensions)
        if bounds is None:
            continue
        x = (bounds[0] + bounds[2]) // 2
        y = (bounds[1] + bounds[3]) // 2
        if left <= x < right and top <= y < bottom:
            yield id(node)


def _generic_sibling_occluded_views(views, dimensions):
    """Detect large clickable layers covering earlier sibling branches."""
    views_by_id = {view["temp_id"]: view for view in views if type(view.get("temp_id")) is int}
    order = {view["temp_id"]: index for index, view in enumerate(views)
             if type(view.get("temp_id")) is int}
    siblings_by_parent = defaultdict(list)
    for view in views:
        parent = view.get("parent")
        if (view.get("visible") is True and type(parent) is int and parent in views_by_id
                and type(view.get("temp_id")) is int):
            siblings_by_parent[parent].append(view)

    width, height = dimensions
    min_width = width / 2 if type(width) is int else 400
    min_height = height / 2 if type(height) is int else 800
    covered = set()
    for siblings in siblings_by_parent.values():
        for overlay in siblings:
            if (overlay.get("enabled") is not True or overlay.get("clickable") is not True
                    or not overlay.get("children")):
                continue
            region = _observed_bounds(overlay, dimensions)
            if region is None:
                continue
            left, top, right, bottom = region
            if right - left < min_width or bottom - top < min_height:
                continue
            if not any(child.get("visible") is True for child in _descendant_views(overlay, views_by_id)):
                continue
            for underneath in siblings:
                if order[underneath["temp_id"]] >= order[overlay["temp_id"]]:
                    break
                covered.update(_covered_sibling_subtree(underneath, views_by_id, dimensions, region))
    return covered


def _descendant_label(view, views_by_id, *, max_parts=3, max_chars=120):
    """Collect visible static text inside a labelless clickable container without crossing inner controls."""
    children = view.get("children")
    if not isinstance(children, (list, tuple)) or not children or not views_by_id:
        return ""
    parts = []
    visited = set()
    stack = [child_id for child_id in reversed(children) if type(child_id) is int]
    while stack and len(parts) < max_parts:
        node_id = stack.pop()
        if node_id in visited or node_id not in views_by_id:
            continue
        visited.add(node_id)
        child = views_by_id[node_id]
        if not child.get("visible"):
            continue
        if child.get("clickable") or child.get("checkable") or child.get("editable"):
            continue
        text = (_text(child, "text") or _text(child, "content_description")).strip()
        if text:
            parts.append(text)
        grand = child.get("children")
        if isinstance(grand, (list, tuple)) and grand:
            for child_id in reversed(grand):
                if type(child_id) is int and child_id not in visited:
                    stack.append(child_id)
    if not parts:
        return ""
    return " ".join(" ".join(parts).split())[:max_chars]


def _ancestor_context(view, views_by_id, max_chars=120):
    """Extract nearest enclosing row/section context to disambiguate colliding repeated controls."""
    if not views_by_id:
        return ()
    ancestors = []
    parent_id = view.get("parent")
    seen = set()
    while type(parent_id) is int and parent_id in views_by_id and parent_id not in seen:
        seen.add(parent_id)
        parent = views_by_id[parent_id]
        ancestors.append(parent)
        parent_id = parent.get("parent")
    context = []
    for ancestor in ancestors:
        desc = _text(ancestor, "content_description").strip()
        res = _text(ancestor, "resource_id").strip()
        label = _descendant_label(ancestor, views_by_id, max_parts=2, max_chars=max_chars)
        if desc or res or label:
            context.append((res, desc[:max_chars], label))
            if len(context) >= 2:
                break
    return tuple(context)


def _visible_rows(state, *, live=False):
    package = _package_name(state)
    dimensions = _viewport_dimensions(state)
    native_events = _native_events_by_view(state)
    occluded = (_timeplanner_occluded_views(state.views, dimensions)
                if live and package == _TIMEPLANNER else set())
    if live:
        occluded |= _generic_sibling_occluded_views(state.views, dimensions)
    views_by_id = {view["temp_id"]: view for view in state.views if type(view.get("temp_id")) is int}
    for view in state.views:
        if not view.get("visible") or view.get("password") or view.get("is_password"):
            continue
        if view.get("package") and view["package"] != package:
            continue
        resource = _text(view, "resource_id")
        if resource in {"android:id/navigationBarBackground", "android:id/statusBarBackground"}:
            continue
        if ":id/" in resource and resource.partition(":id/")[0] not in {package, "android"}:
            continue
        label = _text(view, "text")
        if not view.get("editable"):
            label = label or _text(view, "content_description")
            if not label and (view.get("clickable") or view.get("checkable") or view.get("long_clickable")):
                label = _descendant_label(view, views_by_id)
        bounds = _observed_bounds(view, dimensions)
        safe = view.get("enabled") and bounds is not None
        kind = _widget_kind(view) if safe else "label"
        actions = _allowed_actions(view, native_events, bounds, dimensions) if safe else ()
        if kind == "label" and not actions and not label and not resource:
            continue
        # Input identities survive text edits. Other controls include their label
        # to distinguish separate rows that reuse the same resource ID.
        identity_label = label
        if view.get("editable"):
            identity_label = "" if resource else _text(view, "content_description")
        identity = [state.foreground_activity, resource, _text(view, "class"), identity_label]
        encoded = json.dumps(identity, ensure_ascii=False).encode("utf-8")
        identifier = "w" + hashlib.sha256(encoded).hexdigest()[:16]
        yield identifier, kind, resource, label, actions, bounds, view, id(view) in occluded, views_by_id


def _widget_bindings(state, *, live=False):
    rows = tuple(_visible_rows(state, live=live))
    counts = Counter(row[0] for row in rows)
    disambiguated = {}
    views_by_id = rows[0][8] if rows else {}
    for index, row in enumerate(rows):
        identifier, kind, resource, label, actions, bounds, view, occluded, _ = row
        if counts[identifier] > 1 and actions:
            context = _ancestor_context(view, views_by_id)
            if context:
                ctx_payload = json.dumps([identifier, context], ensure_ascii=False).encode("utf-8")
                disambiguated[index] = "w" + hashlib.sha256(ctx_payload).hexdigest()[:16]
    disamb_counts = Counter(disambiguated.values())
    occurrences = Counter()
    for index, (identifier, kind, resource, label, actions, bounds, view, occluded, _) in enumerate(rows):
        if counts[identifier] > 1:
            candidate_id = disambiguated.get(index)
            if candidate_id is not None and disamb_counts[candidate_id] == 1 and counts.get(candidate_id, 0) == 0:
                identifier = candidate_id
            else:
                # Identical repeated controls have no safe target identity across captures.
                occurrences[identifier] += 1
                identifier = f"{identifier}-{occurrences[identifier]}"
                kind = "label"
                actions = ()
        yield WidgetSnapshot(identifier, kind, label, resource or None,
                             selected=view.get('selected') is True,
                             checked=view.get('checked') is True,
                             checkable=view.get('checkable') is True,
                             focused=view.get('focused') is True,
                             supported_actions=actions, bounds=bounds,
                             scroll_axis=_scroll_axis(view), input_occluded=occluded), view


def snapshot_from_device(run_id, version, device_state):
    """Keep the raw page fingerprint even when the observation has no UTG ID."""
    widgets = tuple(widget for widget, _ in _widget_bindings(device_state, live=True))
    return PageSnapshot(run_id, version, device_state.state_str, widgets)


@dataclass(frozen=True)
class GuidanceFunction:
    candidate_id: str
    cluster_id: str
    function: str
    reason: str = ""


@dataclass(frozen=True)
class GuidanceSource:
    candidate_id: str
    state: object
    widget: object


@dataclass(frozen=True)
class CandidatePool:
    functions: tuple[GuidanceFunction, ...]
    candidates: tuple[GoalCandidate, ...]
    sources: tuple[GuidanceSource, ...] = ()

    @property
    def rejected(self):
        return tuple(item for item in self.functions if item.reason)


def _bind_candidate(run_id, cluster, item, package_name, observations):
    state = cluster.get_target_state(item.function)
    if state is None or state.get_id() < 0:
        return None, "missing_target_state", None
    if _package_name(state) != package_name:
        return None, "foreign_target_state", None
    original = cluster.get_function_target_widget(item.function)
    if original is None:
        return None, "unbound_target", None
    key = id(state)
    if key not in observations:
        try:
            observations[key] = tuple(_widget_bindings(state))
        except OSError:
            observations[key] = None
    bindings = observations[key]
    if bindings is None:
        return None, "observation_unavailable", None
    matches = [widget for widget, view in bindings
               if view.get("widget") is original and widget.allowed_actions]
    if len(matches) != 1:
        return None, "unbound_target", None
    state_id = state.get_id()
    return GoalCandidate(
        run_id, item.candidate_id, str(state_id), item.function,
        f"states/state_{state_id}.json", item.cluster_id,
        tuple(widget for widget, _ in bindings), matches[0].widget_id,
    ), "", GuidanceSource(item.candidate_id, state, original)


def _chrome_anchor_key(candidate, source):
    widget = next((item for item in candidate.widgets if item.widget_id == candidate.target_widget_id), None)
    if widget is None or not widget.resource_id:
        return None
    activity = getattr(getattr(source, 'state', None), 'foreground_activity', '') or ''
    return activity, widget.resource_id, widget.widget_type


def _bind_cluster_functions(run_id, ordered_clusters, package_name, observations, *, ignore_importance=False):
    records = []
    for cluster in ordered_clusters:
        cluster_id = str(cluster.get_id())
        for number, name in enumerate(cluster_function_names(cluster, ignore_importance=ignore_importance), start=1):
            item = GuidanceFunction(f"c{cluster_id}-f{number}", cluster_id, name)
            candidate, reason, source = _bind_candidate(run_id, cluster, item, package_name, observations)
            records.append((GuidanceFunction(item.candidate_id, cluster_id, name, reason), candidate, source))
    return records


def read_candidate_pool(run_id, utg, package_name, clusters=None, *,
                        include_all_clusters=False, per_cluster_limit=10):
    """Keep baseline entries and report which ones can bind to a safe native action."""
    if not include_all_clusters:
        ranked = tuple(islice(utg.clusters if clusters is None else clusters, 10))
        overview = guidance_overview(ranked)
        by_key = {f"State{cluster.get_id()}": cluster for cluster in ranked}
        functions, candidates, sources, observations = [], [], [], {}
        # Match the original Guidance dictionary, where repeated ranked clusters
        # contribute one entry and keep the position of their first occurrence.
        for key, entry in overview.items():
            cluster = by_key[key]
            cluster_id = str(cluster.get_id())
            names = entry.get("FunctionList", ())
            for number, name in enumerate(names, start=1):
                item = GuidanceFunction(f"c{cluster_id}-f{number}", cluster_id, name)
                candidate, reason, source = _bind_candidate(run_id, cluster, item, package_name, observations)
                functions.append(GuidanceFunction(item.candidate_id, cluster_id, name, reason))
                if candidate is not None:
                    candidates.append(candidate)
                    sources.append(source)
        return CandidatePool(tuple(functions), tuple(candidates), tuple(sources))

    ordered = maestro_cluster_order(getattr(utg, "clusters", ()), clusters)
    observations = {}
    records = _bind_cluster_functions(run_id, ordered, package_name, observations, ignore_importance=True)
    anchor_clusters, nav_clusters = defaultdict(set), defaultdict(set)
    for _, candidate, source in records:
        if candidate is None:
            continue
        key = _chrome_anchor_key(candidate, source)
        if key is None:
            continue
        anchor_clusters[key].add(candidate.target_cluster_id)
        if is_navigation_function(candidate.function):
            nav_clusters[key].add(candidate.target_cluster_id)
    global_chrome = {key for key, seen in anchor_clusters.items()
                     if len(seen) >= 3 or len(nav_clusters.get(key, ())) >= 2}

    functions, candidates, sources = [], [], []
    per_cluster_business = defaultdict(int)
    for fn, candidate, source in records:
        if candidate is None:
            functions.append(fn)
            continue
        key = _chrome_anchor_key(candidate, source)
        if key is None or key not in global_chrome:
            if per_cluster_business[candidate.target_cluster_id] >= per_cluster_limit:
                continue
            per_cluster_business[candidate.target_cluster_id] += 1
        functions.append(fn)
        candidates.append(candidate)
        sources.append(source)
    return CandidatePool(tuple(functions), tuple(candidates), tuple(sources))


def candidates_from_utg(run_id, utg, package_name, clusters=None):
    return read_candidate_pool(run_id, utg, package_name, clusters).candidates


def _event_classes():
    from ..input_event import SetTextEvent, TouchEvent
    return TouchEvent, SetTextEvent


def _key_event_class():
    from ..input_event import KeyEvent
    return KeyEvent


def _gesture_event(kind, view):
    from ..input_event import LongTouchEvent, ScrollEvent
    if kind == ActionKind.LONG_PRESS:
        return LongTouchEvent(view=view)
    return ScrollEvent(view=view, direction=_SWIPE_DIRECTIONS[kind])


def bind_event(action, state, snapshot, goal_state):
    """Convert the pending action using a fresh observation of the same page."""
    if (goal_state.status != GoalStatus.ACTIVE
            or snapshot.run_id != goal_state.run_id
            or snapshot.state_version != goal_state.state_version
            or action.source_state_version != snapshot.state_version
            or goal_state.pending_action_id != action.action_id
            or goal_state.last_action != action):
        raise ValueError("设备动作与当前任务或页面观察不匹配")

    if action.kind == ActionKind.BACK:
        if state.state_str != snapshot.state_id:
            raise ValueError("设备动作与当前任务或页面观察不匹配")
        return _key_event_class()(name="BACK")

    fresh = {widget.widget_id: (widget, view) for widget, view in _widget_bindings(state, live=True)}
    current = fresh.get(action.widget_id)
    if current is not None and current[0].input_occluded:
        raise OccludedActionError("当前前景面板遮挡待操作控件")
    if state.state_str != snapshot.state_id:
        raise ValueError("设备动作与当前任务或页面观察不匹配")
    try:
        planned_widget = snapshot.find_widget(action.widget_id)
        observed_widget, view = fresh[action.widget_id]
    except KeyError as exc:
        raise ValueError("待操作控件已不在当前页面") from exc
    if planned_widget != observed_widget:
        raise ValueError("待操作控件在发送前发生变化")
    if not observed_widget.supports(action.kind):
        raise ValueError("当前控件不支持待执行动作")

    if action.kind == ActionKind.CLICK:
        touch_event, _ = _event_classes()
        return touch_event(view=view)
    if action.kind == ActionKind.ENTER:
        if not view.get("focused"):
            raise ValueError("Enter 目标输入框尚未获得焦点")
        return _key_event_class()(name="ENTER")
    if action.kind == ActionKind.TEXT:
        value = action.value if action.value_ref is None else goal_state.get_variable(action.value_ref)
        if not isinstance(value, str) or any(ord(char) < 32 for char in value):
            raise ValueError("输入数据没有确认或包含控制字符")
        _, set_text_event = _event_classes()
        return set_text_event(view=view, text=value)
    return _gesture_event(action.kind, view)
