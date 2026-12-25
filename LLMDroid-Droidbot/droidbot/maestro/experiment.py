"""Preregistered plans, bounded shared model accounting and isolated evaluation."""
import json
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

from .case_export import canonical_hash, contained_file, digest_file, write_json
from .oracle_agent import OracleGate
from .oracle_feedback import OracleRule, RuleChecker

GROUPS = ('B0', 'B1', 'M', 'A1', 'A2', 'A3')
DEFAULT_BUDGET = dict(seconds=300, events=40, model_calls=12, tokens=24000, replans=2)


class BudgetExceeded(RuntimeError):
    pass


class BudgetLedger:
    def __init__(self, limits=None, clock=time.monotonic):
        self.limits = dict(DEFAULT_BUDGET, **(limits or {}))
        if any(type(v) not in (int, float) or not 0 < v < float('inf') for v in self.limits.values()):
            raise ValueError('Budget limits must be finite and positive')
        self.clock, self.started = clock, clock()
        self.events = self.calls = self.tokens = self.replans = 0
        self.unknown_usage = 0
        self.requests = set()

    def check(self):
        if self.clock() - self.started >= self.limits['seconds']:
            raise BudgetExceeded('Goal time exhausted')
        if self.tokens >= self.limits['tokens']:
            raise BudgetExceeded('Token budget exhausted')

    def event(self):
        self.check()
        if self.events >= self.limits['events']:
            raise BudgetExceeded('Event budget exhausted')
        self.events += 1

    def call(self, request_id):
        self.check()
        if request_id in self.requests:
            raise ValueError('Duplicate model request; automatic retry prohibited')
        if self.calls >= self.limits['model_calls']:
            raise BudgetExceeded('Model call budget exhausted')
        self.requests.add(request_id)
        self.calls += 1

    def usage(self, input_tokens, output_tokens):
        if any(type(v) is not int or v < 0 for v in (input_tokens, output_tokens)):
            self.unknown_usage += 1
        else:
            self.tokens += input_tokens + output_tokens

    def metrics(self):
        return dict(elapsed_seconds=self.clock() - self.started, events=self.events,
                    model_calls=self.calls, known_tokens=self.tokens,
                    tokens=None if self.unknown_usage else self.tokens,
                    unknown_usage_calls=self.unknown_usage, replans=self.replans,
                    coverage=None, monetary_cost=None)

    def remaining(self):
        return dict(events_left=max(0, self.limits['events'] - self.events),
                    model_calls_left=max(0, self.limits['model_calls'] - self.calls),
                    tokens_left=None if self.unknown_usage else max(0, self.limits['tokens'] - self.tokens),
                    replans_left=max(0, self.limits['replans'] - self.replans),
                    seconds_left=max(0, self.limits['seconds'] - (self.clock() - self.started)))


class AccountedBackend:
    def __init__(self, backend, ledger, trace):
        self.backend, self.ledger, self.trace = backend, ledger, trace

    def complete(self, request):
        self.ledger.call(request.request_id)
        request = replace(request, payload=dict(request.payload, remaining_budget=self.ledger.remaining()))
        self.trace.write(request.role, 'request', request_id=request.request_id,
                         state_version=request.payload.get('state_version'))
        try:
            response = self.backend.complete(request)
        except Exception as error:
            self.ledger.usage(getattr(error, 'input_tokens', None), getattr(error, 'output_tokens', None))
            self.trace.write(request.role, 'request_failed', request_id=request.request_id,
                             error_type=type(error).__name__,
                             input_tokens=getattr(error, 'input_tokens', None),
                             output_tokens=getattr(error, 'output_tokens', None))
            raise
        self.ledger.usage(response.input_tokens, response.output_tokens)
        self.trace.write(request.role, 'response', request_id=request.request_id,
                         proposal=response.data, input_tokens=response.input_tokens,
                         output_tokens=response.output_tokens)
        if response.request_id != request.request_id:
            raise ValueError('Model response belongs to a different request')
        self.ledger.check()
        return response


