"""Capture real native DeviceState samples; optional actions use InputManager only.

Input JSON lines: {"kind":"CLICK","widget_id":"observed ID"}, or {"stop":true}.
No LLM, no agent simulation and no business-success claim.
"""
import argparse
import json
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
    from droidbot.maestro.android_bridge import bind_event, snapshot_from_device
    from droidbot.maestro.case_export import digest_file, write_json
    from droidbot.maestro.schemas import ActionProposal, GoalState
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apk', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--device', default='emulator-5554')
    p.add_argument('--commands', help='JSON array of observed action selectors; omitted means stdin JSONL')
    args = p.parse_args()
    output = Path(args.out).resolve()
    if output.exists():
        raise ValueError('Capture output must be new')
    output.mkdir(parents=True)
    app = App(args.apk, str(output))
    device = Device(args.device, is_emulator=True, output_dir=str(output), grant_perm=True)
    manager = InputManager(device, app, 'none', False, 20, 2, 'time')
    manager.policy = SimpleNamespace(maestro_runtime=None, last_event=None, last_state=None)
    version = 0
    def capture():
        nonlocal version
        state = device.get_current_state()
        if state is None:
            raise RuntimeError('Native DeviceState unavailable')
        state.save2dir()
        version += 1
        page = snapshot_from_device('native-capture', version, state)
        write_json(output / f'page_{version}.json', page)
        print(json.dumps(dict(page=version, state_id=page.state_id,
             activity=state.foreground_activity, widgets=[dict(id=w.widget_id, text=w.text,
             resource=w.resource_id, actions=[a.value for a in w.allowed_actions])
             for w in page.widgets]), ensure_ascii=True), flush=True)
        return state, page
    try:
        device.set_up()
        device.connect()
        manager.add_event(IntentEvent(app.get_start_intent()))
        state, page = capture()
        write_json(output / 'capture_manifest.json', dict(apk_sha256=digest_file(args.apk),
                   package=app.package_name, device=args.device, kind='NATIVE_NO_MODEL_SMOKE',
                   business_success=None))
        commands = (json.loads(Path(args.commands).read_text(encoding='utf-8')) if args.commands
                    else (json.loads(line) for line in sys.stdin))
        for command in commands:
            if command.get('stop'):
                break
            if command.get('observe'):
                state, page = capture()
                continue
            target = command.get('widget_id')
            if not target:
                matches = [w for w in page.widgets if
                    (not command.get('resource_id') or w.resource_id == command['resource_id'])
                    and (not command.get('text') or w.text == command['text'])
                    and w.supports(command['kind'])]
                if len(matches) != 1:
                    raise ValueError('Observed command selector is missing or ambiguous')
                target = matches[0].widget_id
            action = ActionProposal(f'capture-{version}', command['kind'], target,
                                    version, value=command.get('value'))
            goal_state = GoalState('native-capture', 'capture', version).with_pending_action(action)
            event = bind_event(action, state, page, goal_state)
            # Same preflight callback protocol as runtime; no ADB UI commands here.
            class CaptureGuard:
                def owns_event(self, e):
                    return e is event
                def preflight(self, e, fresh):
                    try:
                        bind_event(action, fresh, page, goal_state)
                        return e is event
                    except (ValueError, KeyError):
                        return False
                def on_event_result(self, e, log):
                    pass
            manager.policy.maestro_runtime = CaptureGuard()
            manager.add_event(event)
            state, page = capture()
    finally:
        device.disconnect()


if __name__ == '__main__':
    main()
