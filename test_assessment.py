import unittest
from dataclasses import replace

from engine import Config, Farm
from environment import EnvironmentConfig


class CycleAssessmentTests(unittest.TestCase):
    def test_shared_decisions_and_actual_changes_appear_in_one_report(self):
        farm = Farm('shared-shortage', policy='planning')
        before = {cell['id']: cell['moisture'] for cell in farm.cells}
        self.assertIsNone(farm.state()['assessment'])
        state = farm.step()
        report = state['assessment']['cycle_report']
        totals = report['totals']

        self.assertEqual(totals['estimated_dry'], sum(a['level'] < a['trigger'] for a in farm.assessments.values()))
        self.assertEqual(totals['critical_before'], sum(before[c['id']] < c['critical'] for c in state['cells']))
        self.assertEqual(totals['critical_after'], sum(cell['moisture'] < cell['critical'] for cell in state['cells']))
        self.assertEqual(totals['dry_after'], sum(cell['moisture'] < cell['trigger'] for cell in state['cells']))
        self.assertAlmostEqual(totals['requested'], sum(row['amount'] for row in state['requests']))
        self.assertAlmostEqual(totals['delivered'], state['used'])
        self.assertAlmostEqual(report['tank_available'] - report['tank_remaining'], totals['delivered'])

        zones = {zone['zone']: zone for zone in report['zones']}
        self.assertGreater(zones['East']['deferred'], 0)
        self.assertGreater(zones['North']['delivered'], 0)
        recovered = {cell for zone in zones.values() for cell in zone['recovered']}
        self.assertEqual(recovered, {cell['id'] for cell in state['cells']
                                     if before[cell['id']] < cell['critical'] <= cell['moisture']})
        still_critical = {cell for zone in zones.values() for cell in zone['still_critical']}
        self.assertEqual(still_critical, {cell['id'] for cell in state['cells']
                                          if before[cell['id']] < cell['critical'] and cell['moisture'] < cell['critical']})

    def test_weather_can_make_a_plot_critical_without_water_delivery(self):
        farm = Farm(config=replace(Config(), sensor_noise=0),
                    env=replace(EnvironmentConfig(), rain_chance=0), policy='bdi')
        farm.tank = 0
        farm.trigger('pump')
        farm.tick = 720 // farm.config.tick_minutes
        for cell in farm.cells:
            cell['moisture'] = {'N-01': 30.01, 'N-02': 25}.get(cell['id'], 80)
        report = farm.step()['assessment']['cycle_report']

        self.assertEqual(report['totals']['delivered'], 0)
        self.assertEqual(report['totals']['critical_before'], 1)
        self.assertEqual(report['totals']['critical_after'], 2)
        self.assertEqual(report['zones'][0]['newly_critical'], ['N-01'])
        self.assertEqual(report['zones'][0]['still_critical'], ['N-02'])
