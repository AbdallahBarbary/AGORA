import unittest
from dataclasses import replace

from agents import ManagerAgent
from engine import Config, Farm
from environment import EnvironmentConfig
from planning import IrrigationPlanner


class PlanningTests(unittest.TestCase):
    def test_diagnosis_keeps_hot_dry_air_separate_from_tank_shortfall(self):
        farm = Farm('healthy', policy='planning')
        normal = farm.step()['assessment']['shared_outlook']
        self.assertEqual(normal['findings'], [])
        self.assertEqual({r['zone'] for r in normal['reports']}, {'North', 'East', 'West', 'South'})

        farm.trigger('heatwave')
        heated = farm.step()['assessment']['shared_outlook']
        self.assertEqual([f['kind'] for f in heated['findings']], ['hot-dry-air'])
        self.assertEqual(len(heated['findings'][0]['evidence']), 4)

        farm.trigger('pump')
        combined = farm.step()['assessment']['shared_outlook']
        self.assertEqual([f['kind'] for f in combined['findings']], ['supply-shortfall', 'hot-dry-air'])
        self.assertIn('0 L received', combined['findings'][0]['evidence'][0])
        self.assertTrue(any('Tank inflow below schedule' in m['text'] for m in farm.state()['messages']
                            if m['kind'] == 'shared-outlook'))

    def test_local_dry_soil_does_not_on_its_own_imply_a_cause(self):
        farm = Farm('one-zone', policy='planning')
        outlook = farm.step()['assessment']['shared_outlook']
        self.assertEqual([f['kind'] for f in outlook['findings']], ['dry-soil-unknown'])
        self.assertEqual(outlook['findings'][0]['status'], 'undetermined')

    def test_contract_net_awards_one_investigator_and_broadcasts_the_finding(self):
        farm = Farm('shared-shortage', policy='planning', config=replace(Config(), sensor_noise=0),
                    env=replace(EnvironmentConfig(), base_drying_rate=0, rain_chance=0))
        farm.tank = 0
        farm.trigger('pump')
        for cell in farm.cells:
            if cell['zone'] == 'North':
                cell['moisture'] = 20
            elif cell['zone'] == 'East' and cell['id'] == 'E-01':
                cell['moisture'] = 25
            else:
                cell['moisture'] = 80

        outlook = farm.step()['assessment']['shared_outlook']
        result = outlook['investigation']
        self.assertEqual(result['zone'], 'North')
        self.assertEqual(result['adjacent_dry_pairs'], 24)
        self.assertEqual(len(result['plot_ids']), 16)
        messages = sorted(farm.bus.feed, key=lambda message: message['id'])
        exchange = [message for message in messages if message['kind'] == 'diagnostic-task']
        acts = [(m['body']['performative'], m['sender'], m['recipient']) for m in exchange]
        self.assertEqual(acts, [
            ('cfp', 'Manager', 'all'), ('propose', 'North', 'Manager'),
            ('propose', 'East', 'Manager'), ('refuse', 'West', 'Manager'),
            ('refuse', 'South', 'Manager'), ('accept-proposal', 'Manager', 'North'),
            ('reject-proposal', 'Manager', 'East'), ('inform', 'North', 'Manager'),
        ])
        self.assertEqual({m['body']['conversation'] for m in exchange}, {result['task']})
        published = next(message for message in messages if message['kind'] == 'shared-outlook')
        self.assertGreater(published['id'], exchange[-1]['id'])
        self.assertEqual(published['body']['investigation'], result)

        farm.step()
        self.assertEqual(farm.assessment['shared_outlook']['investigation']['cycle'], 1)
        self.assertFalse(any(m['kind'] == 'diagnostic-task' and m['cycle'] == 2 for m in farm.bus.feed))

    def test_forecast_risk_can_change_current_allocation(self):
        requests = [
            dict(cell='A', zone='North', amount=400, level=31, rate=-0.8, priority='normal'),
            dict(cell='B', zone='East', amount=400, level=45, rate=0, priority='normal'),
        ]
        manager = ManagerAgent()
        allocations, plan = IrrigationPlanner().plan(
            requests, 1, 400, 0, replace(Config(), emitter_mm_per_hour=8), manager.allocate)

        self.assertEqual(plan['strategy'], 'Prioritize forecast risk')
        self.assertEqual(manager.allocate(requests, 400), {'A': 200, 'B': 200})
        self.assertEqual(allocations, {'A': 400})

    def test_pump_failure_repairs_only_future_allocations(self):
        farm = Farm('shared-shortage', policy='planning')
        farm.tank = 1000
        first = farm.step()['assessment']['irrigation_plan']
        delivered = farm.used
        past_decisions = list(farm.last)
        pending = sum(step['litres'] for step in first['steps'][1:])
        self.assertGreater(pending, 0)
        self.assertAlmostEqual(delivered, first['steps'][0]['litres'])

        farm.trigger('pump')
        revised = farm.step()['assessment']['irrigation_plan']
        self.assertEqual(revised['status'], 'repaired')
        self.assertEqual(revised['inflow_per_cycle'], 0)
        self.assertAlmostEqual(revised['previous_pending_litres'], pending)
        self.assertTrue(all(step['cycle'] >= 2 and step['litres'] == 0 for step in revised['steps']))
        self.assertEqual(farm.used, delivered)
        self.assertEqual([row for row in farm.logs if row['tick'] == 1], past_decisions)
        self.assertTrue(any(message['kind'] == 'irrigation-plan' for message in farm.state()['messages']))

    def test_selected_schedule_respects_water_budget_and_requests(self):
        farm = Farm('shared-shortage', policy='planning')
        for _ in range(20):
            starting_tank = farm.tank
            used = farm.used
            state = farm.step()
            plan = state['assessment']['irrigation_plan']
            remaining = min(farm.capacity, starting_tank + plan['inflow_per_cycle'])
            for index, step in enumerate(plan['steps']):
                if index:
                    remaining = min(farm.capacity, remaining + plan['inflow_per_cycle'])
                self.assertLessEqual(step['litres'], remaining + 1e-8)
                self.assertAlmostEqual(step['litres'], sum(step['zones'].values()))
                remaining = step['tank_after']
            self.assertAlmostEqual(farm.used - used, plan['steps'][0]['litres'])
            self.assertTrue(all(0 <= d['allocated'] <= d['amount'] for d in farm.last))
