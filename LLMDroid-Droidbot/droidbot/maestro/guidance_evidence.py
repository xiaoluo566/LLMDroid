"""Read exploration evidence without changing the UTG or autonomous policy."""
from dataclasses import dataclass, replace
from collections import Counter
import itertools
import re
import unicodedata

import networkx as nx

from .android_arrival import anchor_problem, candidate_origin
from .android_bridge import (
    _NATIVE_ACTIONS, _ancestor_ids, _declared_actions, _descendant_label, _native_events_by_view,
    _package_name, _text, _widget_bindings, _widget_kind,
)
from .goal_selection import (bound_single_step, is_navigation_function, navigation_action_key,
                             stable_navigation_identity, step_binding)
from .schemas import ActionKind


_FOLLOW_UP_LIMIT = 3
_NAVIGATION_FURNITURE = {
    'bottom bar', 'bottom navigation', 'bottom navigation view', 'navigation bar',
    'tab bar', 'tab layout', 'tab strip',
}
_TAB_CONTAINERS = _NAVIGATION_FURNITURE | {'segmented control', 'segments layout', 'nav tab'}
_FURNITURE_GROUPS = _NAVIGATION_FURNITURE | {
    'date picker', 'calendar view', 'picker container',
    'day picker view', 'month view', 'year picker view',
}
_FURNITURE_CONTROLS = {
    'back', 'back button', 'go back', 'navigate up', 'home as up', '返回', '返回上一级',
    'touch outside', 'fab menu scrim', 'scrim', 'scroll bar', 'scrollbar',
    'today button', 'schedule time line', 'schedule part of day', 'schedule day header',
}
_PICKER_ITEM = re.compile(
    r'(?:(?:start|end|next|prev|previous|current) )?(?:year|month|day)'
    r'(?: (?:button|text|header|label|field))?$'
)
_BACK_NAV_CONTROL = re.compile(
    r'(?:.+\s+)?(?:'
    r'(?:toolbar|header|title|nav|navigation|top|left|action|appbar|bar|img|iv|ic|icon|btn|button)'
    r'\s+(?:back|up|return)(?:\s+(?:iv|img|ic|icon|btn|button|arrow|view))?'
    r'|(?:back|navigate\s+up|go\s+back|return)\s+(?:iv|img|ic|icon|btn|button|arrow|view))'
)
_BACK_NAV_EXCEPTIONS = ('backup', 'back up', 'feedback', 'background', 'playback', 'callback')
_GENERIC_NAMES = {'', 'button', 'control', 'content', 'item', 'label', 'input', 'field', 'text'}
_CONTAINER_SUFFIXES = {'container', 'layout', 'view', 'wrapper', 'scrim', 'backdrop', 'scroll', 'header'}
_PROGRESS_INDICATOR = re.compile(
    r'(?:progress indicator|progress bar|loading indicator|loading spinner|loading bar|indeterminate progress)'
)
_RELATIVE_TIMESTAMP = re.compile(
    r'[-–—•·\s]*\d+\s*(?:秒|分钟|小时|天|周|secs?|seconds?|mins?|minutes?|hrs?|hours?|days?|weeks?)'
    r'\s*(?:前|后|ago)?', re.I,
)
_DISMISS_ACTION = re.compile(
    r'^(?:(?:cancel|dismiss|close|ignore|decline|defer)\b'
    r'|skip(?:\s*$|(?:\s+(?:or|and|for\s+now|this(?:\s+step)?|onboarding|tutorial|intro|welcome|sign[\s-]?in|log[\s-]?in|setup|account|registration|profile|verification|permission))\b)'
    r'|continue\s+without\b|not\s+now\b|(?:maybe|consider\s+it|remind\s+me)\s+later\b'
    r'|(?:no[,\s]+thanks|maybe\s+next\s+time|got\s+it)\b'
    r'|i[\'\u2019]?ll\s+think\s+about\s+it\b|stay\s+(?:logged|signed)\s+in\b'
    r'|(?:go|navigate|return|move|back)\s+to\s+previous\b|(?:go|navigate|return|move)\s+back\b'
    r'|navigate\s+up\b'
    r'|(?:exit|leave|quit)\s+(?:onboarding|tutorial|intro|welcome|wizard|setup|guide|walkthrough)\b'
    r'|退出(?:引导|教程|向导|新手引导)'
    r'|取消|关闭|忽略|拒绝|跳过|稍后再说|暂不|返回上一[级层]?|返回$|转到上一层级'
    r'|我会考虑一下|以后再说|下次再说|不[，,]?\s*谢谢|不了)'
    r'|\bconsider\b[^.;]{0,32}\blater\b',
    re.I,
)
_NEGATIVE_RESOURCE = re.compile(
    r'^(?:(?:button )?(?:default )?negative(?: button)?|'
    r'(?:cancel|dismiss|close|ignore|decline|skip|back)(?: button)?|navigate up)$', re.I)
_PLACEHOLDER_RESOURCE = re.compile(
    r'\b(?:empty (?:view|state|text|message|list|label|placeholder)'
    r'|placeholder(?: (?:view|text|label))?'
    r'|no (?:data|items|records|results|content)(?: (?:view|text|label))?)\b', re.I)
_PLACEHOLDER_LABEL = re.compile(
    r'^(?:no (?:data|items|records|results|entries|statistics)\b|nothing (?:here|to show)\b)'
    r'|(?:暂无|没有|无).{0,6}(?:数据|记录|内容|结果|项目|条目|统计)$', re.I)


def effective_route_cost(route_actions: int) -> float:
    if route_actions <= 0:
        return 1.0
    if route_actions <= 3:
        return 1.0 + route_actions
    if route_actions <= 5:
        return 1.0 + 2.0 * route_actions
    return 1.0 + 4.0 * route_actions


