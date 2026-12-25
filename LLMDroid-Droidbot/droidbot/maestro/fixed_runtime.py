"""B's opt-in fixed-goal runner, using A's contracts and original InputManager.

This is an experimental entry point, separate from A's dynamic exploration runtime.
Neither the agents nor this runtime send device events.
"""
import json
import os
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .android_bridge import bind_event, snapshot_from_device
from .android_runtime import observed_record, verified_event_ref
from .case_export import RunRecorder, canonical_hash, write_json
from .decision_backend import ModelRequest, ResponseFormatError
from .experiment import AccountedBackend, BudgetExceeded, BudgetLedger, validate_goal
from .oracle_agent import OracleAgent, OracleGate, model_widgets
from .oracle_feedback import FeedbackClassifier, OracleRule, RuleChecker
from .schemas import ActionKind, ActionProposal, GoalState


class FixedGoalRuntime:
    def __init__(self, output, goal, manifest, backend, *, clock=None):
        self.output, self.goal, self.group = Path(output), validate_goal(goal), manifest['group']
        if self.group not in {'B1', 'M', 'A1', 'A2', 'A3'}:
            raise ValueError('Fixed runner supports B1/M/A1/A2/A3; B0 uses original policy')
        if self.group == 'A3' and not goal.get('template_eligible'):
            raise ValueError('A3 is restricted to pre-registered template subset')
        self.recorder = RunRecorder(output, manifest, goal)
        self.ledger = BudgetLedger(goal['budget'], **({'clock': clock} if clock else {}))
        self.backend = AccountedBackend(backend, self.ledger, self.recorder.trace)
        self.gate, self.checker = OracleGate(), RuleChecker()
        self.run_id = manifest['run_id']
        self.index = self.version = self.sequence = 0
        self.variables, self.recoveries, self.processed = {}, {}, set()
        self._isolated_truth = {}  # Checker-only memory for A2; never put into Agent views or actions.
        self.pending, self.uncertain_write, self.canary_finished = None, False, False
        self.status, self.reason, self.feedback, self.observation = 'ACTIVE', '', None, None
        self.oracle = OracleAgent(self.backend)
        self.active_role = 'control'

    def finish(self, status, reason):
        if self.status != 'ACTIVE':
            return
        self.status, self.reason, self.canary_finished = status, reason, True
        metrics = self.ledger.metrics()
        self.recorder.manifest['ended_at'] = datetime.now(timezone.utc).isoformat()
        write_json(self.output / 'manifest.json', self.recorder.manifest)
        self.recorder.finish(status, reason, metrics)

    def owns_event(self, event):
        return self.pending is not None and event is self.pending[0]

    def _request(self, role, payload):
        self.active_role = role
        request_id = f'{self.run_id}:{self.sequence}:{role}'
        response = self.backend.complete(ModelRequest(role, request_id, payload,
                    timeout_seconds=min(30, self.goal['budget']['seconds'])))
        if not isinstance(response.data, dict):
            raise ValueError('Expected a JSON object')
        return response.data

    def _target(self, step, page):
        if step['kind'] == 'BACK':
            return 'android:back'
        matches = [w for w in page.widgets if
                   (w.widget_id == step.get('widget_id') if step.get('widget_id') else
                    w.resource_id == step.get('resource_id'))]
        if len(matches) != 1:
            raise LookupError('Fixed goal target missing or ambiguous on current page')
        return matches[0].widget_id

    def prepare(self, device_state):
        if self.status != 'ACTIVE' or self.pending:
            return None
        try:
            self.ledger.check()
            if device_state is None:
                self.finish('ENV_FAILURE', 'Device observation unavailable')
                return None
            activity = getattr(device_state, 'foreground_activity', None)
            if activity and activity.partition('/')[0] != self.goal['package']:
                self.finish('BLOCKED', 'Foreground is outside the registered test application')
                return None
            self.version += 1
            page = snapshot_from_device(self.run_id, self.version, device_state)
            if self.index == 0 and self.sequence == 0 and page.state_id != self.goal['initial_state']:
                self.finish('BLOCKED', 'Clean initial state does not match frozen goal')
                return None
            if self.observation:
                self._observe_only(page)
                return None
            if self.index >= len(self.goal['steps']):
                self.finish('UNKNOWN', 'No remaining step; completion not established')
                return None
            step = self.goal['steps'][self.index]
            widget_id = self._target(step, page)
            self.sequence += 1
            state = GoalState(self.run_id, self.goal['goal_id'], self.version,
                              variables=tuple(self.variables.items()) if self.group != 'A2' else (),
                              goal_description=self.goal['description'])
            rules = tuple(OracleRule(**r) for r in step['rules'])
            visible_step = dict(step)
            if self.group == 'A2':
                visible_step.pop('value_ref', None)
                visible_step.pop('confirm_variable', None)
                visible_step['rules'] = [{k: v for k, v in row.items()
                                         if k not in {'variable_ref', 'expected'}} for row in step['rules']]
            public = dict(run_id=self.run_id, goal_id=self.goal['goal_id'],
                 state_version=page.state_version, goal=self.goal['description'],
                 step_index=self.index, step=visible_step, widgets=model_widgets(page),
                 variables=dict(state.variables), feedback=self.feedback,
                 remaining_budget=self.ledger.metrics())
            if self.group == 'B1':
                proposal = self._request('single_agent', dict(public, instruction=(
                    'Plan this fixed step and propose action data and required rule IDs together. '
                    'Return exactly {"step_index":integer,"value":string or null,"rule_ids":[IDs]}. '
                    'Copy step.rules[*].rule_id into rule_ids in the same order; never copy requirement_id. '
                    'For non-TEXT actions value must be null. For TEXT use the exact literal or confirmed reference. '
                    'Use all required pre-registered rules and do not modify the fixed goal.')))
                if set(proposal) != {'step_index', 'value', 'rule_ids'}:
                    raise ValueError('Invalid Single-Agent output')
                ids = proposal['rule_ids']
                if not isinstance(ids, list) or ids != [r.rule_id for r in rules]:
                    raise ValueError('Single-Agent dropped or changed rules')
                value = proposal['value']
                planned_index = proposal['step_index']
            else:
                plan = self._request('planner', dict(public, instruction=(
                    'Plan the next step of this frozen goal. Return exactly {"step_index":integer}. '
                    'Use the given next step_index; do not skip or replace goals.')))
                if set(plan) != {'step_index'}:
                    raise ValueError('Invalid Planner output')
                planned_index = plan['step_index']
                data = self._request('data', dict(public, instruction=(
                    'Propose input for this fixed action. Return exactly {"value":string or null}. '
                    'For TEXT obey the literal, confirmed value_ref or input constraints. '
                    'Other actions require null. Never assert saving succeeded.')))
                if set(data) != {'value'}:
                    raise ValueError('Invalid Data output')
                value = data['value']
            if type(planned_index) is not int or planned_index != self.index:
                raise ValueError('Planner attempted to skip frozen step')
            expected = (self.variables.get(step.get('value_ref')) if step.get('value_ref')
                        and self.group != 'A2' else step.get('value'))
            if expected is not None and value != expected:
                raise ValueError('Data changed literal or confirmed variable')
            if step['kind'] == 'TEXT' and not isinstance(value, str):
                raise ValueError('TEXT requires a string')
            reference = step.get('value_ref') if self.group != 'A2' else None
            action = ActionProposal(f'{self.run_id}:a{self.sequence}', ActionKind(step['kind']),
                         widget_id, self.version, value=value if not reference else None,
                         value_ref=reference)
            state = state.with_pending_action(action)
            evidence = ('UI snapshot',)
            if self.group not in {'A3', 'B1'}:
                self.active_role = 'oracle'
                rules, evidence, _ = self.oracle.propose(state, page, action, rules,
                                                        hide_variables=self.group == 'A2')
            contract = self.gate.freeze(run_id=self.run_id, goal_id=self.goal['goal_id'],
                       action_id=action.action_id, before_version=self.version, rules=rules,
                       confirmed_variables=(self._isolated_truth.items() if self.group == 'A2'
                                            else state.variables), evidence_requests=evidence)
            self.recorder.proposals.write('oracle', 'frozen', contract=contract)
            event = bind_event(action, device_state, page, state)
            self.ledger.event()
            self.pending = (event, action, contract, page, state)
            self.recorder.trace.write('executor', 'validated', action=action)
            return event
        except BudgetExceeded as error:
            self.finish('BUDGET_EXHAUSTED', str(error))
        except ResponseFormatError:
            if self.active_role == 'oracle':
                self.recorder.proposals.write('oracle', 'invalid', generated_rules=1,
                                              reason='Malformed Oracle output counts as a non-executable rule')
            self.finish('AGENT_FAILURE', f'{self.active_role} output failed schema validation')
        except LookupError as error:
            count = self.recoveries.get('path', 0)
            if self.group == 'A1' or count >= self.goal['budget'].get('replans', 2):
                self.finish('BLOCKED', str(error))
            else:
                self.recoveries['path'] = count + 1
                self.ledger.replans += 1
                self.feedback = dict(category='PATH_FAILURE', reason=str(error))
                self.recorder.trace.write('planner', 'path_failure', recovery_count=count + 1)
                # No invented UTG edges; only observe again from the real next page.
        except Exception as error:
            self.finish('AGENT_FAILURE', f'Proposal rejected ({type(error).__name__})')
        return None

    def preflight(self, event, fresh):
        if not self.owns_event(event) or fresh is None or self.status != 'ACTIVE':
            return False
        try:
            self.ledger.check()
            _, action, _, page, state = self.pending
            bind_event(action, fresh, page, state)
            return True
        except (ValueError, KeyError, BudgetExceeded, OSError):
            return False

    def on_event_result(self, event, event_log):
        if not self.owns_event(event):
            return
        _, action, contract, before, state = self.pending
        if action.action_id in self.processed:
            return
        self.processed.add(action.action_id)
        self.pending = None
        after = None
        if event_log is not None and event_log.dispatched and event_log.to_state is not None:
            self.version += 1
            try:
                after = snapshot_from_device(self.run_id, self.version, event_log.to_state)
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.recorder.trace.write('executor', 'post_observation_failed',
                                          error_type=type(error).__name__)
        if event_log is None:
            from .schemas import ExecutionRecord
            record = ExecutionRecord(action.action_id, False, before.state_version, None, 'EXECUTION_UNKNOWN')
        else:
            record = observed_record(action.action_id, before.state_version, event_log,
                                     after.state_version if after else None)
        event_ref = None
        if after is not None and event_log.from_state is not None:
            event_ref = verified_event_ref(self.output, event_log)
        refs = (event_ref,) if event_ref else ()
        results = self.checker.evaluate(contract, after, action_id=action.action_id,
                      dispatched=record.dispatched, before_version=before.state_version, evidence_refs=refs)
        self.recorder.record_step(action=action, execution=record, event_ref=event_ref,
                                  oracle=contract, results=results, before=before, after=after)
        if record.execution_status == 'EXECUTION_UNKNOWN':
            self.uncertain_write = True
            self.finish('UNKNOWN', 'Dispatch uncertain; preserve pending evidence and never resend')
            return
        if not record.dispatched:
            self.finish('BLOCKED', 'Fresh preflight rejected stale or invalid device binding')
            return
        if after and event_ref:
            write_json(self.output / 'final_snapshot.json', dict(asdict(after), event_ref=event_ref))
        status = self.checker.aggregate(contract, results)
        if status == 'UNKNOWN' and self.group != 'A1' and event_ref:
            self.observation = (contract, action, before, event_ref)
            self.recorder.trace.write('oracle', 'observation_requested', evidence_requests=contract.evidence_requests)
            return
        self._resolve(status, action, results)

    def _observe_only(self, page):
        contract, action, before, event_ref = self.observation
        self.observation = None
        # Observation is explicitly indexed; it never sends another save/submit.
        path = f'states/observation_{self.version}.json'
        write_json(self.output / path, page)
        write_json(self.output / 'final_snapshot.json', dict(asdict(page), event_ref=event_ref,
                                                           observation_ref=path))
        results = self.checker.evaluate(contract, page, action_id=action.action_id,
                   dispatched=True, before_version=before.state_version, evidence_refs=(event_ref, path))
        self.recorder.trace.write('oracle', 'readonly_observation', results=results)
        self._resolve(self.checker.aggregate(contract, results), action, results)

    def _resolve(self, status, action, results):
        if status == 'PASS':
            step = self.goal['steps'][self.index]
            if step.get('confirm_variable'):
                name = step['confirm_variable']
                if (action.kind != ActionKind.TEXT or action.value is None
                        or not any(r.status == 'PASS' and r.expected == action.value for r in results)):
                    self.finish('UNKNOWN', 'Variable lacks matching frozen text confirmation')
                    return
                self._isolated_truth[name] = action.value
                if self.group != 'A2':
                    self.variables[name] = action.value
            self.index += 1
            self.feedback = None
            if self.index == len(self.goal['steps']):
                self.finish('PASS', 'All public required rules passed; independent evaluation still required')
        elif status == 'FAIL' and action.kind == ActionKind.TEXT and self.group != 'A1':
            count = self.recoveries.get(self.index, 0)
            if count < 2 and self.goal['steps'][self.index].get('generate'):
                self.recoveries[self.index] = count + 1
                self.feedback = dict(category='DATA_FAILURE', rejected_value=action.value,
                                     results=[{k: v for k, v in asdict(r).items()
                                               if self.group != 'A2' or k != 'expected'} for r in results])
                self.recorder.trace.write('data', 'feedback', **self.feedback)
                return
            self.finish('FAIL', 'Input rejected; fixed literal cannot silently change')
        else:
            feedback = FeedbackClassifier().classify(status=status)
            self.recorder.trace.write('control', 'feedback', feedback=feedback)
            self.finish(status, feedback.reason)


