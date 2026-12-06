"""Continue a bound creation goal through an observed single-name form."""
from dataclasses import dataclass, replace
import re

from .goal_oracle import GoalAssessment
from .guidance_evidence import is_external_risk_control
from .schemas import ActionKind, GoalStatus, WidgetSnapshot


_CREATE = re.compile(r'^(?:(?:create|add|new)\s+(?:an?\s+)?(?:new\s+)?|创建|新建|新增|添加|新)', re.I)
_SUBMIT_FUNC = re.compile(r'^(?:(?:save|submit|confirm|create|add)\s+(?:an?\s+)?(?:new\s+)?|保存|提交|确认创建|创建|添加)', re.I)
_ENTITIES = {
    '标签': 'tag', '类别': 'category', '分类': 'category', '类目': 'category',
    '文件夹': 'folder', '目录': 'folder', '项目': 'project', '笔记本': 'notebook',
    '清单': 'list', '列表': 'list', '分组': 'group', '账户': 'account', '账本': 'account',
    '集合': 'collection', '工作区': 'workspace',
    '笔记': 'note', '便签': 'note', '任务': 'task', '活动': 'activity', '提醒': 'reminder',
}
_CONTAINER_ENTITIES = frozenset({
    'category', 'folder', 'project', 'notebook', 'list',
    'group', 'account', 'tag', 'collection', 'workspace',
})
_SEARCH_INPUT = re.compile(r'\b(?:search|find|filter|query)\b|搜索|查找|筛选', re.I)
_SUBMIT = frozenset({
    'save', 'create', 'add', 'done', 'ok', 'confirm', 'submit', 'apply',
    'register', 'login', 'signin', 'signup', 'start', 'run', 'scan', 'ping', 'send', 'post', 'positive',
    '保存', '创建', '添加', '完成', '确定', '确认', '提交', '应用',
    '新建', '登录', '注册', '开始', '运行', '扫描', '发送',
})
_SUBMIT_PREFIXES = (
    '保存', '创建', '新建', '提交', '确认', '应用', '登录', '注册', '开始', '运行', '扫描',
    '查找开放', '找到开放', 'save ', 'create ', 'submit ', 'apply ', 'confirm ',
    'sign in', 'log in', 'sign up', 'find open',
)
_NON_SUBMIT_RESOURCE_TOKENS = frozenset({
    'order', 'sort', 'position', 'placement', 'description', 'reminder', 'attachment',
    'picker', 'spinner', 'dropdown', 'promo', 'banner', 'upsell',
})
_NON_SUBMIT_PHRASES = (
    '添加到底部', '添加到顶部', '添加到末尾', '添加到开头',
    'add to bottom', 'add to top', 'add to end', 'add to start',
    '开始时间', '开始日期', 'start time', 'start date',
    '保存到', 'save to', 'save as',
)
_CANCEL = {'cancel', '取消', 'navigate up', 'back', '转到上一层级', '返回'}
_NEGATIVE = {
    'cancel', 'delete', 'remove', 'close', 'dismiss', 'reset', 'clear', 'forgot', 'skip', 'back',
    '取消', '删除', '移除', '关闭', '重置', '清除', '忘记', '跳过', '返回',
}
_VARIABLE = 'created_name'


def _normalize_words(text):
    return ' '.join(re.sub(r'[_\-/]+', ' ', text or '').casefold().split())


def _is_search_field(widget):
    tail = (widget.resource_id or '').partition(':id/')[2]
    return any(_SEARCH_INPUT.search(_normalize_words(value)) for value in (widget.text, tail) if value)


def _is_safe_submit(widget, *, submit_tokens=_SUBMIT):
    if (widget.widget_type not in {'button', 'clickable'} or widget.checkable
            or widget.input_occluded or not widget.supports(ActionKind.CLICK)
            or is_external_risk_control(widget.resource_id, widget.text)):
        return False
    label = _normalize_words(widget.text)
    tail = _normalize_words((widget.resource_id or '').partition(':id/')[2])
    label_tokens, tail_tokens = set(label.split()), set(tail.split())
    if label in _NEGATIVE or (label_tokens | tail_tokens) & _NEGATIVE:
        return False
    if tail_tokens & _NON_SUBMIT_RESOURCE_TOKENS or label.startswith(_NON_SUBMIT_PHRASES):
        return False
    return (label in submit_tokens or bool(tail_tokens & submit_tokens)
            or bool(label_tokens & submit_tokens) or label.startswith(_SUBMIT_PREFIXES))


def is_container_entity(entity):
    """Return True when the normalized entity acts as a structural prerequisite container."""
    return isinstance(entity, str) and entity.casefold() in _CONTAINER_ENTITIES