def stagnant_clusters(utg, *, window=40, min_transitions=12, dominance=0.5):
    """Count only recent source states belonging to the UTG's target application."""
    app = getattr(utg, 'app', None)
    package = getattr(app, 'package_name', None)
    if not package:
        get_package = getattr(app, 'get_package_name', None)
        package = get_package() if callable(get_package) else None
    if not package or window <= 0:
        return frozenset()
    counts = Counter()
    for transition in getattr(utg, 'transitions', ())[-window:]:
        state = transition[0] if transition else None
        activity = getattr(state, 'foreground_activity', None)
        if not state or not isinstance(activity, str) or _package_name(state) != package:
            continue
        get_cluster = getattr(state, 'get_cluster', None)
        cluster = get_cluster() if callable(get_cluster) else None
        get_id = getattr(cluster, 'get_id', None)
        cluster_id = get_id() if callable(get_id) else None
        if cluster_id is not None:
            counts[str(cluster_id)] += 1
    total = sum(counts.values())
    if total < min_transitions:
        return frozenset()
    return frozenset(cluster for cluster, count in counts.items() if count / total >= dominance)


def dismiss_action(function, resource_id):
    name = _control_name((resource_id or '').rpartition('/')[2])
    return bool(_DISMISS_ACTION.match((function or '').strip()) or _NEGATIVE_RESOURCE.fullmatch(name))


def _is_placeholder_control(resource_name, normalized_label):
    return bool((resource_name and _PLACEHOLDER_RESOURCE.search(resource_name))
                or (normalized_label and _PLACEHOLDER_LABEL.search(normalized_label)))


@dataclass(frozen=True)
class FollowUpAction:
    kind: ActionKind
    widget_id: str
    resource_id: str
    label: str


@dataclass(frozen=True)
class GuidanceEvidence:
    anchor_history: str = 'unknown'
    untried_destination_actions: int | None = None
    cross_state_history: bool = False
    historical_navigation_noop: bool = False
    follow_up_actions: tuple[FollowUpAction, ...] = ()
    navigation_success_origins: int = 0
    navigation_no_transition_origins: int = 0

    def priority(self, verified):
        if verified:
            return 5
        if self.follow_up_actions:
            return 0
        if self.anchor_history == 'untried':
            return 1
        if self.anchor_history == 'unknown':
            return 2
        return 3 if self.untried_destination_actions is None else 4


def verification_key(candidate):
    native = navigation_action_key(candidate)
    if native is not None:
        return native
    if is_navigation_function(candidate.function):
        return (' '.join(candidate.function.casefold().split()), candidate.target_widget_id,
                bound_single_step(candidate))
    return candidate_origin(candidate)


def attach_navigation_identities(candidates, sources):
    """Derive alias identity from the original app-owned, uniquely bound native event."""
    by_id = {source.candidate_id: source for source in sources}
    result = []
    bindings = {}
    for candidate in candidates:
        source = by_id.get(candidate.candidate_id)
        identity = None
        step = bound_single_step(candidate)
        if source is not None and is_navigation_function(candidate.function) and step is not None:
            kind, target_id = step_binding(step)
            if kind == ActionKind.CLICK:
                state_id = id(source.state)
                if state_id not in bindings:
                    try:
                        bindings[state_id] = tuple(_widget_bindings(source.state))
                    except OSError:
                        bindings[state_id] = ()
                matches = [view for widget, view in bindings[state_id]
                           if widget.widget_id == target_id and view.get('widget') is source.widget]
                if len(matches) == 1:
                    event = next((event for event in source.state.find_events_by_widget(source.widget)
                                  if _native_kind(event) == kind and event.view is matches[0]), None)
                    identity = _navigation_anchor(source.state, event) if event is not None else None
        # Source-less offline callers can provide a trusted identity directly.
        result.append(replace(candidate, navigation_identity=identity) if source is not None else candidate)
    return tuple(result)


def _native_kind(event):
    method = getattr(event, 'get_action_type', None)
    return _NATIVE_ACTIONS.get(getattr(method(), 'name', None)) if callable(method) else None


def _family_action(state, view, kind):
    resource = view.get('resource_id') if isinstance(view, dict) else None
    family = getattr(state, 'structure_str', None)
    if not resource or not family or kind is None:
        return None
    if not view.get('visible') or view.get('password') or view.get('is_password'):
        return None
    package = _package_name(state)
    if view.get('package') not in (None, '', package):
        return None
    if ':id/' in resource and resource.partition(':id/')[0] not in (package, 'android'):
        return None
    return state.foreground_activity, family, resource, view.get('class'), kind


def _text_origin(state, event):
    if _native_kind(event) != ActionKind.TEXT:
        return None
    view_id = (getattr(event, 'view', None) or {}).get('view_str')
    return (state.state_str, view_id) if view_id else None


def _anchor_events(candidate, source):
    events = source.state.find_events_by_widget(source.widget)
    step = bound_single_step(candidate)
    if step:
        required, _ = step_binding(step)
        return tuple(event for event in events if _native_kind(event) == required)
    anchor = next(w for w in candidate.widgets if w.widget_id == candidate.target_widget_id)
    if anchor.supports(ActionKind.TEXT):
        return tuple(event for event in events if _native_kind(event) == ActionKind.TEXT)
    observed = tuple(event for event in events if _native_kind(event) is not None)
    if len({_native_kind(event) for event in observed}) == 1:
        return observed
    return ()


def _navigation_anchor(state, event):
    """Identify app-owned navigation controls by unique resource or composite tab."""
    view = getattr(event, 'view', None)
    if not isinstance(view, dict) or _native_kind(event) != ActionKind.CLICK:
        return None
    package = _package_name(state)
    if not (package and view.get('visible')
            and view.get('enabled') and view.get('view_str') and view.get('class')):
        return None
    if view.get('package') not in (None, '', package) or any(
            view.get(flag) for flag in ('editable', 'password', 'is_password')):
        return None
    resource_id = view.get('resource_id')
    if resource_id:
        resource, _, name = resource_id.partition(':id/')
        if resource != package or not name:
            return None
        matches = [row for row in state.views if row.get('resource_id') == resource_id
                   and row.get('visible')]
        if len(matches) <= 1:
            keys = ('view_str', 'class', 'text', 'content_description')
            signature = tuple(view.get(key) for key in keys)
            if matches and tuple(matches[0].get(key) for key in keys) == signature:
                return state.foreground_activity, resource_id, signature
            return None
    return _tab_navigation_anchor(state, view, package)