def create_fixed_policy(device, app):
    """Constructed only when explicitly selecting -policy maestro_fixed."""
    from ..policy.input_policy import InputPolicy, InputInterruptedException
    from ..input_event import IntentEvent
    goal = json.loads(Path(os.environ['MAESTRO_GOAL_FILE']).read_text(encoding='utf-8'))
    manifest = json.loads(Path(os.environ['MAESTRO_MANIFEST_FILE']).read_text(encoding='utf-8'))
    if os.environ.get('MAESTRO_PROVIDER') == 'minimax':
        from .minimax_backend import MiniMaxBackend
        base = os.environ.get('MINIMAX_BASE_URL', 'https://api.minimaxi.com/anthropic').rstrip('/')
        base = base.removesuffix('/v1')
        if not base.endswith('/anthropic'):
            base += '/anthropic'
        backend = MiniMaxBackend(os.environ['MINIMAX_API_KEY'], os.environ['MAESTRO_MODEL'], base,
                    max_tokens=int(os.environ.get('MINIMAX_MAX_OUTPUT_TOKENS', '2048')),
                    effort=os.environ.get('MINIMAX_EFFORT', 'low'))
    else:
        from .decision_backend import OpenAICompatibleBackend
        from openai import OpenAI
        client = OpenAI(api_key=os.environ['OPENAI_API_KEY'], base_url=os.environ.get('OPENAI_BASE_URL'),
                        max_retries=0, timeout=30)
        backend = OpenAICompatibleBackend(client, os.environ['MAESTRO_MODEL'])

    class FixedPolicy(InputPolicy):
        def __init__(self):
            super().__init__(device, app)
            self.maestro_runtime = None

        def start(self, manager):
            # Registered snapshot restoration is the batch runner's responsibility.
            # Native launch still goes through InputManager/EventLog, before timing the Goal.
            manager.add_event(IntentEvent(app.get_start_intent()))
            self.maestro_runtime = FixedGoalRuntime(app.output_dir, goal, manifest, backend)
            try:
                while manager.enabled and not self.maestro_runtime.canary_finished:
                    event = self.maestro_runtime.prepare(device.get_current_state())
                    if event is not None:
                        manager.add_event(event)
            except KeyboardInterrupt:
                self.maestro_runtime.finish('UNKNOWN', 'Interrupted; no automatic write retry')
                raise
            except Exception as error:
                self.maestro_runtime.finish('ENV_FAILURE', f'Native execution failed ({type(error).__name__})')
                raise
            finally:
                if self.maestro_runtime.status == 'ACTIVE':
                    self.maestro_runtime.finish('UNKNOWN', 'Input manager stopped')

        def generate_event(self):
            raise InputInterruptedException('Use the bounded fixed-goal loop')

    return FixedPolicy()
