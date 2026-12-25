from dataclasses import asdict
from types import SimpleNamespace

import pytest

from maestro.bridge import DroidBotBridge
from maestro.case_export import canonical_hash, digest_file, write_json
from maestro.decision_backend import CallableDecisionBackend, ModelRequest, ModelResponse, ResponseFormatError
from maestro.experiment import (AccountedBackend, BudgetExceeded, BudgetLedger, build_matrix,
                                independent_evaluate, summarize, validate_goal)
from maestro.oracle_feedback import OracleRule
from maestro.schemas import PageSnapshot, WidgetSnapshot
from maestro.trace import JsonlTrace


def spec(number=0):
    return dict(goal_id=f'g{number}', description='Synthetic fixture, never an APK claim',
        package='fixture', initial_state='before', reset={'snapshot': 'fixture'},
        budget=dict(seconds=300, events=40, tokens=24000, model_calls=12, replans=2),
        variable_target=number < 2, template_eligible=number < 2,
        steps=[dict(kind='CLICK', widget_id='w', rules=[asdict(OracleRule('r', 'req',
                     'text_equals', 'public_goal', expected='saved', widget_id='w'))])])


def test_planned_matrix_is_84_and_not_results(tmp_path):
    matrix = build_matrix([spec(i) for i in range(6)])
    assert len(matrix) == 84 and all(r['status'] == 'PLANNED' for r in matrix)
    result = summarize(matrix, tmp_path)
    assert result['M']['planned'] == 18 and result['A2']['planned'] == 6
    assert result['M']['terminal_counts'] == {'NOT_RUN': 18}
    assert result['M']['tokens'] is None and result['M']['independently_confirmed'] == 0


def test_denominators_include_environment_and_unknown(tmp_path):
    matrix = build_matrix([spec()], 1)
    rows = [dict(matrix[0], run_id=x, group='M') for x in ('pass', 'env', 'unknown', 'missing')]
    write_json(tmp_path / 'pass/metrics.json', dict(status='PASS', tokens=10, elapsed_seconds=2, model_calls=1))
    write_json(tmp_path / 'pass/evaluation.json', dict(status='PASS'))
    write_json(tmp_path / 'pass/replay.json', dict(status='PASS'))
    write_json(tmp_path / 'env/metrics.json', dict(status='ENV_FAILURE'))
    write_json(tmp_path / 'unknown/metrics.json', dict(status='UNKNOWN'))
    result = summarize(rows, tmp_path)['M']
    assert result['planned'] == 4 and result['success_rate'] == .25
    assert result['conditional_replay_rate'] == 1 and result['end_to_end_replay_rate'] == .25
    assert result['tokens_per_success'] is None


def test_independent_evaluation_needs_real_eventlog_not_runtime_pass(tmp_path):
    private = dict(goal_id='g', rules=spec()['steps'][0]['rules'])
    write_json(tmp_path / 'manifest.json', dict(run_id='run', goal_id='g'))
    assert independent_evaluate(tmp_path, private)['status'] == 'UNKNOWN'
    page = PageSnapshot('run', 2, 'after', (WidgetSnapshot('w', 'label', 'saved'),))
    write_json(tmp_path / 'final_snapshot.json', dict(asdict(page), event_ref='events/e.json'))
    write_json(tmp_path / 'events/e.json', dict(start_state='before', stop_state='after'))
    assert independent_evaluate(tmp_path, private)['status'] == 'PASS'
    private['rules'][0]['expected'] = 'other'
    assert independent_evaluate(tmp_path, private)['status'] == 'FAIL'
    with pytest.raises(ValueError):
        independent_evaluate(tmp_path, dict(private, goal_id='wrong'))


@pytest.mark.parametrize('limits', [dict(seconds=0), dict(tokens=-1), dict(events=float('nan'))])
def test_budget_invalid(limits):
    with pytest.raises(ValueError):
        BudgetLedger(limits)


