"""Offline only. Run python -B evac_sim.py for CSV. No MQTT client."""
import csv
import sys

from custom_components.grenz_evac.planner import valid
from custom_components.grenz_evac.preview import Charger, Preview, Reading, scenario


class FakeMQTT:
    """Only a synthetic, timestamped frame can enter this in-memory subscription."""
    topic = "simulation/grenz_evac/frame"

    def __init__(self):
        self.preview = Preview()

    def receive(self, topic, now, frame, retained=False):
        if (topic != self.topic or retained is not False
                or not isinstance(frame, tuple) or len(frame) != 4
                or not all(isinstance(r, Reading) and r.retained is False for r in frame[:3])
                or not isinstance(frame[3], Charger)):
            return self.preview.reject("untrusted simulation frame")
        return self.preview.sample(now, *frame)


class Transition:
    """Fictional timing and feedback for a lab exercise, never a device driver."""
    def __init__(self):
        self.state = "idle"
        self.last = self.selected = self.zero = None
        self.fault = None

    def fail(self, reason):
        self.fault = reason
        self.state = "fault"
        return self.state

    def step(self, now, status, feedback, target=None, override=False):
        if self.fault:
            return self.state
        if override is not False:
            return self.fail("operator intervention")
        if not isinstance(feedback, Charger) or feedback.plugged is not True:
            return self.fail("missing feedback or disconnected")
        if (not valid(now) or not valid(feedback.stamp) or feedback.stamp != now
                or self.last is not None and not 0 < now - self.last <= 10):
            return self.fail("stale or out-of-order feedback")
        if (type(feedback.mode) is not int or feedback.mode not in (1, 3)
                or status not in ("running", "stopped")):
            return self.fail("unknown mode or status")
        self.last = now
        currents = feedback.currents
        if (not isinstance(currents, tuple) or len(currents) != 3
                or not all(valid(x) and 0 <= x <= 16 for x in currents)):
            return self.fail("invalid current")
        if self.state == "verified" and feedback.mode != self.target:
            return self.fail("mode mismatch")
        if status == "running" and self.state in ("idle", "restart requested", "verified"):
            if (sum(x >= 6 for x in currents) != feedback.mode
                    or any(0 < x < 6 for x in currents)):
                return self.fail("current mismatch")
        if target is not None:
            if (self.state not in ("idle", "verified") or type(target) is not int
                    or target not in (1, 3)
                    or target == feedback.mode or status != "running"
                    or self.selected is not None and now - self.selected < 300):
                return self.fail("invalid or excessive transition")
            self.target, self.original = target, feedback.mode
            self.state, self.deadline, self.zero = "stop requested", now + 30, None
            return self.state
        if self.state == "idle":
            return self.state
        if self.state != "verified" and now >= self.deadline:
            return self.fail("timeout")
        if self.state in ("stop requested", "zero hold"):
            if feedback.mode != self.original:
                return self.fail("unexpected mode")
            if status == "running":
                if self.state == "zero hold":
                    return self.fail("unexpected restart")
                return self.state
            self.state = "zero hold"
            if any(currents):
                if self.zero is not None:
                    return self.fail("current returned during zero hold")
            elif self.zero is None:
                self.zero = now
            elif now - self.zero >= 5:
                self.state, self.selected = "mode requested", now
        elif self.state == "mode requested":
            if status != "stopped" or any(currents):
                return self.fail("unexpected restart")
            if feedback.mode == self.target:
                self.state = "restart requested"
        elif feedback.mode != self.target:
            return self.fail("mode mismatch")
        elif status == "running":
            self.state = "verified"
        elif self.state == "verified" or any(currents):
            return self.fail("unexpected stop or current")
        return self.state


def replay():
    bus = FakeMQTT()
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow("seconds grid_W battery_W measured_W plugged mode L1_A L2_A L3_A suggested_W phases amps wait_s reason".split())
    for t in range(0, 1200, 10):
        frame = scenario(t, t)
        grid, battery, ev, feedback = frame
        plan = bus.receive(bus.topic, t, frame)
        writer.writerow([t, grid.value, battery.value, ev.value, feedback.plugged,
                         feedback.mode, *feedback.currents, plan.watts, plan.phases,
                         plan.amps, plan.remaining_s, plan.reason])


if __name__ == "__main__":
    replay()
