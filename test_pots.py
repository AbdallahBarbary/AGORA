import json
import unittest
from copy import deepcopy

from pots import assess_pots


NOW = 1800000000


def pot(crop='Tomato', raw=600, **kwargs):
    # A drop of five ADC counts represents one point of this pot's water span.
    return dict(crop=crop, raw=raw, dry=900, wet=400, capacity_ml=200) | kwargs


def snapshot(*pots, budget=40):
    return dict(now=NOW, budget_ml=budget, pots=list(pots) + [dict(crop='')] * (4 - len(pots)))


class LivePotTests(unittest.TestCase):
    def test_same_reading_movable_crops_and_no_forecast_by_default(self):
        result = assess_pots(snapshot(*[pot(name, 575) for name in
                                        ('Wheat', 'Pepper', 'Tomato', 'Lettuce')]))
        rows = result['pots']
        self.assertEqual([r['trigger'] for r in rows], [45, 70, 60, 70])
        self.assertEqual([r['allocated_ml'] for r in rows], [0, 10, 0, 10])
        self.assertEqual([r['level'] for r in rows], [65] * 4)
        self.assertTrue(all(r['forecast'] is None for r in rows))
        self.assertEqual(result['next'], 1)

    def test_individual_capacity_and_reversed_probe(self):
        result = assess_pots(snapshot(pot(raw=610, capacity_ml=50),
                                      pot(raw=390, dry=100, wet=600)))
        a, b = result['pots'][:2]
        self.assertEqual((a['level'], b['level']), (58, 58))
        self.assertEqual((a['requested_ml'], b['requested_ml']), (1, 4))
        self.assertEqual((a['allocated_ml'], b['allocated_ml']), (1, 4))
        self.assertEqual(result['next'], 0)

    def test_budget_prioritizes_critical_and_caps_each_pot(self):
        data = snapshot(pot(raw=620), pot(raw=850), pot(raw=800), pot(raw=500), budget=9)
        result = assess_pots(data)
        amounts = [p['allocated_ml'] for p in result['pots']]
        self.assertEqual(result['next'], 1)
        self.assertGreater(amounts[1], amounts[2])
        self.assertGreater(amounts[2], 0)
        self.assertEqual(amounts[0], 0)
        self.assertEqual(amounts[3], 0)
        self.assertLessEqual(sum(amounts), 9)
        data['budget_ml'] = 1000
        self.assertEqual([p['allocated_ml'] for p in assess_pots(data)['pots']], [8, 10, 10, 0])
        data['budget_ml'] = 0
        empty = assess_pots(data)
        self.assertIsNone(empty['next'])
        self.assertEqual(empty['pots'][1]['requested_ml'], 10)
        self.assertFalse(any(p['allocated_ml'] for p in empty['pots']))

    def test_early_protection_uses_real_elapsed_time(self):
        history = [[NOW - 1800, 560], [NOW - 1200, 570], [NOW, 590]]
        data = snapshot(pot(raw=590, history=history), pot(raw=590))
        original = deepcopy(data)
        result = assess_pots(data)
        a, b = result['pots'][:2]
        self.assertEqual(a['level'], 62)
        self.assertAlmostEqual(a['forecast'], 50)
        self.assertAlmostEqual(a['hours_to_stress'], 2 / 12)
        self.assertIn('Early', a['status'])
        self.assertEqual(a['allocated_ml'], 10)
        self.assertEqual(b['allocated_ml'], 0)
        self.assertIsNone(b['hours_to_stress'])
        self.assertEqual(assess_pots(data), result)
        self.assertEqual(original, data)
        json.dumps(result, allow_nan=False)

    def test_stale_short_noisy_and_wetted_segments_do_not_trigger(self):
        for samples in ([[NOW - 18000, 500], [NOW - 17000, 520]],
                        [[NOW - 5000, 500], [NOW - 4500, 530]],
                        [[NOW - 60, 540], [NOW - 10, 580]],
                        [[NOW - 1200, 585], [NOW - 600, 589]],
                        [[NOW - 1200, 500], [NOW - 600, 610]]):
            with self.subTest(samples=samples):
                result = assess_pots(snapshot(pot(raw=590, history=samples)))
                self.assertIsNone(result['pots'][0]['forecast'])
                self.assertIsNone(result['next'])

    def test_wait_after_watering_then_exclude_old_history(self):
        history = [[NOW - 2000, 530], [NOW - 1200, 550]]
        result = assess_pots(snapshot(pot(raw=800, last_water_s=NOW - 10),
                                      pot(raw=590, last_water_s=NOW - 600, history=history)))
        self.assertIn('Wait', result['pots'][0]['status'])
        self.assertIsNone(result['pots'][1]['forecast'])
        self.assertIsNone(result['next'])

    def test_invalid_pot_isolated_from_valid_neighbor(self):
        for bad in (None, {}, pot(crop=['Tomato']), pot('Rose'), pot(wet=880),
                    pot(raw=0), pot(raw=1023), pot(raw=False), pot(raw=910),
                    pot(raw=690.5), pot(raw=300), pot(dry=None), pot(capacity_ml=0),
                    pot(capacity_ml=float('inf')), pot(history=[[NOW + 1, 600]]),
                    pot(history=[[200, 500], [199, 510]]), pot(history=[[100]]),
                    pot(history=[[100, 600]] * 513), pot(last_water_s=NOW + 1)):
            with self.subTest(bad=bad):
                result = assess_pots(snapshot(bad, pot(raw=750)))
                row = result['pots'][0]
                self.assertEqual(row['requested_ml'], 0)
                self.assertEqual(row['allocated_ml'], 0)
                self.assertTrue(row['status'])
                self.assertEqual(result['next'], 1)
                json.dumps(result, allow_nan=False)

    def test_invalid_shared_settings(self):
        for bad in (None, {}, snapshot() | dict(pots=[{}]), snapshot() | dict(now=True),
                    snapshot() | dict(now=NOW * 1000), snapshot(budget=float('nan')),
                    snapshot(budget='20'), snapshot(budget=-1), snapshot(budget=1001)):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    assess_pots(bad)


if __name__ == '__main__':
    unittest.main()
