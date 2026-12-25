"""Small real MiniMax/real-device engineering pilot; never a full main experiment."""
import argparse
import json
import subprocess
import sys
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'LLMDroid-Droidbot'))


def main():
    from loguru import logger
    logger.disable('androguard')
    from minimax_credentials_b import existing_minimax
    from droidbot.app import App
    from droidbot.device import Device
    from droidbot.input_event import IntentEvent
    from droidbot.input_manager import InputManager
    from droidbot.maestro.android_bridge import bind_event, snapshot_from_device
    from droidbot.maestro.case_export import canonical_hash, digest_file, write_json
    from droidbot.maestro.experiment import DEFAULT_BUDGET, independent_evaluate
    from droidbot.maestro.fixed_runtime import FixedGoalRuntime
    from droidbot.maestro.minimax_backend import MiniMaxBackend
    from droidbot.maestro.oracle_feedback import OracleRule
    from droidbot.maestro.schemas import ActionProposal, GoalState
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--device', default='emulator-5554')
    parser.add_argument('--model', required=True)
    parser.add_argument('--groups', nargs='+', choices=['M', 'B1', 'A1', 'A2', 'A3'], default=['M', 'B1'])
    args = parser.parse_args()
    out = Path(args.out).resolve()
    if out.exists():
        raise ValueError('Pilot output must be fresh; do not overwrite failures')
    out.mkdir(parents=True)
    cfg = existing_minimax()
    model_url = cfg.base_url.removesuffix('/v1') + '/anthropic'
    app = App(args.apk, str(out / 'bootstrap'))
    device = Device(args.device, is_emulator=True, output_dir=app.output_dir, grant_perm=True)
    manager = InputManager(device, app, 'none', False, 20, 2, 'time')
    manager.policy = SimpleNamespace(maestro_runtime=None, last_event=None, last_state=None)
    summaries = []
    def observe():
        state = device.get_current_state()
        if state is None:
            raise RuntimeError('Real DeviceState unavailable')
        return state, snapshot_from_device('bootstrap', 1, state)
    def click_observed(resource):
        state, page = observe()
        matches = [w for w in page.widgets if w.resource_id == resource and w.supports('CLICK')]
        if len(matches) != 1:
            return False
        action = ActionProposal('bootstrap-' + uuid4().hex, 'CLICK', matches[0].widget_id, 1)
        gs = GoalState('bootstrap', 'bootstrap', 1).with_pending_action(action)
        event = bind_event(action, state, page, gs)
        class Guard:
            def owns_event(self, candidate):
                return candidate is event
            def preflight(self, candidate, fresh):
                try:
                    bind_event(action, fresh, page, gs)
                    return candidate is event
                except (ValueError, KeyError):
                    return False
            def on_event_result(self, candidate, log):
                pass
        manager.policy.maestro_runtime = Guard()
        manager.add_event(event)
        manager.policy.maestro_runtime = None
        return True
    try:
        device.set_up()
        device.connect()
        manager.add_event(IntentEvent(app.get_start_intent()))
        # Bootstrap actions are separate native events, not hidden goal success.
        click_observed('org.wikipedia:id/fragment_onboarding_skip_button')
        for group in args.groups:
            device.output_dir = app.output_dir = str(out / 'bootstrap')
            manager.policy.maestro_runtime = None
            click_observed('org.wikipedia:id/nav_tab_search')
            state, page = observe()
            if not any(w.resource_id == 'org.wikipedia:id/nav_tab_reading_lists' and w.supports('CLICK')
                       for w in page.widgets):
                raise RuntimeError('Cannot establish observed Search -> Saved initial state')
            run_id = 'minimax-' + group.lower() + '-' + uuid4().hex[:10]
            run = out / run_id
            run.mkdir()
            device.output_dir = app.output_dir = str(run)
            state, page = observe()
            steps = []
            for index, (target, title) in enumerate([
                ('org.wikipedia:id/nav_tab_reading_lists', 'Saved'),
                ('org.wikipedia:id/nav_tab_search', 'Search'),
                ('org.wikipedia:id/nav_tab_reading_lists', 'Saved')]):
                rule = asdict(OracleRule(f'tab-{index}', f'tab-selected-{index}', 'text_equals',
                    'public_goal', expected=title,
                    resource_id='org.wikipedia:id/navigation_bar_item_large_label_view'))
                steps.append(dict(kind='CLICK', resource_id=target, rules=[rule]))
            goal = dict(goal_id='wiki-revisit-saved-pilot', description=(
                'Starting on Search, open Saved, return to Search, then reopen Saved. '
                'Verify the selected tab title after each action. This is a navigation pilot.'),
                package=app.package_name, initial_state=state.state_str,
                reset={'snapshot': 'OBSERVED_BOOTSTRAP_NOT_FROZEN_SNAPSHOT'},
                budget=dict(DEFAULT_BUDGET), steps=steps, template_eligible=True, reviewed=False)
            backend = MiniMaxBackend(cfg.api_key, args.model, model_url, max_tokens=2048)
            manifest = dict(run_id=run_id, goal_id=goal['goal_id'], group=group,
                started_at=datetime.now(timezone.utc).isoformat(),
                commit=subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip(),
                working_tree_dirty=True, model=args.model, configured_model=cfg.model,
                model_change_reason='Configured MiniMax-M2.7 retired by provider (2069)',
                protocol='MiniMax Anthropic-compatible', temperature=1, max_output_tokens=2048,
                effort=backend.effort, perception='shared-compact-v1',
                apk_sha256=digest_file(args.apk), device=args.device, python=sys.version,
                goal_sha256=canonical_hash(goal), budget_sha256=canonical_hash(goal['budget']),
                validation_kind='REAL_MINIMAX_REAL_DEVICE_PILOT', included_in_main_experiments=False,
                frozen_initial_snapshot=False, backend_version=digest_file(
                    ROOT / 'LLMDroid-Droidbot/droidbot/maestro/minimax_backend.py'),
                runtime_source_sha256=digest_file(ROOT / 'LLMDroid-Droidbot/droidbot/maestro/fixed_runtime.py'),
                oracle_source_sha256=digest_file(ROOT / 'LLMDroid-Droidbot/droidbot/maestro/oracle_agent.py'))
            runtime = FixedGoalRuntime(run, goal, manifest, backend)
            write_json(run / 'initial_snapshot.json', page)
            manager.policy.maestro_runtime = runtime
            while runtime.status == 'ACTIVE':
                state = device.get_current_state()
                event = runtime.prepare(state)
                if event is not None:
                    manager.add_event(event)
                elif runtime.status == 'ACTIVE':
                    time.sleep(0.1)
            private_rules = [asdict(OracleRule('private-selected-saved', 'final-tab', 'text_equals',
                    'registered_rule', expected='Saved',
                    resource_id='org.wikipedia:id/navigation_bar_item_large_label_view'))]
            sequence = [dict(kind=step['kind'], resource_id=step['resource_id']) for step in steps]
            evaluation = independent_evaluate(run, dict(goal_id=goal['goal_id'], rules=private_rules,
                                                       sequence=sequence))
            case = json.loads((run / 'case.json').read_text(encoding='utf-8'))
            write_json(run / 'provider_calls.json', backend.call_metadata)
            complete_sequence = (len(case['steps']) == 3 and all(
                s['execution']['dispatched'] and s['execution']['execution_status'] == 'OBSERVED'
                and s['action']['kind'] == 'CLICK' for s in case['steps']))
            evaluation['complete_registered_sequence'] = complete_sequence
            if not complete_sequence:
                evaluation['status'] = 'UNKNOWN'
            write_json(run / 'evaluation.json', evaluation)
            summary = dict(run_id=run_id, group=group, runtime_status=runtime.status,
                independent_status=evaluation['status'], model_calls=backend.calls,
                completed_actions=len(case['steps']), complete_sequence=complete_sequence,
                metrics=runtime.ledger.metrics(), reason=runtime.reason)
            summaries.append(summary)
            write_json(out / 'pilot_summary.json', dict(kind='REAL_MINIMAX_DEVICE_PILOT',
                model=args.model, main_experiment=False, runs=summaries))
            print(json.dumps(summary, ensure_ascii=True), flush=True)
    finally:
        device.disconnect()


if __name__ == '__main__':
    main()
