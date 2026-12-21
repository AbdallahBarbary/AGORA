"""Guard against accidental changes to the agent code shared by the simulation and the real pots.

Each scenario and policy runs for one simulated day. The test compares a few readable totals and a
fingerprint of the whole state, including agent messages, with values recorded on 20 December 2026.
Floats are rounded to 6 decimals before hashing so tiny platform differences don't matter.

If a change is intended, check it, then record new values:  python test_unchanged.py --record
and paste the printed dictionary over EXPECTED.
"""
import hashlib
import json
import sys
import unittest

from engine import Farm, POLICIES, SCENARIOS

CYCLES = 48


def _rounded(value):
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, dict):
        return {key: _rounded(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_rounded(item) for item in value]
    return value


def summary(scenario, policy):
    farm = Farm(scenario, seed=42, policy=policy)
    for _ in range(CYCLES):
        farm.step(snapshot=False)
    state = _rounded(farm.state())
    fingerprint = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:16]
    moisture = sum(cell['moisture'] for cell in farm.cells) / len(farm.cells)
    return dict(used=round(farm.used, 3), tank=round(farm.tank, 3),
                moisture=round(moisture, 4), fingerprint=fingerprint)


EXPECTED = {
    'healthy/baseline': {'used': 8150.0, 'tank': 28000.0, 'moisture': 74.5961, 'fingerprint': '4e6a248c84704ec1'},
    'healthy/bdi': {'used': 35953.17, 'tank': 24400.997, 'moisture': 79.1679, 'fingerprint': '46a24a54a56d066c'},
    'healthy/planning': {'used': 33996.404, 'tank': 26357.762, 'moisture': 78.9019, 'fingerprint': 'fc6fa34d41c1d9ab'},
    'one-zone/baseline': {'used': 71875.0, 'tank': 3656.25, 'moisture': 72.4134, 'fingerprint': 'be78aa8457d4b81a'},
    'one-zone/bdi': {'used': 75531.25, 'tank': 0, 'moisture': 72.9561, 'fingerprint': '75b567a37c85b5f9'},
    'one-zone/planning': {'used': 75531.25, 'tank': 0, 'moisture': 72.9498, 'fingerprint': 'b0f2acc9754ef43e'},
    'heatwave/baseline': {'used': 8150.0, 'tank': 28000.0, 'moisture': 74.5961, 'fingerprint': 'e7184db89a0cdb21'},
    'heatwave/bdi': {'used': 35953.17, 'tank': 24400.997, 'moisture': 79.1679, 'fingerprint': '7a427b6a8ec55618'},
    'heatwave/planning': {'used': 33996.404, 'tank': 26357.762, 'moisture': 78.9019, 'fingerprint': 'f2dfd128460a02b7'},
    'shortage/baseline': {'used': 18800.0, 'tank': 4200.0, 'moisture': 68.9685, 'fingerprint': '0a566d28ebb3cc8b'},
    'shortage/bdi': {'used': 22758.597, 'tank': 241.403, 'moisture': 69.5865, 'fingerprint': 'c6aee6de65ef5779'},
    'shortage/planning': {'used': 22533.16, 'tank': 466.84, 'moisture': 69.5597, 'fingerprint': '25d89f96a4104c6b'},
    'shared-shortage/baseline': {'used': 60354.167, 'tank': 0, 'moisture': 45.8607, 'fingerprint': '92d80b1fc37cfc08'},
    'shared-shortage/bdi': {'used': 60354.167, 'tank': 0, 'moisture': 45.9294, 'fingerprint': 'dbe9d7a9de325181'},
    'shared-shortage/planning': {'used': 60354.167, 'tank': 0, 'moisture': 45.8403, 'fingerprint': '43863cf5e703b653'},
    'crop-comparison/baseline': {'used': 22600.0, 'tank': 28000.0, 'moisture': 64.0207, 'fingerprint': '06aa899bad7998ef'},
    'crop-comparison/bdi': {'used': 33957.295, 'tank': 26396.871, 'moisture': 66.3046, 'fingerprint': '89212b4b51140a57'},
    'crop-comparison/planning': {'used': 28000.0, 'tank': 28000.0, 'moisture': 65.0765, 'fingerprint': 'b62d90064f18530e'},
    'response-check/baseline': {'used': 1962.5, 'tank': 28037.5, 'moisture': 73.3228, 'fingerprint': '385896a2b2b39948'},
    'response-check/bdi': {'used': 1962.5, 'tank': 28037.5, 'moisture': 73.3273, 'fingerprint': 'd79c3e866d413f45'},
    'response-check/planning': {'used': 1962.5, 'tank': 28037.5, 'moisture': 73.3273, 'fingerprint': '6d25e4d0dec2dc79'},
    'negotiation-demo/baseline': {'used': 400.0, 'tank': 29900.0, 'moisture': 72.8284, 'fingerprint': 'ef14021762593540'},
    'negotiation-demo/bdi': {'used': 4800.0, 'tank': 29900.0, 'moisture': 73.704, 'fingerprint': '4f5a45a38379cb3c'},
    'negotiation-demo/planning': {'used': 900.0, 'tank': 29900.0, 'moisture': 72.95, 'fingerprint': '33f3b3abb00ebbd5'},
}


class UnchangedResultsTests(unittest.TestCase):
    def test_every_scenario_and_policy_matches_the_recording(self):
        self.assertEqual(set(EXPECTED), {f'{s}/{p}' for s in SCENARIOS for p in POLICIES},
                         'Scenarios or policies changed: record new values on purpose.')
        for key, expected in EXPECTED.items():
            scenario, policy = key.split('/')
            with self.subTest(key):
                actual = summary(scenario, policy)
                self.assertEqual({k: actual[k] for k in ('used', 'tank', 'moisture')},
                                 {k: expected[k] for k in ('used', 'tank', 'moisture')})
                self.assertEqual(actual['fingerprint'], expected['fingerprint'],
                                 'Totals match but something else in the state or messages changed.')


if __name__ == '__main__':
    if sys.argv[1:] == ['--record']:
        recorded = {f'{s}/{p}': summary(s, p) for s in SCENARIOS for p in POLICIES}
        print('EXPECTED = {')
        for key, value in recorded.items():
            print(f'    {key!r}: {value!r},')
        print('}')
    else:
        unittest.main()
