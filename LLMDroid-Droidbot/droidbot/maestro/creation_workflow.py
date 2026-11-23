"""Continue a bound creation goal through an observed single-name form."""
from dataclasses import dataclass, replace
import re

from .goal_oracle import GoalAssessment
from .schemas import ActionKind, GoalStatus, WidgetSnapshot


_CREATE = re.compile(r'^(?:(?:create|add|new)\s+(?:an?\s+)?(?:new\s+)?|创建|新建|新增|添加|新)', re.I)
_ENTITIES = {'标签': 'tag', '类别': 'category', '分类': 'category', '笔记': 'note',
             '便签': 'note', '任务': 'task', '活动': 'activity', '提醒': 'reminder'}
_SUBMIT = {'save', 'create', 'add', 'done', 'ok', 'confirm', '保存', '创建', '添加', '完成', '确定'}
_CANCEL = {'cancel', '取消'}
_VARIABLE = 'created_name'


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
    cancel: WidgetSnapshot


@dataclass(frozen=True)
class CreationProgress:
    run_id: str
    goal_id: str
    form: CreationForm
    prior_names: frozenset[str]
    steps: tuple[str, ...]
    evidence: tuple[str, ...]
    value: str | None = None


def _creation_form(entity, page):
    titles = [w for w in page.widgets if w.widget_type == 'label' and creation_entity(w.text) == entity]
    fields = [w for w in page.widgets if w.widget_type in {'input', 'editable'} and w.supports(ActionKind.TEXT)]
    buttons = [w for w in page.widgets if w.widget_type in {'button', 'clickable'} and
               not w.checkable and w.supports(ActionKind.CLICK)]
    submits = [w for w in buttons if _label(w) in _SUBMIT]
    cancels = [w for w in buttons if _label(w) in _CANCEL]
    groups = titles, fields, submits, cancels
    if any(len(group) != 1 for group in groups):
        raise ValueError('No unambiguous matching creation form on the observed page')
    return CreationForm(*(group[0] for group in groups))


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
                         and w.text.strip() == progress.value for w in page.widgets))
    return GoalAssessment(
        state.run_id, state.goal_id, state.state_version, action.action_id if action else None,
        'PASS' if valid else 'UNKNOWN',
        ('The form closed and a new entry with the confirmed name appeared' if valid
         else 'No new entry matching the confirmed name was observed after saving'),
        progress.evidence + ((evidence,) if evidence else ()),
    )
