import unittest

from pots import WET_MARGIN, assess_pots

NOW = 1800000000


def pot(raw, **kwargs):
    # 900 is dry and 400 is drained, so 5 ADC counts are one point of the span.
    return dict(crop='Lettuce', raw=raw, dry=900, wet=400, capacity_ml=200) | kwargs


def first(*pots):
    data = dict(now=NOW, budget_ml=10, pots=list(pots) + [dict(crop='')] * (4 - len(pots)))
    return assess_pots(data)['pots'][0]


class WetMarginTests(unittest.TestCase):
    def test_slightly_wetter_than_drained_counts_as_fully_wet(self):
        for raw in (400, 390, 400 - 5 * WET_MARGIN):
            with self.subTest(raw=raw):
                row = first(pot(raw))
                self.assertEqual(row['level'], 100)
                self.assertEqual(row['requested_ml'], 0)
                self.assertEqual(row['status'], 'Above stress line')

    def test_reversed_probe_gets_the_same_margin(self):
        self.assertEqual(first(pot(640, dry=100, wet=600))['level'], 100)

    def test_far_past_wet_and_any_reading_past_dry_stay_invalid(self):
        for raw in (400 - 5 * WET_MARGIN - 1, 300, 901, 0, 1023):
            with self.subTest(raw=raw):
                row = first(pot(raw))
                self.assertIsNone(row['level'])
                self.assertIn('Check probe', row['status'])

    def test_exactly_dry_is_zero_not_negative_zero(self):
        self.assertEqual(str(first(pot(900))['level']), '0.0')

    def test_very_wet_history_does_not_block_a_forecast(self):
        history = [[NOW - 1800, 390], [NOW - 1200, 560], [NOW - 600, 570]]
        row = first(pot(590, history=history))
        self.assertIn('level', row)
        self.assertNotIn('Check', row['status'])


if __name__ == '__main__':
    unittest.main()
