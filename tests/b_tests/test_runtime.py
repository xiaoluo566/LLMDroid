import json
from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from maestro.case_export import write_json
from maestro.decision_backend import CallableDecisionBackend, ModelResponse
from maestro.fixed_runtime import FixedGoalRuntime
from maestro.oracle_feedback import OracleRule
from maestro.schemas import PageSnapshot, WidgetSnapshot


def goal():
    return dict(goal_id='g', description='Public title goal', package='test.app', initial_state='before',
        reset={'snapshot': 'clean'}, reviewed=False, budget=dict(seconds=300, events=40,
        model_calls=12, tokens=24000, replans=2), template_eligible=True, steps=[dict(kind='TEXT',
        widget_id='title', value='hello', rules=[asdict(OracleRule('r', 'req', 'text_equals',
        'public_goal', expected='hello', widget_id='title'))])])


class ScriptedBackend:
    def __init__(self, invalid=False):
        self.requests, self.invalid = [], invalid

    def complete(self, req):
        self.requests.append(req)
        data = {'planner': {'step_index': 0}, 'data': {'value': 'hello'},
                'oracle': {'rule_ids': ['r'], 'evidence_requests': ['UI snapshot']},
                'single_agent': {'step_index': 0, 'value': 'hello', 'rule_ids': ['r']}}[req.role]
        return ModelResponse(req.request_id, {} if self.invalid else data, 20, 5)


def setup(tmp_path, group='M', spec=None, backend=None):
    b = backend or ScriptedBackend()
    runtime = FixedGoalRuntime(tmp_path, spec or goal(), {'run_id': 'run', 'goal_id': 'g', 'group': group}, b)
    return runtime, b


def snapshot(run, version, state):
    return PageSnapshot(run, version, state.state_str, (WidgetSnapshot('title', 'input', state.text),))


def send(runtime, tmp_path, *, text='hello', dispatched=True, callback=True, evidence=True):
    before = SimpleNamespace(state_str='before', text='')
    after = SimpleNamespace(state_str='after', text=text)
    event = SimpleNamespace(visit=lambda: None)
    with patch('maestro.fixed_runtime.snapshot_from_device', side_effect=snapshot), \
         patch('maestro.fixed_runtime.bind_event', return_value=event):
        result = runtime.prepare(before)
        if result is None:
            return None
        assert runtime.owns_event(event)
        assert runtime.prepare(before) is None
        assert runtime.preflight(event, before)
        if not callback:
            return event
        if evidence:
            write_json(tmp_path / 'events/event_e.json', dict(start_state='before', stop_state='after',
                        event=dict(event_type='set_text', text='hello')))
        log = SimpleNamespace(dispatched=dispatched, from_state=before, to_state=after, tag='e')
        runtime.on_event_result(event, log)
        runtime.on_event_result(event, log)  # must be idempotent
    return event


@pytest.mark.parametrize('group,roles', [('M', ['planner', 'data', 'oracle']),
    ('A1', ['planner', 'data', 'oracle']), ('A2', ['planner', 'data', 'oracle']),
    ('A3', ['planner', 'data']), ('B1', ['single_agent'])])
def test_full_loop_and_modes(tmp_path, group, roles):
    runtime, b = setup(tmp_path, group)
    send(runtime, tmp_path)
    assert runtime.status == 'PASS'
    assert [r.role for r in b.requests] == roles
    assert runtime.ledger.calls == len(roles)
    assert runtime.ledger.events == 1 and len(runtime.recorder.steps) == 1
    assert json.loads((tmp_path / 'metrics.json').read_text())['tokens'] == len(roles) * 25
    assert not (tmp_path / 'evaluation.json').exists()  # public PASS is not independent success


def test_uncertain_dispatch_never_repeats_write(tmp_path):
    runtime, _ = setup(tmp_path)
    event = send(runtime, tmp_path, callback=False)
    runtime.on_event_result(event, None)
    assert runtime.status == 'UNKNOWN' and runtime.uncertain_write
    assert runtime.prepare(SimpleNamespace()) is None
    assert len(runtime.recorder.steps) == 1


def test_stale_preflight_and_rejected_dispatch(tmp_path):
    runtime, _ = setup(tmp_path)
    event = send(runtime, tmp_path, callback=False)
    with patch('maestro.fixed_runtime.bind_event', side_effect=ValueError('stale')):
        assert not runtime.preflight(event, SimpleNamespace())
    runtime.on_event_result(event, SimpleNamespace(dispatched=False, to_state=None))
    assert runtime.status == 'BLOCKED'


