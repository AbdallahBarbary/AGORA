"""The shared tank, the reaction to water the pump didn't give, and the short messages to the Manager."""
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import server
from pot_agents import (CRITICAL_SHARE, HOLD_LIMIT, JUMP_CHECKS, JUMP_CHECKS_MAX, MAX_WAIT_ROUNDS, ROUND_SECONDS,
                        PotAgents, PotManager, PotZoneAgent)
from pot_log import PotLog
from pots import assess_pots
from test_pot_agents import T0, data

DRY = [50, 65, 75, 60]        # North needs 20 mL, East 10 mL; West and South are fine
WET = [90, 65, 75, 60]


class Bench:
    """Four pots in front of the agents. Every reading is checked against the rules that must always hold."""

    def __init__(self, tank=None):
        self.agents, self.pulses = PotAgents(), 0
        if tank:
            self.agents.set_tank(tank)

    def read(self, levels, at, calibration=None, **kwargs):
        request = data(levels, **kwargs)
        request['now'] = T0 + at
        for pot, changes in (calibration or {}).items():
            request['pots'][pot].update(changes)
        self.result, self.view = self.agents.advise(request, assess_pots(request), now=T0 + at)
        self.agents.book.check()
        manager = self.agents.manager
        ready = sum(row['allocated_ml'] for row in self.result['pots'])
        assert ready <= kwargs.get('budget', 10) + 1e-6
        assert manager.tank_left is None or ready <= manager.tank_left + 1e-6
        return self.view

    def given(self):
        return [row['allocated_ml'] for row in self.result['pots']]

    def pump(self, pot, ml, **kwargs):
        self.pulses += 1
        self.agents.pulse_result(pot, ml, f'p{self.pulses}', **kwargs)

    def pour(self, levels, at, **kwargs):
        """Readings about a second apart until the agent is sure."""
        for n in range(JUMP_CHECKS + 1):
            view = self.read(levels, at + n, **kwargs)
        return view

    @property
    def left(self):
        return self.agents.manager.tank_left


class WetPotTests(unittest.TestCase):
    """A pot already at 90% must never get water, however it got there."""

    def test_water_approved_before_the_pour_is_not_released(self):
        bench = Bench()
        bench.read(DRY, 0)
        self.assertEqual(bench.given(), [10, 0, 0, 0])
        bench.read(WET, 20)                                   # the very first wet reading already stops it
        self.assertEqual((bench.given()[0], bench.result['next']), (0, None))

    def test_the_old_dry_readings_are_not_averaged_in(self):
        for rounds in range(1, 12):
            with self.subTest(rounds=rounds):
                bench = Bench()
                for n in range(rounds):
                    bench.read([50, 90, 90, 90], n * ROUND_SECONDS)
                view = bench.pour([90, 90, 90, 90], rounds * ROUND_SECONDS)
                north = view['pots'][0]
                self.assertEqual((north['level'], north['requested_ml'], north['next_slot']), (90, 0, None))
                self.assertEqual(bench.given()[0], 0)

    def test_a_request_never_exceeds_the_room_the_latest_reading_leaves(self):
        bench = Bench()
        for n, level in enumerate((55, 63, 70, 74.6)):            # rising slowly, never a sudden jump
            view = bench.read([level, 90, 90, 90], n * ROUND_SECONDS)
            self.assertLessEqual(view['pots'][0]['requested_ml'], 2 * (75 - level) + 1e-6)
            self.assertLessEqual(bench.given()[0], 2 * (75 - level) + 1e-6)     # a reservation shrinks with the need
        view = bench.read([80, 90, 90, 90], 4 * ROUND_SECONDS)
        self.assertEqual((view['pots'][0]['requested_ml'], bench.given()[0]), (0, 0))


