"""Versioned evidence packages and fail-closed replay, with no model calls."""
import hashlib
import json
from dataclasses import asdict, is_dataclass
from pathlib import Path

from .trace import JsonlTrace, _serializable

SCHEMA_VERSION = 'maestro-b/1'
TERMINALS = frozenset({'PASS', 'FAIL', 'UNKNOWN', 'BLOCKED', 'BUDGET_EXHAUSTED',
                       'ENV_FAILURE', 'AGENT_FAILURE'})
REPLAY_EVENTS = frozenset({'touch', 'set_text', 'long_touch', 'scroll', 'key', 'intent'})


def digest_file(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def canonical_hash(value):
    return hashlib.sha256(json.dumps(_serializable(value), ensure_ascii=False,
                                    sort_keys=True, allow_nan=False).encode('utf-8')).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(_serializable(value), ensure_ascii=False, indent=2,
                                    allow_nan=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def contained_file(root, reference):
    if not isinstance(reference, str) or not reference:
        raise ValueError('Missing evidence reference')
    root = Path(root).resolve()
    path = (root / reference).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('Evidence absent or outside run directory')
    return path


class RunRecorder:
    def __init__(self, root, manifest, goal):
        self.root = Path(root)
        if any((self.root / name).exists() for name in ('manifest.json', 'trace.jsonl', 'case.json')):
            raise ValueError('Run output must be fresh; never overwrite failed runs')
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest = dict(manifest, schema_version=SCHEMA_VERSION)
        self.goal, self.steps, self.finished = goal, [], False
        self.trace = JsonlTrace(self.root / 'trace.jsonl')
        self.proposals = JsonlTrace(self.root / 'oracle_proposals.jsonl')
        write_json(self.root / 'manifest.json', self.manifest)
        write_json(self.root / 'goal.json', goal)

    def record_step(self, *, action, execution, event_ref=None, oracle=None,
                    results=(), before=None, after=None):
        if self.finished or any(s['action_id'] == action.action_id for s in self.steps):
            raise ValueError('Duplicate callback or finished run')
        if execution.action_id != action.action_id:
            raise ValueError('Execution is bound to a different action')
        step = dict(action_id=action.action_id, action=_serializable(action),
                    execution=_serializable(execution), event_ref=event_ref,
                    oracle=_serializable(oracle), results=_serializable(results),
                    start_state=getattr(before, 'state_id', None),
                    stop_state=getattr(after, 'state_id', None))
        if event_ref is not None:
            event = contained_file(self.root, event_ref)
            step['event_sha256'] = digest_file(event)
        self.steps.append(step)
        self.trace.write('executor', 'execution', **step)

    def finish(self, status, reason, metrics=None):
        if status not in TERMINALS:
            raise ValueError('Unknown terminal status')
        if self.finished:
            return
        write_json(self.root / 'case.json', dict(schema_version=SCHEMA_VERSION,
                   run_id=self.manifest['run_id'], goal=self.goal, steps=self.steps,
                   status=status, reason=reason))
        write_json(self.root / 'metrics.json', dict(metrics or {}, status=status, reason=reason))
        self.trace.write('control', 'terminal', status=status, reason=reason)
        self.finished = True


class StrictReplay:
    """Two-phase prepare/ack; never seek, skip, replan, retry, or fabricate evidence."""
    def __init__(self, root, *, initial_state, evidence_root=None):
        self.root = Path(root)
        self.evidence_root = Path(evidence_root) if evidence_root else self.root
        case = json.loads((self.root / 'case.json').read_text(encoding='utf-8'))
        if case.get('schema_version') != SCHEMA_VERSION or not isinstance(case.get('steps'), list):
            raise ValueError('Unsupported case schema')
        self.steps, self.index, self.pending = case['steps'], 0, None
        self.initial_state, self.status, self.reason = initial_state, 'ACTIVE', ''
        self.evidence = []

    def stop(self, status, reason):
        self.status, self.reason, self.pending = status, reason, None
        return None

    def prepare(self, current_state):
        if self.status != 'ACTIVE' or self.pending is not None:
            return None
        if self.index == 0 and current_state != self.initial_state:
            return self.stop('FAIL', 'Initial state differs from registered clean initial state')
        if self.index >= len(self.steps):
            return self.stop('UNKNOWN', 'Empty or unacknowledged case')
        step = self.steps[self.index]
        if current_state != step['start_state']:
            return self.stop('FAIL', 'State mismatch; strict replay never seeks ahead')
        try:
            record = step['execution']
            if not record['dispatched'] or record['execution_status'] != 'OBSERVED':
                raise ValueError('Original action was not confirmed')
            path = contained_file(self.root, step.get('event_ref'))
            if digest_file(path) != step.get('event_sha256'):
                raise ValueError('Original EventLog hash mismatch')
            event = json.loads(path.read_text(encoding='utf-8'))
            if event['start_state'] != step['start_state'] or event['stop_state'] != step['stop_state']:
                raise ValueError('Original EventLog state mismatch')
            native = event['event']
            if native.get('event_type') not in REPLAY_EVENTS:
                raise ValueError('Unknown event type')
            if native['event_type'] == 'key' and native.get('name') not in {'BACK', 'ENTER', 'HOME'}:
                raise ValueError('Unsupported replay key')
        except (ValueError, KeyError, TypeError, OSError) as error:
            return self.stop('UNKNOWN', str(error))
        self.pending = step
        return native

    def acknowledge(self, after_state, evidence_ref, dispatched=True):
        if self.pending is None:
            raise ValueError('No pending replay action')
        try:
            evidence = json.loads(contained_file(self.evidence_root, evidence_ref).read_text(encoding='utf-8'))
            if (not dispatched or evidence.get('start_state') != self.pending['start_state']
                    or evidence.get('stop_state') != after_state):
                return self.stop('UNKNOWN', 'Replay dispatch or EventLog evidence mismatch')
        except (ValueError, OSError):
            return self.stop('UNKNOWN', 'Missing replay evidence')
        if after_state != self.pending['stop_state']:
            return self.stop('FAIL', 'Post-state mismatch')
        self.evidence.append(evidence_ref)
        self.index += 1
        self.pending = None
        if self.index == len(self.steps):
            self.stop('PASS', 'All recorded events replayed in order; business evaluation is separate')

    def result(self):
        return dict(status=self.status, reason=self.reason, replayed_steps=self.index,
                    total_steps=len(self.steps), evidence_refs=self.evidence,
                    business_success=None)
