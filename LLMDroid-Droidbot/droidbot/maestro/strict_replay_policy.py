"""Native InputManager adapter for B's two-phase strict replay."""
import json
from pathlib import Path

from .case_export import StrictReplay, write_json
from .android_runtime import verified_event_ref


def replay_target_live(event, fresh):
    view = getattr(event, 'view', None)
    if not isinstance(view, dict):
        return True  # Explicit coordinate/key events are bound by the full state fingerprint.
    keys = ('resource_id', 'class', 'text', 'content_description', 'bounds')
    signature = lambda item: tuple(json.dumps(item.get(key), sort_keys=True) for key in keys)
    matches = [item for item in getattr(fresh, 'views', ())
               if item.get('visible') and item.get('enabled') and signature(item) == signature(view)]
    return len(matches) == 1


def create_strict_replay_policy(device, app, replay_output):
    from ..policy.input_policy import InputPolicy
    from ..input_event import InputEvent
    source = Path(replay_output)
    goal = json.loads((source / 'goal.json').read_text(encoding='utf-8'))

    class StrictPolicy(InputPolicy):
        def __init__(self):
            super().__init__(device, app)
            self.maestro_runtime = self
            self.replay = StrictReplay(source, initial_state=goal['initial_state'],
                                       evidence_root=app.output_dir)
            self.pending_event = None

        def start(self, manager):
            # No implicit launch or reset: restore the registered clean snapshot first.
            try:
                while manager.enabled and self.replay.status == 'ACTIVE':
                    event = self.generate_event()
                    if event is None:
                        break
                    manager.add_event(event)
            except Exception as error:
                self.replay.stop('UNKNOWN', f'Native replay exception ({type(error).__name__})')
            finally:
                if self.replay.status == 'ACTIVE':
                    self.replay.stop('UNKNOWN', 'Replay interrupted')
                write_json(Path(app.output_dir) / 'replay.json', self.replay.result())

        def generate_event(self):
            current = device.get_current_state()
            if current is None:
                return self.replay.stop('UNKNOWN', 'No real initial observation')
            data = self.replay.prepare(current.state_str)
            if data is None:
                return None
            try:
                event = InputEvent.from_dict(data)
                if event is None:
                    raise ValueError('Native factory rejected event')
            except Exception:
                return self.replay.stop('UNKNOWN', 'Unsupported native event')
            self.pending_event = event
            return event

        def owns_event(self, event):
            return event is self.pending_event

        def preflight(self, event, fresh):
            return (self.owns_event(event) and fresh is not None and self.replay.pending is not None
                    and fresh.state_str == self.replay.pending['start_state']
                    and replay_target_live(event, fresh))

        def on_event_result(self, event, log):
            if not self.owns_event(event):
                return
            self.pending_event = None
            if log is None or not log.dispatched or log.to_state is None:
                self.replay.stop('UNKNOWN', 'Replay dispatch uncertain or rejected')
                return
            ref = verified_event_ref(Path(app.output_dir), log)
            self.replay.acknowledge(log.to_state.state_str, ref, log.dispatched)

    return StrictPolicy()
