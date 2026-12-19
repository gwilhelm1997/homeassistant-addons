"""Offline only. Run python -B evac_sim.py for CSV. No MQTT client."""
import csv
import sys

from custom_components.grenz_evac.preview import Preview, scenario, valid


class FakeMQTT:
    """Only a synthetic, timestamped frame can enter this in-memory subscription."""
    topic = "simulation/grenz_evac/frame"

    def __init__(self):
        self.preview = Preview()

    def receive(self, topic, now, frame, retained=False):
        if topic != self.topic or retained:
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
        if (not valid(now) or self.last is not None and not 0 < now - self.last <= 10
                or feedback is None or feedback.stamp != now or override
                or feedback.plugged is not True or feedback.mode not in (1, 3)
                or status not in ("running", "stopped")):
            return self.fail("missing, interrupted or out-of-order feedback")
        self.last = now
        currents = feedback.currents
        if (not isinstance(currents, tuple) or len(currents) != 3
                or not all(valid(x) and 0 <= x <= 16 for x in currents)):
            return self.fail("invalid current")
        if target is not None:
            if (self.state not in ("idle", "verified") or target not in (1, 3)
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
                self.zero = None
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
            if (sum(x >= 6 for x in currents) != self.target
                    or any(0 < x < 6 for x in currents)):
                return self.fail("current mismatch")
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