def test_account_calls_before_request_and_unknown_tokens(tmp_path):
    ledger = BudgetLedger(dict(model_calls=1))
    trace = JsonlTrace(tmp_path / 'trace.jsonl')
    backend = AccountedBackend(CallableDecisionBackend(lambda r: ModelResponse(r.request_id, {})), ledger, trace)
    backend.complete(ModelRequest('data', 'req', {}))
    assert ledger.calls == 1 and ledger.metrics()['tokens'] is None
    with pytest.raises(ValueError):
        backend.complete(ModelRequest('data', 'req', {}))
    with pytest.raises(BudgetExceeded):
        backend.complete(ModelRequest('data', 'req2', {}))


def test_bad_json_usage_is_preserved_and_failed_request_counts(tmp_path):
    def fail(request):
        raise ResponseFormatError('bad', 10, 5)
    ledger = BudgetLedger()
    backend = AccountedBackend(CallableDecisionBackend(fail), ledger, JsonlTrace(tmp_path / 'trace'))
    with pytest.raises(ResponseFormatError):
        backend.complete(ModelRequest('oracle', 'req', {}))
    assert ledger.calls == 1 and ledger.tokens == 15


def test_time_event_and_token_gates():
    clock = [0]
    ledger = BudgetLedger(dict(seconds=1, events=1, tokens=2), clock=lambda: clock[0])
    ledger.event()
    with pytest.raises(BudgetExceeded):
        ledger.event()
    ledger.usage(1, 1)
    with pytest.raises(BudgetExceeded):
        ledger.check()
    clock[0] = 2
    with pytest.raises(BudgetExceeded):
        ledger.check()


@pytest.mark.parametrize('mutation', ['steps', 'initial_state', 'reset'])
def test_goal_requires_preregistered_initial_state(mutation):
    goal = spec()
    goal.pop(mutation)
    with pytest.raises(ValueError):
        validate_goal(goal)


def test_navigation_uses_current_state_and_handles_failed_edges():
    calls = []
    a, b = SimpleNamespace(state_str='a'), SimpleNamespace(state_str='b')
    utg = SimpleNamespace(get_navigation_steps=lambda start, target: calls.append((start, target)) or [(a, 'event')])
    assert DroidBotBridge.navigation(utg, a, a).status == 'ARRIVED'
    assert DroidBotBridge.navigation(utg, None, b).status == 'UNKNOWN'
    assert DroidBotBridge.navigation(utg, a, b).status == 'READY' and calls == [(a, b)]
    assert DroidBotBridge.navigation(utg, a, b, [('a', 'b')]).status == 'BLOCKED'
    utg.get_navigation_steps = lambda *_: None
    assert DroidBotBridge.navigation(utg, a, b).status == 'UNREACHABLE'
    utg.get_navigation_steps = lambda *_: [(b, 'event')]
    assert DroidBotBridge.navigation(utg, a, b).status == 'STALE'


def test_independent_sequence_checks_actual_event_target_and_hash(tmp_path):
    write_json(tmp_path / 'manifest.json', dict(run_id='run', goal_id='g'))
    native = dict(event_type='touch', view={'resource_id': 'fixture:id/nav'})
    write_json(tmp_path / 'events/e.json', dict(start_state='before', stop_state='after', event=native))
    page = PageSnapshot('run', 2, 'after', (WidgetSnapshot('w', 'label', 'saved'),))
    write_json(tmp_path / 'final_snapshot.json', dict(asdict(page), event_ref='events/e.json'))
    step = dict(action_id='a', action={'kind': 'CLICK'},
        execution=dict(action_id='a', dispatched=True, execution_status='OBSERVED'),
        event_ref='events/e.json', event_sha256=digest_file(tmp_path / 'events/e.json'),
        start_state='before', stop_state='after')
    write_json(tmp_path / 'case.json', {'steps': [step]})
    private = dict(goal_id='g', rules=spec()['steps'][0]['rules'],
                   sequence=[dict(kind='CLICK', resource_id='fixture:id/nav')])
    assert independent_evaluate(tmp_path, private)['status'] == 'PASS'
    private['sequence'][0]['resource_id'] = 'fixture:id/wrong'
    assert independent_evaluate(tmp_path, private)['status'] == 'UNKNOWN'
    private['sequence'].append(dict(kind='CLICK'))
    assert independent_evaluate(tmp_path, private)['status'] == 'UNKNOWN'
