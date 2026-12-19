"""Regression cases at the boundaries between HA readings and planning."""
from unittest import TestCase

from custom_components.grenz_evac.planner import MAX_EV_W, Planner, Settings
from custom_components.grenz_evac.preview import Charger, Preview, Reading


class MeterLimits(TestCase):
    def setUp(self):
        self.preview = Preview(Settings(start_s=10))

    def sample(self, stamp, clock, ev=0, feedback=None):
        return self.preview.sample(stamp, Reading(-3000, stamp), Reading(0, stamp),
                                   Reading(ev, stamp), feedback, clock=clock)

    def test_excess_ev_cannot_manufacture_surplus(self):
        self.sample(10, 10)
        self.assertEqual(self.sample(20, 20, MAX_EV_W + 1).watts, 0)
        self.assertIsNone(self.preview.values)
        self.assertEqual(self.sample(30, 30).watts, 0)
        self.assertEqual(self.sample(40, 40).watts, 2530)

    def test_wall_clock_jump_does_not_shorten_delay(self):
        self.sample(10, 1)
        self.assertEqual(self.sample(35, 2).remaining_s, 9)
        self.assertEqual(self.sample(45, 12).watts, 2530)

    def test_source_gap_restarts_delay(self):
        self.sample(10, 1)
        self.assertEqual(self.sample(20, 11).watts, 2530)
        self.assertEqual(self.sample(51, 21).watts, 0)

    def test_feedback_must_not_disappear(self):
        self.sample(10, 10, feedback=Charger(True, 1, (0, 0, 0), 10))
        self.assertEqual(self.sample(20, 20).watts, 0)

    def test_contradictory_feedback(self):
        for mode, currents in ((True, (8, 0, 0)), (1, (8, 0.1, 0)), (1, [8, 0, 0])):
            with self.assertRaises(ValueError):
                Charger(True, mode, currents, 10).check(1840)

    def test_untrusted_flags(self):
        for flag in (True, 0, None, "false"):
            with self.assertRaises(ValueError):
                Reading(-3000, 10, retained=flag).watts()

    def test_thresholds_and_cancelled_pending_change(self):
        p = Planner(Settings(up_w=6000, down_w=5000, cooldown_s=1, start_s=10, dwell_s=20))
        p.update(0, -5999, 0)
        self.assertEqual(p.update(10, -5999, 0).phases, 1)
        self.assertEqual(p.update(20, -6000, 0).remaining_s, 20)
        self.assertEqual(p.update(30, -5999, 0).remaining_s, 0)
        self.assertEqual(p.update(40, -6000, 0).remaining_s, 20)
        self.assertEqual(p.update(60, -6000, 0).phases, 3)
        self.assertEqual(p.update(70, -5000, 0).remaining_s, 0)
        self.assertEqual(p.update(80, -4999, 0).remaining_s, 20)

    def test_invalid_snapshot_clears_all_outputs(self):
        self.sample(0, 0)
        self.assertGreater(self.sample(10, 10).watts, 0)
        result = self.preview.sample(20, Reading(-3000, 20), Reading(0, 10), Reading(0, 20))
        self.assertIn("battery", result.reason)
        self.assertEqual((result.watts, result.remaining_s), (0, 0))
        self.assertIsNone(self.preview.planner.budget)
        self.assertIsNone(self.preview.values)
