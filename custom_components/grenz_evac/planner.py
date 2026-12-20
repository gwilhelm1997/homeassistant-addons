"""Advisory only. Positive grid = import, positive battery = discharge."""
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

MAX_EV_W = 3 * 16 * 253  # Envelope of the supported vehicle preview.


@dataclass(frozen=True)
class Settings:
    model_kw: int = 22
    volts: int = 230
    min_a: int = 6
    max_a: int = 16
    reserve_w: int = 250
    start_s: int = 60
    dwell_s: int = 90
    cooldown_s: int = 300
    fixed_phases: int = 0
    # Gross surplus before reserve. Zero derives thresholds from settings.
    up_w: int = 0
    down_w: int = 0

    def __post_init__(self):
        if any(type(x) is not int or not 0 <= x <= 86400 for x in vars(self).values()):
            raise ValueError("expected nonnegative integer settings up to 86400")
        if (self.model_kw not in (11, 22) or self.fixed_phases not in (0, 1, 3)
                or not 207 <= self.volts <= 253 or not 6 <= self.min_a <= self.max_a <= 16
                or min(self.start_s, self.dwell_s, self.cooldown_s) < 1):
            raise ValueError("invalid model, phases, voltage, current or timing")
        if not self.minimum_three <= self.down < self.up:
            raise ValueError("three-phase thresholds must cover minimum and have hysteresis")

    @property
    def minimum_three(self):
        return self.reserve_w + 3 * self.min_a * self.volts

    @property
    def down(self):
        return self.down_w or self.minimum_three

    @property
    def up(self):
        return self.up_w or self.down + 2 * self.volts


@dataclass(frozen=True)
class Plan:
    phases: int
    amps: int
    watts: int
    reason: str
    remaining_s: float = 0


def valid(x):
    return type(x) in (float, int) and abs(x) < 1e12 and isfinite(x)


def export_priority(now, current, threshold, results, lookahead):
    """Check Predbat's compressed tariff steps, including the next poll."""
    if not (valid(current) and valid(threshold) and isinstance(results, Mapping)):
        raise ValueError("invalid export tariff")
    points = {}
    for key, rate in results.items():
        stamp = datetime.fromisoformat(key)
        if stamp.tzinfo is None or not valid(rate) or stamp.timestamp() in points:
            raise ValueError("invalid export interval")
        points[stamp.timestamp()] = rate
    end = now + lookahead
    if not points or min(points) > now or max(points) <= end:
        raise ValueError("incomplete export tariff")
    active = max(t for t in points if t <= now)
    return current >= threshold or any(
        rate >= threshold for t, rate in points.items() if active <= t <= end
    )


class Planner:
    def __init__(self, settings=Settings()):
        self.settings = settings
        self.mode = 0
        self.last = self.changed = None
        self.stop("initialising")

    def stop(self, reason, budget=None):
        # Keep the previous selection and cooldown across interruptions.
        self.running = False
        self.pending = None
        self.budget = budget
        return Plan(0, 0, 0, reason)

    def update(self, now, grid, battery, ev=0, *, headroom=None):
        if not valid(now) or (self.last is not None and now <= self.last):
            return self.stop("invalid or out-of-order time")
        if self.last is not None and now - self.last > 30:
            self.stop("sampling gap")
        self.last = now
        if (not all(valid(x) and abs(x) < 1e6 for x in (grid, battery, ev))
                or not 0 <= ev <= MAX_EV_W):
            return self.stop("invalid telemetry")
        s = self.settings
        if headroom is not None and (not valid(headroom) or headroom < s.min_a):
            return self.stop("phase import limit")
        gross = ev - grid - max(0, battery)
        self.budget = max(0, gross - s.reserve_w)
        if self.budget < (s.fixed_phases or 1) * s.min_a * s.volts:
            return self.stop("insufficient surplus", self.budget)
        threshold = s.down if self.mode == 3 else s.up
        target = s.fixed_phases or (3 if gross >= threshold else 1)
        remaining = 0
        if target != self.mode or not self.running:
            if not self.pending or self.pending[0] != target:
                self.pending = target, now
            switching = self.mode and target != self.mode
            delay = max(s.dwell_s if switching else 0, 0 if self.running else s.start_s)
            ready = self.pending[1] + delay
            if switching:
                ready = max(ready, self.changed + s.cooldown_s)
            remaining = max(0, ready - now)
            if not remaining:
                if target != self.mode:
                    self.mode, self.changed = target, now
                self.running = True
                self.pending = None
            elif not self.running or self.budget < self.mode * s.min_a * s.volts:
                self.running = False
                return Plan(0, 0, 0, "waiting for phase change" if switching
                            else "waiting for stable surplus", remaining)
        else:
            self.pending = None
        unit = self.mode * s.volts
        amps = min(s.max_a, int(self.budget // unit))
        if headroom is not None and amps > headroom:
            amps = int(headroom)
            return Plan(self.mode, amps, amps * unit, "phase import cap", remaining)
        return Plan(self.mode, amps, amps * unit,
                    "phase change pending" if remaining else "solar surplus", remaining)
