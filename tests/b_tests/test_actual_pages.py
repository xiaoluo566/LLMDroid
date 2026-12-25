"""Recorded REAL pages; proposal construction is deterministic, no model claims."""
import hashlib
import json
from pathlib import Path

import pytest

from maestro.schemas import ActionProposal, GoalState, PageSnapshot, WidgetSnapshot
from maestro.trace import JsonlTrace

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'maestro_b' / 'native_pages'


@pytest.mark.parametrize('entry', json.loads((FIXTURES / 'provenance.json').read_text(encoding='utf-8')))
def test_five_actual_pages_accept_one_validated_proposal(entry):
    path = FIXTURES / entry['fixture']
    assert hashlib.sha256(path.read_bytes()).hexdigest() == entry['sha256']
    data = json.loads(path.read_text(encoding='utf-8'))
    data['widgets'] = tuple(WidgetSnapshot(**w) for w in data['widgets'])
    page = PageSnapshot(**data)
    candidates = [w for w in page.widgets if w.supports('CLICK')]
    assert candidates
    action = ActionProposal('schema-only-sample', 'CLICK', candidates[0].widget_id, page.state_version)
    state = GoalState(page.run_id, 'fixture-only', page.state_version).with_pending_action(action)
    assert state.pending_action_id == action.action_id
    assert entry['kind'] == 'ACTUAL_DEVICE_STATE' and not entry['human_reviewed']


def test_trace_redacts_credentials_in_model_output_text(tmp_path):
    trace = JsonlTrace(tmp_path / 'trace')
    row = trace.write('oracle', 'bad', proposal={'api_key': 'secret',
                      'reason': 'sk-abcdefghijklmnop Bearer abcdefghijklmnop'})
    assert row['proposal']['api_key'] == '[redacted]'
    assert 'abcdefghijklmnop' not in json.dumps(row)
