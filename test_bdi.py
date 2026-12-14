import unittest
from dataclasses import replace

from engine import Config, Farm, ZONES
from environment import EnvironmentConfig
from forecast import AirDryingModel


class BDIFarmTests(unittest.TestCase):
    def farm(self, policy='bdi', **config_overrides):
        return Farm('one-zone', config=replace(Config(), sensor_noise=0, soil_dropout_rate=0, **config_overrides),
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
        # A pump and emitter large enough to refill the plot to field capacity in one step.
        farm = self.farm(delivery_litres_per_hour=60_000, emitter_mm_per_hour=200)
        plot = next(cell for cell in farm.cells if cell['id'] == 'N-01')
        plot['moisture'] = 49
        for cell in farm.cells:
            if cell is not plot:
                cell['moisture'] = 80
        farm.step()
        refill = (farm.config.target - 49) * farm.config.litres_per_point   # plentiful water: refill to full
        self.assertAlmostEqual(farm.used, refill)

        farm.step()
        assessment = farm.assessments['N-01']
        self.assertAlmostEqual(assessment['bdi']['belief']['previous_allocation'], refill)
        self.assertEqual(assessment['bdi']['intention']['transition'], 'completed')
        self.assertEqual(assessment['option'], 'wait')

    def test_refill_continues_above_the_trigger_with_the_real_emitter(self):
        # The real 3 mm/h emitter adds only ~1.3 points a step, so a refill takes many steps.
        # The intention must keep watering above the trigger instead of stopping just past it.
        farm = self.farm()
        plot = next(cell for cell in farm.cells if cell['id'] == 'N-01')
        for cell in farm.cells:
            cell['moisture'] = 55 if cell is plot else 80
        crossed_trigger = False
        for _ in range(20):
            farm.tank = farm.config.tank_capacity_litres   # water stays cheap throughout
            farm.step()
            if plot['moisture'] > farm.config.trigger + 2:
                crossed_trigger = True
                self.assertEqual(farm.assessments['N-01']['bdi']['intention']['goal'], 'Protect soil moisture')
            if plot['moisture'] > 70:
                break
        self.assertTrue(crossed_trigger)
        self.assertGreater(plot['moisture'], 70)

    def test_baseline_does_not_expose_bdi_intentions(self):
        farm = self.farm('baseline')
        farm.step()
        self.assertEqual(farm.state()['policy'], 'baseline')
        self.assertNotIn('bdi', farm.assessments['N-01'])

    def test_scarcity_can_revise_an_unfinished_intention(self):
        farm = self.farm(emitter_mm_per_hour=60)   # the shared pump, not the emitter, limits one step's dose
        farm.trigger('pump')
        plot = next(cell for cell in farm.cells if cell['id'] == 'N-01')
        for cell in farm.cells:
            cell['moisture'] = 55 if cell is plot else 80
        farm.step()   # plentiful water: the goal is field capacity, but one step's delivery falls short
        intention = farm.assessments['N-01']['bdi']['intention']
        self.assertEqual(intention['goal'], 'Protect soil moisture')
        self.assertEqual(intention['target'], farm.config.target)
        self.assertTrue(farm.config.trigger < plot['moisture'] < farm.config.target)

        farm.tank = 0   # water becomes scarce before the goal is reached
        farm.step()
        assessment = farm.assessments['N-01']
        self.assertEqual(farm.water_price['price'], 3)
        self.assertGreater(assessment['forecast'], farm.config.trigger)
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
                        cell['moisture'] = cell['trigger'] - 15 if cell['id'] == plot else 80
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

    def test_hotter_drier_air_can_change_the_action_at_the_same_moisture(self):
        config = replace(Config(), sensor_noise=0, soil_dropout_rate=0)
        env = replace(EnvironmentConfig(), rain_chance=0)
        typical, hot = [Farm(config=config, env=env, policy='bdi') for _ in range(2)]
        hot.trigger('heatwave')
        for farm in (typical, hot):
            farm.tick = 720 // farm.config.tick_minutes
            farm.cells[0]['moisture'] = 60.68   # just above the stress line: only the hot forecast drops below it
            farm.step()
        cool_plan, warm_plan = [farm.assessments['N-01'] for farm in (typical, hot)]
        self.assertEqual(cool_plan['reading'], warm_plan['reading'])
        self.assertEqual(cool_plan['level'], warm_plan['level'])
        self.assertEqual(typical.water_price['price'], hot.water_price['price'])
        self.assertLess(warm_plan['forecast'], cool_plan['forecast'])
        self.assertEqual(cool_plan['option'], 'wait')
        self.assertEqual(warm_plan['option'], 'protect')
        self.assertGreater(warm_plan['amount'], 0)

    def test_humidity_changes_drying_without_a_temperature_change(self):
        model = AirDryingModel(EnvironmentConfig(), window=3)
        expected = model.observe(dict(temperature=22.6, expected_humidity=50, humidity=50))
        dry = model.observe(dict(temperature=22.6, expected_humidity=50, humidity=30))
        self.assertGreater(dry['loss_per_cycle'], expected['loss_per_cycle'])
        self.assertAlmostEqual(dry['extra_loss_per_cycle'],
                               dry['loss_per_cycle'] - expected['loss_per_cycle'])

    def test_steady_air_does_not_get_added_on_top_of_an_established_trend(self):
        model = AirDryingModel(EnvironmentConfig(), window=3)
        air = dict(temperature=30, expected_humidity=50, humidity=30)
        model.observe(air)
        model.observe(air)
        self.assertAlmostEqual(model.observe(air)['extra_loss_per_cycle'], 0)
