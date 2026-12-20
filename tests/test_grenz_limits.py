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

class PhaseHeadroom(TestCase):
    def test_import_limits(self):
        for mode in (0, 1, 3):
            for cap in (-1, 0, 5.99, 6, 6.99, 12, 15.99, 16, 50, float("nan"), True):
                with self.subTest(mode=mode, cap=cap):
                    p = Planner(Settings(fixed_phases=mode, start_s=10))
                    p.update(0, -15000, 0, headroom=16)
                    self.assertEqual(p.update(10, -15000, 0, headroom=16).amps, 16)
                    result = p.update(20, -15000, 0, headroom=cap)
                    expected = min(16, int(cap)) if cap >= 6 else 0
                    self.assertEqual(result.amps, expected)
                    self.assertEqual(result.watts, (mode or 3) * 230 * expected)
                    if not expected:
                        self.assertEqual(p.update(30, -15000, 0, headroom=16).watts, 0)
                        self.assertEqual(p.update(40, -15000, 0, headroom=16).amps, 16)

    def test_phase_cap_during_switch_and_peak(self):
        p = Preview(Settings(start_s=10))
        def sample(t, grid, cap, pause=None):
            return p.sample(t, Reading(grid,t), Reading(0,t), Reading(0,t),
                            headroom=cap, pause=pause)
        sample(0, -3000, 16)
        self.assertEqual(sample(10, -3000, 16).amps, 11)
        self.assertEqual(sample(20, -12000, 7).amps, 7)
        self.assertEqual(sample(30, -12000, 0, "peak export priority").reason,
                         "peak export priority")
        self.assertIsNone(p.planner.pending)
        self.assertEqual(sample(40, -12000, 16).watts, 0)
