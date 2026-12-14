import json
import unittest
from dataclasses import replace

from agents import ManagerAgent, ZoneAgent
from engine import Config, Farm, SimulatedIrrigation
from messaging import MessageBus
from negotiation import KIND
from outcomes import OutcomeMonitor


class OutcomeTests(unittest.TestCase):
    def test_repeated_independent_shortfalls_and_verified_recovery(self):
        monitor = OutcomeMonitor()
        monitor.check('A', 50, 0, 0, 0)
        for index in range(9):
            result = monitor.check('A', 50, 1, 0, 0)
            self.assertEqual(result['failed_windows'], (index + 1) // 3)
            self.assertEqual(result['investigation'], index == 8)
        for index in range(6):
            result = monitor.check('A', 51 + index, 1, 0, 0)
            if index < 5:
                self.assertTrue(result['investigation'])
        self.assertEqual(result['status'], 'recovered')
        self.assertFalse(result['investigation'])

    def test_noise_and_missing_data_do_not_become_faults(self):
        monitor = OutcomeMonitor()
        monitor.check('A', 60, 0, 0, 9.375)
        for reading in (51, 65, 53, None, 70, 55):
            result = monitor.check('A', reading, .5, -.1, 9.375)
            self.assertFalse(result['investigation'])
            self.assertEqual(result['failed_windows'], 0)

    def test_healthy_response_accounts_for_drying(self):
        monitor = OutcomeMonitor()
        monitor.check('A', 50, 0, 0, 0)
        for index in range(9):
            result = monitor.check('A', 50 + .8 * (index + 1), 1, -.2, 0)
        self.assertEqual(result['status'], 'consistent')
        self.assertEqual(result['failed_windows'], 0)

    def test_demo_detects_fault_limits_dose_and_recovers_after_repair(self):
        farm = Farm('response-check', policy='bdi')
        farm.advance(10)
        a = farm.assessments['E-01']
        self.assertTrue(a['outcome']['investigation'])
        self.assertTrue(a['response_check'])
        self.assertLessEqual(a['amount'], farm.config.plot_budget * .25)
        decision = next(d for d in farm.last if d['cell'] == 'E-01')
        self.assertGreater(decision['allocated'], 0)
        self.assertEqual(decision['delivered'], 0)
        self.assertIn('irrigation-response', [f['kind'] for f in farm.assessment['shared_outlook']['findings']])
        farm.trigger('repair-emitter', 'E-01')
        self.assertTrue(farm.assessments['E-01']['outcome']['investigation'])  # switching the simulator does not resolve belief
        farm.advance(12)
        self.assertFalse(farm.assessments['E-01']['outcome']['investigation'])
        self.assertTrue(any(d['delivered'] > 0 for d in farm.last if d['cell'] == 'E-01'))
        json.dumps(farm.state(), allow_nan=False)

    def test_blocked_water_stays_in_tank_and_soil_balance_closes(self):
        farm = Farm('response-check', policy='bdi')
        soil = lambda: sum(c['moisture'] * c['litres_per_point'] for c in farm.cells)
        start = soil()
        farm.advance(12)
        self.assertAlmostEqual(farm.initial_water + farm.supplied, farm.tank + farm.used)
        self.assertAlmostEqual(soil() - start, farm.used + farm.rain_kept - farm.evaporated - farm.irrigation_drainage, places=6)
        board = next(r for r in farm.assessment['decision_board'] if r['zone'] == 'East')
        self.assertGreater(board['allocated'], board['delivered'])
        self.assertEqual(board['investigations'], 1)


class NegotiationTests(unittest.TestCase):
    def test_demo_exposes_a_successful_counter_and_voluntary_deferral(self):
        farm = Farm('negotiation-demo', policy='bdi')
        farm.step()
        rows = {r['cell']: r for r in farm.assessment['negotiation']['plots']}
        self.assertEqual(rows['N-01']['action'], 'defer')
        self.assertEqual(rows['E-01']['action'], 'counter')
        self.assertAlmostEqual(rows['E-01']['offered'], 50)
        self.assertAlmostEqual(rows['E-01']['allocated'], 100)
        self.assertAlmostEqual(farm.used, 100)

    def request(self, cell, zone, minimum, deadline):
        return dict(cell=cell, zone=zone, crop='Lettuce', priority='normal', amount=150,
                    minimum_dose=minimum, deadline_cycles=deadline, trigger=70, critical=35,
                    litres_per_point=48, stress=.1 if minimum else 0, level=65, forecast=64,
                    rate=-.5, option='protect')

    def round(self, tank=100):
        bus = MessageBus()
        for name in ('Manager', 'East', 'South'):
            bus.register(name)
        requests = [self.request('E-01', 'East', 80, 0), self.request('S-01', 'South', 0, 5)]
        zones = [ZoneAgent('East'), ZoneAgent('South')]
        for zone, request in zip(zones, requests):
            zone.latest_assessments = {request['cell']: request}
            bus.send(1, zone.name, 'Manager', 'recommendation', request, 'Request water')
            bus.send(1, zone.name, 'Manager', 'zone-status', dict(zone=zone.name, stressed=False), 'Ready')
        config = Config()
        def respond():
            for zone in zones:
                zone.respond_to_offer(bus, 1, config)
        result = ManagerAgent().review(bus, 1, tank, config=config, negotiate=respond)
        return result, bus

    def test_counter_and_deferral_change_the_actual_allocation(self):
        result, bus = self.round()
        talks = {r['cell']: r for r in result['assessment']['negotiation']['plots']}
        self.assertEqual(talks['E-01']['offered'], 50)
        self.assertEqual(talks['E-01']['action'], 'counter')
        self.assertEqual(talks['S-01']['action'], 'defer')
        self.assertEqual(result['allocations'], {'E-01': 100, 'S-01': 0})
        self.assertTrue(talks['E-01']['minimum_met'])
        messages = sorted((m for m in bus.feed if m['kind'] == KIND), key=lambda m: m['id'])
        self.assertEqual([m['body']['phase'] for m in messages], ['offer', 'offer', 'response', 'response', 'confirm', 'confirm'])
        self.assertEqual({m['body']['conversation'] for m in messages}, {'water-1'})

    def test_counter_does_not_create_water_or_a_future_reservation(self):
        result, _ = self.round(tank=10)
        self.assertLessEqual(sum(result['allocations'].values()), 10)
        talk = next(r for r in result['assessment']['negotiation']['plots'] if r['cell'] == 'E-01')
        self.assertFalse(talk['minimum_met'])
        self.assertEqual(talk['review_at'], 2)

    def test_selective_receive_preserves_unrelated_messages(self):
        bus = MessageBus()
        bus.register('A')
        bus.send(1, 'Manager', 'A', 'decision', {}, 'An allocation')
        bus.send(1, 'Manager', 'A', KIND, {}, 'An offer')
        self.assertEqual(len(bus.receive('A', KIND)), 1)
        self.assertEqual(bus.receive('A')[0]['kind'], 'decision')

    def test_board_includes_monitoring_zones_and_matches_released_water(self):
        farm = Farm('crop-comparison', policy='bdi')
        farm.step()
        rows = farm.assessment['decision_board']
        self.assertEqual(len(rows), 4)
        self.assertAlmostEqual(sum(r['delivered'] for r in rows), farm.used)
        self.assertEqual(next(r for r in rows if r['zone'] == 'South')['requested'], 0)
        self.assertIn('Monitoring', next(r for r in rows if r['zone'] == 'South')['reason'])

    def test_planner_respects_confirmed_caps_and_physics(self):
        farm = Farm('crop-comparison', policy='planning')
        for _ in range(12):
            old_used = farm.used
            farm.step()
            self.assertAlmostEqual(farm.used - old_used, farm.assessment['irrigation_plan']['steps'][0]['litres'])
            self.assertLessEqual(farm.used - old_used, farm.config.pump_budget + 1e-8)
            for d in farm.last:
                self.assertLessEqual(d['allocated'], d.get('current_cap', farm.config.plot_budget) + 1e-8)


if __name__ == '__main__':
    unittest.main()
