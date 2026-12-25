from dataclasses import replace

import pytest

from maestro.decision_backend import CallableDecisionBackend, ModelResponse, ResponseFormatError
from maestro.oracle_agent import OracleAgent, OracleGate, model_widgets
from maestro.oracle_feedback import FeedbackClassifier, OracleRule, RuleChecker
from maestro.schemas import ActionProposal, GoalState, PageSnapshot, WidgetSnapshot


def rule(**kwargs):
    return OracleRule(**dict(dict(rule_id='r', requirement_id='public-1', kind='text_equals',
                          expected_source='public_goal', widget_id='title', expected='hello'), **kwargs))


def contract(rules=None, **kwargs):
    return OracleGate().freeze(**dict(dict(run_id='run', goal_id='goal', action_id='a',
          before_version=1, rules=rules or (rule(),)), **kwargs))


def page(text='hello', **kwargs):
    return PageSnapshot(**dict(dict(run_id='run', state_version=2, state_id='after',
                        widgets=(WidgetSnapshot('title', 'input', text),)), **kwargs))


def evaluate(c=None, p=None, **kwargs):
    return RuleChecker().evaluate(c or contract(), p or page(), **dict(dict(action_id='a',
            dispatched=True, before_version=1, evidence_refs=('events/real.json',)), **kwargs))


@pytest.mark.parametrize('kind', ['exec', 'python', 'ui_change', '', 'PASS'])
def test_rule_whitelist(kind):
    with pytest.raises(ValueError):
        rule(kind=kind)


@pytest.mark.parametrize('fields', [dict(rule_id=''), dict(requirement_id=''),
    dict(expected_source='post_observation'), dict(required='true'), dict(resource_id='id'),
    dict(widget_id=None), dict(expected=1), dict(variable_ref='x'),
    dict(kind='widget_exists'), dict(kind='state_equals', expected='')])
def test_rule_validation(fields):
    with pytest.raises(ValueError):
        rule(**fields)


@pytest.mark.parametrize('fields', [dict(action_id='wrong'), dict(dispatched=False),
    dict(before_version=2), dict(evidence_refs=()), dict(evidence_refs=('',))])
def test_evidence_missing_is_unknown(fields):
    assert evaluate(**fields)[0].status == 'UNKNOWN'


def test_wrong_run_unknown_and_mismatch_fail():
    assert evaluate(p=page(run_id='other'))[0].status == 'UNKNOWN'
    assert evaluate(p=page('bad'))[0].status == 'FAIL'
    assert evaluate()[0].status == 'PASS'


def test_missing_text_target_unknown():
    assert evaluate(p=page(widgets=()))[0].status == 'UNKNOWN'


def test_resource_selector_ambiguity_unknown():
    c = contract((rule(widget_id=None, resource_id='same'),))
    widgets = tuple(WidgetSnapshot(x, 'input', 'hello', 'same') for x in ('a', 'b'))
    assert evaluate(c, page(widgets=widgets))[0].status == 'UNKNOWN'


def test_exists_and_state():
    exists = rule(kind='widget_exists', expected=None)
    c = contract((exists,))
    assert evaluate(c)[0].status == 'PASS'
    assert evaluate(c, page(widgets=()))[0].status == 'FAIL'
    c = contract((rule(kind='state_equals', expected='after'),))
    assert evaluate(c)[0].status == 'PASS'


def test_confirmed_variable_freezes_value():
    r = rule(kind='value_equals_ref', expected_source='confirmed_variable',
             expected=None, variable_ref='name')
    with pytest.raises(ValueError):
        contract((r,))
    c = contract((r,), confirmed_variables=(('name', 'hello'),))
    assert evaluate(c)[0].status == 'PASS'
    assert evaluate(c, page('different'))[0].expected == 'hello'


def test_immutable_contract_and_no_relaxation():
    gate = OracleGate()
    args = dict(run_id='run', goal_id='goal', action_id='a', before_version=1, rules=(rule(),))
    first = gate.freeze(**args)
    assert gate.freeze(**args) == first
    with pytest.raises(ValueError):
        gate.freeze(**dict(args, rules=(rule(expected='different'),)))
    assert gate.freeze(**dict(args, run_id='new')).run_id == 'new'


@pytest.mark.parametrize('fields', [dict(rules=()), dict(rules=(rule(), rule())),
    dict(run_id=''), dict(before_version=-1), dict(evidence_requests=()),
    dict(evidence_requests=('',)), dict(rules=(rule(required=False),))])
