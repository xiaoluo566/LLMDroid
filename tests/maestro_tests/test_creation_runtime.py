"""Live page stages for a creation goal originally planned as a single click."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'LLMDroid-Droidbot' / 'droidbot'))
from maestro.android_bridge import CandidatePool, snapshot_from_device
from maestro.android_runtime import AndroidRuntime
from maestro.decision_backend import FakeDecisionBackend, ModelResponse
from maestro.goal_selection import GoalCandidate


def widget(resource, label, kind='Button', **attrs):
    return dict(resource_id=f'example.app:id/{resource}', text=label, visible=True, enabled=True,
                clickable=kind != 'TextView', editable=kind == 'EditText',
                bounds=[[0, 0], [60, 60]], **{'class': f'android.widget.{kind}'}) | attrs


def page(state, *widgets):
    return SimpleNamespace(foreground_activity='example.app/.Main', state_str=state,
                           get_id=lambda: 1, views=list(widgets))


class CreationBackend(FakeDecisionBackend):
    def complete(self, request):
        self.requests.append(request)
        payload = request.payload
        if request.role == 'goal_selection':
            result = {'candidate_id': 'c1', 'subgoals': [f'click:{self.anchor}']}
        elif request.role == 'oracle':
            action = payload['action']
            result = {'kind': 'text_equals' if action['kind'] == 'TEXT' else 'ui_change',
                      'widget_id': action['widget_id']}
        elif request.role == 'data':
            widget_id, name = payload['current_subgoal'].removeprefix('generate:').split('=')
            assert payload['constraints']['min_length'] == '1'
            result = {'variable': {'name': name, 'value': 'Test Label'},
                      'action': {'kind': 'TEXT', 'widget_id': widget_id, 'value': 'Test Label'}}
        else:
            raise AssertionError(request.role)
        return ModelResponse(request.request_id, result)


@pytest.fixture
def scenario(tmp_path):
    before = page('list', widget('tag_add', '新建标签'), widget('tag_title', 'Other', 'TextView'))
    backend = CreationBackend()
    runtime = AndroidRuntime(SimpleNamespace(output_dir=tmp_path, package_name='example.app'), backend)
    observed = snapshot_from_device(runtime.run_id, 0, before)
    backend.anchor = observed.widgets[0].widget_id
    candidate = GoalCandidate(runtime.run_id, 'c1', '1', 'create a new tag', 'states/state_1.json',
                              '1', observed.widgets, backend.anchor)
    with patch('maestro.android_runtime.read_candidate_pool', return_value=CandidatePool((), (candidate,))):
        assert runtime.select(SimpleNamespace(clusters=()))
    (tmp_path / 'events').mkdir()

    def execute(start, end, tag):
        touch = lambda view: SimpleNamespace(get_views=lambda: [view])
        text = lambda view, text: SimpleNamespace(get_views=lambda: [view], text=text)
        with patch('maestro.android_bridge._event_classes', return_value=(touch, text)):
            event = runtime.prepare(start)
        assert event is not None
        (tmp_path / 'events' / f'event_{tag}.json').write_text(json.dumps({
            'start_state': start.state_str, 'stop_state': end.state_str,
        }), encoding='utf-8')
        runtime.on_event_result(event, SimpleNamespace(to_state=end, from_state=start, dispatched=True,
                                                        tag=tag, device=None))
        return event

    def read_trace():
        return [json.loads(line) for line in (tmp_path / 'maestro-trace.jsonl').read_text(
            encoding='utf-8').splitlines()]

    def form(state, value='名称*', *, title='新标签', save='保存', duplicate=False):
        fields = [widget('input_tag_field', value, 'EditText')]
        if duplicate:
            fields.append(widget('additional_name', '', 'EditText'))
        return page(state, widget('title', title, 'TextView'), *fields,
                    widget('positive', save), widget('negative', '取消'))

    return runtime, backend, before, execute, read_trace, form


@pytest.mark.parametrize('result', ['created', 'closed_without_result', 'created_but_still_in_form'])
def test_live_form_continues_original_goal_through_data_and_save(scenario, result):
    runtime, backend, before, execute, read_trace, form = scenario
    goal_id = runtime.state.goal_id
    opened, filled = form('form'), form('typed', 'Test Label')
    if result == 'created':
        result_page = page('saved', *before.views, widget('tag_result', 'Test Label', 'TextView'))
    elif result == 'created_but_still_in_form':
        result_page = page('still-open', *filled.views, widget('tag_result', 'Test Label', 'TextView'))
    else:
        result_page = before

    execute(before, opened, 'open')
    assert runtime.state.goal_id == goal_id
    assert runtime.state.current_subgoal.startswith('generate:')
    assert not any(r['event'] == 'goal_finished' for r in read_trace())
    assert execute(opened, filled, 'type').text == 'Test Label'
    assert runtime.state.current_subgoal.startswith('click:')
    execute(filled, result_page, 'save')

    trace = read_trace()
    expected = 'PASS' if result == 'created' else 'UNKNOWN'
    assert [r['status'] for r in trace if r['event'] == 'goal_finished'] == [expected]
    assert [r['action']['kind'] for r in trace if r['event'] == 'action_proposed'] == ['CLICK', 'TEXT', 'CLICK']
    assert len([r for r in backend.requests if r.role == 'data']) == 1
    assert not any(r.role == 'goal_oracle' for r in backend.requests)


@pytest.mark.parametrize('options', [{'duplicate': True}, {'title': '新任务'}, {'save': '删除'}])
def test_ambiguous_or_unrelated_form_is_not_typed_into(scenario, options):
    runtime, backend, before, execute, read_trace, form = scenario
    execute(before, form('form', **options), 'open')
    assert runtime.state is None
    assert [r['status'] for r in read_trace() if r['event'] == 'goal_finished'] == ['UNKNOWN']
    assert not any(r.role == 'data' for r in backend.requests)


def test_changed_form_after_planning_cannot_accept_input(scenario):
    runtime, backend, before, execute, read_trace, form = scenario
    execute(before, form('form'), 'open')
    assert runtime.prepare(form('different', title='新任务')) is None
    assert [r['status'] for r in read_trace() if r['event'] == 'goal_finished'] == ['UNKNOWN']
    assert not any(r.role == 'data' for r in backend.requests)


def test_creation_without_a_new_form_keeps_existing_goal_verification(scenario):
    runtime, backend, before, execute, read_trace, _ = scenario
    execute(before, page('direct', *before.views, widget('result', 'New label', 'TextView')), 'direct')
    assert any(request.role == 'goal_oracle' for request in backend.requests)
    assert not any(row['event'] == 'stage_planned' for row in read_trace())
    assert runtime.state is None


def test_preflight_rejects_save_if_value_changes_without_changing_hash(scenario):
    runtime, _, before, execute, _, form = scenario
    opened, filled = form('form'), form('typed', 'Test Label')
    execute(before, opened, 'open')
    execute(opened, filled, 'type')
    touch = lambda view: SimpleNamespace(get_views=lambda: [view])
    with patch('maestro.android_bridge._event_classes', return_value=(touch, None)):
        event = runtime.prepare(filled)
        assert runtime.preflight(event, filled)
        assert not runtime.preflight(event, form('typed', 'Different'))
