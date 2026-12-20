"""Synthetic closed-loop tests. No sockets or HA services."""
from dataclasses import replace
from datetime import datetime, timezone
from unittest import TestCase

from evac_control import Charger, Controller, Frame, Reading, Result


def at(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def frame(t, amps=0, **changes):
    w = 690 * amps
    return replace(Frame("BOOST:80", Charger(True, 3, (amps,)*3, t), Reading(w, t),
                         12, 40, t, (15, 12, 16), t, "Hold charging", t, False,
                         10, 20, {at(0): 10, at(500): 20}, False,
                         Reading(w+2000, t), Reading(100, t), amps == 0), **changes)


class ModeTests(TestCase):
    def setUp(self):
        self.c = Controller()

    def run_at(self, t, amps=0, **args):
        return self.c.step(t, frame(t, amps, **args))

    def started(self):
        self.assertEqual(self.run_at(0), Result("Setting current", "SET_CURRENT", 12))
        self.assertEqual(self.run_at(5), Result("Starting", "START", 12))
        self.assertEqual(self.run_at(10, 12), Result("Charging", amps=12))

    def test_target_stays_complete_after_soc_dip(self):
        self.started()
        self.assertEqual(self.run_at(15, 12, vehicle_soc=80).command, "STOP")
        self.assertEqual(self.run_at(20, vehicle_soc=79), Result("Target reached"))
        self.assertEqual(self.run_at(25, request="BOOST:90").command, "SET_CURRENT")

    def test_pause_does_not_need_soc_or_tariff(self):
        self.started()
        self.assertEqual(self.run_at(15, 12, request="PAUSE:80", vehicle_soc=None,
                                     export_steps=None).command, "STOP")
        self.assertEqual(self.run_at(20, request="PAUSE:80"), Result("Paused"))

    def test_off_peak_window(self):
        self.assertEqual(self.run_at(0, request="OFF_PEAK:80"), Result("Outside off-peak"))
        for t, expected in [(5, "SET_CURRENT"), (10, "START")]:
            self.assertEqual(self.run_at(t, request="OFF_PEAK:80", low_slot=True).command, expected)
        self.assertEqual(self.run_at(15, 12, request="OFF_PEAK:80").command, "STOP")

    def test_solar_requires_stability_and_rejects_house_battery(self):
        def solar(t, amps=0, discharge=0):
            return self.run_at(t, amps, request="SOLAR:80", predbat="Demand",
                               grid=Reading(690*amps-9000, t), battery=Reading(discharge, t))
        for t in range(0, 60, 5):
            self.assertEqual(solar(t).command, "")
        self.assertEqual(solar(60).amps, 12)
        self.assertEqual(solar(65).command, "START")
        self.assertEqual(solar(70, 12, 8000).command, "STOP")

    def test_peak_and_phase_blocks_resume(self):
        for block in (dict(export_rate=20), dict(predbat="Exporting"),
                      dict(phase_limits=(16, 5, 16)), dict(phase_limits=(16, 10, 16)),
                      dict(allocation_stamp=None), dict(error=True)):
            with self.subTest(block=block):
                self.c = Controller()
                self.started()
                self.assertEqual(self.run_at(15, 12, **block).command, "STOP")
                self.assertFalse(self.run_at(20).command)
                self.assertEqual(self.run_at(25).command, "SET_CURRENT")

    def test_every_mode_and_phase(self):
        for mode in ("SOLAR", "OFF_PEAK", "BOOST", "BYPASS", "PAUSE"):
            for i in range(3):
                for bad in (None, True, -1, 0, 5.99, float("nan"), 99):
                    limits = [16]*3
                    limits[i] = bad
                    with self.subTest(mode=mode, phase=i, bad=bad):
                        for t in range(0, 75, 5):
                            result = self.run_at(t, request=mode+":80", phase_limits=tuple(limits),
                                                 low_slot=True, predbat="Demand", grid=Reading(-10000,t))
                            self.assertFalse(result.command)
                        self.c = Controller()

    def test_invalid_or_missing_inputs_never_start(self):
        for bad in (dict(request="BOOST:0"), dict(request="BOOST:101"), dict(request=None),
                    dict(vehicle_soc=None), dict(vehicle_soc=float("nan")), dict(soc_stamp=-80),
                    dict(override=True), dict(charger=None), dict(power=Reading(0, 0, retained=True)),
                    dict(plan_stamp=-601), dict(predbat="unknown"), dict(export_steps={}),
                    dict(export_steps={at(0): 10, at(30): 20, at(100): 10}),
                    dict(phase_limits=(16,)), dict(allocation_stamp=1)):
            self.c = Controller()
            self.assertIn(self.run_at(0, **bad).command, ("", "STOP"))

    def test_latched_faults(self):
        for bad in (dict(override=True), dict(charger=Charger(False, 3, (0,)*3, 15)),
                    dict(power=Reading(0,15)), dict(setpoint=16), dict(vehicle_soc=None)):
            self.c = Controller()
            self.started()
            self.assertEqual(self.run_at(15, 12, **bad).command, "STOP")
            self.assertTrue(self.run_at(20).state.startswith("Fault"))

    def test_missing_acknowledgements(self):
        self.run_at(0)
        for t in (5, 10, 15):
            r = self.run_at(t, setpoint=6)
            self.assertNotEqual(r.command, "START")
        self.assertIn("current unconfirmed", r.state)
        self.c = Controller()
        for t in range(0, 30, 5):
            r = self.run_at(t)
        self.assertIn("start unconfirmed", r.state)
        self.c = Controller()
        self.started()
        for t in range(15, 40, 5):
            r = self.run_at(t, 12, request="PAUSE:80")
        self.assertIn("stop unconfirmed", r.state)

class AllocationTests(TestCase):
    def test_no_double_allocation(self):
        from evac_control import allocate
        for i in range(3):
            for current in range(61):
                a = [10, 10, 10]
                a[i] = current
                ev, others = allocate(tuple(a), (0, 0, 0), (3, 3, 3), 16, max_a=60, max_w=13500)
                self.assertEqual(len(set(ev)), 1)
                self.assertTrue(ev[0] == 0 or 6 <= ev[0] <= 16)
                self.assertLessEqual(ev[i]+others[i], max(0, 59-current-3))

    def test_import_on_any_one_phase(self):
        from evac_control import allocate
        for w in ((13500, -9000, -9000), (-9000, 13000, -9000), (-9000, -9000, 12500)):
            ev, _ = allocate((5,)*3, w, (0,)*3, 16, max_a=60, max_w=13500)
            self.assertEqual(ev, (0,)*3)
        for bad in (None, (0,0), (0,0,-1), (0,0,float("nan"))):
            with self.assertRaises(ValueError):
                allocate((0,)*3, (0,)*3, bad, 16, max_a=60, max_w=13500)


class RehearsalTests(TestCase):
    def test_bypass_without_tariff_or_predbat_still_obeys_grid_and_target(self):
        from evac_control import Rehearsal
        sim = Rehearsal(0)
        request = dict(state="BYPASS:80", last_changed=at(1), attributes={})
        def tick(t, a=0, **args):
            return sim.tick(t, frame(t, a, **args), request, None, None, None)["state"]
        self.assertEqual(tick(5, allocation_stamp=None), "No grid allocation")
        self.assertEqual(tick(10), "Setting current")
        self.assertEqual(tick(15), "Starting")
        self.assertEqual(tick(20, 12), "Charging")
        self.assertEqual(tick(25, 12, phase_limits=(16, 4, 16)), "Stopping")
        self.assertEqual(tick(30), "Stopped")
        self.assertEqual(tick(35), "Setting current")
        self.assertEqual(tick(40), "Starting")
        self.assertEqual(tick(45, 12, vehicle_soc=80), "Stopping")
        self.assertEqual(tick(50, vehicle_soc=80), "Target reached")
        self.assertEqual([p for _, p, _ in sim.messages], ["12","START","STOP"]*2)

    def test_only_bypass_overrides_peak_and_leaving_it_restores_peak(self):
        def peak(t, mode, a=0):
            return frame(t, a, request=mode+":80", predbat="Exporting", export_rate=25,
                         low_slot=True, grid=Reading(-10000,t))
        for mode in ("BOOST", "OFF_PEAK", "SOLAR"):
            c = Controller()
            self.assertEqual(c.step(0, peak(0, mode)), Result("Peak export"))
            self.assertEqual(c.step(5, peak(5, "BYPASS")).command, "SET_CURRENT")
            self.assertEqual(c.step(10, peak(10, "BYPASS")).command, "START")
            self.assertEqual(c.step(15, peak(15, "BYPASS", 12)).state, "Charging")
            self.assertEqual(c.step(20, peak(20, mode, 12)).command, "STOP")

    def test_bypass_keeps_faults_and_stale_grid_blocks(self):
        for bad in (dict(override=True), dict(vehicle_soc=None), dict(allocation_stamp=-11),
                    dict(charger=None), dict(phase_limits=None)):
            self.assertIn(Controller().step(0, frame(0, request="BYPASS:80", **bad)).command,
                          ("", "STOP"))

    def test_watch_to_broker_and_back(self):
        from evac_control import Rehearsal
        sim = Rehearsal(0)
        def entity(state, **attrs):
            return dict(state=state, attributes=attrs, last_changed=at(1), last_reported=at(1))
        request = entity("BOOST:80")
        status = entity("Hold charging", run_state="Hold charging", error=False, last_updated=at(1))
        rates = entity("10", threshold=20, results={at(0): 10, at(500): 20})
        def tick(t, a=0, soc=40):
            return sim.tick(t, frame(t, a, request="PAUSE:1", vehicle_soc=soc),
                            request, status, rates, None)
        self.assertEqual(tick(5)["state"], "Setting current")
        self.assertEqual(tick(10)["state"], "Starting")
        reply = tick(15, 12)
        self.assertEqual(reply["state"], "Charging")
        self.assertEqual(reply["attributes"]["actual_w"], 8280)
        self.assertFalse(reply["attributes"]["commissioned"])
        self.assertEqual(tick(20, 12, 80)["state"], "Stopping")
        self.assertEqual(tick(25, 0, 80)["state"], "Target reached")
        self.assertEqual([p for _, p, _ in sim.messages], ["12", "START", "STOP"])
        self.assertTrue(all(t.startswith("simulation/") and not r for t, _, r in sim.messages))
        sim = Rehearsal(30)
        self.assertEqual(tick(35)["state"], "Awaiting request")
        self.assertFalse(sim.messages)
        request["last_changed"] = at(36)
        self.assertEqual(tick(40)["state"], "Setting current")
        request["last_changed"] = at(31)
        self.assertIn("Fault", tick(45)["state"])
        self.assertEqual(sim.messages[-1][1], "STOP")


class InterlockTests(TestCase):
    def test_cycle_limit(self):
        controller = Controller()
        for t in (0, 20, 40):
            controller.step(t, frame(t))
            self.assertEqual(controller.step(t+5, frame(t+5)).command, "START")
            self.assertEqual(controller.step(t+10, frame(t+10, 12, export_rate=30)).command, "STOP")
            controller.step(t+15, frame(t+15))
        controller.step(60, frame(60))
        self.assertIn("cycling", controller.step(65, frame(65)).state)

    def test_zero_power_alone_does_not_acknowledge_stop(self):
        controller = Controller()
        controller.step(0, frame(0))
        controller.step(5, frame(5))
        controller.step(10, frame(10, 12, request="PAUSE:80"))
        for t in (15, 20, 25, 30):
            r = controller.step(t, frame(t, stopped=False))
            self.assertNotEqual(r.command, "START")
        self.assertIn("stop unconfirmed", r.state)

    def test_solar_stability_resets_on_peak(self):
        controller = Controller()
        for t in range(0, 115, 5):
            r = controller.step(t, frame(t, request="SOLAR:80", predbat="Demand",
                                         grid=Reading(-9000,t), export_rate=24 if t==55 else 10))
            self.assertFalse(r.command)
