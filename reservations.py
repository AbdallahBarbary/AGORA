"""Time slots and water reservations for the real pots. A slot is one 5-minute agent round.

A pot asks for an amount, its earliest slot and its latest useful slot. Reservations obey three
limits: a slot's water budget, at most one dose per pot per slot, and one reservation per pot per
slot. Two pots that want more than a slot holds are in dispute. The winner is decided by critical
need, then whether it was served this round (a pot just watered yields, so one pot can't keep every
slot), then the sooner deadline, then the longer wait, then the pot's number. The loser moves to the
next slot, even past its deadline (marked late). After MAX_RETRIES moves its need is recorded as unmet.

States: reserved (waiting for its slot), delivered, released (need gone, water returned),
moved (lost a dispute and rebooked later), expired (slot passed without full delivery).
When the tank's contents are known, all promises together never exceed what is left (see fit).
Needs that never find a slot are recorded as unmet.
Every reserved mL ends up delivered, released, moved, expired, or is still reserved.
"""
EPSILON = 1e-6
MAX_RETRIES = 3
HORIZON = 6          # slots ahead a pot without a falling trend may book (30 minutes)


def rank(request):
    """Lower sorts first: critical need, not just served, sooner deadline, longer wait, pot number."""
    deadline = request.get('latest')
    return (request.get('priority') != 'critical', bool(request.get('served')),
            float('inf') if deadline is None else deadline, -request.get('wait', 0), request['pot'])


