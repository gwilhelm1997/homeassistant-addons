from datetime import datetime
from unittest import TestCase

from custom_components.grenz_evac.planner import export_priority


class ExportTests(TestCase):
    def test_each_edge_in_both_offsets(self):
        for offset in ("+1200", "+1300"):
            def at(hour):
                return f"2026-01-05T{hour:02}:00:00{offset}"

            steps = {at(h): 22 if h in (6, 16) else 15 for h in (23, 20, 16, 10, 6, 0)}
            for start, stop in ((6, 10), (16, 20)):
                first = datetime.fromisoformat(at(start)).timestamp()
                last = datetime.fromisoformat(at(stop)).timestamp()
                for stamp, expected in ((first-11, False), (first-10, True), (first, True),
                                        (last-1, True), (last, False), (last+60, False)):
                    self.assertEqual(export_priority(stamp, 15, 22, steps, 10), expected)
                self.assertTrue(export_priority(last, 22, 22, steps, 10))

    def test_bad_coverage_or_values(self):
        start, end = "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"
        now = datetime.fromisoformat(start).timestamp() + 10
        for table in ({}, {start: 15}, {end: 15}, {start: 15, end: None},
                      {start: 15, end: 15, "2026-01-01": 22},
                      {start: 15, end: 15, "2026-01-01T13:00:00+1300": 22}):
            with self.assertRaises(ValueError):
                export_priority(now, 15, 22, table, 10)

    def test_weekend_uses_published_steps(self):
        rates = {"2026-01-03T00:00:00+1300": 15, "2026-01-05T07:00:00+1300": 22}
        sunday = datetime.fromisoformat("2026-01-04T08:30:00+1300").timestamp()
        self.assertFalse(export_priority(sunday, 15, 22, rates, 10))
