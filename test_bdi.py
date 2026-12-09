import unittest
from dataclasses import replace

from engine import Config, Farm, ZONES
from environment import EnvironmentConfig


class BDIFarmTests(unittest.TestCase):
    def farm(self, policy='bdi'):
        return Farm('one-zone', config=replace(Config(), sensor_noise=0),
                    env=replace(EnvironmentConfig(), base_drying_rate=0, rain_chance=0),
                    policy=policy)

    def test_intention_is_retained_when_water_is_unavailable(self):
        farm = self.farm()
        farm.tank = 0
        farm.trigger('pump')
        farm.step()
        first = farm.assessments['N-01']
        self.assertEqual(first['option'], 'protect')
        self.assertEqual(first['bdi']['intention']['transition'], 'adopted')
        self.assertEqual(farm.used, 0)
        self.assertTrue(any(message['kind'] == 'intention' for message in farm.state()['messages']))

        farm.step()
        second = farm.assessments['N-01']['bdi']
        self.assertEqual(second['intention']['transition'], 'retained')
        self.assertEqual(second['intention']['since'], 1)
        self.assertEqual(second['belief']['previous_allocation'], 0)

    def test_farm_feedback_can_complete_an_intention(self):
        farm = self.farm()
        plot = next(cell for cell in farm.cells if cell['id'] == 'N-01')
        plot['moisture'] = 45
        for cell in farm.cells:
            if cell is not plot:
                cell['moisture'] = 80
        farm.step()
        self.assertAlmostEqual(farm.used, 560)

        farm.step()
        assessment = farm.assessments['N-01']
        self.assertAlmostEqual(assessment['bdi']['belief']['previous_allocation'], 560)
        self.assertEqual(assessment['bdi']['intention']['transition'], 'completed')
        self.assertEqual(assessment['option'], 'wait')

    def test_baseline_does_not_expose_bdi_intentions(self):
        farm = self.farm('baseline')
        farm.step()
        self.assertEqual(farm.state()['policy'], 'baseline')
        self.assertNotIn('bdi', farm.assessments['N-01'])

    def test_scarcity_can_revise_an_unfinished_intention(self):
        farm = self.farm()
        farm.trigger('pump')
        for cell in farm.cells:
            cell['moisture'] = 42
        farm.step()
        self.assertAlmostEqual(farm.tank, 0)
        self.assertEqual(farm.assessments['N-01']['bdi']['intention']['goal'], 'Protect soil moisture')

        farm.step()
        assessment = farm.assessments['N-01']
        self.assertLess(assessment['forecast'], 50)
        self.assertEqual(assessment['bdi']['intention']['transition'], 'revised')
        self.assertEqual(assessment['option'], 'wait')

    def test_same_local_reading_is_revised_only_when_a_peer_reports_urgent_need(self):
        for index, zone in enumerate(ZONES):
            peer = ZONES[(index + 1) % len(ZONES)]
            plot = f'{zone[0]}-01'
            with self.subTest(zone=zone, peer=peer):
                alone, shared = self.farm(), self.farm()
                for farm in (alone, shared):
                    for cell in farm.cells:
                        cell['moisture'] = 45 if cell['id'] == plot else 80
                for cell in shared.cells:
                    if cell['zone'] == peer:
                        cell['moisture'] = 18
                alone.step()
                shared.step()

                local = alone.assessments[plot]
                revised = shared.assessments[plot]
                self.assertEqual(local['bdi']['belief'], revised['bdi']['belief'])
                self.assertEqual(local['option'], 'protect')
                self.assertEqual(revised['option'], 'wait')
                self.assertEqual(revised['bdi']['proposed_litres'], local['amount'])
                self.assertEqual(revised['bdi']['intention']['transition'], 'revised')
                self.assertEqual(revised['bdi']['shared_evidence']['zones'], [peer])
                self.assertFalse(any(decision['cell'] == plot for decision in shared.last))
                self.assertEqual(shared.assessment['shared_outlook']['affected_zones'], [peer])
                self.assertEqual({type(agent) for agent in shared.agents},
                                 {type(shared.agents[0])})

    def test_outlook_distinguishes_overflow_from_missing_supply(self):
        farm = self.farm()
        farm.step()
        outlook = farm.assessment['shared_outlook']
        self.assertGreater(farm.spilled, 0)
        self.assertEqual(outlook['observed_inflow'], outlook['scheduled_inflow'])

        farm.trigger('pump')
        farm.step()
        outlook = farm.assessment['shared_outlook']
        self.assertEqual(outlook['observed_inflow'], 0)
        self.assertIn('Tank supply is below schedule', outlook['message'])

    def test_demo_exposes_a_revision_on_the_first_step(self):
        farm = Farm('shared-shortage', policy='bdi')
        farm.step()
        self.assertTrue(any(a['bdi']['intention']['transition'] == 'revised'
                            and a['bdi'].get('shared_evidence')
                            for a in farm.assessments.values()))
