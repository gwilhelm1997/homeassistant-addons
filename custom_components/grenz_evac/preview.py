"""Timestamped meter boundary shared by Home Assistant and offline replay."""
from dataclasses import dataclass

from .planner import MAX_EV_W, Planner, Settings, valid


@dataclass(frozen=True)
class Reading:
    value: float
    stamp: float
    unit: str = "W"
    retained: bool = False

    def watts(self):
        if self.retained is not False:
            raise ValueError("retained power")
        if self.unit not in ("W", "kW"):
            raise ValueError("expected W or kW")
        if not valid(self.value):
            raise ValueError("invalid power")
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
        if (type(self.mode) is not int or self.mode not in (1, 3)
                or not isinstance(self.currents, tuple) or len(self.currents) != 3
                or not all(valid(x) and 0 <= x <= 16 for x in self.currents)):
            raise ValueError("unknown charger feedback")
        active = sum(x >= 0.3 for x in self.currents)
        total = sum(self.currents)
        if ((active and active != self.mode) or (watts > 0) != bool(active)
                or any(0 < x < 0.3 for x in self.currents)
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

    def sample(self, now, grid, battery, ev, charger=None, *, clock=None, pause=None,
               headroom=None):
        self.age = None
        try:
            readings = (grid, battery, ev)
            if not all(isinstance(r, Reading) for r in readings):
                raise ValueError("missing power measurement")
            stamps = tuple(r.stamp for r in readings)
            if charger is not None:
                stamps += (charger.stamp,)
            if not all(valid(t) for t in (now, *stamps)):
                raise ValueError("invalid timestamp")
            if max(stamps) > now:
                raise ValueError("future measurement")
            self.age = now - min(stamps)
            if self.age > 60:
                raise ValueError("stale measurement")
            if max(stamps) - min(stamps) > 15:
                raise ValueError("sources more than 15 s apart")
            if self.stamps:
                if len(stamps) != len(self.stamps):
                    raise ValueError("source set changed")
                for name, stamp, previous in zip(("grid", "battery", "EV", "feedback"),
                                                 stamps, self.stamps):
                    if stamp <= previous:
                        raise ValueError(f"waiting for new {name} measurement")
                    if stamp - previous > 30:
                        self.planner.stop("measurement gap")
            self.stamps = stamps
            self.values = tuple(r.watts() for r in readings)
            if charger is not None:
                charger.check(self.values[2])
            if not 0 <= self.values[2] <= MAX_EV_W:
                raise ValueError("EV draw outside preview range")
            if any(abs(x) >= 1e6 for x in self.values):
                raise ValueError("invalid power range")
            if pause:
                return self.planner.stop(pause)
            return self.planner.update(now if clock is None else clock, *self.values,
                                       headroom=headroom)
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