def validate_goal(goal):
    required = {'goal_id', 'description', 'package', 'initial_state', 'reset', 'steps', 'budget'}
    if not required <= goal.keys() or not all(goal.get(k) for k in required):
        raise ValueError('Goal lacks frozen initial state, reset, steps or budget')
    ids = []
    for step in goal['steps']:
        if step['kind'] not in {'CLICK', 'TEXT', 'BACK', 'ENTER', 'LONG_PRESS', 'SWIPE_UP', 'SWIPE_DOWN'}:
            raise ValueError('Unsupported fixed-goal action')
        if step['kind'] != 'BACK' and bool(step.get('widget_id')) == bool(step.get('resource_id')):
            raise ValueError('A step requires exactly one stable target selector')
        rules = tuple(OracleRule(**r) for r in step['rules'])
        if not rules or not any(r.required for r in rules):
            raise ValueError('A step requires pre-registered public requirements')
        ids.extend(r.rule_id for r in rules)
        if step.get('value_ref') is not None and step.get('value') is not None:
            raise ValueError('Literal and reference are mutually exclusive')
    if len(ids) != len(set(ids)):
        raise ValueError('Rule IDs must be unique across a goal')
    BudgetLedger(goal['budget'])
    return goal


def build_matrix(goals, repeats=3):
    if type(repeats) is not int or repeats < 1:
        raise ValueError('Positive repeat count required')
    rows = []
    for goal in goals:
        validate_goal(goal)
        for group in GROUPS:
            if group == 'A2' and not goal.get('variable_target'):
                continue
            if group == 'A3' and not goal.get('template_eligible'):
                continue
            for repeat in range(1, repeats + 1):
                rows.append(dict(run_id=f'{goal["goal_id"]}-{group}-{repeat}', goal_id=goal['goal_id'],
                                 group=group, repeat=repeat, goal_sha256=canonical_hash(goal),
                                 app=goal['package'], budget_sha256=canonical_hash(goal['budget']),
                                 status='PLANNED'))
    return rows


def independent_evaluate(run_root, private_spec):
    """Private rules never enter Agent views. Evidence must exist on disk."""
    root = Path(run_root)
    manifest = json.loads((root / 'manifest.json').read_text(encoding='utf-8'))
    if private_spec['goal_id'] != manifest['goal_id']:
        raise ValueError('Independent evaluation goal mismatch')
    try:
        if 'sequence' in private_spec:
            case = json.loads(contained_file(root, 'case.json').read_text(encoding='utf-8'))
            sequence = private_spec['sequence']
            steps = case['steps']
            if not sequence or len(steps) != len(sequence):
                raise ValueError('Required action sequence incomplete')
            event_types = {'CLICK': 'touch', 'TEXT': 'set_text', 'BACK': 'key', 'ENTER': 'key'}
            for expected_step, actual in zip(sequence, steps):
                execution, action = actual['execution'], actual['action']
                event_path = contained_file(root, actual['event_ref'])
                event = json.loads(event_path.read_text(encoding='utf-8'))
                native = event['event']
                if (not execution['dispatched'] or execution['execution_status'] != 'OBSERVED'
                        or execution['action_id'] != actual['action_id']
                        or digest_file(event_path) != actual['event_sha256']
                        or action['kind'] != expected_step['kind']
                        or native.get('event_type') != event_types.get(expected_step['kind'])
                        or event['start_state'] != actual['start_state']
                        or event['stop_state'] != actual['stop_state']):
                    raise ValueError('Independent event sequence mismatch')
                if (expected_step.get('resource_id') is not None and
                        (native.get('view') or {}).get('resource_id') != expected_step['resource_id']):
                    raise ValueError('Independent native target mismatch')
        page_doc = json.loads(contained_file(root, 'final_snapshot.json').read_text(encoding='utf-8'))
        from .schemas import PageSnapshot, WidgetSnapshot
        page = PageSnapshot(page_doc['run_id'], page_doc['state_version'], page_doc['state_id'],
                            tuple(WidgetSnapshot(**w) for w in page_doc['widgets']))
        event_ref = page_doc['event_ref']
        event = json.loads(contained_file(root, event_ref).read_text(encoding='utf-8'))
        if event.get('stop_state') != page.state_id or page.run_id != manifest['run_id']:
            raise ValueError('Final observation not bound to real EventLog')
        rules = tuple(OracleRule(**r) for r in private_spec['rules'])
        contract = OracleGate().freeze(run_id=manifest['run_id'], goal_id=manifest['goal_id'],
                   action_id='independent-final', before_version=0, rules=rules,
                   confirmed_variables=private_spec.get('variables', {}).items())
        results = RuleChecker().evaluate(contract, page, action_id='independent-final',
                   dispatched=True, before_version=0, evidence_refs=(event_ref, 'final_snapshot.json'))
        status = RuleChecker.aggregate(contract, results)
        detail = [asdict(r) for r in results]
    except (KeyError, ValueError, OSError, TypeError):
        status, detail = 'UNKNOWN', []
    evaluation = dict(status=status, rules=detail, evaluator_version='maestro-b-independent/1',
                      private_spec_sha256=canonical_hash(private_spec),
                      timestamp=datetime.now(timezone.utc).isoformat())
    write_json(root / 'evaluation.json', evaluation)
    return evaluation


