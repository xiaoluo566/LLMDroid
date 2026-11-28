"""Match a bounded exploration click to the live destination of a verified goal."""

from dataclasses import dataclass
import re

from .android_bridge import _declared_actions, _native_events_by_view, _package_name
from .guidance_evidence import (FollowUpAction, _control_name, _destination_actions,
                                _family_action, _native_kind)
from .schemas import ActionKind


_COMMIT_CONTROL = re.compile(
    r'^(?:save|submit|confirm|apply|done|ok|delete|remove|button default positive)\b'
    r'|^(?:保存|提交|确认|确定|应用|完成|删除|移除)')


@dataclass(frozen=True)
class GuidanceFollowUp:
    parent_goal_id: str
    page_id: str
    action: FollowUpAction
    family_action: tuple
    step: int = 1


MAX_FOLLOW_UP_STEPS = 2


def live_click_identity(state, page, action):
    if (state is None or page.state_id != state.state_str or action.kind != ActionKind.CLICK
            or not action.resource_id.startswith(f'{_package_name(state)}:id/')):
        return None
    try:
        widget = page.find_widget(action.widget_id)
    except KeyError:
        return None
    if (widget.resource_id != action.resource_id or widget.input_occluded
            or widget.selected or widget.checked or not widget.supports(ActionKind.CLICK)):
        return None
    resource_name = action.resource_id.partition(':id/')[2]
    if any(_COMMIT_CONTROL.match(_control_name(value)) for value in (widget.text, resource_name, action.label)):
        return None
    views = [view for view in state.views if view.get('visible')
             and view.get('resource_id') == action.resource_id]
    if len(views) != 1:
        return None
    view, = views
    events = _native_events_by_view(state) or {}
    if (ActionKind.CLICK not in events.get(id(view), {})
            or ActionKind.CLICK not in _declared_actions(view)):
        return None
    _, current_actions = _destination_actions(state, set())
    current = current_actions.get(action.resource_id)
    if (current is None or current.widget_id != action.widget_id or current.kind != ActionKind.CLICK
            or _COMMIT_CONTROL.match(_control_name(current.label))):
        return None
    return _family_action(state, view, ActionKind.CLICK)


def previously_attempted(utg, identity):
    return any(_family_action(before, getattr(event, 'view', None), _native_kind(event)) == identity
               for before, event, _ in getattr(utg, 'transitions', ()))


def live_follow_up_actions(state, page, utg, attempted_follow_ups, *, exclude_resource_ids=(),
                           exclude_widget_ids=(), prefer_new_from_resource_ids=None):
    if state is None or page.state_id != state.state_str:
        return ()
    _, actions = _destination_actions(state, set())
    prior = frozenset(prefer_new_from_resource_ids or ())
    eligible = []
    for resource_id, action in sorted(actions.items(), key=lambda item: (item[0] in prior, item[0])):
        if (resource_id in exclude_resource_ids or action.widget_id in exclude_widget_ids
                or action.kind != ActionKind.CLICK):
            continue
        identity = live_click_identity(state, page, action)
        if identity is not None and identity not in attempted_follow_ups and not previously_attempted(utg, identity):
            eligible.append(action)
    return tuple(eligible)
