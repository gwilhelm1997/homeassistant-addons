"""Fixed three-phase control rehearsal. No broker, HA writes or phase changes."""
import re
from dataclasses import dataclass, replace
from datetime import datetime
from math import ceil

from custom_components.grenz_evac.planner import Planner, Settings, export_priority, valid
from custom_components.grenz_evac.preview import Charger, Reading


def allocate(amps, watts, pending, request, *, max_a, max_w):
    """Split spare capacity once per meter cycle. No credit for measured EV current.

    pending includes other outstanding load reservations on each phase. Publish
    only the remainder to other loads. Use one writer for the complete cycle.
    """
    if not (all(isinstance(row, tuple) and len(row) == 3 for row in (amps, watts, pending))
            and all(valid(n) and n >= 0 for n in (*amps, *pending))
            and all(valid(w) for w in watts) and valid(max_a) and max_a > 0
            and valid(max_w) and max_w > 0 and type(request) is int
            and 0 <= request <= 16):
        raise ValueError("invalid site allocation")
    room = tuple(max(0, ceil(min(max_a-a, (max_w-max(0, w))/253)-p)-1)
                 for a, w, p in zip(amps, watts, pending))
    grant = min(request, *room)
    if grant < 6:
        grant = 0
    return (grant,)*3, tuple(a-grant for a in room)


@dataclass(frozen=True)
class Frame:
    request: str
    charger: Charger
    power: Reading
    setpoint: int
    vehicle_soc: float
    soc_stamp: float
    # Absolute allocations, including EV draw. Never feed spare grid amps here.
    phase_limits: tuple
    allocation_stamp: float
    predbat: str
    plan_stamp: float
    error: bool
    export_rate: float
    export_threshold: float
    export_steps: dict
    low_slot: bool
    grid: Reading
    battery: Reading
    stopped: bool
    override: bool = False


@dataclass(frozen=True)
class Result:
    state: str
    command: str = ""
    amps: int = 0


class Controller:
    """One instance per explicitly armed plug session. Commands require new feedback."""
    def __init__(self):
        self.solar = Planner(Settings(fixed_phases=3))
        self.last = self.deadline = self.completed = self.timestamps = None
        self.starts = []
        self.last_plan = None
        self.phase = "idle"
        self.amps = 0
        self.fault = None

    def fail(self, why):
        self.fault = why
        return Result("Fault: " + why, "STOP")

    def stop(self, now, reason, running, *, reset_solar=True):
        if reset_solar:
            self.solar.stop(reason)
        if self.phase == "stopping":
            if running and now >= self.deadline:
                return self.fail("stop unconfirmed")
            if running:
                return Result("Stopping")
        elif running or self.phase == "starting":
            self.phase, self.deadline = "stopping", now + 20
            return Result("Stopping", "STOP")
        self.phase = "idle"
        return Result(reason)

    def step(self, now, f):
        if self.fault:
            return Result("Fault: " + self.fault, "STOP")
        try:
            if not isinstance(f, Frame) or not isinstance(f.charger, Charger) or f.override is not False:
                return self.fail("missing frame or override")
            c = f.charger
            if (not valid(now) or not valid(c.stamp) or c.stamp != now
                    or self.last is not None and not 0 < now - self.last <= 10
                    or not isinstance(f.power, Reading) or f.power.stamp != now):
                return self.fail("feedback stale")
            self.last = now
            watts = f.power.watts()
            c.check(watts)
            if (c.mode != 3 or type(f.setpoint) is not int or not 6 <= f.setpoint <= 16
                    or max(c.currents) > f.setpoint):
                return self.fail("phase or current mismatch")
            running = watts > 0
            if type(f.stopped) is not bool or (running and f.stopped):
                return self.fail("conflicting stop feedback")
            if not running and not f.stopped and self.phase not in ("starting", "stopping"):
                return self.fail("stop not confirmed")
            match = re.fullmatch(r"(SOLAR|OFF_PEAK|BOOST|BYPASS|PAUSE):([1-9][0-9]?|100)", f.request)
            if not match:
                return self.fail("invalid request")
            mode, target = match[1], int(match[2])
            if self.completed != f.request:
                self.completed = None
            if mode == "PAUSE":
                return self.stop(now, "Paused", not f.stopped)
            if running and self.phase in ("idle", "setting"):
                return self.fail("unexpected start")
            if not (valid(f.vehicle_soc) and 0 <= f.vehicle_soc <= 100
                    and valid(f.soc_stamp) and 0 <= now - f.soc_stamp <= 60):
                return self.fail("vehicle SOC unavailable")
            if f.vehicle_soc >= target:
                self.completed = f.request
            if self.completed:
                return self.stop(now, "Target reached", not f.stopped)
            if self.phase == "stopping":
                return self.stop(now, "Stopped", not f.stopped)
            if self.phase == "running" and not running:
                return self.fail("unexpected stop")
            stamps = (f.soc_stamp, f.allocation_stamp)
            if all(valid(s) and s <= now for s in stamps):
                if self.timestamps and any(a < b for a, b in zip(stamps, self.timestamps)):
                    return self.fail("out-of-order telemetry")
                self.timestamps = stamps
            if mode != "BYPASS" and valid(f.plan_stamp) and f.plan_stamp <= now:
                if self.last_plan is not None and f.plan_stamp < self.last_plan:
                    return self.fail("out-of-order plan")
                self.last_plan = f.plan_stamp
            desired, reason = self.allowance(now, f, mode, watts)
            if desired < 6:
                return self.stop(now, reason, running, reset_solar=False)
            if self.phase in ("starting", "running"):
                if f.setpoint != self.amps:
                    return self.fail("setpoint changed")
                if desired < self.amps:
                    return self.stop(now, "Limit reduced", running)
                if self.phase == "starting" and now >= self.deadline:
                    return self.fail("start unconfirmed")
                if running:
                    self.phase = "running"
                    return Result("Charging", amps=self.amps)
                return Result("Starting")
            if self.phase == "setting":
                if now >= self.deadline:
                    return self.fail("current unconfirmed")
                if f.setpoint != self.amps:
                    return Result("Setting current")
                if desired < self.amps:
                    self.phase = "idle"
                    return Result("Limit reduced")
                self.starts = [t for t in self.starts if now - t < 300]
                if len(self.starts) >= 3:
                    return self.fail("excessive cycling")
                self.starts.append(now)
                self.phase, self.deadline = "starting", now + 20
                return Result("Starting", "START", self.amps)
            self.phase, self.deadline, self.amps = "setting", now + 15, desired
            return Result("Setting current", "SET_CURRENT", desired)
        except (AttributeError, TypeError, ValueError, OverflowError, OSError):
            return self.fail("invalid telemetry")

    def allowance(self, now, f, mode, watts):
        def block(reason):
            self.solar.stop(reason)
            return 0, reason

        if mode != "BYPASS":
            if (f.error is not False or not valid(f.plan_stamp) or not 0 <= now-f.plan_stamp <= 600
                    or f.predbat not in ("Demand", "Charging", "Hold charging", "Hold for car",
                                         "Exporting", "Hold exporting", "Freeze exporting")):
                return block("Predbat unavailable")
            if (f.predbat in ("Exporting", "Hold exporting", "Freeze exporting")
                    or export_priority(now, f.export_rate, f.export_threshold, f.export_steps, 30)):
                return block("Peak export")
        if (not valid(f.allocation_stamp) or not 0 <= now-f.allocation_stamp <= 10
                or not isinstance(f.phase_limits, tuple) or len(f.phase_limits) != 3
                or not all(valid(a) and 0 <= a <= 60 for a in f.phase_limits)):
            return block("No grid allocation")
        limit = min(16, int(min(f.phase_limits)))
        if limit < 6:
            return block("Grid limit")
        if mode == "OFF_PEAK" and f.low_slot is not True:
            return block("Outside off-peak")
        if mode != "SOLAR":
            self.solar.stop("manual mode")
            return limit, ""
        if f.predbat != "Demand":
            return block("Predbat hold")
        if not all(isinstance(r, Reading) and valid(r.stamp) and 0 <= now-r.stamp <= 10
                   for r in (f.grid, f.battery)):
            return block("Solar data stale")
        plan = self.solar.update(now, f.grid.watts(), f.battery.watts(), watts, headroom=limit)
        return plan.amps, plan.reason