def test_missing_eventlog_requests_one_readonly_observation_only_if_prior_evidence_exists(tmp_path):
    runtime, _ = setup(tmp_path)
    send(runtime, tmp_path, evidence=False)
    assert runtime.status == 'UNKNOWN'
    assert runtime.ledger.events == 1


def test_a1_terminates_recoverable_failure_and_m_recovers_input(tmp_path):
    spec = goal()
    spec['steps'][0]['generate'] = True
    runtime, _ = setup(tmp_path, 'M', spec)
    send(runtime, tmp_path, text='rejected')
    assert runtime.status == 'ACTIVE' and runtime.feedback['category'] == 'DATA_FAILURE'
    send(runtime, tmp_path)
    assert runtime.status == 'PASS' and runtime.ledger.events == 2
    other, _ = setup(tmp_path / 'a1', 'A1', spec)
    send(other, tmp_path / 'a1', text='rejected')
    assert other.status == 'FAIL'


def test_fixed_literal_failure_is_not_silently_rewritten(tmp_path):
    runtime, _ = setup(tmp_path)
    send(runtime, tmp_path, text='rejected')
    assert runtime.status == 'FAIL'


def test_variable_confirmation_and_a2_context_removal(tmp_path):
    spec = goal()
    spec['steps'][0]['confirm_variable'] = 'name'
    runtime, _ = setup(tmp_path, spec=spec)
    send(runtime, tmp_path)
    assert runtime.variables == {'name': 'hello'}
    other, b = setup(tmp_path / 'a2', 'A2', spec)
    send(other, tmp_path / 'a2')
    assert other.variables == {}
    assert all(r.payload.get('variables') == {} for r in b.requests)


def test_a2_reference_never_injects_private_truth(tmp_path):
    spec = goal()
    spec['steps'][0].pop('value')
    spec['steps'][0]['value_ref'] = 'name'
    runtime, b = setup(tmp_path, 'A2', spec)
    runtime._isolated_truth['name'] = 'secret-truth'
    send(runtime, tmp_path)
    assert runtime.status == 'PASS'
    assert runtime.recorder.steps[0]['action']['value'] == 'hello'
    assert runtime.recorder.steps[0]['action']['value_ref'] is None
    assert all('secret-truth' not in json.dumps(r.payload) for r in b.requests)
    assert all('value_ref' not in r.payload.get('step', {}) for r in b.requests)


def test_invalid_agent_and_budget_limits_stop_before_event(tmp_path):
    runtime, _ = setup(tmp_path, backend=ScriptedBackend(invalid=True))
    send(runtime, tmp_path)
    assert runtime.status == 'AGENT_FAILURE' and runtime.ledger.events == 0
    spec = goal()
    spec['budget']['model_calls'] = 1
    other, _ = setup(tmp_path / 'budget', spec=spec)
    send(other, tmp_path / 'budget')
    assert other.status == 'BUDGET_EXHAUSTED' and other.ledger.events == 0


def test_path_recovery_bounded_without_invented_device_actions(tmp_path):
    runtime, b = setup(tmp_path)
    empty = PageSnapshot('run', 1, 'before', ())
    with patch('maestro.fixed_runtime.snapshot_from_device', return_value=empty):
        for _ in range(4):
            runtime.prepare(SimpleNamespace())
    assert runtime.status == 'BLOCKED' and runtime.ledger.events == 0 and not b.requests


def test_wrong_initial_state_and_environment_failure(tmp_path):
    runtime, _ = setup(tmp_path)
    with patch('maestro.fixed_runtime.snapshot_from_device', return_value=PageSnapshot('run', 1, 'wrong')):
        runtime.prepare(SimpleNamespace())
    assert runtime.status == 'BLOCKED'
    other, _ = setup(tmp_path / 'env')
    other.prepare(None)
    assert other.status == 'ENV_FAILURE'


def test_a3_ineligible_and_invalid_group_rejected(tmp_path):
    spec = goal()
    spec['template_eligible'] = False
    with pytest.raises(ValueError):
        setup(tmp_path, 'A3', spec)
    with pytest.raises(ValueError):
        setup(tmp_path, 'B0')


def test_single_agent_requirement_id_is_not_accepted_as_rule_id(tmp_path):
    backend = CallableDecisionBackend(lambda r: ModelResponse(r.request_id, dict(
        step_index=0, value='hello', rule_ids=['req']), 10, 5))
    runtime, _ = setup(tmp_path, 'B1', backend=backend)
    send(runtime, tmp_path)
    assert runtime.status == 'AGENT_FAILURE' and runtime.ledger.events == 0