def _nearest_tab_container(view, views_by_id):
    # The ancestor set bounds traversal even when a malformed hierarchy cycles.
    ancestors = _ancestor_ids(view, views_by_id)
    parent_id = view.get('parent')
    for _ in range(len(ancestors)):
        parent = views_by_id[parent_id]
        for name in (_resource_name(parent), _control_name(_text(parent, 'class').rpartition('.')[2])):
            if name in _TAB_CONTAINERS:
                return parent_id, name.replace(' ', '_')
        parent_id = parent.get('parent')
    return None


def _tab_signature(view, views_by_id):
    label = ' '.join(_resolved_view_label(view, views_by_id).split())
    return view.get('view_str'), view.get('class'), label, view.get('content_description')


def _tab_navigation_anchor(state, view, package):
    views_by_id = {row['temp_id']: row for row in state.views if type(row.get('temp_id')) is int}
    container = _nearest_tab_container(view, views_by_id)
    if container is None:
        return None
    container_id, token = container
    signature = _tab_signature(view, views_by_id)
    label = signature[2]
    if (_control_name(label) in _GENERIC_NAMES or not any(char.isalpha() for char in label)
            or dismiss_action(label, view.get('resource_id'))):
        return None
    peers = [_tab_signature(row, views_by_id)
             for row in state.views if row.get('visible') and row.get('clickable')
             and container_id in _ancestor_ids(row, views_by_id)]
    if [peer for peer in peers if peer[2].casefold() == label.casefold()] != [signature]:
        return None
    return state.foreground_activity, f'{package}:tab/{token}', signature


def live_navigation_controls(state, page):
    """Match stable bridge IDs to native CLICK identities on this observed page."""
    collect = getattr(state, 'get_possible_input', None)
    if page is None or not callable(collect):
        return frozenset()
    events = collect()
    if not isinstance(events, (tuple, list)):
        return frozenset()
    controls = {}
    for event in events:
        identity = _navigation_anchor(state, event)
        if identity is not None:
            controls[id(event.view)] = identity
    return frozenset((widget.widget_id, controls[id(view)])
                     for widget, view in _widget_bindings(state, live=True)
                     if id(view) in controls)


def live_navigation_matches(candidate, page, controls):
    """Reuse only the original single-click navigation on an equivalent live control."""
    if page is None or candidate.run_id != page.run_id or navigation_action_key(candidate) is None:
        return False
    widget_id, identity = candidate.target_widget_id, candidate.navigation_identity
    if (widget_id, identity) not in controls:
        resource = identity[1] if len(identity) > 1 else None
        if not isinstance(resource, str) or ':tab/' not in resource:
            return False
        stable = stable_navigation_identity(identity)
        if not any(live_id == widget_id and stable_navigation_identity(live_identity) == stable
                   for live_id, live_identity in controls):
            return False
    return anchor_problem(candidate, page, ((ActionKind.CLICK, widget_id),)) is None


def _control_name(value):
    return ' '.join(re.sub(r'[^\w]+|_+', ' ', re.sub(
        r'(?<=[a-z0-9])(?=[A-Z])', ' ', value or '')).casefold().split())


_EXTERNAL_RISK_CONTROL = re.compile(
    r'\b(?:backup|create backup|restore backup|import file|share|share app|rate|rate app|'
    r'donate|privacy policy|terms of service|terms and conditions|forgot password|password reset|'
    r'(?:log ?in|sign ?in|sign ?up)(?: with)? google|stand with|'
    r'facebook|twitter|instagram|you ?tube|linked ?in|tik ?tok|reddit|telegram|discord|git ?hub|'
    r'learn more|read more|more info|help center|feedback|contact us|tell a friend|invite friends|'
    r'refer a friend|import list|export list|export data|import data|open in browser)\b'
    r'|\b(?:go\s+to\s+)?(?:system|android|device|phone|permission|permissions|notification|battery|'
    r'accessibility|location)\s+settings\b'
    r'|(?:去设置|前往设置|系统设置|权限设置|打开系统设置|应用权限)'
    r'|(?:创建备份|恢复备份|导入备份|分享应用|^分享$|给应用评分|应用评分|捐款|捐赠|'
    r'隐私政策|服务条款|用户协议|忘记密码|重置密码|使用\s*facebook|'
    r'了解详情|了解更多|查看帮助|帮助与反馈|意见反馈|联系我们|告诉朋友|邀请好友|推荐给朋友|'
    r'粉丝专页|导入列表|导出列表|导入数据|导出数据|在浏览器中打开|社交网络)'
)
_LOCALE_MUTATION_CONTROL = re.compile(
    r'\b(?:pref lang|app lang|app language|ui language|change language|select language|'
    r'language pref|language settings|display language|locale)\b'
    r'|^(?:language|language default|语言|语言 默认|应用语言|切换语言)$'
    r'|\b(?:pref calendar|calendar system|calendar type|date system|hijri|persian|hebrew|'
    r'islamic|buddhist|ethiopian|coptic|umm al qura|solar hijri)\b'
    r'|^(?:日历 系统默认|日历类型|历法|历法设置|切换历法)$'
    r'|(?:گاه[\u200c\s]?شماری|هجری|التقويم|לוח שנה)'
    r'|(?<!\w)(?:afrikaans|deutsch|español|espanol|français|francais|italiano|'
    r'português|portugues|русский|العربية|한국어|日本語|हिन्दी|polski|türkçe|'
    r'nederlands|svenska|česky|українська|bahasa|tiếng việt|indonesian|català|euskara|galego)(?!\w)'
)
_STRUCTURAL_HUB_CONTROL = re.compile(
    r'\b(?:category|categories|cat|folder|folders|project|projects|notebook|settings|setting|'
    r'preferences|module|modules|tool|tools|configure|customize|account|accounts|security|'
    r'network|internet|devices|services|saved|reading lists?|places|nearby|statistics|stats|'
    r'schedule|library|edits|overview|dashboard|more|menu|drawer|explore|discover|search|history|'
    r'bookmarks|favorites)\b'
    r'|^(?:类别|分类|创建类别|创建分类|新建类别|新建分类|设置|通用|应用设置|應用設定|模块|工具|自定义|'
    r'帐户|账户|安全|网络|因特网|互联网|设备|服务|已保存|阅读清单|地点|附近|统计|计划|记录|编辑|概览|选项|'
    r'更多|菜单|探索|发现|搜索|历史|收藏|书签)$'
)
_LEAF_SETTING_ACTION = re.compile(
    r'^(?:select|set|confirm|choose|toggle|enable|disable|pick|change)\b'
    r'|^(?:选择|确认|开启|关闭|切换|设置.+)'
)


