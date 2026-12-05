"""Reactive editors opened by compact guidance and its follow-up clicks."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from . import test_android_arrival_runtime as fixture
from . import test_guidance_follow_up_runtime as follow_up
from maestro.android_bridge import snapshot_from_device
from maestro.decision_backend import ModelResponse
from maestro.schemas import Budget, GoalSpec
from maestro.session import create_goal_state


def editor(fingerprint, *values, extra=()):
    fields = [fixture.view(f'detail_{i}', value, editable=True)
              for i, value in enumerate(values, 1)]
    return fixture.page(*fields, fixture.view('save_details', 'Save'), *extra,
                        fingerprint=fingerprint, index=3)


def snapshot(page, version):
    return snapshot_from_device('run', version, page)


def test_reactive_form_limits_input_to_four_fields():
    from maestro.reactive_form import MAX_FORM_INPUTS

    assert MAX_FORM_INPUTS == 4


@pytest.mark.parametrize('field_count', [1, 2, 4])
def test_detects_new_form_without_cancel_button(field_count):
    from maestro.reactive_form import detect_reactive_form

    before = fixture.page(fixture.view('details', 'Edit details'), fingerprint='records')
    opened = editor('editor', *([''] * field_count))
    form = detect_reactive_form(snapshot(before, 0), snapshot(opened, 1))
    assert form is not None
    assert len(form.fields) == field_count


@pytest.mark.parametrize('events,model_calls,expected', [(8, 8, 4), (4, 8, 3), (8, 2, 2)])
def test_begin_reactive_form_reserves_one_event_for_submit(events, model_calls, expected):
    from maestro.reactive_form import begin_reactive_form, detect_reactive_form

    before = snapshot(fixture.page(fingerprint='entries'), 0)
    opened = snapshot(editor('editor', '', '', '', '', ''), 1)
    form = detect_reactive_form(before, opened)
    state = replace(create_goal_state('run', GoalSpec('goal', 'Edit entry', ('click:edit',)), 1),
                    budget=Budget(events_left=events, model_calls_left=model_calls))
    progress, next_state = begin_reactive_form(form, state, opened, 'observed')
    assert len(progress.form.fields) == expected
    assert next_state.budget == state.budget


@pytest.mark.parametrize('label', ['Next', 'Continue', 'Accept', 'Check', '下一步', '继续'])
def test_reactive_form_accepts_generic_progress_controls(label):
    from maestro.reactive_form import detect_reactive_form

    before = snapshot(fixture.page(fingerprint='entries'), 0)
    field = fixture.view('field', '', editable=True)
    advance = fixture.view('advance', label)
    cancel = fixture.view('cancel_advance', label)

    def detect(*views):
        return detect_reactive_form(before, snapshot(fixture.page(*views, fingerprint='step'), 1))

    assert detect(field, advance) is not None
    assert detect(advance) is None
    assert detect(field, cancel) is None
    assert detect(field, advance, fixture.view('confirm', 'Confirm')) is None


@pytest.mark.parametrize('resource,label', [('search_records', ''), ('field', 'Filter'), ('field', '查找')])
def test_reactive_form_ignores_search_and_filter_inputs(resource, label):
    from maestro.reactive_form import detect_reactive_form

    before = fixture.page(fingerprint='records')
    opened = editor('editor', extra=(fixture.view(resource, label, editable=True),))
    assert detect_reactive_form(snapshot(before, 0), snapshot(opened, 1)) is None


def test_reactive_form_rejects_two_submit_controls():
    from maestro.reactive_form import detect_reactive_form

    before = fixture.page(fingerprint='records')
    opened = editor('editor', '', extra=(fixture.view('apply', 'Apply'),))
    assert detect_reactive_form(snapshot(before, 0), snapshot(opened, 1)) is None


def test_unlabeled_compound_submit_controls_must_be_positive_and_unambiguous():
    from maestro.reactive_form import detect_reactive_form

    before = snapshot(fixture.page(fingerprint='records'), 0)

    def detect(*resources):
        shown = fixture.page(
            fixture.view('category_name', '', editable=True),
            *(fixture.view(resource, '') for resource in resources), fingerprint='new-form',
        )
        return detect_reactive_form(before, snapshot(shown, 1))

    assert detect('cancel_button') is None
    assert detect('apply_button', 'save_button') is None
    form = detect('apply_button')
    assert form is not None
    assert form.submit.resource_id == 'app:id/apply_button'
    assert [field.resource_id for field in form.fields] == ['app:id/category_name']


def test_reactive_form_requires_page_change_even_when_fields_appear():
    from maestro.reactive_form import detect_reactive_form

    before = fixture.page(fingerprint='same-page')
    opened = editor('same-page', '')
    assert detect_reactive_form(snapshot(before, 0), snapshot(opened, 1)) is None


@pytest.fixture
def scenario():
    case = follow_up.TestGuidanceFollowUp()
    case.setup_method()
    try:
        yield case
    finally:
        case.teardown_method()


def configure_data(case, monkeypatch, values):
    complete = case.backend.complete
    supplied_values = iter(values)

    def reply(request):
        if request.role != 'data':
            return complete(request)
        case.backend.requests.append(request)
        widget_id, name = request.payload['current_subgoal'].removeprefix('generate:').split('=')
        assert name.startswith('form_input_')
        constraints = request.payload['constraints']
        assert (constraints['min_length'], constraints['max_length']) == ('1', '48')
        value = next(supplied_values)
        return ModelResponse(request.request_id, {
            'variable': {'name': name, 'value': value},
            'action': {'kind': 'TEXT', 'widget_id': widget_id, 'value': value},
        })

    def text_event(view, text):
        return SimpleNamespace(view=view, text=text, get_views=lambda: [view])

    monkeypatch.setattr(case.backend, 'complete', reply)
    monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (follow_up.Touch, text_event))


def execute(case, before, after, tag):
    event = case.runtime.prepare(before)
    assert event is not None and case.runtime.preflight(event, before)
    case.report(event, before, after, tag)
    return event


@pytest.fixture
def main_editor(scenario, monkeypatch):
    case = scenario
    origin = fixture.page(fixture.view('edit_details', 'Edit details'), fingerprint='records')
    candidate = case.case.candidate(origin, 'editor-goal', 'edit record details')
    case.case.utg.maestro_route_costs = lambda: {1: 0}
    case.backend.responses['planner_stage'] = {
        'candidate_id': candidate.candidate_id, 'subgoals': [f'click:{candidate.target_widget_id}'],
    }
    assert case.case.select(candidate, current=origin) == candidate
    assert case.runtime._guidance_budget is not None
    configure_data(case, monkeypatch, ('Sample title', 'Sample description'))
    opened = editor('editor', '', '')
    event = case.runtime.prepare(origin)
    assert event is not None and case.runtime.preflight(event, origin)
    assert case.runtime.goal_contract.kind == 'unsupported'
    goal_id = case.runtime.state.goal_id
    case.report(event, origin, opened, 'open')
    return case, opened, goal_id


def fill_main_editor(case, opened, goal_id):
    assert case.records('reactive_form_detected'), 'Opening the editor should extend the compact goal'
    assert case.runtime.state.goal_id == goal_id
    assert not case.records('goal_finished')
    typed_first = editor('editor-first', 'Sample title', '')
    filled = editor('editor-filled', 'Sample title', 'Sample description')
    inputs = [(opened, typed_first, 'Sample title'), (typed_first, filled, 'Sample description')]
    for index, (before, after, value) in enumerate(inputs, 1):
        assert case.runtime.state.current_subgoal.startswith('generate:')
        event = execute(case, before, after, f'type-{index}')
        assert event.view['resource_id'] == f'app:id/detail_{index}'
        assert event.text == value
    submit = snapshot(filled, 0).widgets[-1].widget_id
    assert case.runtime.state.current_subgoal == f'click:{submit}'
    return filled


@pytest.mark.parametrize('form_closes,expected', [(True, 'PASS'), (False, 'UNKNOWN')])
def test_main_editor_requires_two_confirmed_inputs_and_form_closure(main_editor, form_closes, expected):
    case, opened, goal_id = main_editor
    filled = fill_main_editor(case, opened, goal_id)
    result_label = dict(fixture.view('saved_record', 'Sample title',
                                     **{'class': 'android.widget.TextView'}), clickable=False)
    result = (fixture.page(result_label, fingerprint='records-saved', index=4) if form_closes
              else editor('editor-with-result-label', 'Sample title', 'Sample description',
                          extra=(result_label,)))
    assert execute(case, filled, result, 'submit').view['resource_id'] == 'app:id/save_details'

    assert case.records('reactive_form_stage_planned')
    if form_closes:
        assert [row['assessment']['status'] for row in case.records('goal_assessed')] == ['PASS']
    assert [(row['goal_id'], row['status']) for row in case.records('goal_finished')] == [(goal_id, expected)]
    assert [row['action']['kind'] for row in case.records('action_proposed')] == ['CLICK', 'TEXT', 'TEXT', 'CLICK']


def test_main_editor_preflight_rejects_changed_confirmed_value(main_editor):
    case, opened, goal_id = main_editor
    filled = fill_main_editor(case, opened, goal_id)
    submit = case.runtime.prepare(filled)
    assert submit is not None and case.runtime.preflight(submit, filled)

    changed = editor(filled.state_str, 'Different title', 'Sample description')
    assert not case.runtime.preflight(submit, changed)
    assert case.runtime._dispatch_block == 'reactive_form_changed'


def test_compact_container_creation_falls_back_to_reactive_for_two_fields(scenario, monkeypatch):
    case = scenario
    before = fixture.page(fixture.view('new_category', 'Create category'), fingerprint='categories')
    candidate = case.case.candidate(before, 'create-category', 'create category')
    case.case.utg.maestro_route_costs = lambda: {1: 0}
    case.backend.responses['planner_stage'] = {
        'candidate_id': candidate.candidate_id, 'subgoals': [f'click:{candidate.target_widget_id}'],
    }
    assert case.case.select(candidate, current=before) == candidate
    configure_data(case, monkeypatch, ('Work', 'For shared tasks'))

    def form(fingerprint, name='', description=''):
        title = dict(fixture.view('toolbar_title', '创建类别',
                                  **{'class': 'android.widget.TextView'}), clickable=False)
        return editor(fingerprint, name, description, extra=(title, fixture.view('cancel', 'Cancel')))

    opened = form('category-form')
    named = form('category-name-entered', 'Work')
    filled = form('category-description-entered', 'Work', 'For shared tasks')
    saved = fixture.page(
        dict(fixture.view('category_row', 'Work', **{'class': 'android.widget.TextView'}), clickable=False),
        fingerprint='category-saved', index=4,
    )
    assert execute(case, before, opened, 'open-category').view is before.views[0]

    detected, = case.records('reactive_form_detected')
    assert detected['field_count'] == 2
    assert not case.records('goal_finished')
    assert execute(case, opened, named, 'category-name').text == 'Work'
    assert execute(case, named, filled, 'category-description').text == 'For shared tasks'
    assert execute(case, filled, saved, 'category-submit').view['resource_id'] == 'app:id/save_details'
    assessed, = case.records('goal_assessed')
    assert (assessed['assessment']['status'], assessed['verdict_source']) == ('PASS', 'deterministic')
    assert [row['status'] for row in case.records('goal_finished')] == ['PASS']
    assert not [request for request in case.backend.requests if request.role == 'goal_oracle']


@pytest.mark.parametrize('input_kind,submit_label', [('generate', ''), ('text', 'Save')])
def test_arrival_planned_category_submit_is_assessed_without_goal_oracle(
        scenario, monkeypatch, input_kind, submit_label):
    case = scenario

    def form(fingerprint, name='', description=''):
        return fixture.page(
            fixture.view('category_name', name, editable=True),
            fixture.view('category_description', description, editable=True),
            fixture.view('apply_button', submit_label), fingerprint=fingerprint, index=3,
        )

    opened = form('category-editor')
    typed_name = form('category-name-entered', 'Work')
    filled = form('category-description-entered', 'Work', 'Shared tasks')
    saved = fixture.page(
        dict(fixture.view('category_row', 'Work', **{'class': 'android.widget.TextView'}), clickable=False),
        fingerprint='category-list', index=4,
    )
    candidate = case.case.candidate(opened, 'save-category', 'save category', widget=2)
    name, description, submit = candidate.widgets
    name_arg = 'category_name' if input_kind == 'generate' else 'Work'
    case.backend.responses['planner_stage'] = {
        'candidate_id': candidate.candidate_id, 'subgoals': [
            f'{input_kind}:{name.widget_id}={name_arg}',
            f'text:{description.widget_id}=Shared tasks',
            f'click:{submit.widget_id}',
        ],
    }
    if input_kind == 'generate':
        case.backend.responses['data'] = {
            'action': {'kind': 'TEXT', 'widget_id': name.widget_id, 'value': 'Work'},
            'variable': {'name': name_arg, 'value': 'Work'},
        }

    def text_event(view, text):
        return SimpleNamespace(view=view, text=text, get_views=lambda: [view])

    monkeypatch.setattr('maestro.android_bridge._event_classes', lambda: (follow_up.Touch, text_event))
    case.case.utg.maestro_route_costs = lambda: {3: 1}
    assert case.case.select(candidate, current=case.origin) == candidate
    assert case.runtime.state is None
    event = execute(case, opened, typed_name, 'category-name')
    assert (event.view['resource_id'], event.text) == ('app:id/category_name', 'Work')
    assert case.runtime.goal_contract.kind == 'unsupported'
    event = execute(case, typed_name, filled, 'category-description')
    assert (event.view['resource_id'], event.text) == ('app:id/category_description', 'Shared tasks')
    assert execute(case, filled, saved, 'category-submit').view is filled.views[2]
    assert [row['assessment']['status'] for row in case.records('step_assessed')] == ['PASS'] * 3

    assessed, = case.records('goal_assessed')
    assert (assessed['assessment']['status'], assessed['verdict_source']) == ('PASS', 'deterministic')
    assert [row['status'] for row in case.records('goal_finished')] == ['PASS']
    assert [request.role for request in case.backend.requests] == [
        'goal_selection', 'planner_stage', *(['data'] if input_kind == 'generate' else []),
    ]
    assert 'category' in case.runtime._verified_entities


def test_follow_up_opens_reactive_form_with_remaining_parent_budget(scenario, monkeypatch):
    case = scenario
    parent = case.select(monkeypatch, first_entry=True)
    case.runtime.state = replace(case.runtime.state, budget=Budget(events_left=3, model_calls_left=4))
    parent_id = case.runtime.state.goal_id
    destination = case.destination('schedule-open', fixture.view('edit_details', 'Edit details'))
    case.report(parent, case.origin, destination, 'parent')
    configure_data(case, monkeypatch, ('Sample title',))

    child = case.runtime.prepare(destination)
    assert child is not None and case.runtime.preflight(child, destination)
    assert child.view['resource_id'] == 'app:id/edit_details'
    remaining = case.runtime.state.budget
    assert remaining.events_left == 2
    opened = editor('editor', '')
    case.report(child, destination, opened, 'follow-up')

    assert case.records('step_assessed')[-1]['assessment']['status'] == 'PASS'
    assert case.runtime.state is not None, 'A passing follow-up click should start the editor sub-session'
    assert case.runtime.state.budget == remaining
    assert case.runtime.state.current_subgoal.startswith('generate:')
    filled = editor('editor-filled', 'Sample title')
    assert execute(case, opened, filled, 'type').text == 'Sample title'
    saved = fixture.page(fingerprint='saved-destination', index=4)
    assert execute(case, filled, saved, 'submit').view['resource_id'] == 'app:id/save_details'

    finished, = case.records('reactive_form_finished')
    assert finished['status'] == 'PASS'
    assert [(row['goal_id'], row['status']) for row in case.records('goal_finished')] == [(parent_id, 'PASS')]