def form_submit_entity(function, widgets, target_widget_id):
    """Identify a safe open-form submission control and return its normalized entity name."""
    if not isinstance(function, str) or not target_widget_id:
        return None
    match = _SUBMIT_FUNC.match(function.strip())
    if match is None:
        return None
    raw_entity = function.strip()[match.end():].strip(' \'"“”').casefold()
    entity = _ENTITIES.get(raw_entity, raw_entity) if re.fullmatch(
        r'[a-z][a-z -]*|[\u4e00-\u9fff]+', raw_entity) else None
    if not entity:
        return None
    target = next((widget for widget in widgets if widget.widget_id == target_widget_id), None)
    if target is None or not _is_safe_submit(target):
        return None
    if not any(widget.widget_type in {'input', 'editable'} and widget.supports(ActionKind.TEXT)
               and not widget.input_occluded and not _is_search_field(widget) for widget in widgets):
        return None
    return entity


def creation_entity(text):
    match = _CREATE.match(text.strip())
    if match is None:
        return None
    entity = text.strip()[match.end():].strip(' \'"“”').casefold()
    return _ENTITIES.get(entity, entity) if re.fullmatch(r'[a-z][a-z -]*|[\u4e00-\u9fff]+', entity) else None


def _label(widget):
    return widget.text.strip().casefold()


def shows_creation_title(entity, page):
    return any(widget.widget_type == 'label' and creation_entity(widget.text) == entity
               for widget in page.widgets)


def _identity(widget):
    return widget.widget_id, widget.resource_id, widget.text


def _find(page, frozen):
    return next((widget for widget in page.widgets if widget.widget_id == frozen.widget_id), None)


def _observed_latest(state, page, evidence):
    action = state.last_action
    return bool(evidence and page.run_id == state.run_id and page.state_version == state.state_version
                and state.status == GoalStatus.UNKNOWN and state.current_subgoal is None
                and state.pending_action_id is None and action
                and action.action_id in state.observed_action_ids
                and action.action_id in state.evaluated_action_ids
                and state.completed_action_ids and state.completed_action_ids[-1] == action.action_id
                and state.state_version > action.source_state_version)


@dataclass(frozen=True)
class CreationForm:
    title: WidgetSnapshot
    field: WidgetSnapshot
    submit: WidgetSnapshot
    cancel: WidgetSnapshot | None = None


@dataclass(frozen=True)
class CreationProgress:
    run_id: str
    goal_id: str
    form: CreationForm
    prior_names: frozenset[str]
    steps: tuple[str, ...]
    evidence: tuple[str, ...]
    value: str | None = None


def _dedupe_nested_titles(titles):
    if len(titles) < 2:
        return titles
    label = _label(titles[0])
    if any(widget.bounds is None or _label(widget) != label for widget in titles):
        return titles

    def area(widget):
        left, top, right, bottom = widget.bounds
        return (right - left) * (bottom - top)

    # The later widget is deeper in the tree when a wrapper and its title share bounds.
    inner = min(reversed(titles), key=area)
    left, top, right, bottom = inner.bounds
    if all(outer_left <= left and outer_top <= top and right <= outer_right and bottom <= outer_bottom
           for outer_left, outer_top, outer_right, outer_bottom in (widget.bounds for widget in titles)):
        return [inner]
    return titles


def _creation_form(entity, page):
    titles = _dedupe_nested_titles([
        w for w in page.widgets if w.widget_type == 'label' and creation_entity(w.text) == entity
    ])
    fields = [w for w in page.widgets if w.widget_type in {'input', 'editable'}
              and w.supports(ActionKind.TEXT) and not w.input_occluded and not _is_search_field(w)]
    buttons = [w for w in page.widgets if w.widget_type in {'button', 'clickable'} and
               not w.checkable and w.supports(ActionKind.CLICK)]
    submits = [w for w in buttons if _is_safe_submit(w)]
    cancels = [w for w in buttons if _label(w) in _CANCEL]
    if any(len(group) != 1 for group in (titles, fields, submits)) or len(cancels) > 1:
        raise ValueError('No unambiguous matching creation form on the observed page')
    return CreationForm(titles[0], fields[0], submits[0], cancels[0] if cancels else None)


