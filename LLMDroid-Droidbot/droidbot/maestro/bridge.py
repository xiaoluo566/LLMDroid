"""Thin B adapter: reuse native page binding and the one InputManager pathway."""
from dataclasses import dataclass

from .android_bridge import bind_event, candidates_from_utg, snapshot_from_device
from .android_runtime import observed_record, verified_event_ref


@dataclass(frozen=True)
class NavigationResult:
    status: str
    steps: tuple = ()
    reason: str = ''


class DroidBotBridge:
    snapshot = staticmethod(snapshot_from_device)
    bind = staticmethod(bind_event)
    candidates = staticmethod(candidates_from_utg)
    execution_record = staticmethod(observed_record)
    event_reference = staticmethod(verified_event_ref)

    @staticmethod
    def navigation(utg, current, target, blocked_edges=()):
        if current is None or target is None:
            return NavigationResult('UNKNOWN', reason='Missing current or target state')
        if current.state_str == target.state_str:
            return NavigationResult('ARRIVED')
        steps = utg.get_navigation_steps(current, target)
        if not steps:
            return NavigationResult('UNREACHABLE')
        if steps[0][0].state_str != current.state_str:
            return NavigationResult('STALE', reason='UTG route does not start at current state')
        blocked = set(blocked_edges)
        for index, (source, _) in enumerate(steps):
            destination = steps[index + 1][0] if index + 1 < len(steps) else target
            if (source.state_str, destination.state_str) in blocked:
                return NavigationResult('BLOCKED', reason='Route contains a failed edge')
        return NavigationResult('READY', tuple(steps))