def is_external_risk_control(resource_id: str | None, *labels: str) -> bool:
    names = ((resource_id or '').rpartition('/')[2], *labels)
    for name in filter(None, names):
        normalized = _control_name(name)
        if _EXTERNAL_RISK_CONTROL.search(normalized) or _LOCALE_MUTATION_CONTROL.search(normalized):
            return True
        # Word normalization drops combining marks used in some locale names.
        if not name.isascii():
            raw = ' '.join(unicodedata.normalize('NFC', name.casefold()).split())
            if _LOCALE_MUTATION_CONTROL.search(raw):
                return True
    return False


def is_structural_hub_control(resource_id: str | None, *labels: str) -> bool:
    if is_external_risk_control(resource_id, *labels):
        return False
    if any(dismiss_action(label, resource_id) for label in ('', *labels) if label is not None):
        return False
    if any(_LEAF_SETTING_ACTION.match(_control_name(label)) for label in labels if label):
        return False
    names = ((resource_id or '').rpartition('/')[2], *labels)
    return any(_STRUCTURAL_HUB_CONTROL.search(_control_name(name)) for name in names)


def _is_overflow_description(description):
    return (_control_name(description) in {'more options', 'overflow', 'options', 'menu'}
            or description.strip() in {'更多选项', '选项', '菜单'})


def _resource_name(view):
    return _control_name(_text(view, 'resource_id').rpartition('/')[2])


def _is_back_nav_control(name):
    return bool(_BACK_NAV_CONTROL.fullmatch(name)) and not any(
        word in name for word in _BACK_NAV_EXCEPTIONS)


def _furniture(view):
    return (_resource_name(view) in _FURNITURE_GROUPS
            or _control_name(_text(view, 'class').rpartition('.')[2]) in _FURNITURE_GROUPS)


def _resolved_view_label(view, views_by_id):
    label = _text(view, 'text')
    if not view.get('editable'):
        label = label or _text(view, 'content_description') or _descendant_label(view, views_by_id)
    return label


def _labeled_family_action(state, widget, view, kind, views_by_id):
    if (state is None or view is None or kind != ActionKind.CLICK
            or not re.fullmatch(r'w[0-9a-f]+', widget.widget_id or '')):
        return None
    family = getattr(state, 'structure_str', None)
    if not family or not view.get('visible') or view.get('password') or view.get('is_password'):
        return None
    package = _package_name(state)
    if view.get('package') not in (None, '', package):
        return None
    resource = view.get('resource_id') or ''
    if ':id/' in resource and resource.partition(':id/')[0] not in (package, 'android'):
        return None
    label = ' '.join((widget.text or _resolved_view_label(view, views_by_id)).split())
    normalized = _control_name(label)
    overflow = not resource and _is_overflow_description(_text(view, 'content_description'))
    if not overflow and (normalized in _GENERIC_NAMES or not any(char.isalpha() for char in normalized)):
        return None
    return ('labeled', state.foreground_activity, family, resource, view.get('class'),
            kind, ' '.join(label.split()).casefold())


def _unique_family_action(state, page, views_by_id):
    """Return widget_id -> view for live single-click controls that hold unique native identity."""
    if state is None or page is None or page.state_id != state.state_str:
        return {}
    events = _native_events_by_view(state) or {}
    package = _package_name(state)
    try:
        bindings = tuple(_widget_bindings(state, live=True))
    except OSError:
        return {}
    resource_counts = Counter(view.get('resource_id') for view in state.views
                              if view.get('visible') and view.get('resource_id'))
    live = {}
    for widget, view in bindings:
        if not re.fullmatch(r'w[0-9a-f]+', widget.widget_id):
            continue
        if (ActionKind.CLICK not in events.get(id(view), {})
                or ActionKind.CLICK not in _declared_actions(view)):
            continue
        resource = widget.resource_id or ''
        if resource:
            if not resource.startswith(f'{package}:id/'):
                continue
            if resource_counts[resource] == 1 and _family_action(state, view, ActionKind.CLICK):
                live[widget.widget_id] = view
                continue
        if _labeled_family_action(state, widget, view, ActionKind.CLICK, views_by_id) is not None:
            live[widget.widget_id] = view
    return live


def _follow_up(state, widget, view, kind, views_by_id):
    resource = widget.resource_id or ''
    package, _, identifier = resource.partition(':id/')
    app_package = _package_name(state)
    if resource and not (package and identifier and package == app_package):
        return None
    if not resource and view.get('package') not in (None, '', app_package):
        return None
    name = _resource_name(view)
    if (_PROGRESS_INDICATOR.fullmatch(name)
            or name.endswith(('progress indicator', 'progress bar', 'loading indicator', 'loading spinner'))
            or 'progressbar' in _text(view, 'class').casefold()):
        return None
    if (name in _FURNITURE_CONTROLS or _is_back_nav_control(name)
            or _PICKER_ITEM.fullmatch(name) or _furniture(view)
            or any(_furniture(views_by_id[parent]) for parent in _ancestor_ids(view, views_by_id))):
        return None
    description = _text(view, 'content_description')
    # An editable value can contain previously entered data. Use its hint or resource name.
    label = ' '.join((description if view.get('editable') else widget.text or description).split())
    if not resource and (re.fullmatch(r'\d{1,4}', label) or _RELATIVE_TIMESTAMP.fullmatch(label)):
        return None
    normalized_label = _control_name(label)
    if (normalized_label in _FURNITURE_CONTROLS or _is_back_nav_control(normalized_label)
            or _PICKER_ITEM.fullmatch(normalized_label)):
        return None
    if (dismiss_action(label, resource) or dismiss_action(name, resource)
            or dismiss_action(widget.text, resource)):
        return None
    if (_is_placeholder_control(name, normalized_label)
            or _is_placeholder_control(name, _control_name(widget.text))):
        return None
    if not resource and _is_overflow_description(description):
        label = ' '.join(description.split())
    elif normalized_label in _GENERIC_NAMES or not any(char.isalpha() for char in normalized_label):
        label = ''
    if not resource and not label:
        return None
    if not label and (name in _GENERIC_NAMES or name.rsplit(' ', 1)[-1] in _CONTAINER_SUFFIXES
                      or not any(char.isalpha() for char in name)):
        return None
    action = FollowUpAction(kind, widget.widget_id, resource, (label or name)[:80])
    return (not label, action.label.casefold(), action.widget_id), action