def begin_creation(entity, contract, state, before, page, evidence):
    """A verified single entry click can extend one creation goal by two stages."""
    if (not _observed_latest(state, page, evidence) or before is None
            or before.run_id != state.run_id or before.state_version != state.last_action.source_state_version
            or state.run_id != contract.run_id or state.goal_id != contract.goal_id
            or state.goal_description != contract.function
            or state.subgoals != (f'click:{contract.target_widget_id}',)
            or state.last_action.widget_id != contract.target_widget_id
            or state.last_action.kind != ActionKind.CLICK
            or before.state_id == page.state_id
            or state.budget.events_left < 2 or state.budget.model_calls_left < 3):
        raise ValueError('Creation requires a verified entry action and budget for both form actions')
    form = _creation_form(entity, page)
    if any(_find(before, widget) is not None for widget in (form.title, form.field)):
        raise ValueError('Creation form was not newly opened by the observed action')
    step = f'generate:{form.field.widget_id}={_VARIABLE}'
    stages = state.subgoals + (step,)
    progress = CreationProgress(state.run_id, state.goal_id, form,
                                frozenset(w.text.strip() for w in before.widgets + page.widgets),
                                stages, (evidence,))
    constraints = state.input_constraints + ((step, 'min_length', '1'), (step, 'max_length', '48'))
    return progress, state._updated(subgoals=stages, current_subgoal=step, status=GoalStatus.ACTIVE,
                                    input_constraints=constraints)


def _ready_form(progress, page, value):
    form = progress.form
    field = _find(page, form.field)
    if field is None or not field.supports(ActionKind.TEXT) or (value is not None and field.text != value):
        return False
    for frozen in (form.title, form.submit, form.cancel):
        if frozen is None:
            continue
        current = _find(page, frozen)
        if current is None or _identity(current) != _identity(frozen) or current.input_occluded:
            return False
        if frozen is not form.title and not current.supports(ActionKind.CLICK):
            return False
    return True


def plan_submission(progress, state, page, evidence):
    """Advance only after Data's value was observed and the same form still exists."""
    value = state.get_variable(_VARIABLE)
    if (not _observed_latest(state, page, evidence) or (state.run_id, state.goal_id) !=
            (progress.run_id, progress.goal_id) or progress.value is not None
            or state.subgoals != progress.steps or state.last_action.kind != ActionKind.TEXT
            or state.last_action.widget_id != progress.form.field.widget_id
            or not value or value != value.strip() or value in progress.prior_names
            or not _ready_form(progress, page, value)):
        raise ValueError('Generated name or original form could not be confirmed')
    step = f'click:{progress.form.submit.widget_id}'
    return replace(progress, value=value, evidence=progress.evidence + (evidence,)), state._updated(
        subgoals=state.subgoals + (step,), current_subgoal=step, status=GoalStatus.ACTIVE,
    )


def creation_stage_ready(progress, state, page):
    step = progress.steps[-1] if progress.value is None else f'click:{progress.form.submit.widget_id}'
    return (state.current_subgoal == step and page.run_id == progress.run_id
            and state.goal_id == progress.goal_id and _ready_form(progress, page, progress.value))


def matches_confirmed_entry(observed_text, expected_value, prior_texts=()):
    """Match new entity text with case folding and optional prefixes or item counts."""
    prior_folded = {(text or '').strip().casefold() for text in prior_texts}
    raw = (observed_text or '').strip()
    expected = (expected_value or '').strip().casefold()
    if not raw or not expected or raw.casefold() in prior_folded:
        return False
    if raw.casefold() == expected:
        return True
    stripped_prefix = raw.lstrip('#@•·*-–— \t')
    if stripped_prefix.casefold() == expected:
        return True
    stripped_count = re.sub(r'\s*[\(\[（【]\d+[\)\]）】]\s*$', '', raw).strip()
    if stripped_count.casefold() == expected:
        return True
    stripped_both = re.sub(r'\s*[\(\[（【]\d+[\)\]）】]\s*$', '', stripped_prefix).strip()
    return stripped_both.casefold() == expected


def assess_creation(progress, state, page, evidence):
    form = progress.form
    action = state.last_action
    step = f'click:{form.submit.widget_id}'
    valid = bool(progress.value and _observed_latest(state, page, evidence)
                 and (state.run_id, state.goal_id) == (progress.run_id, progress.goal_id)
                 and state.subgoals == progress.steps + (step,)
                 and action.kind == ActionKind.CLICK and action.widget_id == form.submit.widget_id
                 and not any(_find(page, widget) is not None for widget in (form.title, form.field))
                 and any(w.widget_type in {'label', 'button', 'clickable'} and not w.input_occluded
                         and matches_confirmed_entry(w.text, progress.value, progress.prior_names)
                         for w in page.widgets))
    return GoalAssessment(
        state.run_id, state.goal_id, state.state_version, action.action_id if action else None,
        'PASS' if valid else 'UNKNOWN',
        ('The form closed and a new entry with the confirmed name appeared' if valid
         else 'No new entry matching the confirmed name was observed after saving'),
        progress.evidence + ((evidence,) if evidence else ()),
    )
