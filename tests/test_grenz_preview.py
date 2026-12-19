import unittest
from unittest.mock import patch

from custom_components.grenz_evac.planner import Planner, Settings
from custom_components.grenz_evac.preview import Charger, Preview, Reading, scenario
from evac_sim import FakeMQTT, Transition


class MeterTests(unittest.TestCase):
    def test_settings(self):
        for option in (dict(max_a=32), dict(min_a=5), dict(volts=0), dict(start_s=False),
                       dict(dwell_s=-1), dict(down_w=4300), dict(up_w=4390),
                       dict(model_kw=7), dict(fixed_phases=2), dict(reserve_w=-1)):
            with self.assertRaises(ValueError):
                Settings(**option)

    def test_fixed(self):
        for phases, expected in ((1, 2400), (3, 0)):
            planner = Planner(Settings(model_kw=11, fixed_phases=phases, volts=240,
                                       max_a=10, reserve_w=500, start_s=2))
            planner.update(0, -3000, 0)
            self.assertEqual(planner.update(2, -3000, 0).watts, expected)
            planner.update(3, -9000, 0)
            self.assertEqual(planner.update(5, -9000, 0).watts, phases * 2400)

    def test_freshness(self):
        p = Preview(Settings(start_s=1))
        def read(t, g):
            return p.sample(t, g, Reading(-10, t), Reading(0, t)).watts
        self.assertEqual(read(100, Reading(-3, 100, "kW")), 0)
        self.assertEqual(read(101, Reading(-3, 101, "kW")), 2530)
        for g in (Reading(-3, 101, "kW"), Reading(-3000, 99), Reading(-3000, 103),
                  Reading(-3000, 10), Reading(-3000, 80), Reading(-3000, 102, "VA"),
                  Reading(-3000, 102, retained=True), None):
            self.assertEqual(read(102, g), 0)
        self.assertEqual(read(103, Reading(-3000, 103)), 0)

    def test_stop_preserves_cooldown(self):
        p = Planner(Settings(start_s=1, dwell_s=2))
        p.update(0, -3000, 0)
        self.assertEqual(p.update(1, -3000, 0).phases, 1)
        p.update(2, None, 0)
        p.update(3, -8000, 0)
        self.assertEqual(p.update(5, -8000, 0).remaining_s, 296)
        self.assertEqual(p.update(4, -8000, 0).watts, 0)

    @patch("socket.socket", side_effect=AssertionError("network access"))
    def test_simulated_subscription_only(self, socket):
        bus = FakeMQTT()
        self.assertFalse(hasattr(bus, "publish"))
        self.assertEqual(bus.receive("sigen_evac_local/power_w", 0, scenario(0, 0)).watts, 0)
        self.assertEqual(bus.receive(bus.topic, 0, scenario(0, 0), True).watts, 0)
        plans = {t: bus.receive(bus.topic, t, scenario(t, t)) for t in range(0, 1200, 10)}
        self.assertEqual(plans[100].phases, 1)
        self.assertEqual(plans[500].phases, 3)
        for t in (140, 710, 780, 810, 950, 1040):
            self.assertEqual(plans[t].watts, 0)
        self.assertIn("conflicting", plans[950].reason)
        self.assertIn("stale", plans[1040].reason)
        socket.assert_not_called()


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.machine = Transition()

    def step(self, t, status="stopped", mode=1, currents=(0, 0, 0), **kwargs):
        return self.machine.step(t, status, Charger(True, mode, currents, t), **kwargs)

    def request(self):
        self.assertEqual(self.step(0, "running", 1, (8, 0, 0), target=3), "stop requested")
        self.assertEqual(self.step(1), "zero hold")

    def test_both_directions(self):
        for original, target in ((1, 3), (3, 1)):
            self.machine = Transition()
            self.step(0, "running", original, (8,) * original + (0,) * (3-original), target=target)
            self.step(1, mode=original)
            self.assertEqual(self.step(4, mode=original), "zero hold")
            self.assertEqual(self.step(6, mode=original), "mode requested")
            self.assertEqual(self.step(7, mode=target), "restart requested")
            currents = (8,) * target + (0,) * (3-target)
            self.assertEqual(self.step(8, "running", target, currents), "verified")
            self.assertEqual(self.step(9, "running", target, currents, target=original), "fault")

    def test_faults_latch(self):
        for kwargs in (dict(status="running"), dict(override=True), dict(mode=3),
                       dict(currents=(None, 0, 0)), dict(currents=None)):
            self.machine = Transition()
            self.request()
            self.assertEqual(self.step(2, **kwargs), "fault")
            self.assertEqual(self.step(3), "fault")
        self.machine = Transition()
        self.request()
        self.assertEqual(self.machine.step(2, "stopped", Charger(False, 1, (0,0,0), 2)), "fault")

    def test_timeout_and_mismatch(self):
        self.request()
        self.step(6)
        self.step(7, mode=3)
        self.assertEqual(self.step(8, "running", 3, (8, 0, 0)), "fault")
        self.machine = Transition()
        self.request()
        for t in (6, 15, 24, 30):
            self.step(t)
        self.assertEqual(self.machine.fault, "timeout")
