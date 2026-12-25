"""Native Saved-tab smoke with SCRIPTED proposals. Not a model/MAESTRO experiment."""
import argparse
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'LLMDroid-Droidbot'))


def main():
    from loguru import logger
    logger.disable('androguard')
    from droidbot.app import App
    from droidbot.device import Device
    from droidbot.input_event import IntentEvent
    from droidbot.input_manager import InputManager
    from droidbot.maestro.case_export import write_json
    from droidbot.maestro.decision_backend import ModelResponse
    from droidbot.maestro.experiment import DEFAULT_BUDGET, independent_evaluate
    from droidbot.maestro.fixed_runtime import FixedGoalRuntime
    from droidbot.maestro.oracle_feedback import OracleRule
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apk', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--device', default='emulator-5554')
    args = p.parse_args()
    out = Path(args.out).resolve()
    if out.exists():
        raise ValueError('Native smoke output must be fresh')
    app = App(args.apk, str(out))
    device = Device(args.device, is_emulator=True, output_dir=str(out), grant_perm=True)
    manager = InputManager(device, app, 'none', False, 5, 2, 'time')
    manager.policy = SimpleNamespace(maestro_runtime=None, last_event=None, last_state=None)
    runtime = None
    try:
        device.set_up()
        device.connect()
        manager.add_event(IntentEvent(app.get_start_intent()))
        before = device.get_current_state()
        rule = asdict(OracleRule('saved-visible', 'saved-page-marker', 'widget_exists',
                      'registered_rule', resource_id='org.wikipedia:id/menu_search_lists'))
        goal = dict(goal_id='native-saved-smoke', description='Open the observed Saved page',
            package=app.package_name, initial_state=before.state_str, reset={'snapshot': 'NOT_PREREGISTERED'},
            budget=DEFAULT_BUDGET, steps=[dict(kind='CLICK', resource_id='org.wikipedia:id/nav_tab_reading_lists', rules=[rule])])
        class Scripted:
            def complete(self, request):
                response = {'planner': {'step_index': 0}, 'data': {'value': None},
                    'oracle': {'rule_ids': ['saved-visible'], 'evidence_requests': ['UI snapshot']}}[request.role]
                return ModelResponse(request.request_id, response)  # No invented token usage.
        runtime = FixedGoalRuntime(out, goal, dict(run_id='native-no-model-smoke',
            goal_id=goal['goal_id'], group='M', validation_kind='SCRIPTED_BACKEND_REAL_DEVICE',
            included_in_main_experiments=False), Scripted())
        manager.policy.maestro_runtime = runtime
        event = runtime.prepare(before)
        if event is not None:
            manager.add_event(event)
        if runtime.observation:
            runtime.prepare(device.get_current_state())
        if runtime.status == 'ACTIVE':
            runtime.finish('UNKNOWN', 'Smoke did not establish completion')
        evaluation = independent_evaluate(out, dict(goal_id=goal['goal_id'], rules=[rule]))
        write_json(out / 'smoke_result.json', dict(status=runtime.status,
            independent_ui_check=evaluation['status'], device_events=runtime.ledger.events,
            actual_model_calls=0, proposal_adapter_calls=runtime.ledger.calls,
            kind='SCRIPTED_BACKEND_REAL_DEVICE', research_conclusion=None))
        print('Native smoke status:', runtime.status, '; independent UI check:', evaluation['status'])
    finally:
        device.disconnect()


if __name__ == '__main__':
    main()