def summarize(matrix, runs_root):
    """All scheduled rows stay in denominator, including absent, ENV and UNKNOWN."""
    output = {}
    for group in GROUPS:
        planned = [r for r in matrix if r['group'] == group]
        if not planned:
            continue
        success = 0
        counts, tokens, elapsed, calls = {}, [], [], []
        false_pass = false_fail = replayed = replay_scheduled = generated_pass = 0
        generated_rules = executable_rules = consistent = consistency_total = 0
        recovery_runs = recovered = 0
        by_app = {}
        for row in planned:
            root = Path(runs_root) / row['run_id']
            def read(name):
                try:
                    return json.loads((root / name).read_text(encoding='utf-8'))
                except (ValueError, OSError):
                    return {}
            metrics, evaluation, replay = read('metrics.json'), read('evaluation.json'), read('replay.json')
            case, goal = read('case.json'), read('goal.json')
            status = metrics.get('status', 'NOT_RUN')
            counts[status] = counts.get(status, 0) + 1
            confirmed = evaluation.get('status') == 'PASS'
            success += confirmed
            app = row.get('app', 'UNSPECIFIED')
            app_counts = by_app.setdefault(app, dict(planned=0, independently_confirmed=0))
            app_counts['planned'] += 1
            app_counts['independently_confirmed'] += confirmed
            false_pass += status == 'PASS' and evaluation.get('status') == 'FAIL'
            false_fail += status == 'FAIL' and confirmed
            generated_pass += confirmed
            if confirmed and replay:
                replay_scheduled += 1
                replayed += replay.get('status') == 'PASS'
            tokens.append(metrics.get('tokens'))
            elapsed.append(metrics.get('elapsed_seconds'))
            calls.append(metrics.get('model_calls'))
            for step in case.get('steps', []):
                results = {r['rule_id']: r for r in step.get('results', [])}
                for rule in (step.get('oracle') or {}).get('rules', []):
                    generated_rules += 1
                    result = results.get(rule['rule_id'], {})
                    executable_rules += result.get('status') in {'PASS', 'FAIL'}
                    if rule['kind'] == 'value_equals_ref':
                        consistency_total += 1
                        consistent += result.get('status') == 'PASS'
            # Unexecuted registered variable checks remain UNKNOWN in the denominator.
            planned_checks = sum(r['kind'] == 'value_equals_ref' for s in goal.get('steps', []) for r in s['rules'])
            observed_checks = sum(r['kind'] == 'value_equals_ref' for s in case.get('steps', [])
                                  for r in (s.get('oracle') or {}).get('rules', []))
            consistency_total += max(0, planned_checks - observed_checks)
            recovered_failure = False
            try:
                trace = [json.loads(line) for line in (root / 'trace.jsonl').read_text(encoding='utf-8').splitlines()]
                recovered_failure = any(e.get('event') in {'path_failure', 'feedback'} and
                    (e.get('category') == 'DATA_FAILURE' or e.get('event') == 'path_failure') for e in trace)
                proposals = [json.loads(line) for line in (root / 'oracle_proposals.jsonl').read_text(encoding='utf-8').splitlines()]
                generated_rules += sum(e.get('generated_rules', 0) for e in proposals if e.get('event') == 'invalid')
            except (ValueError, OSError):
                pass
            recovery_runs += recovered_failure
            recovered += recovered_failure and confirmed
        def total(values):
            return sum(values) if all(isinstance(v, (int, float)) for v in values) else None
        output[group] = dict(planned=len(planned), independently_confirmed=success,
                  success_rate=success / len(planned), terminal_counts=counts,
                  tokens=total(tokens), model_calls=total(calls), elapsed_seconds=total(elapsed),
                  tokens_per_success=total(tokens) / success if success and total(tokens) is not None else None,
                  false_pass=false_pass, false_fail=false_fail,
                  generated_rules=generated_rules, executable_rules=executable_rules,
                  oracle_executable_rate=executable_rules / generated_rules if generated_rules else None,
                  consistency_checks=consistency_total, consistency_pass=consistent,
                  consistency_rate=consistent / consistency_total if consistency_total else None,
                  recoverable_runs=recovery_runs, recovered_runs=recovered,
                  recovery_rate=recovered / recovery_runs if recovery_runs else None,
                  by_app=by_app,
                  conditional_replay_rate=replayed / replay_scheduled if replay_scheduled else None,
                  end_to_end_replay_rate=replayed / len(planned),
                  replay_scheduled=replay_scheduled, replay_success=replayed)
    return output
