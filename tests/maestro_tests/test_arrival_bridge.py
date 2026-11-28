"""RED contracts for the bounded live-page arrival bridge."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from . import test_android_arrival_runtime as fixture
from .test_maestro_navigation_arrival import NavigationArrivalTests, Mode, UtgBasedInputPolicy
from maestro.android_bridge import snapshot_from_device
from maestro.schemas import Budget


@pytest.fixture
def context():
    case = fixture.AndroidArrivalRuntimeTests()
    case.setUp()
    yield case
    case.doCleanups()


def bridge_planner(case, response):
    from maestro.arrival_bridge import ArrivalBridgePlanner
    case.backend.responses['arrival_bridge'] = response
    return ArrivalBridgePlanner(case.backend)


def test_planner_filters_unsafe_occluded_and_attempted_steps(context):
    from maestro.arrival_bridge import MAX_ARRIVAL_BRIDGE_STEPS
    assert MAX_ARRIVAL_BRIDGE_STEPS == 2
    controls = [fixture.view(name, text) for name, text in [
        ('open', 'Open'), ('cancel', 'Cancel'), ('save', 'Save'), ('delete', 'Delete'),
        ('apply', 'Apply'), ('cn_save', '??'), ('cn_delete', '??'), ('used', 'Used')]]
    controls += [dict(fixture.view('covered', 'Covered'), visible=False),
                 fixture.view('scroll', 'Scroll', scrollable=True)]
    snapshot = snapshot_from_device(context.runtime.run_id, 0, fixture.page(*controls))
    ids = {w.resource_id.rsplit('/', 1)[-1]: w.widget_id for w in snapshot.widgets}
    planner = bridge_planner(context, {'action': f"click:{ids['open']}"})
    outcome = planner.plan(context.runtime.run_id, snapshot, context.candidate(context.historical, 'goal', 'open goal'),
                           Budget(), 'bridge-1', attempted_steps=(f"click:{ids['used']}",))
    assert outcome.action == f"click:{ids['open']}"
    offered = context.backend.requests[-1].payload['actions']
    assert f"click:{ids['open']}" in offered
    assert any(item.startswith('swipe_') and ids['scroll'] in item for item in offered)
    assert 'covered' not in ids
    assert all(ids[name] not in ' '.join(offered) for name in
               ('cancel', 'save', 'delete', 'apply', 'cn_save', 'cn_delete', 'used'))


@pytest.mark.parametrize('answer', [None, 'click'])
def test_planner_parses_action_or_null(context, answer):
    raw = fixture.page(fixture.view('open', 'Open'))
    snapshot = snapshot_from_device(context.runtime.run_id, 0, raw)
    action = f'click:{snapshot.widgets[0].widget_id}' if answer else None
    planner = bridge_planner(context, {'action': action})
    outcome = planner.plan(context.runtime.run_id, snapshot, context.candidate(raw, 'goal', 'open goal'),
                           Budget(), 'bridge-1', attempted_steps=())
    assert outcome.action == action
    assert outcome.timed_out is False


@pytest.mark.parametrize('timeout_type', [TimeoutError, type('APITimeoutError', (Exception,), {})])
def test_planner_reports_timeout(context, timeout_type):
    raw = fixture.page(fixture.view('open', 'Open'))
    snapshot = snapshot_from_device(context.runtime.run_id, 0, raw)
    planner = bridge_planner(context, {})
    with patch.object(context.backend, 'complete', side_effect=timeout_type('timeout')):
        outcome = planner.plan(context.runtime.run_id, snapshot, context.candidate(raw, 'goal', 'open goal'),
                               Budget(), 'bridge-1', attempted_steps=())
    assert outcome.timed_out is True


def test_runtime_retries_timeout_and_caps_two_distinct_bridge_steps(context):
    from maestro.arrival_bridge import ArrivalBridgeOutcome
    candidate = context.candidate(context.historical, 'goal', 'open goal')
    assert context.select(candidate, current=context.live) == candidate
    planner = context.runtime.arrival_bridge_planner
    actions = [f'click:{candidate.target_widget_id}', f'swipe_up:{candidate.target_widget_id}']
    outcomes = [ArrivalBridgeOutcome(timed_out=True), ArrivalBridgeOutcome(action=actions[0]),
                ArrivalBridgeOutcome(action=actions[1])]
    with patch.object(planner, 'plan', side_effect=outcomes) as plan, \
         patch('maestro.android_runtime.bind_event', side_effect=[Mock(), Mock()]):
        assert context.runtime.plan_arrival_bridge(context.live) is not None
        assert context.runtime.plan_arrival_bridge(context.live) is not None
        assert context.runtime.plan_arrival_bridge(context.live) is None
    assert plan.call_count == 3
    assert actions[0] in plan.call_args.kwargs['attempted_steps']
    assert any(row['event'] == 'arrival_bridge_timeout_retry' for row in context.trace())


@pytest.mark.skipif(UtgBasedInputPolicy is None, reason='Native DroidBot dependencies unavailable')
@pytest.mark.parametrize('bridge_succeeds', [True, False])
def test_policy_bridges_exhausted_arrival_and_rechecks_anchor(context, bridge_succeeds):
    from droidbot.input_event import TouchEvent
    case = NavigationArrivalTests()
    case.setUp()
    runtime = case.policy.maestro_runtime = context.runtime
    event = TouchEvent(x=10, y=10)
    with patch.object(runtime, 'arrival_problem', side_effect=['goal_anchor_missing', None]), \
         patch.object(runtime, 'plan_arrival_bridge', create=True,
                      return_value=event if bridge_succeeds else None) as bridge, \
         patch.object(runtime, 'prepare', return_value=Mock()), \
         patch.object(runtime, 'block_navigation') as block:
        case.evolve()
        bridge.assert_called_once_with(case.policy._live_state)
        if bridge_succeeds:
            assert case.mode() == Mode.NAVIGATE
            assert case.policy._UtgBasedInputPolicy__resolve_new_action() is event
            case.evolve()
            assert case.mode() == Mode.TEST_FUNCTION
            block.assert_not_called()
        else:
            block.assert_called_once_with('goal_anchor_missing')
            assert case.mode() == Mode.EXPLORE
