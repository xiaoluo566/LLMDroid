"""B-side frozen, evidence-bound rules. UI transitions are never business PASS."""
from dataclasses import dataclass
from typing import Optional

from .cooperation import Feedback

RULE_KINDS = frozenset({'widget_exists', 'text_equals', 'value_equals_ref', 'state_equals'})
SOURCES = frozenset({'public_goal', 'confirmed_variable', 'pre_observation', 'registered_rule'})


@dataclass(frozen=True)
class OracleRule:
    rule_id: str
    requirement_id: str
    kind: str
    expected_source: str
    expected: Optional[str] = None
    widget_id: Optional[str] = None
    resource_id: Optional[str] = None
    variable_ref: Optional[str] = None
    required: bool = True

    def __post_init__(self):
        if not self.rule_id or not self.requirement_id or self.kind not in RULE_KINDS:
            raise ValueError('Invalid rule ID, requirement or rule kind')
        if self.expected_source not in SOURCES or type(self.required) is not bool:
            raise ValueError('Untrusted expected source or required flag')
        if self.kind == 'state_equals':
            if not isinstance(self.expected, str) or not self.expected:
                raise ValueError('State rule requires an expected state')
        elif bool(self.widget_id) == bool(self.resource_id):
            raise ValueError('Use exactly one stable widget selector')
        if self.kind == 'value_equals_ref':
            if not self.variable_ref or self.expected is not None or self.expected_source != 'confirmed_variable':
                raise ValueError('Reference rule must use a confirmed variable')
        elif self.variable_ref is not None:
            raise ValueError('Unexpected variable reference')
        if self.kind == 'text_equals' and not isinstance(self.expected, str):
            raise ValueError('Text rule requires literal expected text')
        if self.kind == 'widget_exists' and self.expected is not None:
            raise ValueError('Existence rule cannot carry an expected value')


@dataclass(frozen=True)
class OracleResult:
    rule_id: str
    oracle_revision: int
    status: str
    observed: Optional[str]
    expected: Optional[str]
    evidence_refs: tuple[str, ...]
    reason: str


class RuleChecker:
    def evaluate(self, contract, page, *, action_id, dispatched, before_version,
                 evidence_refs=()):
        refs = tuple(evidence_refs)
        valid = (page is not None and page.run_id == contract.run_id
                 and before_version == contract.before_version
                 and page.state_version > before_version and dispatched
                 and action_id == contract.action_id and refs and all(refs))
        results = []
        for rule in contract.rules:
            expected = dict(contract.expected_values).get(rule.rule_id, rule.expected)
            status, observed, reason = 'UNKNOWN', None, 'Missing or mismatched execution evidence'
            if valid:
                if rule.kind == 'state_equals':
                    observed = page.state_id
                    status = 'PASS' if observed == expected else 'FAIL'
                else:
                    matches = [w for w in page.widgets if
                               (w.widget_id == rule.widget_id if rule.widget_id else
                                w.resource_id == rule.resource_id)]
                    if len(matches) == 1:
                        observed = matches[0].text
                        status = ('PASS' if rule.kind == 'widget_exists' or observed == expected else 'FAIL')
                    elif not matches and rule.kind == 'widget_exists':
                        status = 'FAIL'
                reason = 'Frozen rule evaluated' if status != 'UNKNOWN' else 'Target missing or ambiguous'
            results.append(OracleResult(rule.rule_id, contract.oracle_revision, status,
                                        observed, expected, refs, reason))
        return tuple(results)

    @staticmethod
    def aggregate(contract, results):
        required = {r.rule_id for r in contract.rules if r.required}
        by_id = {r.rule_id: r for r in results}
        if not required or len(by_id) != len(results) or not required <= by_id.keys():
            return 'UNKNOWN'
        chosen = [by_id[key] for key in required]
        if any(r.oracle_revision != contract.oracle_revision for r in chosen):
            return 'UNKNOWN'
        if any(r.status == 'FAIL' for r in chosen):
            return 'FAIL'
        return 'PASS' if all(r.status == 'PASS' for r in chosen) else 'UNKNOWN'


@dataclass(frozen=True)
class ClassifiedFeedback:
    category: str
    target_role: str
    reason: str
    evidence_refs: tuple[str, ...]

    def to_a_feedback(self, state, action_id):
        # BUG_CANDIDATE is intentionally kept outside A's current enum.
        if self.category == 'BUG_CANDIDATE':
            raise ValueError('Crash candidate needs independent review; never relabel as ENV')
        return Feedback(f'{action_id}:{self.category}:{state.state_version}', state.run_id,
                        state.goal_id, action_id, state.state_version, self.category,
                        self.reason, self.evidence_refs)


class FeedbackClassifier:
    def classify(self, *, evidence_refs=(), crash=False, environment=False, invalid=False,
                 path=False, input_rejected=False, conflict=False, status='UNKNOWN'):
        flags = [(crash, 'BUG_CANDIDATE', 'review'), (environment, 'ENV_FAILURE', 'control'),
                 (invalid, 'AGENT_FAILURE', 'agent'), (path, 'PATH_FAILURE', 'planner'),
                 (input_rejected, 'DATA_FAILURE', 'data'),
                 (conflict, 'CONSTRAINT_CONFLICT', 'planner')]
        for flag, category, role in flags:
            if flag:
                return ClassifiedFeedback(category, role, category, tuple(evidence_refs))
        category = 'BUG_CANDIDATE' if status == 'FAIL' else 'ORACLE_UNCERTAIN'
        return ClassifiedFeedback(category, 'review' if status == 'FAIL' else 'oracle',
                                  'Rule failure requires review' if status == 'FAIL' else 'Evidence incomplete',
                                  tuple(evidence_refs))