class TankTests(unittest.TestCase):
    def test_without_an_amount_the_agents_work_as_before(self):
        view = Bench().read(DRY, 0)
        self.assertIsNone(view['tank'])
        self.assertTrue(any('Tank 10 mL' in m['text'] for m in view['messages']))

    def test_doses_come_off_and_hand_watering_does_not(self):
        bench = Bench(100)
        bench.read(DRY, 0)
        bench.pump(0, 10)
        bench.agents.pulse_result(0, 10, 'p1')                # the same event again
        self.assertEqual(bench.read(DRY, 5)['tank']['left_ml'], 90)
        bench.pour(WET, 10)
        self.assertEqual(bench.left, 90)

    def test_an_interrupted_pulse_takes_its_planned_dose_off_the_tank_only(self):
        bench = Bench(100)
        bench.read(DRY, 0)
        bench.pump(0, None, planned_ml=6)
        self.assertEqual(bench.left, 94)
        self.assertEqual(bench.agents.agents[0].delivered, 0)
        bench.pump(0, None)                                   # nothing known at all: ignored
        self.assertEqual(bench.left, 94)

    def test_the_price_rises_and_the_agents_ask_for_less(self):
        asked, prices = [], []
        for used in (0, 30, 60, 90):
            bench = Bench()
            bench.agents.restore_tank(100, used)
            view = bench.read(DRY, 0)
            asked.append(view['pots'][0]['requested_ml'])
            prices.append(view['tank']['price'])
        self.assertEqual(asked, sorted(asked, reverse=True))
        self.assertEqual(len(set(asked)), 4)
        for price, expected in zip(prices, (1, 1.6, 2.2, 2.8)):
            self.assertAlmostEqual(price, expected)

    def test_the_last_water_is_kept_for_a_critical_pot(self):
        for north, gets in ((50, 0), (20, 10)):              # 20% is below tomato's critical 30%
            with self.subTest(north=north):
                bench = Bench()
                bench.agents.restore_tank(100, 100 * (1 - CRITICAL_SHARE))
                view = bench.read([north, 65, 75, 60], 0)
                self.assertEqual(bench.given(), [gets, 0, 0, 0])
                self.assertFalse(bench.agents.book.active(pot=1))
                if not gets:
                    self.assertIn('kept for critical pots', view['pots'][0]['reason'])

    def test_a_normal_pot_only_gets_the_water_above_the_reserve(self):
        bench = Bench()
        bench.agents.restore_tank(100, 76)                    # 24 left, 20 kept back
        bench.read(DRY, 0)
        self.assertAlmostEqual(sum(bench.given()), 4)
        self.assertAlmostEqual(bench.agents.book.promised(), 4)

    def test_an_empty_tank_promises_nothing_and_a_refill_starts_a_round(self):
        bench = Bench()
        bench.agents.restore_tank(20, 20)
        view = bench.read([20, 65, 75, 60], 0)
        self.assertEqual((bench.given(), bench.agents.book.promised()), ([0] * 4, 0))
        self.assertIn('The tank is empty.', view['pots'][0]['reason'])
        bench.agents.set_tank(50)
        view = bench.read([20, 65, 75, 60], 5)
        self.assertEqual((view['round'], bench.given()[0]), (2, 10))

    def test_the_float_switch_still_has_the_final_say(self):
        bench = Bench(100)
        bench.read(DRY, 0)
        bench.read(DRY, 2, budget=0)                          # the page sends no budget while the float reads low
        self.assertEqual((bench.given(), bench.result['next']), ([0] * 4, None))

    def test_a_smaller_amount_cuts_promises_already_made(self):
        bench = Bench(100)
        bench.read(DRY, 0, budget=40)
        self.assertGreater(bench.agents.book.promised(), 12)
        bench.agents.set_tank(12)
        self.assertLessEqual(bench.agents.book.promised(), 12)
        bench.agents.book.check()

    def test_bad_amounts_are_refused(self):
        for bad in (0, -5, 10_001, True, '100', None, float('nan'), float('inf')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                PotAgents().set_tank(bad)

    def test_a_restart_remembers_the_tank_and_counts_no_pulse_twice(self):
        with tempfile.TemporaryDirectory() as folder:
            log = PotLog(Path(folder) / 'pots.sqlite3')
            self.assertIsNone(log.tank_state())
            agents = PotAgents()
            with mock.patch.object(server, 'pot_log', log), mock.patch.object(server, 'pot_agents', agents):
                def event(name, kind, **details):
                    server._pot_log_post('/api/pots/event', dict(event_id=name, kind=kind, pot=0, data=details))
                event('old', 'pulse-end', estimated_ml=9)
                answer, status = server._pot_log_post('/api/pots/tank', dict(ml=100))
                self.assertEqual((status, answer['saved'], answer['tank']['left_ml']), (200, True, 100))
                event('a', 'pulse-end', estimated_ml=10, planned_ml=10)
                event('b', 'interrupted', estimated_ml=None, planned_ml=5)
                event('c', 'not-started', pulse_ms=400)
                self.assertEqual(agents.manager.tank_left, 85)
            state = log.tank_state()
            self.assertEqual(state, dict(ml=100, used=15, event_ids=['a', 'b']))
            fresh = PotAgents()
            fresh.restore_tank(*state.values())
            fresh.pulse_result(0, 10, 'a')                    # the browser sends it again after the restart
            self.assertEqual(fresh.manager.tank_left, 85)


class HandWateringTests(unittest.TestCase):
    def test_the_whole_story(self):
        bench = Bench(100)
        bench.read(DRY, 0)
        for n in range(JUMP_CHECKS):                          # still checking: no water, no new round yet
            view = bench.read(WET, 20 + n)
            self.assertEqual((view['round'], bench.given(), view['story']), (1, [0] * 4, None))
        view = bench.read(WET, 20 + JUMP_CHECKS)
        self.assertEqual((view['round'], bench.given(), bench.result['next']), (2, [0, 10, 0, 0], 1))
        self.assertEqual(view['story']['text'], 'North got wetter: 50% → 90%. It gave up its 20 mL, and East gets 10 mL now.')
        self.assertFalse(bench.agents.book.active(pot=0))
        self.assertEqual(view['pots'][0]['goal'], 'Monitor plot')
        texts = [m['text'] for m in view['messages'] if m['sender'] == 'North']
        self.assertEqual(texts[:2], ['My reading jumped. Hold my water while I check it.',
                                     'I got wetter without the pump. I no longer need my water.'])
        self.assertEqual(bench.read(WET, 60)['round'], 2)     # one reaction, not one per reading
        self.assertEqual(bench.read(WET, 60)['reservations']['missed_slots'], 0)

    def test_a_passing_spike_changes_nothing(self):
        bench = Bench()
        bench.read(DRY, 0)
        bench.read(WET, 20)
        bench.read(WET, 21)
        view = bench.read(DRY, 22)
        self.assertEqual((view['round'], bench.given(), view['story']), (1, [10, 0, 0, 0], None))
        self.assertEqual(len(bench.agents.agents[0].memory['North pot']), 1)

    def test_a_reading_sent_twice_is_not_a_second_reading(self):
        bench = Bench()
        bench.read(DRY, 0)
        for _ in range(10):
            self.assertEqual(bench.read(WET, 20)['round'], 1)

    def test_a_pump_dose_is_not_mistaken_for_hand_watering(self):
        for reported in (True, False):                       # the pulse report can arrive after the reading
            with self.subTest(reported=reported):
                bench = Bench(100)
                bench.read(DRY, 0)
                if reported:
                    bench.pump(0, 10)
                view = bench.pour([62, 65, 75, 60], 10, last_water={0: T0 + 5})    # reads higher than its 5 points
                self.assertEqual((view['round'], view['story']), (1, None))
                view = bench.pour(WET, 30, last_water={0: T0 + 5})                 # 40 points: more than any dose
                self.assertIn('North got wetter: 50% → 90%', view['story']['text'])

    def test_a_pour_at_the_moment_of_a_look_is_checked_first(self):
        bench = Bench()
        bench.read(DRY, 0)
        for n in range(JUMP_CHECKS):
            self.assertEqual(bench.read(WET, ROUND_SECONDS + n)['round'], 1)   # the Manager waits those few seconds
        view = bench.read(WET, ROUND_SECONDS + JUMP_CHECKS)
        self.assertEqual((view['round'], bench.given()), (2, [0, 10, 0, 0]))
        self.assertIn('North got wetter', view['story']['text'])

    def test_a_pot_that_never_settles_cannot_hold_up_the_others(self):
        bench = Bench()
        bench.read(DRY, 0)
        manager = bench.agents.manager
        manager.held['North'], manager.wanted = T0 + 1, True
        self.assertEqual(bench.read(DRY, HOLD_LIMIT)['round'], 1)
        self.assertEqual(bench.read(DRY, HOLD_LIMIT + 1)['round'], 2)

    def test_water_still_soaking_in_is_believed_after_a_while(self):
        bench = Bench()
        bench.read(DRY, 0)
        for n in range(JUMP_CHECKS_MAX + 1):
            view = bench.read([min(100, 62 + 5 * n), 65, 75, 60], 20 + n)
        self.assertEqual(view['round'], 2)

    def test_a_pot_flooded_past_its_drained_reference_still_reacts(self):
        bench = Bench()
        bench.read(DRY, 0)
        view = bench.pour([130, 65, 75, 60], 20)
        self.assertEqual((view['round'], bench.given()), (2, [0, 10, 0, 0]))
        self.assertIn('50% → over 100%', view['story']['text'])
        self.assertIn('wetter than my drained reference', view['pots'][0]['reason'])

    def test_a_pot_that_is_still_dry_asks_again(self):
        bench = Bench()
        bench.read([20, 90, 90, 90], 0)
        view = bench.pour([40, 90, 90, 90], 20)
        self.assertEqual((view['round'], view['pots'][0]['level']), (2, 40))
        self.assertGreater(bench.given()[0], 0)
        self.assertEqual(view['story']['text'], 'North got wetter: 20% → 40%. It gave up its 20 mL, then asked again because it is still dry.')

    def test_watering_a_pot_that_was_not_waiting_disturbs_nobody(self):
        bench = Bench()
        bench.read(DRY, 0)
        view = bench.pour([50, 65, 95, 60], 20)
        self.assertEqual((view['round'], bench.given()), (1, [10, 0, 0, 0]))
        self.assertEqual(view['story']['text'], 'West got wetter: 75% → 95%. It had no water reserved.')

    def test_two_pots_watered_together_and_nobody_else_waiting(self):
        bench = Bench()
        bench.read(DRY, 0)
        view = bench.pour([90, 95, 75, 60], 20)
        self.assertIn('North got wetter: 50% → 90%', view['story']['text'])
        self.assertIn('East got wetter: 65% → 95%', view['story']['text'])
        self.assertIn('No other pot needs it now', view['story']['text'])
        self.assertEqual((bench.given(), bench.agents.book.promised()), ([0] * 4, 0))

    def test_when_this_rounds_water_is_used_the_next_pot_is_named(self):
        bench = Bench(100)
        bench.read(DRY, 0)
        bench.pump(0, 10)
        view = bench.pour(WET, 60, budget=0, last_water={0: T0 + 5})
        self.assertRegex(view['story']['text'], r'It gave up its 10 mL, and East is next, in round \d+\.')
        self.assertEqual(bench.given(), [0] * 4)

    def test_a_new_calibration_is_not_a_wetter_pot(self):
        bench = Bench()
        bench.read(DRY, 0)
        for n, wet in enumerate((500, 600, 550)):             # being typed in: 50% becomes 62.5%, 83% and 71%
            view = bench.read(DRY, 20 + n, calibration={0: dict(wet=wet)})
            self.assertEqual((view['story'], bench.given()[0]), (None, 0))
        view = bench.read(DRY, 30, calibration={0: dict(wet=550)})
        self.assertEqual((view['round'], view['story']), (2, None))
        self.assertAlmostEqual(view['pots'][0]['level'], 100 * 250 / 350)

    def test_early_rounds_do_not_count_as_waiting_or_as_missed_water(self):
        bench = Bench()
        bench.read(DRY, 0, budget=40)
        for at in (20, 40, 60, 80):
            bench.agents.manager.wanted = True
            view = bench.read(DRY, at, budget=40)
        self.assertEqual(view['round'], 5)
        self.assertEqual([p['wait_rounds'] for p in view['pots']], [0] * 4)
        self.assertEqual(view['reservations']['missed_slots'], 0)
        self.assertEqual(bench.given()[:2], [10, 10])

    def test_typing_in_the_tank_does_not_cost_a_pot_its_turn(self):
        bench = Bench()
        bench.read(DRY, 0)
        before = [(r['pot'], r['slot'], r['amount']) for r in bench.agents.book.active()]
        bench.agents.set_tank(100)
        bench.read(DRY, 20)
        self.assertEqual(bench.given(), [10, 0, 0, 0])
        self.assertEqual([(r['pot'], r['slot'], r['amount']) for r in bench.agents.book.active()],
                         [(pot, slot + 1, ml) for pot, slot, ml in before])

    def test_a_half_delivered_dose_carries_on_in_an_early_round(self):
        bench = Bench(100)
        bench.read(DRY, 0)
        bench.pump(0, 4)
        bench.agents.manager.wanted = True
        bench.read(DRY, 20, budget=6)
        self.assertEqual(bench.given(), [6, 0, 0, 0])

    def test_a_silent_agent_cannot_stop_the_reaction(self):
        bench = Bench()
        bench.read(DRY, 0)
        bench.agents.agents[2].react = lambda bus: False
        bench.pour(WET, 20)
        for at in (35, 40, 45, 50):
            view = bench.read(WET, at)
        self.assertEqual((view['round'], view['silent'], bench.given()), (2, ['West'], [0, 10, 0, 0]))
        self.assertIn('East gets', view['story']['text'])

    def test_a_pour_during_a_restart_is_noticed(self):
        bench, inputs = Bench(), []
        for n in range(3):
            view = bench.read(DRY, n * ROUND_SECONDS)
            inputs.append(dict(round=view['round'], time=T0 + n * ROUND_SECONDS, inputs=bench.agents.inputs))
        fresh = Bench()
        fresh.agents.restore(inputs, now=T0 + 700)
        view = fresh.pour(WET, 700)
        self.assertEqual((view['pots'][0]['level'], fresh.given()[0]), (90, 0))


class ShortMessageTests(unittest.TestCase):
    def test_agents_never_send_the_manager_moisture_or_crop_science(self):
        rng = random.Random(3)
        numbers = {'level', 'forecast', 'trigger', 'stress', 'stress_line', 'reading', 'rate', 'target', 'critical', 'bdi'}
        for trial in range(20):
            bench = Bench(rng.choice((None, 100)))
            levels = [rng.uniform(5, 95) for _ in range(4)]
            for n in range(8):
                levels = [None if rng.random() < .05 else max(1, (level or 50) + rng.uniform(-4, 1)) for level in levels]
                bench.read(levels, n * ROUND_SECONDS)
            sent = [m for m in bench.agents.bus.feed if m['recipient'] == 'Manager']
            self.assertTrue(sent)
            for m in sent:
                self.assertNotRegex(m['text'], r'%|FAO|[Ff]orecast|stress line')
                self.assertFalse(numbers & set(m['body']), m)

    def test_the_request_says_condition_amount_and_urgency(self):
        view = Bench().read(DRY, 0)
        texts = [m['text'] for m in view['messages'] if m['kind'] == 'recommendation']
        self.assertEqual(texts, ['I’m dry. I’d like 50 mL and need at least 20 mL, now.',
                                 'I’m dry. I’d like 40 mL and need at least 10 mL, now.'])

    def test_the_card_and_log_keep_every_number(self):
        north = Bench().read(DRY, 0)['pots'][0]
        for key in ('level', 'forecast', 'trigger', 'target', 'requested_ml', 'protective_ml', 'raw', 'crop_belief', 'deadline_rounds'):
            self.assertIsNotNone(north[key], key)

    def request(self, zone, condition='dry', want=40, need=20, due=0, wait=0):
        return PotManager().read_request(dict(cell=zone + ' pot', zone=zone, condition=condition, want_ml=want, need_ml=need,
                                              due_rounds=due, wait_rounds=wait))

    def winner(self, *requests, water=10):
        given = PotManager().allocate(list(requests), water)
        self.assertAlmostEqual(sum(given.values()), min(water, sum(min(10, r['amount']) for r in requests)))
        return max(given, key=given.get).split()[0]

    def test_the_manager_ranks_by_condition_urgency_long_wait_amount_then_wait(self):
        ask = self.request
        self.assertEqual(self.winner(ask('North', due=0, need=40), ask('South', 'critical', due=0, need=20)), 'South')
        self.assertEqual(self.winner(ask('North', due=3, need=40), ask('East', due=1, need=6, want=15)), 'East')
        self.assertEqual(self.winner(ask('North', need=40), ask('East', need=6, want=15, wait=MAX_WAIT_ROUNDS)), 'East')
        self.assertEqual(self.winner(ask('North', need=5), ask('East', need=20)), 'East')
        self.assertEqual(self.winner(ask('North', need=20), ask('East', need=19, wait=1)), 'East')   # both need two doses
        self.assertEqual(self.winner(ask('North'), ask('East')), 'North')

    def test_critical_pots_share_in_proportion_to_their_need(self):
        given = PotManager().allocate([self.request('North', 'critical', need=30), self.request('East', 'critical', need=10)], 8)
        self.assertEqual([round(x, 6) for x in given.values()], [6, 2])


class RandomTests(unittest.TestCase):
    def test_water_always_adds_up_whatever_happens(self):
        """Random pours, spikes, lost probes, pulses, refills and crop changes. Bench.read checks every reading."""
        for seed in range(40):
            rng = random.Random(seed)
            bench = Bench(rng.choice((None, 15, 60, 100)))
            budget, levels, at, reactions = rng.choice((5, 10, 40)), [rng.uniform(15, 95) for _ in range(4)], 0, 0
            left, spent, window, last = bench.left, 0.0, 0, {}
            for _ in range(250):
                at += rng.choice((1, 1, 1, 2, 60, 150))
                if at - window >= ROUND_SECONDS:
                    spent, window = 0.0, at
                event, shown = rng.random(), list(levels)
                if event < .03:
                    levels[rng.randrange(4)] += rng.uniform(5, 60)
                elif event < .05:
                    shown[rng.randrange(4)] = rng.choice((None, 100, 2))
                elif event < .06 and left is not None:
                    left = rng.choice((10, 50, 120))
                    bench.agents.set_tank(left)
                levels = [max(3, min(125, level - .004 * rng.random())) for level in levels]
                with self.subTest(seed=seed, at=at):
                    view = bench.read(shown, at, budget=budget - spent, last_water={i: T0 + s for i, s in last.items()})
                    for level, trigger, given in zip(shown, (60, 70, 70, 45), bench.given()):
                        self.assertTrue(level is not None and level < trigger + 15 or given == 0)   # never water a wet pot
                    pot = bench.result['next']
                    if pot is not None and rng.random() < .8:
                        ml, ok = bench.given()[pot], rng.random() < .9
                        bench.pump(pot, ml if ok else None, planned_ml=ml)
                        spent, last[pot] = spent + ml, at
                        levels[pot] += ml / 2 * rng.uniform(.5, 2)
                        left = None if left is None else max(0, left - ml)
                    if left is not None:
                        self.assertAlmostEqual(bench.left, left, places=6)
                    bench.agents.book.check()
                reactions += view['story'] is not None
            self.assertGreater(view['round'], 3)


if __name__ == '__main__':
    unittest.main()
