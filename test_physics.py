import random
import unittest
from dataclasses import replace

from crop import relative_yield, root_zone_step, water_stress
from engine import Config, Farm, SimulatedIrrigation, SimulatedSensor
from environment import EnvironmentConfig, Weather


class FarmPhysicsTests(unittest.TestCase):
    def test_full_tank_and_severe_demand_still_require_multiple_cycles(self):
        farm = Farm('shared-shortage', policy='planning')
        first = farm.step()['assessment']['irrigation_plan']
        self.assertLessEqual(farm.used, farm.config.pump_budget + 1e-8)
        self.assertGreater(farm.tank, 0)
        self.assertTrue(any(step['litres'] > 0 for step in first['steps'][1:]))
        self.assertTrue(any(decision.get('pending', 0) > 0 for decision in farm.last))
        self.assertTrue(all(decision['allocated'] <= farm.config.plot_budget + 1e-8 for decision in farm.last))

    def test_actuator_rejects_a_dose_that_bypasses_the_scheduler(self):
        cells = [{'id': 'N-01', 'moisture': 55.0}]
        config = Config()
        actuator = SimulatedIrrigation()
        for schedule, tank in (({'N-01': config.plot_budget + 1}, 500),
                               ({'N-01': 50}, 40), ({'missing': 20}, 500)):
            with self.subTest(schedule=schedule, tank=tank):
                with self.assertRaises(ValueError):
                    actuator.apply(cells, schedule, config, tank=tank)
                self.assertEqual(cells[0]['moisture'], 55)

    def test_water_stress_slows_transpiration_and_reduces_yield_index(self):
        self.assertEqual(water_stress(30, 60), .5)
        _, _, wet = root_zone_step(70, 0, 2, 60, .15)
        _, _, dry = root_zone_step(30, 0, 2, 60, .15)
        self.assertAlmostEqual(wet, 2)
        self.assertAlmostEqual(dry, 1.15)
        self.assertLess(relative_yield(dry, 2, 1.05), relative_yield(wet, 2, 1.05))

    def test_solar_timing_and_season_change_without_inflating_the_daily_curve(self):
        weather = Weather(EnvironmentConfig(), 30, 42)
        self.assertGreater(weather.solar_factor(24), 10 * weather.solar_factor(0))
        self.assertAlmostEqual(sum(weather.solar_factor(tick) for tick in range(48)) / 48, 1, places=2)
        self.assertNotEqual(weather.daylight_hours(20), weather.daylight_hours(172))
        self.assertNotEqual(weather.crop_factor(0), weather.crop_factor(100 * 48))

    def test_probe_bias_persists_and_outages_can_recover(self):
        cell = {'id': 'N-01', 'moisture': 50.0}
        config = replace(Config(), soil_dropout_rate=1)
        sensor = SimulatedSensor(42)
        rng = random.Random(42)
        self.assertIsNone(sensor.read([cell], rng, config)['N-01'])
        fixed_bias = sensor.bias['N-01']
        self.assertNotEqual(fixed_bias, 0)
        config = replace(config, soil_dropout_rate=0)
        self.assertIsNone(sensor.read([cell], rng, config)['N-01'])
        self.assertIsNone(sensor.read([cell], rng, config)['N-01'])
        self.assertIsNotNone(sensor.read([cell], rng, config)['N-01'])
        self.assertEqual(sensor.bias['N-01'], fixed_bias)

    def test_agents_continue_to_plan_with_missing_probe_data(self):
        farm = Farm(policy='planning', config=replace(Config(), soil_dropout_rate=1))
        state = farm.step()
        self.assertTrue(all(cell['reading'] is None and cell['plan']['reading'] is None for cell in state['cells']))
        self.assertTrue(all(0 <= cell['plan']['forecast'] <= 100 for cell in state['cells']))
        self.assertIsNotNone(state['assessment']['irrigation_plan'])
