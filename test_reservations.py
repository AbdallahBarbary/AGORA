import random
import unittest

from pot_agents import MAX_WAIT_ROUNDS, ROUND_SECONDS, PotAgents
from pots import assess_pots
from reservations import MAX_RETRIES, ReservationBook
from test_pot_agents import T0, data


def book_with(capacity=10, slots=20, max_dose=10):
    book = ReservationBook(max_dose)
    for slot in range(1, slots + 1):
        book.set_capacity(slot, capacity)
    return book


def ask(pot, amount=10, earliest=1, latest=None, priority='normal', **extra):
    return dict(pot=pot, amount=amount, earliest=earliest, latest=latest, priority=priority, **extra)


class ReservationBookTests(unittest.TestCase):
    def test_critical_need_wins_a_dispute_and_the_loser_moves_on(self):
        book = book_with()
        east = book.book(ask(1, latest=3), 1)
        north = book.book(ask(0, latest=1, priority='critical'), 1)
        self.assertEqual((north['slot'], north['state']), (1, 'reserved'))
        self.assertEqual(east['state'], 'moved')
        moved = book.active(pot=1)[0]
        self.assertEqual((moved['slot'], moved['retries']), (2, 1))
        self.assertTrue(any('Lost slot 1 to station 1' in e['text'] for e in book.log))
        book.check()

    def test_ties_go_to_the_pot_not_just_served_then_deadline_then_wait(self):
        book = book_with()
        served = book.book(ask(0, latest=2, served=True), 1)
        waiting = book.book(ask(1, latest=2, served=False), 1)
        self.assertEqual((waiting['slot'], book.active(pot=0)[0]['slot']), (1, 2))
        self.assertEqual(served['state'], 'moved')
        book = book_with()
        book.book(ask(0, latest=5, wait=4), 1)
        sooner = book.book(ask(1, latest=2, wait=0), 1)
        self.assertEqual(sooner['slot'], 1)
        book = book_with()
        book.book(ask(0, latest=2, wait=1), 1)
        longer = book.book(ask(1, latest=2, wait=3), 1)
        self.assertEqual(longer['slot'], 1)

    def test_one_reservation_per_pot_per_slot_and_dose_cap(self):
        book = book_with(capacity=40)
        first, second = book.book(ask(0, amount=25), 1), book.book(ask(0, amount=5), 1)
        self.assertEqual((first['slot'], first['amount']), (1, 10))
        self.assertEqual(second['slot'], 2)
        book.check()

    def test_three_moves_then_unmet(self):
        book = book_with(slots=12)
        for slot in range(1, 10):
            book.book(ask(0, earliest=slot, priority='critical'), slot)
        self.assertIsNone(book.book(ask(1, earliest=1), 1))
        self.assertEqual(book.unmet[-1]['pot'], 1)
        moves = [e for e in book.log if e['kind'] == 'disputed' and e['pot'] == 1]
        self.assertEqual(len(moves), MAX_RETRIES + 1)
        book.check()

    def test_a_loser_may_be_served_late_rather_than_not_at_all(self):
        book = book_with()
        book.book(ask(0, latest=1, priority='critical'), 1)
        late = book.book(ask(1, latest=1), 1)
        self.assertEqual((late['slot'], late['late']), (2, True))

    def test_delivery_release_expiry_and_totals_add_up(self):
        book = book_with()
        on_time = book.book(ask(0), 1)
        short = book.book(ask(1, earliest=2), 1)
        gone = book.book(ask(2, earliest=3), 1)
        self.assertEqual(book.deliver(0, 1, 12), 10)       # never counts more than was reserved
        self.assertEqual(book.deliver(3, 1, 5), 0)         # no reservation: nothing counted
        book.deliver(1, 2, 4)
        book.release(2, 2, 'rain')
        book.close_before(3)
        self.assertEqual((on_time['state'], short['state'], gone['state']), ('delivered', 'expired', 'released'))
        metrics = book.metrics()
        self.assertEqual((metrics['on_time'], metrics['missed_slots'], metrics['releases']), (1, 1, 1))
        self.assertEqual(metrics['ml'], dict(reserved=30, delivered=14, released=10, moved=0, expired=6, pending=0))
        book.check()

    def test_a_slot_that_shrinks_moves_the_lowest_ranked_holder(self):
        book = book_with(capacity=20)
        book.book(ask(0, priority='critical'), 1)
        normal = book.book(ask(1), 1)
        book.set_capacity(1, 10)
        book.trim(1, 1)
        self.assertEqual(normal['state'], 'moved')
        self.assertEqual(book.active(pot=1)[0]['slot'], 2)
        book.check()

    def test_random_operations_never_overbook_or_lose_water(self):
        rng = random.Random(7)
        for trial in range(30):
            book = ReservationBook(10)
            slot = 1
            for _ in range(150):
                for later in range(slot, slot + 12):
                    book.capacity.setdefault(later, rng.choice((0, 5, 10, 20, 40)))
                action = rng.random()
                if action < .5:
                    book.book(ask(rng.randrange(4), amount=rng.uniform(.5, 25), earliest=slot + rng.randrange(3),
                                  latest=slot + rng.randrange(6), priority=rng.choice(('normal', 'critical')),
                                  wait=rng.randrange(5), served=rng.random() < .3), slot)
                elif action < .7:
                    book.deliver(rng.randrange(4), slot, rng.uniform(0, 12))
                elif action < .8:
                    book.release(rng.randrange(4), slot, 'test')
                elif action < .9:
                    book.set_capacity(slot, rng.choice((0, 5, 10)))
                    book.trim(slot, slot)
                else:
                    slot += 1
                    book.close_before(slot)
                book.check()


