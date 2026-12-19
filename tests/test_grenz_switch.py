"""Fault injection against the in-memory simulator only."""
from dataclasses import replace
from unittest import TestCase

from custom_components.grenz_evac.preview import Charger, scenario
from evac_sim import FakeMQTT, Transition


class FrameTests(TestCase):
    def test_incomplete_or_untyped_frames(self):
        bus = FakeMQTT()
        frame = scenario(100, 100)
        for bad in (None, (), frame[:3], (*frame, None), (*frame[:3], None),
                    (object(), *frame[1:]), (replace(frame[0], retained=None), *frame[1:])):
            with self.subTest(bad=bad):
                plan = bus.receive(bus.topic, 100, bad)
                self.assertEqual(plan.reason, "untrusted simulation frame")
                self.assertEqual(plan.watts, 0)

    def test_retained_frame_breaks_stability(self):
        bus = FakeMQTT()
        for t in range(30, 100, 10):
            plan = bus.receive(bus.topic, t, scenario(t, t))
        self.assertGreater(plan.watts, 0)
        for flag in (True, None, 0):
            self.assertEqual(bus.receive(bus.topic, 100, scenario(100, 100), flag).watts, 0)
        self.assertEqual(bus.receive(bus.topic, 110, scenario(110, 110)).watts, 0)


class TransitionFaultTests(TestCase):
    def setUp(self):
        self.machine = Transition()
        self.running = Charger(True, 1, (8, 0, 0), 0)
        self.zero = Charger(True, 1, (0, 0, 0), 1)

    def start(self):
        self.assertEqual(self.machine.step(0, "running", self.running, 3), "stop requested")
        self.assertEqual(self.machine.step(1, "stopped", self.zero), "zero hold")

    def test_inconsistent_start(self):
        for feedback in (None, {}, replace(self.running, mode=True),
                         replace(self.running, stamp=False), replace(self.running, mode=3),
                         replace(self.running, currents=(0, 0, 0)),
                         replace(self.running, currents=(8, 0.1, 0))):
            with self.subTest(feedback=feedback):
                self.assertEqual(Transition().step(0, "running", feedback, 3), "fault")

    def test_invalid_target(self):
        three = Charger(True, 3, (8, 8, 8), 0)
        for target in (True, 1.0, 2, 3, "1"):
            self.assertEqual(Transition().step(0, "running", three, target), "fault")

    def test_current_returns_before_selection(self):
        self.start()
        self.assertEqual(self.machine.step(6, "stopped", replace(self.running, stamp=6)), "fault")
        self.assertEqual(self.machine.step(7, "stopped", replace(self.zero, stamp=7)), "fault")
        self.assertIsNone(self.machine.selected)

    def test_feedback_gap_or_replay(self):
        for now, stamp in ((1, 1), (0, 0), (6, 1), (6, 7), (12, 12)):
            with self.subTest(now=now, stamp=stamp):
                self.machine = Transition()
                self.start()
                self.assertEqual(self.machine.step(now, "stopped", replace(self.zero, stamp=stamp)), "fault")

    def test_restart_deadline(self):
        self.start()
        self.machine.step(6, "stopped", replace(self.zero, stamp=6))
        for t in (7, 17, 27):
            state = self.machine.step(t, "stopped", replace(self.zero, mode=3, stamp=t))
            self.assertEqual(state, "restart requested")
        self.assertEqual(self.machine.step(30, "running", Charger(True, 3, (8, 8, 8), 30)), "fault")
        self.assertEqual(self.machine.fault, "timeout")

    def test_new_request_cannot_mask_mode_drift(self):
        self.start()
        self.machine.step(6, "stopped", replace(self.zero, stamp=6))
        self.machine.step(7, "stopped", replace(self.zero, mode=3, stamp=7))
        for t in range(8, 306, 10):
            self.assertEqual(self.machine.step(t, "running", Charger(True, 3, (8, 8, 8), t)), "verified")
        self.assertEqual(self.machine.step(306, "running", replace(self.running, stamp=306), 3), "fault")
        self.assertEqual(self.machine.fault, "mode mismatch")