class Rehearsal:
    """HA-shaped inputs and simulation-only transport. Never replay a saved request."""
    def __init__(self, armed_at):
        if not valid(armed_at):
            raise ValueError("invalid session")
        self.armed_at = armed_at
        self.controller = Controller()
        self.messages = []

    def tick(self, now, frame, request, status, rates, slot):
        # Only normalized, non-restored samples from the same verified session.
        def epoch(value):
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                raise ValueError("timezone required")
            return stamp.timestamp()

        def fresh(entity):
            return (not entity["attributes"].get("restored")
                    and 0 <= now - epoch(entity["last_reported"]) <= 600
                    and entity["state"] not in ("unknown", "unavailable", ""))

        try:
            changed = epoch(request["last_changed"])
            if (changed <= self.armed_at and self.controller.last is None and not self.controller.fault
                    and frame.stopped is True and frame.power.watts() == 0
                    and frame.charger.currents == (0, 0, 0)):
                return {"state": "Awaiting request", "attributes": {"commissioned": False}}
            if (request["attributes"].get("restored") or not self.armed_at < changed <= now
                    or changed < getattr(self, "changed", self.armed_at)):
                raise ValueError("new request required")
            self.changed = changed
            raw = request["state"]
            if isinstance(raw, str) and raw.startswith(("PAUSE:", "BYPASS:")):
                sample = replace(frame, request=raw)
            else:
                attrs = status["attributes"]
                tariff = rates["attributes"]
                sample = replace(frame, request=raw,
                                 predbat=attrs["run_state"] if fresh(status) and not
                                 status["state"].startswith(("Warn:", "Error:")) else None,
                                 plan_stamp=min(epoch(attrs["last_updated"]), epoch(rates["last_reported"])),
                                 error=attrs["error"] if fresh(rates) else True,
                                 export_rate=float(rates["state"]), export_threshold=tariff["threshold"],
                                 export_steps=tariff["results"],
                                 low_slot=raw.startswith("OFF_PEAK:") and fresh(slot) and slot["state"] == "on")
            result = self.controller.step(now, sample)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError):
            raw = None
            result = self.controller.fail("missing or stale HA input")
        if result.command:
            topic, payload = ("current/set", str(result.amps)) if result.command == "SET_CURRENT" else (
                "command", result.command)
            self.messages.append(("simulation/grenz_evac/" + topic, payload, False))
        return {"state": result.state, "attributes": {
            "request": raw, "sample_epoch": now, "commissioned": False,
            "actual_w": None if self.controller.fault else sample.power.watts()}}