def test_gate_rejects_invalid(fields):
    with pytest.raises(ValueError):
        OracleGate().freeze(**dict(dict(run_id='run', goal_id='goal', action_id='a',
                        before_version=1, rules=(rule(),)), **fields))


def test_all_required_aggregate():
    c = contract((rule(), rule(rule_id='r2')))
    results = evaluate(c)
    assert RuleChecker.aggregate(c, results) == 'PASS'
    assert RuleChecker.aggregate(c, results[:1]) == 'UNKNOWN'
    assert RuleChecker.aggregate(c, results + results) == 'UNKNOWN'
    assert RuleChecker.aggregate(c, (replace(results[0], oracle_revision=2), results[1])) == 'UNKNOWN'
    assert RuleChecker.aggregate(c, (replace(results[0], status='FAIL'), results[1])) == 'FAIL'
    assert RuleChecker.aggregate(c, (replace(results[0], status='UNKNOWN'), results[1])) == 'UNKNOWN'


def oracle_input():
    return GoalState('run', 'goal', 1), PageSnapshot('run', 1, 'before'), ActionProposal('a', 'TEXT', 'title', 1, value='hello')


def test_model_oracle_has_own_context_without_private_evaluator():
    calls = []
    def complete(req):
        calls.append(req)
        return ModelResponse(req.request_id, dict(rule_ids=['r'], evidence_requests=['UI snapshot']), 11, 5)
    rules, refs, response = OracleAgent(CallableDecisionBackend(complete)).propose(*oracle_input(), (rule(),))
    assert rules == (rule(),) and refs == ('UI snapshot',)
    assert calls[0].role == 'oracle'
    assert 'private_spec' not in calls[0].payload and response.input_tokens == 11


@pytest.mark.parametrize('data', [{}, dict(rule_ids=[], evidence_requests=['UI']),
    dict(rule_ids=['invented'], evidence_requests=['UI']),
    dict(rule_ids=['r', 'r'], evidence_requests=['UI']),
    dict(rule_ids=['r'], evidence_requests=[]), dict(rule_ids=['r'], evidence_requests=[2]),
    dict(rule_ids=['r'], evidence_requests=['UI'], status='PASS')])
def test_model_oracle_rejects_illegal_output_preserves_usage(data):
    backend = CallableDecisionBackend(lambda req: ModelResponse(req.request_id, data, 5, 3))
    with pytest.raises(ResponseFormatError) as e:
        OracleAgent(backend).propose(*oracle_input(), (rule(),))
    assert e.value.input_tokens == 5


def test_model_oracle_rejects_stale_and_bad_timeout():
    with pytest.raises(ValueError):
        OracleAgent(None, float('nan'))
    state, snapshot, action = oracle_input()
    with pytest.raises(ValueError):
        OracleAgent(None).propose(state, replace(snapshot, state_version=0), action, (rule(),))


@pytest.mark.parametrize('flag,category,role', [('crash', 'BUG_CANDIDATE', 'review'),
    ('environment', 'ENV_FAILURE', 'control'), ('invalid', 'AGENT_FAILURE', 'agent'),
    ('path', 'PATH_FAILURE', 'planner'), ('input_rejected', 'DATA_FAILURE', 'data'),
    ('conflict', 'CONSTRAINT_CONFLICT', 'planner')])
def test_feedback_routing(flag, category, role):
    f = FeedbackClassifier().classify(**{flag: True}, evidence_refs=('e',))
    assert (f.category, f.target_role) == (category, role)
    state = GoalState('run', 'goal', 2)
    if flag == 'crash':
        with pytest.raises(ValueError):
            f.to_a_feedback(state, 'a')
    else:
        assert f.to_a_feedback(state, 'a').category == category


def test_rule_failure_is_candidate_and_missing_is_uncertain():
    assert FeedbackClassifier().classify(status='FAIL').category == 'BUG_CANDIDATE'
    assert FeedbackClassifier().classify().category == 'ORACLE_UNCERTAIN'


def test_compact_shared_perception_preserves_evidence_without_execution_geometry():
    original = page(widgets=(WidgetSnapshot('title', 'input', 'hello', 'app:id/title',
                                           selected=True, checked=True, bounds=(0, 0, 10, 10)),))
    view = model_widgets(original)[0]
    assert view['id'] == 'title' and view['text'] == 'hello'
    assert view['resource_id'] == 'app:id/title' and view['selected'] and view['checked']
    assert 'TEXT' in view['actions']
    assert 'bounds' not in view and 'input_occluded' not in view
    assert original.widgets[0].bounds == (0, 0, 10, 10)