class ReservationBook:
    def __init__(self, max_dose):
        self.max_dose = max_dose
        self.items = []
        self.next_id = 1
        self.capacity = {}       # slot -> mL available in that slot
        self.supply = None       # mL left in the tank, or None when it isn't known
        self.unmet = []          # needs that never found a slot
        self.log = []            # what changed, newest last, for the page and the record

    # ---------- reading ----------
    def active(self, slot=None, pot=None):
        return [r for r in self.items if r['state'] == 'reserved'
                and (slot is None or r['slot'] == slot) and (pot is None or r['pot'] == pot)]

    def booked(self, slot):
        return sum(r['amount'] - r['delivered'] for r in self.active(slot))

    def promised(self, pot=None, critical=None):
        """mL reserved in every slot and not delivered yet, for one pot or one kind of need."""
        return sum(r['amount'] - r['delivered'] for r in self.active(pot=pot)
                   if critical is None or (r['priority'] == 'critical') == critical)

    def free(self, slot):
        return max(0.0, self.capacity.get(slot, 0.0) - self.booked(slot))

    def totals(self):
        """Every reserved mL is delivered, released, moved, expired or still reserved."""
        out = dict(reserved=0.0, delivered=0.0, released=0.0, moved=0.0, expired=0.0, pending=0.0)
        for r in self.items:
            out['reserved'] += r['amount']
            out['delivered'] += r['delivered']
            rest = r['amount'] - r['delivered']
            out[{'reserved': 'pending', 'released': 'released', 'moved': 'moved', 'expired': 'expired',
                 'delivered': 'expired'}[r['state']]] += rest
        return out

    def note(self, slot, kind, pot, text, **details):
        self.log.append(dict(slot=slot, kind=kind, pot=pot, text=text, **details))
        del self.log[:-200]

    # ---------- changing ----------
    def set_capacity(self, slot, ml):
        self.capacity[slot] = max(0.0, ml)

    def close_before(self, slot):
        """Slots before `slot` are over: fully delivered or expired."""
        for r in self.items:
            if r['state'] == 'reserved' and r['slot'] < slot:
                if r['delivered'] + EPSILON >= r['amount']:
                    r['state'] = 'delivered'
                else:
                    r['state'] = 'expired'
                    self.note(r['slot'], 'expired', r['pot'], f"Slot {r['slot']} ended with "
                              f"{r['amount'] - r['delivered']:.1f} of {r['amount']:.1f} mL not delivered.",
                              shortfall=r['amount'] - r['delivered'])

    def release(self, pot, slot, reason):
        """The pot no longer needs water: give its reservations back."""
        for r in self.active(pot=pot):
            if r['slot'] >= slot:
                r['state'] = 'released'
                self.note(slot, 'released', pot, f"Released {r['amount'] - r['delivered']:.1f} mL in slot {r['slot']}: {reason}")

    def cut(self, r, ml):
        """Give back up to `ml` of one reservation's undelivered water. Returns the mL given back."""
        rest = r['amount'] - r['delivered']
        if ml + EPSILON >= rest:
            r['state'] = 'released'
            return rest
        r['amount'] -= ml
        return ml

    def shrink(self, pot, slot, need):
        """The pot now needs less than it reserved in this slot: give back the difference."""
        for r in self.active(slot, pot):
            excess = r['amount'] - r['delivered'] - need
            if excess > EPSILON:
                self.note(slot, 'released', pot, f"Released {self.cut(r, excess):.1f} mL in slot {slot}: it needs less now.")

    def fit(self, now, supply, for_normal):
        """Keep every promise within the tank: `supply` mL in all, `for_normal` mL of it for needs
        that aren't critical. Cuts the latest slots first, then the lowest-ranked pots."""
        self.supply = supply
        for allowed, everyone in ((for_normal, False), (supply, True)):
            holders = [r for r in self.active() if everyone or r['priority'] != 'critical']
            excess = sum(r['amount'] - r['delivered'] for r in holders) - allowed
            for r in sorted(holders, key=lambda r: (r['slot'], rank(r)), reverse=True):
                if excess <= EPSILON:
                    break
                given_back = self.cut(r, excess)
                excess -= given_back
                self.note(now, 'released', r['pot'], f"Released {given_back:.1f} mL in slot {r['slot']}: the tank " +
                          ('can’t cover it.' if everyone else 'keeps its last water for critical pots.'))

    def start_early(self, slot):
        """The round of `slot` is replaced by a new one before its time was up. Every booking moves
        along by one slot, so nobody loses a turn and nothing counts as missed."""
        for r in self.active():
            rest = r['amount'] - r['delivered']
            if r['delivered'] > EPSILON:         # keep what was delivered here and carry on with the rest
                r.update(amount=r['delivered'], state='delivered')
                if rest <= EPSILON:
                    continue
                r = self.reserve(dict(r, now=r['made_in']), slot, rest)
            r['slot'] += 1
            if r['latest'] is not None:
                r['latest'] += 1
            self.capacity[r['slot']] = max(self.capacity.get(r['slot'], 0.0), self.booked(r['slot']))

    def trim(self, slot, now):
        """If a slot now holds less water than was reserved (the budget was spent elsewhere),
        move the lowest-ranked reservations on, as if they had lost a dispute."""
        for holder in sorted(self.active(slot), key=rank, reverse=True):
            excess = self.booked(slot) - self.capacity.get(slot, 0.0)
            if excess <= EPSILON:
                return
            amount = holder['amount'] - holder['delivered']
            if holder['delivered'] > EPSILON:
                # Partly delivered: keep what was delivered here and move only the part that doesn't fit.
                amount = min(amount, excess)
                holder['amount'] -= amount
                if holder['delivered'] + EPSILON >= holder['amount']:
                    holder['state'] = 'delivered'
            else:
                holder['state'] = 'moved'
            self.note(slot, 'disputed', holder['pot'], f"Slot {slot} has less water than reserved; "
                      f"{amount:.1f} mL moved to a later slot.")
            moved = dict(pot=holder['pot'], amount=amount, earliest=slot + 1, latest=holder['latest'],
                         priority=holder['priority'], wait=holder['wait'], served=holder['served'],
                         retries=holder['retries'] + 1)
            if moved['retries'] > MAX_RETRIES:
                self.unmet.append(dict(pot=holder['pot'], amount=holder['amount'], slot=slot, priority=holder['priority']))
                self.note(slot, 'unmet', holder['pot'], f"Moved {MAX_RETRIES} times; recorded as unmet.", amount=holder['amount'])
            else:
                self.book(moved, now)

    def deliver(self, pot, slot, ml):
        """Count delivered water against this pot's reservation for the slot. Returns the mL counted."""
        for r in self.active(slot, pot):
            counted = min(ml, r['amount'] - r['delivered'])
            r['delivered'] += counted
            if r['delivered'] + EPSILON >= r['amount']:
                r['state'] = 'delivered'
            return counted
        return 0.0

    def reserve(self, request, slot, amount):
        r = dict(id=self.next_id, pot=request['pot'], slot=slot, amount=amount, delivered=0.0, state='reserved',
                 priority=request.get('priority'), latest=request.get('latest'), wait=request.get('wait', 0),
                 served=bool(request.get('served')), retries=request.get('retries', 0), made_in=request.get('now'),
                 late=request.get('latest') is not None and slot > request['latest'])
        self.next_id += 1
        self.items.append(r)
        return r

    def book(self, request, now):
        """Find a slot from request['earliest'] for request['amount'] mL, settling disputes.
        Returns the reservation, or None if the need is recorded as unmet."""
        request = dict(request, now=now, retries=request.get('retries', 0))
        amount = min(request['amount'], self.max_dose)
        if amount <= EPSILON:
            return None
        last = request['earliest'] + HORIZON
        slot = request['earliest']
        while slot <= last and request['retries'] <= MAX_RETRIES:
            if self.active(slot, request['pot']):          # one reservation per pot per slot
                slot += 1
                continue
            if self.free(slot) + EPSILON < amount:
                self.make_room(request, slot, amount)       # a dispute: lower-ranked holders move on
            if self.free(slot) + EPSILON >= amount:
                return self.reserve(request, slot, amount)
            request['retries'] += 1
            self.note(now, 'disputed', request['pot'], f"Slot {slot} is full with higher-ranked needs; "
                      f"trying slot {slot + 1} (move {request['retries']} of {MAX_RETRIES}).", slot_wanted=slot)
            slot += 1
        self.unmet.append(dict(pot=request['pot'], amount=amount, slot=now, priority=request.get('priority')))
        self.note(now, 'unmet', request['pot'], f"No slot for {amount:.1f} mL within {MAX_RETRIES} moves. "
                  "Recorded as unmet; it asks again next round.", amount=amount)
        return None

    def make_room(self, request, slot, amount):
        """Move lower-ranked reservations out of a slot this request needs. Each move counts as a retry."""
        holders = sorted((r for r in self.active(slot) if r['delivered'] <= EPSILON and rank(r) > rank(request)),
                         key=rank, reverse=True)
        for holder in holders:
            if self.free(slot) + EPSILON >= amount:
                return
            holder['state'] = 'moved'
            self.note(slot, 'disputed', holder['pot'], f"Lost slot {slot} to station {request['pot'] + 1}, "
                      f"which ranks higher (critical need, deadline, wait, then pot number).", winner=request['pot'])
            moved = dict(pot=holder['pot'], amount=holder['amount'], earliest=slot + 1, latest=holder['latest'],
                         priority=holder['priority'], wait=holder['wait'], served=holder['served'],
                         retries=holder['retries'] + 1)
            if moved['retries'] > MAX_RETRIES:
                self.unmet.append(dict(pot=holder['pot'], amount=holder['amount'], slot=slot, priority=holder['priority']))
                self.note(slot, 'unmet', holder['pot'], f"Moved {MAX_RETRIES} times; recorded as unmet.", amount=holder['amount'])
                continue
            self.book(moved, slot)

    def check(self):
        """Invariants. Raises AssertionError if the book was ever overbooked or double booked."""
        for slot in {r['slot'] for r in self.items}:
            assert self.booked(slot) <= self.capacity.get(slot, 0.0) + EPSILON, f'slot {slot} overbooked'
            pots = [r['pot'] for r in self.active(slot)]
            assert len(pots) == len(set(pots)), f'slot {slot} double booked'
        assert self.supply is None or self.promised() <= self.supply + EPSILON, 'more promised than the tank holds'
        assert all(r['amount'] <= self.max_dose + EPSILON and 0 <= r['delivered'] <= r['amount'] + EPSILON for r in self.items)
        t = self.totals()
        assert abs(t['reserved'] - t['delivered'] - t['released'] - t['moved'] - t['expired'] - t['pending']) < 1e-6

    def metrics(self):
        closed = [r for r in self.items if r['state'] in ('delivered', 'expired')]
        return dict(closed_slots=len(closed), on_time=sum(r['state'] == 'delivered' for r in closed),
                    missed_slots=sum(r['state'] == 'expired' for r in closed),
                    releases=sum(r['state'] == 'released' for r in self.items),
                    moves=sum(r['state'] == 'moved' for r in self.items),
                    unmet=len(self.unmet), unmet_ml=sum(u['amount'] for u in self.unmet),
                    disputes=sum(e['kind'] == 'disputed' for e in self.log),
                    ml={k: round(v, 2) for k, v in self.totals().items()})
