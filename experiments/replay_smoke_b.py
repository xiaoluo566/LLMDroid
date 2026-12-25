"""Replay an existing case on a real device; optional registered UI reset uses InputManager."""
import argparse
import sys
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
    from droidbot.maestro.android_bridge import snapshot_from_device, bind_event
    from droidbot.maestro.schemas import ActionProposal, GoalState
    from droidbot.maestro.strict_replay_policy import create_strict_replay_policy
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--apk', required=True)
    p.add_argument('--source', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--device', default='emulator-5554')
    p.add_argument('--reset-resource', help='Optional observed navigation control before strict replay')
    args = p.parse_args()
    out = Path(args.out).resolve()
    if out.exists():
        raise ValueError('Replay output must be fresh')
    app = App(args.apk, str(out))
    device = Device(args.device, is_emulator=True, output_dir=str(out), grant_perm=True)
    manager = InputManager(device, app, 'none', False, 5, 2, 'time')
    manager.policy = SimpleNamespace(maestro_runtime=None, last_event=None, last_state=None)
    try:
        device.set_up()
        device.connect()
        manager.add_event(IntentEvent(app.get_start_intent()))
        if args.reset_resource:
            state = device.get_current_state()
            page = snapshot_from_device('replay-reset', 1, state)
            matches = [w for w in page.widgets if w.resource_id == args.reset_resource and w.supports('CLICK')]
            if len(matches) != 1:
                raise ValueError('Reset target missing or ambiguous; no reset action sent')
            action = ActionProposal('reset', 'CLICK', matches[0].widget_id, 1)
            gs = GoalState('replay-reset', 'reset', 1).with_pending_action(action)
            event = bind_event(action, state, page, gs)
            class ResetGuard:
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
            manager.policy.maestro_runtime = ResetGuard()
            manager.add_event(event)
        manager.policy = create_strict_replay_policy(device, app, args.source)
        manager.policy.start(manager)
        print('Strict replay:', manager.policy.replay.result())
    finally:
        device.disconnect()


if __name__ == '__main__':
    main()
