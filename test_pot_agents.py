import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from copy import deepcopy
from pathlib import Path

import server
from forecast import TrendForecaster
from pot_agents import GAP_RESET, REPLY_TIMEOUT, ROUND_SECONDS, PotAgents, PotZoneAgent, TimedTrendForecaster
from pot_log import PotLog
from pots import assess_pots, safety_problem

T0 = 1_800_000_000
CROPS = ('Tomato', 'Lettuce', 'Pepper', 'Wheat')


def data(levels, budget=10, crops=CROPS, source='live', last_water=None):
    pots = []
    for i, (crop, level) in enumerate(zip(crops, levels)):
        pot = dict(crop=crop, raw=None if level is None else round(900 - 5 * level), dry=900, wet=400, capacity_ml=200)
        if last_water and i in last_water:
            pot['last_water_s'] = last_water[i]
        pots.append(pot)
    return dict(now=T0, budget_ml=budget, source=source, session='t', pots=pots)


class PotAgentTests(unittest.TestCase):
    def setUp(self):
        self.agents = PotAgents()

    def run_round(self, levels, at, **kwargs):
        request = data(levels, **kwargs)
        rule = assess_pots(request)
        result, view = self.agents.advise(request, deepcopy(rule), now=T0 + at)
        return rule, result, view

    def test_the_agents_decide_by_default(self):
        self.assertEqual(PotAgents().mode, 'control')
        rule, result, view = self.run_round([50, 65, 75, 60], 0)
        self.assertEqual(view['mode'], 'control')
        self.assertTrue(all(row['status'].startswith('Agents:') for row in result['pots']))
        self.assertEqual(result['pots'][0]['forecast'], view['pots'][0]['forecast'])   # cards show the agents' forecast

    def test_testing_mode_never_changes_the_rules_advice(self):
        self.agents.set_mode('advise')
        rule, result, view = self.run_round([50, 65, 75, 60], 0)
        self.assertEqual(result, rule)
        self.assertEqual(view['mode'], 'advise')
        self.assertEqual(len(view['pots']), 4)

    def test_sample_data_never_reaches_the_agents(self):
        rule, result, view = self.run_round([50, 65, 75, 60], 0, source='sample')
        self.assertIsNone(view)
        self.assertEqual(result, rule)
        self.assertEqual(self.agents.round, 0)

    def test_one_round_every_five_minutes(self):
        self.assertEqual(self.run_round([50, 65, 75, 60], 0)[2]['round'], 1)
        view = self.run_round([50, 65, 75, 60], ROUND_SECONDS - 1)[2]
        self.assertEqual((view['round'], view['seconds_to_next_round']), (1, 1))
        self.assertEqual(self.run_round([50, 65, 75, 60], ROUND_SECONDS)[2]['round'], 2)

    def test_a_changed_crop_starts_a_new_round_and_agent(self):
        self.run_round([50, 65, 75, 60], 0)
        old = self.agents.agents[1]
        view = self.run_round([50, 65, 75, 60], 10, crops=('Tomato', 'Wheat', 'Pepper', 'Wheat'))[2]
        self.assertEqual(view['round'], 2)
        self.assertIsNot(self.agents.agents[1], old)
        self.assertEqual(view['pots'][1]['crop'], 'Wheat')

    def test_dry_pots_negotiate_and_messages_use_millilitres(self):
        view = self.run_round([50, 65, 75, 60], 0)[2]
        north, east = view['pots'][:2]
        self.assertEqual((north['state'], north['allocated_ml']), ('adjusted', 10))
        self.assertEqual((east['state'], east['allocated_ml']), ('rejected', 0))
        self.assertEqual(view['pots'][2]['state'], 'monitoring')
        texts = [m['text'] for m in view['messages']]
        self.assertTrue(any('Provisional offer to North' in t for t in texts))
        self.assertTrue(any('counter' in t for t in texts))
        self.assertFalse(any(' L.' in t or ' L ' in t for t in texts))
        self.assertTrue(any('Tank 10 mL' in t for t in texts))
        self.assertLessEqual(sum(p['allocated_ml'] for p in view['pots']), 10)

    def test_each_agent_looks_up_its_crop_and_introduces_itself_once(self):
        view = self.run_round([50, 65, 75, 60], 0)[2]
        intro = [m['text'] for m in view['messages'] if m['kind'] == 'crop-profile']
        self.assertEqual(intro, ['I look after the tomato pot.', 'I look after the lettuce pot.',
                                 'I look after the pepper pot.', 'I look after the wheat pot.'])
        self.assertEqual(view['pots'][0]['crop_belief'], 'I’m a tomato pot. FAO-56 says stress below 60%.')   # on the card
        self.assertEqual([p['trigger'] for p in view['pots']], [60, 70, 70, 45])
        view = self.run_round([50, 65, 75, 60], ROUND_SECONDS)[2]
        self.assertFalse(any(m['kind'] == 'crop-profile' for m in view['messages']))

    def test_unlisted_plant_uses_its_group_and_the_typed_name_never_matters(self):
        for name in ('Basil', 'Bazil', 'tomato??'):
            with self.subTest(name=name):
                request = data([50, 65, 75, 60])
                request['pots'][0].update(crop=name, crop_group='Leafy plants and herbs')
                view = PotAgents().advise(request, assess_pots(request), now=T0)[1]
                north = view['pots'][0]
                self.assertEqual((north['trigger'], north['crop']), (70, name))
                self.assertIn('leafy plants and herbs group: stress below 70%, estimated', north['crop_belief'])
                self.assertGreater(north['requested_ml'], 0)

    def test_unknown_crop_never_gets_water(self):
        for crop, group in (('Basil', None), ('Basil', 'Magic plants'), ('Tomatoe', None)):
            with self.subTest(crop=crop, group=group):
                request = data([20, 90, 90, 90])
                request['pots'][0].update(crop=crop, crop_group=group)
                result, view = PotAgents().advise(request, assess_pots(request), now=T0)
                self.assertEqual((view['pots'][0]['state'], view['pots'][0]['allocated_ml']), ('unknown crop', 0))
                self.assertEqual((result['pots'][0]['allocated_ml'], result['next']), (0, None))
                self.assertIn('until a crop or group is chosen', view['pots'][0]['reason'])

    def test_the_agent_and_the_guard_agree_on_every_raw_value(self):
        for dry, wet in ((900, 400), (100, 600), (500, 520)):
            for raw in (*range(1024), None, True, 512.5, -1, 1024):
                pot = dict(crop='Tomato', raw=raw, dry=dry, wet=wet, capacity_ml=200)
                rule = assess_pots(dict(now=T0, budget_ml=10, pots=[pot] + [dict(crop='')] * 3))['pots'][0]['level']
                level, problem = PotZoneAgent.convert(pot)
                self.assertEqual(level, rule, (dry, wet, raw))
                self.assertEqual(level is None, bool(safety_problem(pot, T0)), (dry, wet, raw))
                self.assertEqual(level is None, bool(problem))

    def test_a_zone_agent_judges_its_own_reading(self):
        agent = PotZoneAgent('North', 'Tomato')
        good = data([50, 0, 0, 0])['pots'][0]
        self.assertTrue(agent.perceive(good, T0))
        self.assertEqual((agent.raw, agent.level, agent.lost), (650, 50, False))
        self.assertFalse(agent.perceive(dict(good, raw=0), T0))
        self.assertEqual((agent.level, agent.problem, agent.lost, agent.fallbacks), (None, 'my probe looks disconnected', True, 1))
        agent.perceive(good, T0)
        self.assertTrue(agent.lost)      # one good reading is not enough
        agent.perceive(dict(good, last_water_s=T0 - 100), T0)
        self.assertEqual((agent.lost, agent.soak_left), (False, 200))

    def test_the_guard_only_blocks_and_the_rules_amounts_are_never_used(self):
        request = data([50, 65, 75, 60])
        rule = assess_pots(request)
        for row in rule['pots']:
            row.update(requested_ml=99, allocated_ml=99)
        result = self.agents.advise(request, dict(rule, next=3), now=T0)[0]
        self.assertEqual([row['allocated_ml'] for row in result['pots']], [10, 0, 0, 0])
        self.assertEqual(result['next'], 0)
        request['pots'][0]['last_water_s'] = T0 - 10
        result = self.agents.advise(request, assess_pots(request), now=T0 + 20)[0]
        self.assertEqual((result['pots'][0]['allocated_ml'], result['next']), (0, None))

    def timed(self, minutes, levels, water=None, horizon=12):
        forecaster = TimedTrendForecaster(3, 12)
        forecaster.times.extend(T0 + 60 * m for m in minutes)
        return forecaster.predict(levels, water or [0] * (len(levels) - 1), horizon)

    def test_even_readings_forecast_exactly_as_before(self):
        levels, water = [60, 59.2, 63.1, 62.4, 61.9], [0, 5, 0, 0]
        for n in range(1, 6):
            for horizon in (0, 1, 12):
                self.assertAlmostEqual(self.timed(range(0, 5 * n, 5), levels[:n], water[:n - 1], horizon),
                                       TrendForecaster(3).predict(levels[:n], water[:n - 1], horizon))

    def test_a_12_minute_gap_recovers_the_true_drying_rate(self):
        minutes = [0, 5, 17, 22]                       # one 12-minute gap; true drying is 0.2 points a minute
        levels = [70 - .2 * m for m in minutes]
        now, later = self.timed(minutes, levels, horizon=0), self.timed(minutes, levels)
        self.assertAlmostEqual(now, levels[-1])
        self.assertAlmostEqual((now - later) / 60, .2)
        by_count = TrendForecaster(3)
        old = (by_count.predict(levels, [0] * 3, 0) - by_count.predict(levels, [0] * 3, 12)) / 60
        self.assertGreater(abs(old - .2), .05)         # counting readings got this wrong

    def test_readings_seconds_apart_are_not_a_trend(self):
        self.assertAlmostEqual(self.timed([0, .2, .4], [60, 59, 58]), 59)

    def test_running_agents_use_the_real_time_between_rounds(self):
        for minute in (0, 5, 17, 22):
            view = self.run_round([80 - .2 * minute, 90, 90, 90], 60 * minute)[2]
        north = view['pots'][0]
        self.assertAlmostEqual((north['level'] - north['forecast']) / 60, .2, places=2)

    def test_each_agent_keeps_its_own_clock(self):
        self.run_round([50, 65, 75, 60], 0)
        self.agents.agents[1].next_look_at = T0 + 100     # East wants to look sooner than the others
        self.assertEqual(self.run_round([50, 65, 75, 60], 99)[2]['round'], 1)
        view = self.run_round([50, 65, 75, 60], 100)[2]
        self.assertEqual(view['round'], 2)
        looks = [m['sender'] for m in view['messages'] if m['kind'] == 'look']
        self.assertEqual(looks, ['East'])
        self.assertEqual({a.next_look_at for a in self.agents.agents}, {T0 + 100 + ROUND_SECONDS})   # all joined in

    def silent(self, *phases):
        """Make East stop answering from the given message kind on."""
        east, react = self.agents.agents[1], PotZoneAgent.react
        east.react = lambda bus: (False if bus.inboxes['East'] and bus.inboxes['East'][0]['kind'] in phases else react(east, bus))

    def test_a_silent_agent_cannot_stall_the_round(self):
        for phase in ('tank-status', 'shared-outlook', 'water-negotiation'):
            with self.subTest(silent_from=phase):
                self.agents = PotAgents()
                self.run_round([50, 65, 75, 60], 0)
                self.agents.book.release(1, 1, 'test')   # so East has to compete and gets an offer
                self.silent(phase)
                _, result, view = self.run_round([50, 65, 75, 60], ROUND_SECONDS)
                self.assertEqual(view['round'], 1)                       # waiting for East
                self.assertIsNone(result['next'])                        # and no water meanwhile
                for later in (REPLY_TIMEOUT - 1, REPLY_TIMEOUT):
                    _, result, view = self.run_round([50, 65, 75, 60], ROUND_SECONDS + later)
                self.assertEqual((view['round'], view['silent']), (2, ['East']))
                self.assertEqual(view['pots'][1]['state'], 'fallback')
                self.assertGreater(view['pots'][0]['requested_ml'], 0)
                del self.agents.agents[1].react                          # East answers again
                view = self.run_round([50, 65, 75, 60], 2 * ROUND_SECONDS + 10)[2]
                self.assertEqual((view['round'], view['silent']), (3, []))
                self.assertNotEqual(view['pots'][1]['state'], 'fallback')

    def test_the_manager_chooses_the_pot_and_agents_report_their_own_wait(self):
        self.run_round([50, 65, 20, 60], 0, budget=40)                   # West is critically dry
        manager = self.agents.manager
        self.assertEqual(manager.choose_next({0: 5, 1: 5, 2: 5}), 2)
        self.assertEqual(manager.choose_next({0: 5, 1: 5, 2: 0}), 0)
        self.assertIsNone(manager.choose_next({0: 0, 1: 0}))
        self.run_round([50, 65, 20, 60], ROUND_SECONDS, budget=40)
        self.assertEqual([a.waits for a in self.agents.agents], [1, 1, 1, 0])
        self.assertEqual(manager.requests[2]['wait_rounds'], 1)

    def test_clearing_a_tag_updates_the_card_and_frees_its_water(self):
        self.run_round([50, 65, 75, 60], 0)
        self.assertTrue(self.agents.book.active(pot=1))
        view = self.run_round([50, 65, 75, 60], 10, crops=('Tomato', '', 'Pepper', 'Wheat'))[2]
        self.assertEqual((view['pots'][1]['state'], view['pots'][1]['crop']), ('no crop', None))
        self.assertFalse(self.agents.book.active(pot=1))
        view = self.run_round([50, 65, 75, 60], 20, crops=('', '', '', ''))[2]
        self.assertEqual({p['state'] for p in view['pots']}, {'no crop'})

    def test_no_budget_means_no_water(self):
        view = self.run_round([50, 65, 75, 60], 0, budget=0)[2]
        self.assertTrue(all(p['allocated_ml'] == 0 for p in view['pots']))

    def test_lost_reading_falls_back_then_recovers_slowly(self):
        self.run_round([50, 65, 75, 60], 0)
        view = self.run_round([None, 65, 75, 60], ROUND_SECONDS)[2]
        self.assertEqual((view['pots'][0]['state'], view['pots'][0]['allocated_ml']), ('fallback', 0))
        self.assertEqual(view['fallbacks'], 1)
        first_back = self.run_round([48, 65, 75, 60], 2 * ROUND_SECONDS)[2]['pots'][0]
        self.assertTrue(first_back['recovering'])
        self.assertEqual(first_back['allocated_ml'], 0)
        self.assertIn('Reading just recovered', first_back['reason'])
        second_back = self.run_round([48, 65, 75, 60], 3 * ROUND_SECONDS)[2]['pots'][0]
        self.assertFalse(second_back['recovering'])
        self.assertGreater(second_back['requested_ml'], 0)
        # Water now, or a reserved slot if another pot already holds this one.
        self.assertTrue(second_back['allocated_ml'] > 0 or second_back['next_slot'])

    def test_a_newly_calibrated_pot_is_set_up_not_failed(self):
        view = self.run_round([None, None, 75, 60], 0)[2]
        self.assertEqual(view['pots'][0]['state'], 'setup')
        self.assertEqual(view['fallbacks'], 0)
        view = self.run_round([50, None, 75, 60], 20)[2]   # calibrated: a round starts at once
        self.assertEqual(view['round'], 2)
        self.assertFalse(view['pots'][0]['recovering'])
        self.assertGreater(view['pots'][0]['allocated_ml'], 0)
        self.assertEqual(self.run_round([50, None, 75, 60], 40)[2]['round'], 2)   # no extra rounds after that

    def test_waiting_counts_rounds_below_the_line_without_water(self):
        for n in range(3):
            view = self.run_round([50, 65, 75, 60], n * ROUND_SECONDS)[2]
        self.assertEqual([p['wait_rounds'] for p in view['pots']], [2, 2, 0, 0])
        self.agents.pulse_result(0, 4.0, 'e1')
        view = self.run_round([50, 65, 75, 60], 3 * ROUND_SECONDS)[2]
        self.assertEqual(view['pots'][0]['wait_rounds'], 0)

    def test_control_uses_agent_allocations_only_where_the_rule_says_it_is_safe(self):
        self.agents.set_mode('control')
        rule, result, view = self.run_round([50, 65, 75, 60], 0)
        self.assertEqual((result['next'], result['pots'][0]['allocated_ml']), (0, 10))
        self.assertTrue(result['pots'][0]['status'].startswith('Agents:'))
        self.assertTrue({'crop', 'level', 'trigger', 'forecast', 'requested_ml', 'allocated_ml', 'status'}
                        <= set(result['pots'][0]))
        # A pulse is reported twice (an outbox resend): counted once.
        self.agents.pulse_result(0, 4.0, 'e1')
        self.agents.pulse_result(0, 4.0, 'e1')
        result = self.run_round([50, 65, 75, 60], 30)[1]
        self.assertEqual(result['pots'][0]['allocated_ml'], 6)
        # Soaking after a dose: the rule says wait, so the agents' water is held back.
        result = self.run_round([50, 65, 75, 60], 40, last_water={0: T0 - 10})[1]
        self.assertEqual((result['pots'][0]['allocated_ml'], result['next']), (0, None))
        self.assertIn('wait for a safe reading', result['pots'][0]['status'])

    def test_bad_pulse_reports_are_ignored(self):
        for pot, ml in ((5, 4), (True, 4), (0, -1), (0, 50), (0, None), (0, 'x')):
            self.agents.pulse_result(pot, ml)
        self.assertEqual(self.agents.manager.delivered, [0.0] * 4)
        with self.assertRaises(ValueError):
            self.agents.set_mode('autopilot')

    def test_long_gap_starts_fresh_trends(self):
        self.run_round([50, 65, 75, 60], 0)
        self.run_round([50, 65, 75, 60], ROUND_SECONDS)
        north = self.agents.agents[0]
        self.assertEqual(len(north.memory['North pot']), 2)
        self.run_round([50, 65, 75, 60], (GAP_RESET + 2) * ROUND_SECONDS)
        self.assertEqual(len(north.memory['North pot']), 1)

    def test_restore_rebuilds_reading_history_from_the_log(self):
        with tempfile.TemporaryDirectory() as folder:
            log = PotLog(Path(folder) / 'pots.sqlite3')
            for n, level in enumerate((52, 51, 50)):
                self.run_round([level, 65, 75, 60], n * ROUND_SECONDS)
                log.record_round(self.agents.view, self.agents.inputs, 'advise', 't')
            rounds = log.recent_rounds()
            agent_rows = [r for r in log.export_csv('decisions').splitlines() if 'agents-advise' in r]
        self.assertEqual(len(rounds), 3)
        self.assertEqual(len(agent_rows), 12)
        fresh = PotAgents()
        self.assertEqual(fresh.restore(rounds, now=T0 + 2 * ROUND_SECONDS + 60), 3)
        self.assertEqual([level for level, _ in fresh.agents[0].memory['North pot']], [52, 51, 50])
        self.assertEqual(fresh.round, 3)
        self.assertEqual(PotAgents().restore(rounds, now=T0 + 99 * ROUND_SECONDS), 0)   # too old to trust