def _destination_actions(state, attempted):
    try:
        bindings = tuple(_widget_bindings(state, live=True))
    except OSError:
        return None, {}
    native = _native_events_by_view(state)
    views_by_id = {view['temp_id']: view for view in state.views if type(view.get('temp_id')) is int}
    resource_counts = Counter(view.get('resource_id') for view in state.views
                              if view.get('visible') and view.get('resource_id'))
    raw_actions, named_actions = set(), {}
    for widget, view in bindings:
        declared = _declared_actions(view).intersection(widget.allowed_actions)
        singleton_resource = bool(widget.resource_id and resource_counts[widget.resource_id] == 1)
        untried = {key for kind in declared
                   if (key := (_family_action(state, view, kind) if singleton_resource
                               else _labeled_family_action(state, widget, view, kind, views_by_id)))
                   and key not in attempted}
        raw_actions.update(untried)
        if native is None:
            continue
        kinds = {key[5] if len(key) == 7 and key[0] == 'labeled' else key[-1]
                 for key in untried}.intersection(native.get(id(view), ()))
        kind = ActionKind.TEXT if view.get('editable') else ActionKind.CLICK
        if kind not in kinds or (example := _follow_up(state, widget, view, kind, views_by_id)) is None:
            continue
        rank, action = example
        bucket = (action.resource_id if singleton_resource and _family_action(state, view, kind) is not None
                  else f"{action.resource_id or 'nores'}#{action.widget_id}")
        prior = named_actions.get(bucket)
        if prior is None or rank < prior[0]:
            named_actions[bucket] = example
    return len(raw_actions), {bucket: example[1] for bucket, example in named_actions.items()}


def _exact_destinations(utg, state, events, text_origins):
    action_ids = {event.get_event_str(state) for event in events}
    return tuple(node for node, edge in utg.G[state.state_str].items()
                 if _package_name(utg.G.nodes[node]['state']) == _package_name(state)
                 and (action_ids.intersection(edge.get('events', ()))
                      or (text_origins and any(_text_origin(state, item['event']) in text_origins
                                              for item in edge.get('events', {}).values()))))


def _remaining_actions(utg, reached, attempted, destinations):
    states = [utg.G.nodes[node]['state'] for node in reached]
    families = {(state.foreground_activity, getattr(state, 'structure_str', None)) for state in states}
    if len(families) != 1 or not next(iter(families))[1]:
        return None
    for node in reached:
        if node not in destinations:
            destinations[node] = _destination_actions(utg.G.nodes[node]['state'], attempted)
    counts, examples = zip(*(destinations[node] for node in reached))
    best = max((count for count in counts if count is not None), default=None)
    consistent = set(examples[0].values()).intersection(*(row.values() for row in examples[1:]))
    ordered = sorted(
        consistent,
        key=lambda action: (not bool(action.resource_id), action.resource_id,
                            action.label.casefold(), action.widget_id),
    )
    return (None if best == 0 and None in counts else best), tuple(ordered[:_FOLLOW_UP_LIMIT])


def _related_navigation(utg, state, event, history, attempted, destinations):
    runs = history.get(_navigation_anchor(state, event), {})
    origins = [nodes for origin, nodes in runs.items() if origin != state.state_str]
    if not origins:
        return GuidanceEvidence('untried')
    successful = [nodes for nodes in origins if nodes]
    evidence = GuidanceEvidence('attempted', cross_state_history=True,
                                navigation_success_origins=len(successful),
                                navigation_no_transition_origins=len(origins) - len(successful))
    if not successful:
        return evidence
    remaining = _remaining_actions(utg, set().union(*successful), attempted, destinations)
    if remaining is None:
        return evidence
    count, follow_ups = remaining
    return replace(evidence, anchor_history='observed_transition', untried_destination_actions=count,
                   follow_up_actions=follow_ups)


def _candidate_evidence(utg, candidate, source, attempted, text_attempts, history, destinations):
    state = source.state
    if state.state_str not in utg.G:
        return GuidanceEvidence()
    events = _anchor_events(candidate, source)
    if not events:
        return GuidanceEvidence()
    text_origins = {key for event in events if (key := _text_origin(state, event))}
    reached = _exact_destinations(utg, state, events, text_origins)
    if reached:
        count, follow_ups = _remaining_actions(utg, reached, attempted, destinations) or (None, ())
        return GuidanceEvidence('observed_transition', count, follow_up_actions=follow_ups)
    if len(events) == 1 and is_navigation_function(candidate.function):
        event, = events
        if (_native_kind(event) == ActionKind.CLICK and event.view.get('widget') is source.widget
                and (event.view.get('selected') is True or event.view.get('checked') is True)):
            return GuidanceEvidence(historical_navigation_noop=True)
    if text_origins.intersection(text_attempts) or any(utg.is_event_explored(event, state) for event in events):
        return GuidanceEvidence('attempted')
    if len(events) == 1 and is_navigation_function(candidate.function):
        return _related_navigation(utg, state, events[0], history, attempted, destinations)
    return GuidanceEvidence('untried')


def read_guidance_evidence(utg, candidates, sources):
    """Use native action keys for transitions and stable structure for novelty."""
    if not sources:
        return {}
    attempted, text_attempts, history = set(), set(), {}
    for state, event, destination in utg.transitions:
        key = _family_action(state, getattr(event, 'view', None), _native_kind(event))
        if key:
            attempted.add(key)
        if key := _text_origin(state, event):
            text_attempts.add(key)
        if anchor := _navigation_anchor(state, event):
            nodes = history.setdefault(anchor, {}).setdefault(state.state_str, set())
            edge = utg.G.get_edge_data(state.state_str, destination.state_str, default={})
            if (_package_name(destination) == _package_name(state)
                    and event.get_event_str(state) in edge.get('events', ())):
                nodes.add(destination.state_str)
    by_id = {source.candidate_id: source for source in sources}
    destinations = {}
    return {candidate.candidate_id: _candidate_evidence(
                utg, candidate, by_id[candidate.candidate_id], attempted, text_attempts, history, destinations)
            for candidate in candidates if candidate.candidate_id in by_id}


