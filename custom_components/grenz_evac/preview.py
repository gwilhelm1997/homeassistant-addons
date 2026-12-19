"""Timestamped meter boundary shared by Home Assistant and offline replay."""
from dataclasses import dataclass

from .planner import Planner, Settings, valid


@dataclass(frozen=True)
class Reading:
    value: float
    stamp: float
    unit: str = "W"
    retained: bool = False

    def watts(self):
        if self.retained or self.unit not in ("W", "kW") or not valid(self.value):
            raise ValueError("invalid or retained power")
        return self.value * (1000 if self.unit == "kW" else 1)


@dataclass(frozen=True)
class Charger:
    plugged: bool
    mode: int
    currents: tuple
    stamp: float

    def check(self, watts):
        if self.plugged is not True:
            raise ValueError("disconnected")
        if (self.mode not in (1, 3) or len(self.currents) != 3
                or not all(valid(x) and 0 <= x <= 16 for x in self.currents)):
            raise ValueError("unknown charger feedback")
        active = sum(x >= 0.3 for x in self.currents)
        total = sum(self.currents)
        if ((active and active != self.mode) or (watts > 0) != bool(active)
                or not 207 * total <= watts <= 253 * total):
            raise ValueError("conflicting phase feedback")


class Preview:
    def __init__(self, settings=Settings()):
        self.planner = Planner(settings)
        self.stamps = None
        self.values = None
        self.age = None

    def reject(self, reason):
        self.values = None
        return self.planner.stop(reason)

    def sample(self, now, grid, battery, ev, charger=None):
        self.age = None
        try:
            readings = (grid, battery, ev)
            stamps = tuple(r.stamp for r in readings)
            if charger is not None:
                stamps += (charger.stamp,)
            if not all(valid(t) for t in (now, *stamps)):
                raise ValueError("invalid timestamp")
            self.age = now - min(stamps)
            if max(stamps) > now or self.age > 60 or max(stamps) - min(stamps) > 15:
                raise ValueError("stale, future or unsynchronised sources")
            if self.stamps and any(a <= b for a, b in zip(stamps, self.stamps)):
                raise ValueError("waiting for new measurements")
            self.stamps = stamps
            self.values = tuple(r.watts() for r in readings)
            if charger is not None:
                charger.check(self.values[2])
            if self.values[2] < 0 or any(abs(x) >= 1e6 for x in self.values):
                raise ValueError("invalid power range")
            return self.planner.update(now, *self.values)
        except (AttributeError, TypeError, ValueError) as error:
            return self.reject(str(error) or "missing telemetry")


def scenario(elapsed, now):
    """Repeat a synthetic solar day in 20 minutes. No network or HA states."""
    t = int(elapsed) % 1200
    gross = 0 if t < 30 else 3100 if t < 200 else 7800 if t < 700 else 2900
    if 140 <= t < 160:
        gross = 800  # cloud
    if 700 <= t < 740:
        gross = 1200  # house load
    battery = 2500 if 760 <= t < 800 else 0
    mode = 3 if 460 <= t < 700 else 1
    amps = 8 if 460 <= t < 700 or 900 <= t < 1000 else 0
    watts = amps * 230 * mode
    currents = (amps, amps, amps) if mode == 3 else (amps, 0, 0)
    feedback = Charger(not 800 <= t < 850, 3 if 950 <= t < 980 else mode, currents, now)
    return (Reading(watts - gross, now - (75 if 1020 <= t < 1060 else 0)),
            Reading(battery, now), Reading(watts, now), feedback)
