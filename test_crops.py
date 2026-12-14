import json
import unittest
from dataclasses import replace

from agents import ManagerAgent
from crop_profiles import PROFILES, TUCSON, radiation
from station_climate import monthly_extremes
from calibrate import FILES
from engine import Config, Farm, SimulatedIrrigation
from environment import EnvironmentConfig
from run_store import RunStore


class CropTests(unittest.TestCase):
    @unittest.skipUnless(len(FILES) == 2, 'Requires Tucson 2024 and 2025')
    def test_station_inputs_reproduce_offline_table(self):
        self.assertEqual(monthly_extremes(), TUCSON)

    def test_fao_radiation_and_root_storage_examples(self):
        self.assertAlmostEqual(radiation(246, -20), 32.2, delta=.1)
        profile = replace(PROFILES['North'], root_depth_m=.8)
        farm = Farm(config=Config(available_water_mm_per_m=170), crops={'North': profile})
        tomato = farm.crop_growth('North', 0)
        self.assertAlmostEqual(tomato['taw_mm'], 136)
        self.assertAlmostEqual(tomato['raw_mm'], 54.4)

    def test_midseason_et_conserves_daily_volume_across_timestep_sizes(self):
        for minutes in (15, 30, 60):
            farm = Farm(config=Config(tick_minutes=minutes, sensor_noise=0, soil_dropout_rate=0),
                        env=EnvironmentConfig(rain_chance=0, drying_spread=0))
            for c in farm.cells:
                c['moisture'] = 100
            wheat = farm.crop_growth('South', 0)
            self.assertAlmostEqual(wheat['kc'], 1.15)
            farm.advance(1440 // minutes)
            expected = wheat['eto_mm_day'] * 1.15 * 100
            self.assertAlmostEqual(farm.crop_water['S-01'][1], expected, delta=expected * .005)

    def farm(self, scenario='crop-comparison', policy='bdi', **kwargs):
        return Farm(scenario, policy=policy,
                    config=replace(Config(), sensor_noise=0, soil_dropout_rate=0),
                    env=replace(EnvironmentConfig(), rain_chance=0), **kwargs)

    def test_equal_moisture_produces_crop_specific_decisions(self):
        farm = self.farm()
        farm.step()
        for zone in ('North', 'South'):
            self.assertTrue(all(a['option'] == 'wait' for a in farm.assessments.values() if a['zone'] == zone))
        for zone in ('East', 'West'):
            self.assertTrue(all(a['option'] == 'protect' for a in farm.assessments.values() if a['zone'] == zone))
        self.assertEqual({z['crop'] for z in farm.state()['zones']}, {'Tomato', 'Lettuce', 'Pepper', 'Wheat'})
        json.dumps(farm.state(), allow_nan=False)

    def test_same_soil_different_root_storage_and_dose_response(self):
        farm = self.farm()
        cells = [dict(next(c for c in farm.cells if c['zone'] == z)) for z in ('North', 'East', 'West', 'South')]
        self.assertEqual({cfg.available_water_mm_per_m for cfg in farm.zone_configs.values()}, {160})
        self.assertEqual([c['litres_per_point'] for c in cells], [112, 48, 80, 160])
        SimulatedIrrigation().apply(cells, {c['id']: 48 for c in cells}, farm.config, tank=1000)
        self.assertAlmostEqual(cells[1]['moisture'], 66)
        self.assertAlmostEqual(cells[3]['moisture'], 65.3)

    def test_growth_stage_changes_demand(self):
        for crop in PROFILES.values():
            self.assertNotEqual(crop.growth(0, 30)['demand_factor'], crop.growth(200 * 48, 30)['demand_factor'])

    def test_full_water_balance_with_rain_irrigation_and_drainage(self):
        for policy in ('baseline', 'bdi', 'planning'):
            farm = Farm('shared-shortage', policy=policy, env=replace(EnvironmentConfig(), rain_chance=.3))
            soil = lambda: sum(c['moisture'] * c['litres_per_point'] for c in farm.cells)
            start = soil()
            for _ in range(100):
                old_used = farm.used
                farm.step(snapshot=False)
                self.assertLessEqual(farm.used - old_used, farm.config.pump_budget + 1e-7)
                self.assertTrue(all(0 <= c['moisture'] <= 100 for c in farm.cells))
            self.assertAlmostEqual(soil() - start, farm.used + farm.rain_kept - farm.evaporated - farm.irrigation_drainage, places=6)
            self.assertAlmostEqual(farm.initial_water + farm.supplied, farm.used + farm.tank, places=6)

    def test_hand_watering_uses_local_storage(self):
        farm = self.farm()
        cell = next(c for c in farm.cells if c['id'] == 'E-01')
        farm.trigger('water', 'E-01')
        self.assertAlmostEqual(cell['moisture'], 65 + 1000 / 48)

    def test_saved_summary_counts_crop_thresholds(self):
        farm = self.farm()
        for c in farm.cells:
            c['moisture'] = 32
        summary = RunStore._summary(farm.state())
        self.assertEqual(summary['critical_plots'], 32)  # lettuce and pepper, not tomato or wheat

    def test_wheat_can_outrank_lettuce_when_severely_stressed(self):
        farm = self.farm()
        for c in farm.cells:
            c['moisture'] = 10 if c['zone'] == 'South' else 65
        farm.step()
        self.assertGreater(sum(r['allocated'] for r in farm.last if r['zone'] == 'South'), 0)
        self.assertFalse(any(r['allocated'] > 0 for r in farm.last if r['zone'] != 'South'))

    def request(self, cell, *, amount=100, minimum=50, stress=.1, deadline=0, priority='normal', **extra):
        return dict(cell=cell, zone='East', crop='Lettuce', amount=amount, minimum_dose=minimum,
                    stress=stress, deadline_cycles=deadline, priority=priority,
                    trigger=70, critical=35, litres_per_point=48, **extra)

    def test_protection_precedes_optional_refill_and_respects_deadline(self):
        requests = [self.request('refill', minimum=0, stress=0, deadline=20),
                    self.request('later', deadline=3), self.request('soon', deadline=1)]
        self.assertEqual(ManagerAgent().allocate(requests, 75), {'refill': 0, 'later': 25, 'soon': 50})

    def test_severe_shares_are_capped_and_redistributed(self):
        requests = [self.request('a', amount=10, minimum=10, priority='critical', stress=.8),
                    self.request('b', amount=200, minimum=200, priority='critical', stress=.6),
                    self.request('c', minimum=50)]
        result = ManagerAgent().allocate(requests, 100)
        self.assertEqual(result, {'a': 10, 'b': 90, 'c': 0})

    def test_previous_deferrals_break_equal_risk_ties(self):
        requests = [self.request('a'), self.request('b', deferred_cycles=2)]
        self.assertEqual(ManagerAgent().allocate(requests, 50), {'a': 0, 'b': 50})

    def test_crop_allocations_respect_tank_pump_and_emitters(self):
        config = replace(Config(), delivery_litres_per_hour=100, emitter_mm_per_hour=.4)
        requests = [self.request(str(i), amount=500, minimum=500, priority='critical') for i in range(4)]
        for tank in (0, 15, 1000):
            result = ManagerAgent().allocate(requests, tank, config)
            self.assertLessEqual(sum(result.values()), min(tank, config.pump_budget) + 1e-8)
            self.assertTrue(all(0 <= value <= config.plot_budget for value in result.values()))

    def test_sensor_failure_still_exposes_uncertainty(self):
        farm = self.farm()
        farm.config = replace(farm.config, soil_dropout_rate=1)
        farm.step()
        self.assertTrue(all(a['confidence'] == 'low' for a in farm.assessments.values()))


if __name__ == '__main__':
    unittest.main()
