"""Reactive editors opened by compact guidance and its follow-up clicks."""
from dataclasses import replace
from types import SimpleNamespace

import pytest

from . import test_android_arrival_runtime as fixture
from . import test_guidance_follow_up_runtime as follow_up
from maestro.android_bridge import snapshot_from_device
from maestro.decision_backend import ModelResponse
from maestro.schemas import Budget


def editor(fingerprint, *values, extra=()):
    fields = [fixture.view(f'detail_{i}', value, editable=True)
              for i, value in enumerate(values, 1)]
    return fixture.page(*fields, fixture.view('save_details', 'Save'), *extra,
                        fingerprint=fingerprint, index=3)


def snapshot(page, version):
    return snapshot_from_device('run', version, page)


def test_reactive_form_limits_input_to_two_fields():
    from maestro.reactive_form import MAX_FORM_INPUTS

    assert MAX_FORM_INPUTS == 2


@pytest.mark.parametrize('field_count', [1, 2])
def test_detects_new_form_without_cancel_button(field_count):
    from maestro.reactive_form import detect_reactive_form

    before = fixture.page(fixture.view('details', 'Edit details'), fingerprint='records')
    opened = editor('editor', *([''] * field_count))
    assert detect_reactive_form(snapshot(before, 0), snapshot(opened, 1)) is not None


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