def _cold_start_landings(utg, package_name):
    first_str = getattr(getattr(utg, 'first_state', None), 'state_str', None)
    starts = []
    for transition in getattr(utg, 'transitions', ()) or ():
        if len(transition) < 3:
            continue
        src, event, dst = transition[:3]
        if dst is None or _package_name(dst) != package_name:
            continue
        is_start = getattr(event, 'is_start_event', None)
        intent = getattr(event, 'intent', None)
        if ((callable(is_start) and is_start())
                or (isinstance(intent, str) and 'start' in intent and package_name in intent)):
            dst_str = getattr(dst, 'state_str', None)
            if dst_str:
                starts.append((getattr(src, 'state_str', None), dst_str))
    if not starts:
        return frozenset(), frozenset()
    from_first = frozenset(dst for src, dst in starts if first_str and src == first_str)
    initial = from_first or frozenset({starts[0][1]})
    later = frozenset(dst for _, dst in starts[1:])
    return initial, later


def _post_cold_start_landings(utg, package_name):
    return tuple(_cold_start_landings(utg, package_name)[1])


def post_restart_unreachable_states(utg, restart_landing_states, package_name, clusters=None, *,
                                    current_state_str=None):
    """Find in-app UTG states unreachable from observed post-restart landing clusters."""
    graph = getattr(utg, 'G', None)
    if not package_name or not isinstance(graph, nx.DiGraph) or len(graph) < 3:
        return frozenset()
    initial_landings, cold_start_landings = _cold_start_landings(utg, package_name)
    if not restart_landing_states and not cold_start_landings:
        return frozenset()
    app_nodes = {
        node for node, data in graph.nodes(data=True)
        if data.get('state') is not None and _package_name(data['state']) == package_name
    }
    if not app_nodes:
        return frozenset()
    g_app = graph.subgraph(app_nodes)
    landing_ids = set(restart_landing_states or ()) | set(cold_start_landings)
    superseded_initial = initial_landings - landing_ids
    if current_state_str and current_state_str in g_app:
        landing_ids.add(current_state_str)
    seeds = {state_id for state_id in landing_ids if state_id in g_app}
    for group in (clusters or (), getattr(utg, 'clusters', ()) or ()):
        for cluster in group:
            get_states = getattr(cluster, 'get_states', None)
            if not callable(get_states):
                continue
            members = [getattr(state, 'state_str', None) for state in (get_states() or ())]
            if (any(member in landing_ids for member in members)
                    and not any(member in superseded_initial for member in members)):
                seeds.update(member for member in members if member in g_app)
    if not seeds or not any(g_app.out_degree(seed) > 0 for seed in seeds):
        return frozenset()
    reachable = set(seeds)
    for seed in seeds:
        reachable.update(nx.descendants(g_app, seed))
    first_str = getattr(getattr(utg, 'first_state', None), 'state_str', None)
    if superseded_initial and isinstance(first_str, str) and first_str in graph:
        for node in list(reachable):
            if node in seeds or node == current_state_str:
                continue
            try:
                replay_paths = tuple(itertools.islice(nx.shortest_simple_paths(graph, first_str, node), 3))
            except nx.NetworkXNotImplemented:
                replay_paths = tuple(itertools.islice(nx.all_simple_paths(graph, first_str, node, cutoff=10), 3))
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                continue
            if replay_paths and not any(any(step in seeds for step in path) for path in replay_paths):
                reachable.remove(node)
    return frozenset(node for node in app_nodes if node not in reachable)


def cluster_state_counts(utg, clusters=None):
    """Count recorded states per cluster safely across mock and native UTG graphs."""
    counts = {}
    for group in (clusters or (), getattr(utg, 'clusters', ()) or ()):
        for cluster in group:
            get_id = getattr(cluster, 'get_id', None)
            get_states = getattr(cluster, 'get_states', None)
            if not callable(get_id) or not callable(get_states):
                continue
            try:
                counts[str(get_id())] = len(get_states())
            except TypeError:
                continue
    return counts


def _state_has_visible_anchor(state, anchor):
    for view in getattr(state, 'views', ()) or ():
        if not isinstance(view, dict) or not view.get('visible') or not view.get('enabled'):
            continue
        if (view.get('resource_id') or None) != anchor.resource_id:
            continue
        if _widget_kind(view) != anchor.widget_type:
            continue
        label = _text(view, 'text')
        if not view.get('editable'):
            label = label or _text(view, 'content_description')
        if label == anchor.text:
            return True
    return False


def stale_ephemeral_anchor(candidate, source, clusters, *, min_later_states=2, recent_window=3):
    """Detect historical non-navigation overlays absent from all recent later cluster captures."""
    if source is None or is_navigation_function(candidate.function):
        return False
    source_state = getattr(source, 'state', None)
    get_source_id = getattr(source_state, 'get_id', None)
    try:
        source_id = int(get_source_id()) if callable(get_source_id) else int(candidate.state_id)
    except (TypeError, ValueError):
        return False
    anchor = next((w for w in candidate.widgets if w.widget_id == candidate.target_widget_id), None)
    if anchor is None:
        return False
    cluster = next((c for c in (clusters or ())
                    if callable(getattr(c, 'get_id', None)) and str(c.get_id()) == candidate.target_cluster_id), None)
    get_states = getattr(cluster, 'get_states', None)
    if cluster is None or not callable(get_states):
        return False
    later = []
    for state in get_states() or ():
        get_id = getattr(state, 'get_id', None)
        if not callable(get_id):
            continue
        try:
            state_id = int(get_id())
        except (TypeError, ValueError):
            continue
        if state_id > source_id:
            later.append((state_id, state))
    if len(later) < min_later_states:
        return False
    later.sort(key=lambda item: item[0], reverse=True)
    recent = [state for _, state in later[:recent_window]]
    return not any(_state_has_visible_anchor(state, anchor) for state in recent)


