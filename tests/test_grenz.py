import unittest
from custom_components.grenz_evac.planner import Planner

class Tests(unittest.TestCase):
    def setUp(self):
        self.p = Planner()

    def sun(self, watts, start=0, end=60):
        for t in range(start,end+1,10):
            plan = self.p.update(t,-watts,0)
        return plan

    def test_minimum(self):
        self.assertEqual(self.sun(1629).watts,0)
        self.assertEqual(self.sun(1630,70,130).watts,1380)

    def test_no_flicker(self):
        self.assertEqual(self.sun(6000,0,50).watts,0)
        self.assertEqual(self.p.update(60,100,0).watts,0)
        self.assertEqual(self.sun(6000,70,120).watts,0)

    def test_tesla_limit(self):
        self.assertEqual(self.sun(17000).watts,11040)

    def test_battery(self):
        self.sun(6000)
        self.assertEqual(self.p.update(70,-6000,5000).watts,0)

    def test_feedback(self):
        self.sun(3010)
        self.assertEqual(self.p.update(70,-250,0,2760).watts,2760)

    def test_invalid(self):
        for value in (None,float('inf'),float('nan')):
            self.assertEqual(self.p.update(0,value,0).watts,0)

    def test_gap(self):
        self.sun(6000)
        self.assertEqual(self.p.update(130,-6000,0).watts,0)

    def test_cooldown(self):
        self.sun(3000)
        self.assertEqual(self.sun(7000,70,350).phases,1)
        self.assertEqual(self.sun(7000,360,360).phases,3)
        self.assertEqual(self.sun(4500,370,370).phases,3)
        self.assertEqual(self.sun(3000,380,650).watts,0)
        self.assertEqual(self.sun(3000,660,660).phases,1)

    def test_budget(self):
        for w in range(0,15000,53):
            self.p=Planner()
            a=self.sun(w)
            self.assertLessEqual(a.watts,max(0,w-250))
            self.assertTrue(a.amps==0 or 6<=a.amps<=16)
