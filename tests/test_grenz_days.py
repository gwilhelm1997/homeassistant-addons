"""Fifty deterministic 24 h traces, with independent budget and timing checks."""
import math
import random
import unittest

from custom_components.grenz_evac.planner import Settings
from custom_components.grenz_evac.preview import Preview, Reading


class SolarDays(unittest.TestCase):
    def replay(self, seed, guarded):
        rng = random.Random(seed)
        fixed = (0, 1, 3, 0, 0)[seed % 5]
        volts = rng.randint(207, 253)
        cfg = Settings(model_kw=(11, 22)[seed % 2], fixed_phases=fixed,
                       min_a=rng.randint(6, 8), max_a=rng.randint(12, 16),
                       volts=volts, reserve_w=rng.randint(0, 700),
                       start_s=rng.randint(1, 9) * 10, dwell_s=rng.randint(1, 12) * 10,
                       cooldown_s=rng.randint(10, 60) * 10)
        preview = Preview(cfg)
        last_mode = last_change = active_since = None
        previous = delivered = faults = 0
        for t in range(0, 86400, 10):
            if t % 300 == 0:
                cloud = rng.uniform(0.2, 1)
                load = rng.randrange(200, 4500)
                battery = rng.randrange(-3000, 3500)
            sun = max(0, round(18000 * math.sin(math.pi * (t - 21600) / 43200) * cloud))
            ev = previous if rng.random() > 0.1 else 0
            grid = load + ev - sun - battery
            budget = max(0, sun - load + min(0, battery) - cfg.reserve_w)
            meter = Reading(grid, t) if seed % 2 else Reading(grid / 1000, t, "kW")
            fault = rng.randrange(600)
            if fault < 6:
                faults += 1
                meter = (None, Reading(grid, t - 70), Reading(grid, t + 1),
                         Reading(grid, t, retained=True), Reading(float("nan"), t),
                         Reading(grid, t, "kWh"))[fault]
            # Keep sun, household load and fault schedule identical across paired runs.
            paused = guarded and (t + seed * 60) % 3600 < 600
            p = preview.sample(t, meter, Reading(battery, t), Reading(ev, t),
                               pause="Predbat hold" if paused else None)
            if paused:
                self.assertIsNone(preview.planner.budget)
                self.assertEqual(p.remaining_s, 0)
            if paused or fault < 6 or budget < (fixed or 1) * cfg.min_a * volts:
                self.assertEqual(p.watts, 0, t)
                active_since = None
            elif active_since is None:
                active_since = t
            self.assertLessEqual(p.watts, budget, t)
            self.assertEqual(p.watts, p.phases * p.amps * volts, t)
            self.assertGreaterEqual(p.remaining_s, 0, t)
            if p.watts:
                delivered += 1
                self.assertGreaterEqual(t - active_since, cfg.start_s, t)
                self.assertIn(p.phases, (fixed,) if fixed else (1, 3), t)
                self.assertTrue(cfg.min_a <= p.amps <= cfg.max_a, t)
                if p.phases != last_mode:
                    if last_mode is not None:
                        self.assertGreaterEqual(t - last_change, cfg.cooldown_s, t)
                    last_mode, last_change = p.phases, t
            else:
                self.assertEqual((p.amps, p.phases), (0, 0), t)
            previous = p.watts
        self.assertGreater(delivered, 0)
        self.assertGreater(faults, 0)


def day_test(seed, guarded):
    def run(self):
        self.replay(seed, guarded)
    return run


for day in range(1, 51):
    setattr(SolarDays, f"test_day_{day:02}", day_test(day, False))
    setattr(SolarDays, f"test_guarded_day_{day:02}", day_test(day, True))
