import unittest
from dataclasses import replace

from engine import Config, Farm
from environment import EnvironmentConfig
from pricing import forecast_price, project_tank


class ForecastPricingTests(unittest.TestCase):
    def test_surplus_and_shortfall_at_the_same_tank_level(self):
        tank = 1000
        surplus = project_tank(tank, tank, 300, [100] * 4)
        self.assertEqual(surplus.overflow, 600)
        self.assertEqual(surplus.ending, 900)
        self.assertEqual(forecast_price(tank, surplus, tank, 2), (0, 'overflow'))

        shortfall = project_tank(tank, tank, 50, [100, 100, 900, 300])
        self.assertEqual(shortfall.overflow, 0)
        self.assertGreater(shortfall.unmet, 0)
        self.assertEqual(forecast_price(tank, shortfall, tank, 2), (3, 'shortfall'))

    def test_shortfall_takes_priority_over_earlier_spill(self):
        projection = project_tank(1000, 1000, 250, [100, 200, 1400])
        self.assertGreater(projection.overflow, 0)
        self.assertGreater(projection.unmet, 0)
        self.assertEqual(forecast_price(1000, projection, 1000, 2), (3, 'shortfall'))

    def test_agents_use_the_forecast_price_before_they_propose(self):
        config = replace(Config(), sensor_noise=0)
        env = replace(EnvironmentConfig(), rain_chance=0, base_drying_rate=.04)
        current, forecast = [
            Farm(config=config, env=env, policy='planning', pricing=mode)
            for mode in ('current', 'forecast')
        ]
        for farm in (current, forecast):
            for cell in farm.cells:
                cell['moisture'] = 55 if cell['id'] == 'N-01' else 80
            farm.step()

        self.assertEqual(current.water_price['price'], 1)
        self.assertEqual(forecast.water_price['price'], 0)
        plan = forecast.assessments['N-01']
        self.assertEqual(plan['forecast'], current.assessments['N-01']['forecast'])
        # Both prices mean plentiful water, so the plot below the stress line is refilled to field capacity.
        room = min(config.target - plan['forecast'], config.target - plan['level'])   # capped by room in the soil
        self.assertAlmostEqual(plan['amount'], room * config.litres_per_point)
        self.assertTrue(all(agent.price == 0 for agent in forecast.agents))
        self.assertTrue(all(agent.price == 1 for agent in current.agents))

    def test_pump_bottleneck_raises_price_with_a_full_tank(self):
        farm = Farm('shared-shortage', policy='bdi')
        farm.step()   # zones report a deficit far beyond what the pump can deliver in a few hours
        farm.step()
        signal = farm.water_price
        self.assertEqual(signal['reason'], 'delivery-limit')
        self.assertAlmostEqual(signal['price'], 1 + 2 * signal['delivery_scarcity'])
        self.assertGreater(signal['price'], 1 + 2 * (1 - signal['tank'] / 30_000))
        self.assertFalse(Farm('shared-shortage', policy='baseline').step()['water_price'].get('delivery_scarcity'))

    def test_heat_raises_price_before_a_full_tank_drains(self):
        farm = Farm('healthy', policy='planning', pricing='forecast')
        farm.trigger('heatwave')
        state = farm.step()
        signal = state['water_price']
        self.assertEqual(signal['tank'], state['capacity'])
        self.assertEqual(signal['reason'], 'shortfall')
        self.assertGreater(signal['projection']['unmet'], 0)
        normal = Farm('healthy', policy='planning', pricing='forecast').step()['water_price']
        self.assertGreater(signal['price'], normal['price'])
        self.assertGreater(signal['price'], 1)
