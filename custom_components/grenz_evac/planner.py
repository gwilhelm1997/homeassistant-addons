"""Advisory only. Positive grid = import, positive battery = discharge."""
from dataclasses import dataclass
from math import isfinite, floor


@dataclass(frozen=True)
class Plan:
    phases: int
    amps: int
    watts: int
    reason: str


class Planner:
    def __init__(self):
        self.mode = 0
        self.pending = None
        self.last = None
        self.changed = None

    def stop(self, reason):
        self.mode = 0
        self.pending = self.changed = None
        return Plan(0, 0, 0, reason)

    def update(self, now, grid, battery, ev=0, volts=230):
        if self.last is not None and not 0 <= now - self.last <= 30:
            self.stop("sampling gap")
        self.last = now
        if not all(isinstance(x, (float,int)) and isfinite(x) and abs(x)<1e6
                   for x in (grid,battery,ev,volts)) or ev < 0 or not 207 <= volts <= 253:
            return self.stop("invalid telemetry")
        # Meter includes the running charger. Never count battery discharge as PV.
        available = ev - grid - max(0, battery) - 250
        if available < 6 * volts:
            return self.stop("insufficient surplus")
        target = 3 if available >= 20 * volts else 1
        if self.mode == 3 and available >= 18 * volts:
            target = 3
        if target != self.mode:
            if not self.pending or self.pending[0] != target:
                self.pending = target, now
            held = now - self.pending[1]
            cooldown = self.changed is not None and now - self.changed < 300
            if held >= (90 if self.mode else 60) and not cooldown:
                self.mode, self.changed, self.pending = target, now, None
            elif not self.mode or available < self.mode * 6 * volts:
                return Plan(0,0,0,"waiting for stable surplus or phase cooldown")
        else:
            self.pending = None
        amps = min(16, floor(available / (self.mode * volts)))
        return Plan(self.mode, amps, round(amps * volts * self.mode),
                    "phase change pending" if self.pending else "solar surplus")