def _shortlist_tier(candidate, summary, *, unreached_first=False, prefer_current_page=False):
    same_cluster_missing = summary.get('anchor_missing_cluster', False)
    keep_clickable_in_cluster = (
        summary.get('exploration_priority', 5) <= 1 and not summary.get('scroll_only', False)
    )
    prefer_live_unverified = (prefer_current_page and summary.get('current_page', False)
                              and not summary.get('dismiss_action', False)
                              and not summary.get('goal_verified', False))
    return (
        summary.get('anchor_missing_state', False)
        or summary.get('stale_ephemeral_anchor', False)
        or summary.get('route_failed_cluster', False),
        not prefer_live_unverified and summary.get('in_stagnant_cluster', False)
        and not is_navigation_function(candidate.function),
        summary.get('dismiss_action', False),
        not prefer_live_unverified,
        not (not prefer_current_page and (bool(summary.get('container_creation', False))
                                          or bool(summary.get('open_form_submit', False)))),
        not unreached_first,
        same_cluster_missing and not keep_clickable_in_cluster,
        summary.get('scroll_only', False),
        same_cluster_missing,
        bool(summary.get('external_risk', False)),
        bool(summary.get('saturated_hub', False)),
        not bool(summary.get('unvisited_module', False)),
    )


def _live_untried_candidate(ranked, existing):
    def eligible(summary):
        return (
            summary.get('current_page')
            and (summary.get('anchor_history') == 'untried' or summary.get('unreached_navigation')
                 or summary.get('coverage_score', 0) > 0)
            and not any(summary.get(flag) for flag in (
                'dismiss_action', 'scroll_only', 'goal_verified', 'route_failed_cluster',
                'anchor_missing_state', 'stale_ephemeral_anchor', 'external_risk',
            ))
        )

    existing_ids = {c.candidate_id for c, _ in existing}
    if any(eligible(summary) for _, summary in existing):
        return None
    alternatives = [
        item for item in ranked
        if item[0].candidate_id not in existing_ids and eligible(item[1])
    ]
    if not alternatives:
        return None
    return min(alternatives, key=lambda item: (
        not item[1].get('first_entry', False),
        not item[1].get('unreached_navigation', False),
        not is_navigation_function(item[0].function),
        item[1].get('exploration_priority', 5),
        item[1].get('route_actions', 0),
        item[1].get('source_rank', 0),
    ))


def _discovery_backfill(healthy, occupied, clusters):
    available = [
        (candidate, summary) for candidate, summary in healthy
        if candidate.candidate_id not in occupied
        and not any(summary.get(flag) for flag in ('external_risk', 'scroll_only', 'goal_verified'))
        and _has_discovery_evidence(candidate, summary)
    ]
    return sorted(available, key=lambda item: (
        not item[1].get('first_entry'),
        not item[1].get('unreached_navigation'),
        not item[1].get('structural_hub'),
        not item[1].get('unvisited_module'),
        item[0].target_cluster_id in clusters,
        item[1].get('route_actions', 0),
        item[1].get('source_rank', 0),
    ))


def _has_discovery_evidence(candidate, summary):
    if summary.get('structural_hub') and summary.get('exploration_priority', 5) <= 1:
        return True
    if not (summary.get('first_entry') or summary.get('unreached_navigation')):
        return False
    # Legacy identity hints can keep the original reserved slot. Backfill only
    # expands navigation with the native view fingerprint supplied by the bridge.
    identity = candidate.navigation_identity
    return identity is None or stable_navigation_identity(identity) != identity


