"""Opt-in wall-clock timings for the Android event loop."""

from contextlib import contextmanager
import os
from time import perf_counter


class PhaseTiming:
    def __init__(self, scope):
        self.scope = scope
        self.enabled = os.environ.get('DROIDBOT_TIMING') == '1'
        self.durations_ms = {}

    @contextmanager
    def measure(self, name):
        if not self.enabled:
            yield
            return
        start = perf_counter()
        try:
            yield
        finally:
            self.durations_ms[name] = (perf_counter() - start) * 1000

    def log(self, logger):
        durations = ' '.join(f'{name}={ms:.3f}ms' for name, ms in self.durations_ms.items())
        logger.info('[DroidBotTiming] %s %s', self.scope, durations)
