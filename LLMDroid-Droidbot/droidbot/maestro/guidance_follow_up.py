"""Match a bounded exploration click to the live destination of a verified goal."""

from dataclasses import dataclass
import re

from .android_bridge import _declared_actions, _native_events_by_view, _package_name
from .guidance_evidence import FollowUpAction, _control_name, _family_action, _native_kind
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
    if any(_COMMIT_CONTROL.match(_control_name(value)) for value in (widget.text, resource_name)):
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
    return _family_action(state, view, ActionKind.CLICK)


def previously_attempted(utg, identity):
    return any(_family_action(before, getattr(event, 'view', None), _native_kind(event)) == identity
               for before, event, _ in getattr(utg, 'transitions', ()))
