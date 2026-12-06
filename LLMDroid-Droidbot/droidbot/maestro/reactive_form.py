"""Generic reactive multi-step form detection, stage progression, and closure verification."""
from dataclasses import dataclass, replace
import re
from typing import Optional, Tuple

from .creation_workflow import _SUBMIT as _CREATION_SUBMIT
from .creation_workflow import _is_safe_submit, _normalize_words, matches_confirmed_entry
from .goal_oracle import GoalAssessment
from .guidance_evidence import _control_name
from .schemas import ActionKind, GoalStatus, WidgetSnapshot


MAX_FORM_INPUTS = 4

_SEARCH_INPUT = re.compile(r'\b(?:search|find|filter|query)\b|搜索|查找|筛选', re.I)
_SUBMIT = _CREATION_SUBMIT | {'next', 'continue', 'accept', 'check', '下一步', '继续'}
_INPUT_TYPES = {'input', 'editable'}
_AUTH_CREDENTIAL = re.compile(
    r'\b(?:password|passcode|captcha|verification code|enter (?:your )?pin|pin code)\b'
    r'|^pin(?: (?:input|field|entry|number))*$|密码|验证码'
)
_AUTH_ACTION = re.compile(
    r'\b(?:log ?in|sign ?in|sign ?up|register|create account|forgot password)\b'
    r'|^(?:登录|注册|加入|登录 加入.*)$'
)


def _resource_tail(widget):
    return (widget.resource_id or '').partition(':id/')[2]


def _is_search_input(widget):
    return any(
        _SEARCH_INPUT.search(_normalize_words(value))
        for value in (widget.text, _resource_tail(widget))
        if value
    )


def _is_submit_control(widget):
    return _is_safe_submit(widget, submit_tokens=_SUBMIT)


def _find(page, widget):
    current = next((item for item in page.widgets if item.widget_id == widget.widget_id), None)
    if current is not None:
        return current
    matches = _editable_bounds_matches(page, widget)
    return matches[0] if len(matches) == 1 else None


def _editable_bounds_matches(page, widget):
    if widget.widget_type not in _INPUT_TYPES or widget.resource_id is not None or widget.bounds is None:
        return []
    return [item for item in page.widgets if item.widget_type in _INPUT_TYPES
            and item.resource_id is None and item.bounds == widget.bounds]


def _has_auth_signal(widget, pattern):
    return any(pattern.search(_control_name(value)) for value in (widget.text, _resource_tail(widget)) if value)


def _observed_latest(state, page, evidence):
    action = state.last_action
    return bool(
        evidence and page.run_id == state.run_id and page.state_version == state.state_version
        and state.status == GoalStatus.UNKNOWN and state.current_subgoal is None
        and state.pending_action_id is None and action
        and action.action_id in state.observed_action_ids
        and action.action_id in state.evaluated_action_ids
        and state.completed_action_ids and state.completed_action_ids[-1] == action.action_id
        and state.state_version > action.source_state_version
    )


@dataclass(frozen=True)
class ReactiveForm:
    fields: Tuple[WidgetSnapshot, ...]
    submit: WidgetSnapshot


@dataclass(frozen=True)
class ReactiveFormProgress:
    run_id: str
    goal_id: str
    form: ReactiveForm
    prior_page_id: str
    steps: Tuple[str, ...]
    evidence: Tuple[str, ...]
    stage_index: int = 0
    confirmed_values: Tuple[Tuple[str, str], ...] = ()
    parent_goal_id: Optional[str] = None
    submitted: bool = False


def detect_reactive_form(before, page):
    """Detect a newly opened, unambiguous form with editable fields and one submit button."""
    if before is None or page is None or before.run_id != page.run_id or before.state_id == page.state_id:
        return None
    before_ids = {widget.widget_id for widget in before.widgets}
    fields = [
        widget for widget in page.widgets
        if widget.widget_type in _INPUT_TYPES
        and widget.supports(ActionKind.TEXT)
        and not widget.input_occluded
        and not _is_search_input(widget)
        and widget.widget_id not in before_ids
    ]
    submits = [widget for widget in page.widgets if _is_submit_control(widget)]
    if not fields or len(submits) != 1:
        return None
    if (_has_auth_signal(submits[0], _AUTH_ACTION)
            or any(_has_auth_signal(widget, _AUTH_CREDENTIAL)
                   or (widget.widget_type == 'label' and _has_auth_signal(widget, _AUTH_ACTION))
                   for widget in page.widgets)):
        return None
    return ReactiveForm(tuple(fields[:MAX_FORM_INPUTS]), submits[0])


def begin_reactive_form(form, state, page, evidence, *, parent_goal_id=None):
    """Extend or initialize a GoalState for bounded reactive form input and submission."""
    if not evidence or page.run_id != state.run_id or state.pending_action_id is not None:
        raise ValueError('Reactive form requires an observed page without pending actions')
    max_inputs = min(MAX_FORM_INPUTS, len(form.fields), max(0, state.budget.events_left - 1),
                     state.budget.model_calls_left)
    if max_inputs < 1 or state.budget.events_left < 2 or state.budget.model_calls_left < 1:
        raise ValueError('Insufficient remaining budget for reactive form completion')
    bounded = ReactiveForm(form.fields[:max_inputs], form.submit)
    first = bounded.fields[0]
    step = f'generate:{first.widget_id}=form_input_1'
    stages = state.subgoals + (step,)
    progress = ReactiveFormProgress(
        state.run_id, state.goal_id, bounded, page.state_id, stages, (evidence,),
        stage_index=0, parent_goal_id=parent_goal_id,
    )
    constraints = state.input_constraints + ((step, 'min_length', '1'), (step, 'max_length', '48'))
    return progress, state._updated(
        subgoals=stages, current_subgoal=step, status=GoalStatus.ACTIVE, input_constraints=constraints,
    )