class AgentReservationTests(unittest.TestCase):
    def rounds(self, levels, count, deliver=False, budget=10):
        """Rounds on pots whose soil responds: 1 mL raises a 200 mL-span pot by 0.5 points; it dries 0.3 a round."""
        agents, views, levels = PotAgents(), [], list(levels)
        agents.set_mode('control')
        for n in range(count):
            request = data(levels, budget=budget)
            result, view = agents.advise(request, assess_pots(request), now=T0 + n * ROUND_SECONDS)
            views.append(view)
            self.assertLessEqual(sum(p['allocated_ml'] for p in view['pots']), budget + 1e-6)
            if deliver and result['next'] is not None:
                pot, dose = result['next'], result['pots'][result['next']]['allocated_ml']
                agents.pulse_result(pot, dose, f'e{n}')
                levels[pot] = min(100, levels[pot] + dose / 2)
            levels = [level - .3 for level in levels]
            agents.book.check()
        return agents, views

    def test_two_dry_pots_both_get_water(self):
        _, views = self.rounds([50, 65, 75, 60], 10, deliver=True)
        served = [[i for i, p in enumerate(v['pots']) if p['allocated_ml'] > 0] for v in views]
        self.assertIn([0], served)
        self.assertIn([1], served)

    def test_a_long_wait_stops_voluntary_deferral(self):
        agents = PotAgents()
        north_critical = data([20, 65, 75, 60])
        first = agents.advise(north_critical, assess_pots(north_critical), now=T0)[1]
        self.assertEqual(first['pots'][1]['state'], 'deferred')   # East defers to critical North at first
        agents.agents[1].waits = MAX_WAIT_ROUNDS - 1                      # one more dry round makes the limit
        view = agents.advise(north_critical, assess_pots(north_critical), now=T0 + ROUND_SECONDS)[1]
        self.assertEqual(view['pots'][1]['wait_rounds'], MAX_WAIT_ROUNDS)
        east = view['pots'][1]
        self.assertNotEqual(east['state'], 'deferred')
        self.assertGreater(east['requested_ml'], 0)
        self.assertTrue(east['next_slot'] or east['allocated_ml'] or view['reservations']['unmet'])

    def test_reservations_are_delivered_on_time_when_the_pump_runs(self):
        agents, views = self.rounds([50, 65, 75, 60], 6, deliver=True)
        metrics = views[-1]['reservations']
        self.assertGreater(metrics['on_time'], 0)
        self.assertEqual(metrics['missed_slots'], 0)
        self.assertTrue(any(p['next_slot'] for v in views for p in v['pots']))

    def test_reservations_expire_when_nothing_is_delivered(self):
        _, views = self.rounds([50, 65, 75, 60], 4, deliver=False)
        self.assertGreater(views[-1]['reservations']['missed_slots'], 0)
        self.assertTrue(any(p['wait_rounds'] >= MAX_WAIT_ROUNDS for p in views[-1]['pots']))

    def test_need_gone_releases_the_reservation(self):
        agents = PotAgents()
        dry = data([50, 65, 75, 60])
        agents.advise(dry, assess_pots(dry), now=T0)
        self.assertTrue(agents.book.active(pot=1))
        lost = data([50, None, 75, 60])   # East's probe stops reading: its water goes back to the pool
        view = agents.advise(lost, assess_pots(lost), now=T0 + ROUND_SECONDS)[1]
        self.assertFalse(agents.book.active(pot=1))
        self.assertGreater(view['reservations']['releases'], 0)
        self.assertTrue(any('no valid reading' in c['text'] for c in view['reservations']['changes']))


if __name__ == '__main__':
    unittest.main()