def guidance_shortlist(candidates, summaries, limit=5, *, stagnant=False, prefer_current_page=False):
    ranked = [(c, summaries[c.candidate_id]) for c in candidates]
    healthy = [
        (c, s) for c, s in ranked
        if not s.get('dismiss_action')
        and not s.get('route_failed_cluster')
        and not s.get('anchor_missing_state')
        and not s.get('stale_ephemeral_anchor')
    ]
    if healthy:
        ranked = [(c, s) for c, s in ranked if not s.get('route_failed_cluster')]
    first_entry = next((item for item in ranked if item[1]['first_entry']), None)
    observed = [
        (c, s) for c, s in ranked
        if s['coverage_score'] > 0
        and not s.get('dismiss_action')
        and not s.get('route_failed_cluster')
    ]
    chosen, reserved = [], None
    creation_slots = []
    short_routes, short_slots = {}, 0
    short_groups = Counter()
    if observed:
        creation_pool = [
            item for item in ranked
            if item not in observed and (
                item[1].get('container_creation') or item[1].get('open_form_submit')
                or (item[1].get('unverified_creation') and item[1].get('exploration_priority', 5) <= 2)
            )
        ]
        creation_budget = min(2, max(0, limit - 2), len(creation_pool))
        if creation_budget > 0:
            creation_pool.sort(key=lambda item: (
                bool(item[1].get('anchor_missing_state')),
                bool(item[1].get('anchor_missing_cluster')),
                not bool(item[1].get('container_creation')),
                not bool(item[1].get('open_form_submit')),
                not bool(item[1].get('current_page')),
                item[1]['route_actions'],
                item[1]['source_rank'],
            ))
            creation_slots = creation_pool[:creation_budget]
            limit -= len(creation_slots)
        if limit > 1:
            reserved = _live_untried_candidate(ranked, (*observed, *creation_slots))
            if reserved is None:
                reserved = _comparison_candidate(ranked, (*observed, *creation_slots))
            if reserved is not None:
                limit -= 1
        ranked = list(observed)
        if prefer_current_page or any(summary.get('route_actions', 0) >= 6 for _, summary in observed):
            route_limit = 2 if prefer_current_page else 4
            short = [
                item for item in healthy if item not in creation_slots and item != reserved
                and (item[1].get('route_actions', 0) <= route_limit
                     or (prefer_current_page and item[1].get('current_page')))
            ]
            if prefer_current_page:
                short = [
                    (candidate, summary) for candidate, summary in short
                    if not summary.get('external_risk')
                    and not (is_navigation_function(candidate.function)
                             and summary.get('anchor_history') == 'observed_transition'
                             and summary['coverage_score'] == 0)
                ]
            short_routes = {
                candidate.candidate_id: (candidate.target_cluster_id, summary.get('anchor', {}).get('resource_id'))
                for candidate, summary in short
            }
            short_slots = min(3, limit, len(short_routes))
            ranked = [*ranked, *(item for item in short if item not in observed)]
    else:
        if first_entry is None and limit > 1:
            unreached = [item for item in ranked if item[1].get('unreached_navigation')]
            if unreached:
                reserved = min(unreached, key=lambda item: (
                    item[1].get('anchor_missing_state', False),
                    item[1].get('anchor_missing_cluster', False),
                    not item[1].get('current_page', False),
                    item[1]['route_actions'],
                    item[1]['source_rank'],
                ))
                ranked.remove(reserved)
                limit -= 1
        if any(s['exploration_priority'] <= 2 for _, s in ranked):
            ranked = [(c, s) for c, s in ranked
                      if s['exploration_priority'] <= 2 or s.get('unreached_navigation')
                      or s.get('container_creation') or s.get('open_form_submit')
                      or s.get('unverified_creation')]
        if first_entry is not None and limit > 0:
            ranked.remove(first_entry)
            chosen.append(first_entry)
    clusters = {candidate.target_cluster_id for candidate, _ in chosen}
    nav_identities = {stable_navigation_identity(candidate.navigation_identity)
                      for candidate, _ in chosen if candidate.navigation_identity}
    anchors = {(candidate.target_cluster_id, summary.get('anchor', {}).get('resource_id'))
               for candidate, summary in chosen if summary.get('anchor', {}).get('resource_id')}
    navigation_count = len(chosen)
    while ranked and len(chosen) < limit:
        eligible = tuple(i for i, (candidate, _) in enumerate(ranked)
                         if short_slots and candidate.candidate_id in short_routes)
        if eligible and not prefer_current_page:
            diverse = tuple(i for i in eligible
                            if short_groups[short_routes[ranked[i][0].candidate_id]] < 2)
            eligible = diverse or eligible
        if not eligible:
            eligible = tuple(i for i, (_, summary) in enumerate(ranked) if not observed or summary['coverage_score'] > 0)
        if not eligible:
            break
        preserve_non_navigation = navigation_count >= 2 and any(
            not is_navigation_function(ranked[i][0].function) for i in eligible)
        if preserve_non_navigation:
            eligible = tuple(i for i in eligible if not is_navigation_function(ranked[i][0].function))
        best = min(eligible, key=lambda i: (
            *_shortlist_tier(ranked[i][0], ranked[i][1], prefer_current_page=prefer_current_page),
            bool(ranked[i][0].navigation_identity)
            and stable_navigation_identity(ranked[i][0].navigation_identity) in nav_identities,
            ranked[i][1].get('route_actions', 0) if prefer_current_page else 0,
            ranked[i][1]['exploration_priority'],
            not ranked[i][1].get('low_visit_cluster', False),
            -ranked[i][1]['coverage_score'],
            ranked[i][1]['navigation_no_transition_origins'] > 0,
            bool(ranked[i][1].get('anchor', {}).get('resource_id')) and
            (ranked[i][0].target_cluster_id, ranked[i][1]['anchor']['resource_id']) in anchors,
            ranked[i][0].target_cluster_id in clusters,
            ranked[i][1].get('route_actions', 0),
            -(ranked[i][1].get('untried_destination_actions') or 0),
            i))
        candidate, summary = ranked.pop(best)
        if short_slots and candidate.candidate_id in short_routes:
            short_slots -= 1
            short_groups[short_routes[candidate.candidate_id]] += 1
        chosen.append((candidate, summary))
        clusters.add(candidate.target_cluster_id)
        if candidate.navigation_identity:
            nav_identities.add(stable_navigation_identity(candidate.navigation_identity))
        if resource := summary.get('anchor', {}).get('resource_id'):
            anchors.add((candidate.target_cluster_id, resource))
        navigation_count += is_navigation_function(candidate.function)
    if observed and len(chosen) < limit:
        occupied = {candidate.candidate_id for candidate, _ in (*chosen, *creation_slots)}
        if reserved is not None:
            occupied.add(reserved[0].candidate_id)
        chosen.extend(_discovery_backfill(healthy, occupied, clusters)[:limit - len(chosen)])
    live_unreached_reserved = bool(
        reserved is not None and stagnant
        and (not observed or reserved[1].get('current_page', False))
        and (reserved[1].get('unreached_navigation', False) or reserved[1].get('first_entry', False))
    )
    if reserved is not None:
        if live_unreached_reserved:
            chosen.insert(0, reserved)
        else:
            chosen.append(reserved)
    if creation_slots:
        chosen.extend(creation_slots)
    chosen.sort(key=lambda item: _shortlist_tier(
        item[0], item[1],
        unreached_first=bool(
            stagnant and (not observed or item[1].get('current_page', False))
            and (item[1].get('unreached_navigation', False) or item[1].get('first_entry', False))
        ),
        prefer_current_page=prefer_current_page,
    ))
    return tuple(chosen)


def _comparison_candidate(ranked, observed):
    existing_ids = {c.candidate_id for c, _ in observed}
    observed_anchors = {stable_navigation_identity(c.navigation_identity)
                        for c, _ in observed if c.navigation_identity}
    alternatives = []
    for candidate, summary in ranked:
        if (candidate.candidate_id in existing_ids
                or summary['coverage_score'] > 0 or summary['goal_verified'] or summary['recent_route_failure']
                or summary.get('dismiss_action') or summary.get('route_failed_cluster')
                or summary.get('scroll_only')
                or (candidate.navigation_identity
                    and stable_navigation_identity(candidate.navigation_identity) in observed_anchors)):
            continue
        native = navigation_action_key(candidate) is not None
        priority = summary['exploration_priority']
        live_untried = bool(summary.get('current_page') and summary.get('anchor_history') == 'untried')
        if live_untried or native or priority <= 2:
            rank = (bool(summary.get('anchor_missing_state')),
                    bool(summary.get('anchor_missing_cluster')),
                    not live_untried,
                    not summary['first_entry'], not native, priority,
                    summary['route_actions'], summary['source_rank'])
            alternatives.append((rank, (candidate, summary)))
    return min(alternatives, key=lambda entry: entry[0])[1] if alternatives else None
