"""Match a bounded exploration click to the live destination of a verified goal."""

from dataclasses import dataclass
import re

from .android_bridge import _declared_actions, _native_events_by_view, _package_name
from .guidance_evidence import (FollowUpAction, _control_name, _destination_actions,
                                _family_action, _labeled_family_action, _native_kind,
                                _resolved_view_label, _unique_family_action)
from .schemas import ActionKind


_COMMIT_CONTROL = re.compile(
    r'^(?:save|submit|confirm|apply|done|ok|delete|remove|clear|reset|restore|button default positive)\b'
    r'|^(?:保存|提交|确认|确定|应用|完成|删除|移除|清除|清空|重置|恢复)')


@dataclass(frozen=True)
class GuidanceFollowUp:
    parent_goal_id: str
    page_id: str
    action: FollowUpAction
    family_action: tuple
    step: int = 1


MAX_FOLLOW_UP_STEPS = 3


def is_commit_control(widget, label=''):
    """Return True when a clickable control looks like a state-mutating commit action."""
    resource_name = (widget.resource_id or '').partition(':id/')[2]
    return any(_COMMIT_CONTROL.match(_control_name(value))
               for value in (widget.text, resource_name, label) if value)


def live_click_identity(state, page, action, *, current_actions=None, native_views=None):
    if state is None or page.state_id != state.state_str or action.kind != ActionKind.CLICK:
        return None
    package = _package_name(state)
    if action.resource_id and not action.resource_id.startswith(f'{package}:id/'):
        return None
    try:
        widget = page.find_widget(action.widget_id)
    except KeyError:
        return None
    if (widget.resource_id != (action.resource_id or None) or widget.input_occluded
            or (widget.selected and not widget.checkable) or not widget.supports(ActionKind.CLICK)):
        return None
    if is_commit_control(widget, action.label):
        return None
    views_by_id = {view['temp_id']: view for view in state.views if type(view.get('temp_id')) is int}
    live = _unique_family_action(state, page, views_by_id) if native_views is None else native_views
    view = live.get(widget.widget_id)
    if view is None:
        return None
    resource_counts = sum(1 for row in state.views
                          if row.get('visible') and action.resource_id and row.get('resource_id') == action.resource_id)
    if action.resource_id and resource_counts == 1:
        identity = _family_action(state, view, ActionKind.CLICK)
    else:
        identity = _labeled_family_action(state, widget, view, ActionKind.CLICK, views_by_id)
    if identity is None:
        return None
    if current_actions is None:
        _, actions = _destination_actions(state, set())
        current = next((item for item in actions.values() if item.widget_id == action.widget_id), None)
    else:
        current = current_actions.get(action.widget_id)
    if (current is None or current.widget_id != action.widget_id or current.kind != ActionKind.CLICK
            or _COMMIT_CONTROL.match(_control_name(current.label))):
        return None
    return identity


def previously_attempted(utg, identity):
    if identity is None:
        return False
    labeled = len(identity) == 7 and identity[0] == 'labeled'
    for before, event, _ in getattr(utg, 'transitions', ()):
        view = getattr(event, 'view', None)
        kind = _native_kind(event)
        if not labeled:
            if _family_action(before, view, kind) == identity:
                return True
            continue
        if before is None or not isinstance(view, dict) or kind != identity[5]:
            continue
        family = getattr(before, 'structure_str', None)
        if (before.foreground_activity, family, view.get('resource_id') or '',
                view.get('class')) != identity[1:5]:
            continue
        views_by_id = {row['temp_id']: row for row in getattr(before, 'views', ()) or ()
                       if type(row.get('temp_id')) is int}
        label = _resolved_view_label(view, views_by_id)
        if label and ' '.join(label.split()).casefold() == identity[6]:
            return True
    return False


def live_follow_up_actions(state, page, utg, attempted_follow_ups, *, exclude_resource_ids=(),
                           exclude_widget_ids=(), prefer_new_from_resource_ids=None,
                           prefer_new_from_widget_ids=None):
    if state is None or page.state_id != state.state_str:
        return ()
    _, actions = _destination_actions(state, set())
    prior_resources = frozenset(prefer_new_from_resource_ids or ())
    prior_widgets = frozenset(prefer_new_from_widget_ids or ())
    eligible = []
    for _, action in sorted(actions.items(), key=lambda item: (
            (bool(item[1].resource_id) and item[1].resource_id in prior_resources)
            or item[1].widget_id in prior_widgets,
            not bool(item[1].resource_id),
            item[1].resource_id or '',
            item[1].label.casefold(),
            item[1].widget_id)):
        if ((action.resource_id and action.resource_id in exclude_resource_ids)
                or action.widget_id in exclude_widget_ids
                or action.kind != ActionKind.CLICK):
            continue
        identity = live_click_identity(state, page, action)
        if identity is not None and identity not in attempted_follow_ups and not previously_attempted(utg, identity):
            eligible.append(action)
    return tuple(eligible)