def _controls_ready(progress, page, confirmed_values):
    submit = _find(page, progress.form.submit)
    if (submit is None or submit.input_occluded or not submit.supports(ActionKind.CLICK)
            or (submit.resource_id, submit.text, submit.widget_type)
            != (progress.form.submit.resource_id, progress.form.submit.text, progress.form.submit.widget_type)):
        return False
    expected = dict(confirmed_values)
    for field in progress.form.fields:
        current = _find(page, field)
        if (current is None or current.input_occluded or not current.supports(ActionKind.TEXT)
                or (current.resource_id, current.widget_type) != (field.resource_id, field.widget_type)):
            return False
        if field.widget_id in expected and current.text != expected[field.widget_id]:
            return False
    return True


def reactive_form_ready(progress, state, page):
    """Verify confirmed field values, remaining inputs, and the submit control stay intact."""
    expected_step = (
        progress.steps[-1] if progress.stage_index < len(progress.form.fields)
        else f'click:{progress.form.submit.widget_id}'
    )
    return (
        state.current_subgoal == expected_step
        and page.run_id == progress.run_id
        and state.goal_id == progress.goal_id
        and _controls_ready(progress, page, progress.confirmed_values)
    )


def advance_reactive_form(progress, state, page, evidence):
    """Verify the latest input value and schedule the next field or final submission click."""
    if (not _observed_latest(state, page, evidence) or progress.submitted
            or (state.run_id, state.goal_id) != (progress.run_id, progress.goal_id)
            or progress.stage_index >= len(progress.form.fields)
            or state.subgoals != progress.steps):
        raise ValueError('Reactive form input step could not be verified')
    field = progress.form.fields[progress.stage_index]
    var_name = f'form_input_{progress.stage_index + 1}'
    value = state.get_variable(var_name)
    if (state.last_action.kind != ActionKind.TEXT or state.last_action.widget_id != field.widget_id
            or not isinstance(value, str) or not value or value != value.strip()):
        raise ValueError('Confirmed reactive form value is missing or mismatched')
    confirmed = progress.confirmed_values + ((field.widget_id, value),)
    if not _controls_ready(progress, page, confirmed):
        raise ValueError('Reactive form controls changed before next stage')
    next_index = progress.stage_index + 1
    if next_index < len(progress.form.fields):
        next_field = progress.form.fields[next_index]
        step = f'generate:{next_field.widget_id}=form_input_{next_index + 1}'
        steps = state.subgoals + (step,)
        updated_progress = replace(
            progress, stage_index=next_index, steps=steps,
            evidence=progress.evidence + (evidence,), confirmed_values=confirmed,
        )
        constraints = state.input_constraints + ((step, 'min_length', '1'), (step, 'max_length', '48'))
        return updated_progress, state._updated(
            subgoals=steps, current_subgoal=step, status=GoalStatus.ACTIVE, input_constraints=constraints,
        ), step
    step = f'click:{progress.form.submit.widget_id}'
    steps = state.subgoals + (step,)
    updated_progress = replace(
        progress, stage_index=next_index,
        evidence=progress.evidence + (evidence,), confirmed_values=confirmed, submitted=True,
    )
    return updated_progress, state._updated(
        subgoals=steps, current_subgoal=step, status=GoalStatus.ACTIVE,
    ), step


def assess_reactive_form(progress, state, page, evidence):
    """Fail closed unless submit closed the form with confirmed values or clean transition."""
    action = state.last_action
    submit_step = f'click:{progress.form.submit.widget_id}'
    confirmed_texts = {value.strip() for _, value in progress.confirmed_values if value and value.strip()}
    form_closed = not any(_find(page, field) is not None or _editable_bounds_matches(page, field)
                          for field in progress.form.fields)
    value_visible = any(
        widget.widget_type in {'label', 'button', 'clickable'} and not widget.input_occluded
        and any(matches_confirmed_entry(widget.text, expected) for expected in confirmed_texts)
        for widget in page.widgets
    )
    transitioned = page.state_id != progress.prior_page_id
    valid = bool(
        progress.submitted and confirmed_texts and _observed_latest(state, page, evidence)
        and (state.run_id, state.goal_id) == (progress.run_id, progress.goal_id)
        and state.subgoals == progress.steps + (submit_step,)
        and action is not None and action.kind == ActionKind.CLICK
        and action.widget_id == progress.form.submit.widget_id
        and form_closed and (value_visible or transitioned)
    )
    return GoalAssessment(
        state.run_id, state.goal_id, state.state_version, action.action_id if action else None,
        'PASS' if valid else 'UNKNOWN',
        ('The reactive form closed cleanly after submitting confirmed inputs'
         if valid else 'Reactive form closure or submitted outcome was not established'),
        (evidence,),
    )