class AgentServerTests(unittest.TestCase):
    def setUp(self):
        self.original = server.pot_agents, server.pot_log
        server.pot_agents, server.pot_log = PotAgents(), None
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.http.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.http.server_port}'

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        server.pot_agents, server.pot_log = self.original

    def call(self, path, body):
        req = urllib.request.Request(self.base + path, json.dumps(body).encode(), {'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_mode_switch_and_pulse_events_reach_the_agents(self):
        status, answer = self.call('/api/pots', data([50, 65, 75, 60]))
        self.assertEqual((status, answer['agents']['mode'], answer['agents']['round']), (200, 'control', 1))
        self.assertEqual((answer['next'], answer['pots'][0]['allocated_ml']), (0, 10))
        self.assertEqual(self.call('/api/pots/mode', {'mode': 'sideways'})[0], 400)
        event = dict(event_id='p1', kind='pulse-end', pot=0, data={'estimated_ml': 4.0})
        self.assertEqual(self.call('/api/pots/event', event)[1], {'status': 'off'})
        self.call('/api/pots/event', event)
        self.assertEqual(self.call('/api/pots', data([50, 65, 75, 60]))[1]['pots'][0]['allocated_ml'], 6)
        self.assertEqual(self.call('/api/pots/mode', {'mode': 'advise'})[1], {'mode': 'advise'})
        self.assertEqual(self.call('/api/pots/mode', {'mode': 'control'})[1], {'mode': 'control'})


if __name__ == '__main__':
    unittest.main()
