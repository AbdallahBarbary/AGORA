"""The four BDI zone agents and the Manager, running on the real pots. Volumes are in mL.

One zone agent per pot (North, East, West, South). Every ROUND_SECONDS the agents read the latest
calibrated moisture, share evidence, propose doses, and negotiate with the Manager over the water
the page allows for this round. The page asks for advice every 1.2 s; between rounds it gets the
round's decision again.

The agents decide the watering. Each zone agent turns its own raw probe value into moisture, judges
whether to trust it, and asks for no water when it can't. pots.safety_problem is an independent
guard outside the agents that can only block a dose. The 10 mL, 2-second, one-pump and low-water limits still apply.

Modes
  control  the default: the agents decide, for pots the safety checks allow to be watered now
  advise   testing only: the simple threshold rule in pots.py decides, and the agents' decisions
           are shown and recorded beside it

The agents never see simulator data. Their only inputs are the page's readings, its budget, and
pulse results reported by the page.
"""
from collections import deque
from dataclasses import dataclass, replace
from math import ceil, floor
from threading import Lock
import time

from agents import AgentConfig, ManagerAgent, MANAGER
from bdi import BDIZoneAgent
from crop_table import look_up
from engine import Config
from messaging import MessageBus
from pots import MAX_DOSE_ML, MIN_SPAN_ADC, SOAK_SECONDS, WET_MARGIN, safety_problem
from reservations import HORIZON, MAX_RETRIES, ReservationBook, rank

ZONES = ('North', 'East', 'West', 'South')
ROUND_SECONDS = 300      # one decision round; matches the pumps' 5-minute pause
GAP_RESET = 3            # missed rounds after which old readings no longer make a trend
RESUME_AFTER = 2         # valid rounds a pot needs after a lost reading before it may ask for water
REFILL_BAND = 15         # ASSUMPTION: refill to this many points above the stress line when water is plentiful
POT_SENSOR_NOISE = 2.0   # ASSUMPTION: moisture points of probe noise, until measured from the log
MODES = ('advise', 'control')
MAX_WAIT_ROUNDS = 3      # ASSUMPTION: a pot below its stress line this many rounds without water is treated as urgent

# Forecasting over 5-minute rounds: a one-hour look-ahead from at least 15 minutes of readings,
# the same minimum the current rule uses. The tank is one round's budget (one full dose).
POT_AGENT_CONFIG = AgentConfig(forecast_minutes=60, forecast_window=12, min_trend_readings=3, min_readings=1,
                               comfortable_tank=MAX_DOSE_ML)


@dataclass(frozen=True)
class PotConfig(Config):
    """Config in mL for one pot: one 'point' is 1% of the pot's calibrated water span."""
    capacity_ml: float = 200
    round_budget_ml: float = 10
    max_dose_ml: float = MAX_DOSE_ML

    @property
    def litres_per_point(self):
        return self.capacity_ml / 100

    @property
    def pump_budget(self):
        return self.round_budget_ml

    @property
    def plot_budget(self):
        return self.max_dose_ml


def pot_config(agent, capacity_ml, budget_ml):
    return PotConfig(trigger=agent.trigger, critical=agent.trigger / 2, target=agent.target,
                     sensor_noise=POT_SENSOR_NOISE, soil_dropout_rate=0, tick_minutes=ROUND_SECONDS // 60,
                     capacity_ml=capacity_ml, round_budget_ml=budget_ml)


class TimedTrendForecaster:
    """Straight-line drying trend against real elapsed time, measured in rounds.

    Like forecast.TrendForecaster (known irrigation is removed first, and evenly spaced readings give
    the same answer), but a late or early reading counts for the time that really passed. The slope
    needs min_trend readings that also cover the time they would if evenly spaced; otherwise a few
    seconds of probe noise could look like fast drying, so the average is used."""

    def __init__(self, min_trend, window):
        self.min_trend = min_trend
        self.times = deque(maxlen=window)

    def predict(self, readings, irrigation, horizon):
        added = [0.0]
        for water in irrigation:
            added.append(added[-1] + water)
        dry = [r - a for r, a in zip(readings, added)]
        times = list(self.times)[-len(dry):]
        if len(times) != len(dry):
            raise ValueError('Every reading needs its time')
        elapsed = [(t - times[0]) / ROUND_SECONDS for t in times]
        n = len(dry)
        mean_x, mean_y = sum(elapsed) / n, sum(dry) / n
        slope = 0.0
        if n >= self.min_trend and elapsed[-1] >= self.min_trend - 1:
            slope = (sum((x - mean_x) * (y - mean_y) for x, y in zip(elapsed, dry))
                     / sum((x - mean_x) ** 2 for x in elapsed))
        now = mean_y + slope * (elapsed[-1] - mean_x) + added[-1]
        return max(0.0, min(100.0, now + slope * horizon))


def _ml(value):
    return floor(max(0.0, value) * 100 + 1e-9) / 100


class PotZoneAgent(BDIZoneAgent):
    """A BDI zone agent for one pot. No air sensor, so forecasts use soil readings only."""

    def __init__(self, name, crop, group=None):
        super().__init__(name, POT_AGENT_CONFIG, TimedTrendForecaster(POT_AGENT_CONFIG.min_trend_readings,
                         POT_AGENT_CONFIG.forecast_window), crop_name=crop)
        self.unit = 'mL'
        # The agent looks up what it is growing and sets its own goals from it.
        self.knowledge = look_up(crop, group)
        self.trigger = self.knowledge.stress_line if self.knowledge else None
        self.target = min(100, self.trigger + REFILL_BAND) if self.knowledge else None
        self.introduced = False
        # Beliefs about its own probe.
        self.raw = self.level = self.capacity_ml = None
        self.problem = 'No reading yet.'
        self.soak_left = 0
        self.seen_valid = False    # setup is not a fault: only a reading that was there can be lost
        self.lost = False          # lost its reading and has not yet had RESUME_AFTER steady rounds
        self.valid_streak = 0
        self.fallbacks = 0
        self.keep_asking = set()   # cells that have waited too long to defer again

    def defer(self, assessment, previous, cycle, peers, outlook):
        """Defer to more urgent pots, unless this pot has already waited MAX_WAIT_ROUNDS."""
        if assessment['cell'] in self.keep_asking:
            assessment['rationale'] = 'Waited too long to defer again; asking for water. ' + assessment['rationale']
            return
        super().defer(assessment, previous, cycle, peers, outlook)

    # ---------- perception ----------
    @staticmethod
    def convert(pot):
        """Raw probe value to % of the calibrated span. Returns (level, '') or (None, problem)."""
        raw, dry, wet, capacity = (pot.get(k) for k in ('raw', 'dry', 'wet', 'capacity_ml'))
        if any(type(v) is not int or not 0 <= v <= 1023 for v in (dry, wet)) or abs(wet - dry) < MIN_SPAN_ADC:
            return None, 'my dry and drained references are missing or too close together'
        if type(capacity) not in (int, float) or not 1 <= capacity <= 10000:
            return None, 'my water span is missing'
        if type(raw) is not int or not 0 < raw < 1023:
            return None, 'my probe looks disconnected'
        level = 100 * (raw - dry) / (wet - dry) + 0.0
        if 100 < level <= 100 + WET_MARGIN:
            return 100.0, ''       # just after watering, soil can read a little past drained
        if not 0 <= level <= 100:
            return None, 'my reading is outside its calibration'
        return level, ''

    def perceive(self, pot, now):
        """Read the probe and update beliefs: the level, or why the reading can't be trusted."""
        pot = pot if isinstance(pot, dict) else {}
        self.raw, self.capacity_ml = pot.get('raw'), pot.get('capacity_ml')
        self.level, self.problem = self.convert(pot)
        last = pot.get('last_water_s')
        self.soak_left = max(0, SOAK_SECONDS - (now - last)) if type(last) in (int, float) and 0 <= last <= now else 0
        if self.level is None:
            if self.seen_valid:
                self.fallbacks += 1
                self.lost, self.valid_streak = True, 0
        else:
            self.seen_valid = True
            self.valid_streak += 1
            if self.valid_streak >= RESUME_AFTER:
                self.lost = False
        return self.knowledge is not None and self.level is not None

    def remember_time(self, when):
        """The time of the reading about to be added to memory."""
        self.forecaster.times.append(when)

    def sees_first_reading(self, pot):
        return not self.seen_valid and self.knowledge is not None and isinstance(pot, dict) and self.convert(pot)[0] is not None

    def assess_cell(self, cell, reading, config, *, cycle, weather=None):
        assessment = super().assess_cell(cell, reading, config, cycle=cycle, weather=weather)
        if self.lost and assessment['amount'] > 0:
            # It decides for itself to watch a little longer before asking for water again.
            assessment.update(option='wait', amount=0.0,
                              rationale='Reading just recovered. Waiting for steady readings before asking for water.')
        elif self.soak_left > 0 and assessment['amount'] > 0:
            assessment['rationale'] += f' My last dose is still soaking in, so water can start in {self.soak_left:.0f} s.'
        return assessment

    def crop_belief(self):
        k = self.knowledge
        if k is None:
            return f'I don’t know the crop “{self.crop_name}”. I ask for no water until a crop or group is chosen.'
        if k.source == 'group':
            return (f'No FAO-56 entry chosen for {k.name.lower()}. Using the {k.group.lower()} group: '
                    f'stress below {self.trigger:g}%, estimated.')
        return f'I’m a {k.name.lower()} pot. FAO-56 says stress below {self.trigger:g}%.'

    def introduce(self, bus, cycle):
        """Tell the Manager once what this pot grows and where that knowledge came from."""
        if not self.introduced:
            self.introduced = True
            bus.send(cycle, self.name, MANAGER, 'crop-profile',
                     dict(zone=self.name, crop=self.crop_name, stress_line=self.trigger,
                          source=self.knowledge.source if self.knowledge else 'unknown'), self.crop_belief())

    def read_inbox(self, bus, config):
        # Take the Manager's price only. Water counts as received when the page reports a
        # finished pulse, not when it is authorized, because the Uno can refuse a pulse.
        for message in bus.receive(self.name):
            if message['kind'] == 'tank-status':
                self.price = message['body']['price']

    def report_evidence(self, bus, cycle, cells, readings, config):
        self.read_inbox(bus, config)
        previous = self.intentions.copy()
        mine, assessments = self.assess_zone(cycle, cells, readings, config)
        status = self.zone_status(mine, {a['cell']: a['level'] for a in assessments}, config)
        urgent = [a for a in assessments if a['priority'] == 'critical']
        drying = [a['cell'] for a in assessments if a['rate'] < 0]
        demand = sum(a['amount'] for a in urgent)
        deficit = sum(max(0.0, config.trigger - a['level']) for a in assessments) * config.litres_per_point
        report = dict(status, urgent_demand=demand, urgent_plots=[a['cell'] for a in urgent], deficit=deficit,
                      irrigation_checks=[a['outcome'] for a in assessments if a.get('outcome', {}).get('investigation')],
                      urgent_deliverable=sum(min(a['amount'], config.plot_budget) for a in urgent),
                      drying_plots=drying)
        bus.send(cycle, self.name, MANAGER, 'zone-evidence', report,
                 f"{status['dry']} pot estimated dry, {len(drying)} trending down. "
                 f"Critical request {demand:.1f} mL.")
        return mine, previous, assessments


class PotAgents:
    def __init__(self):
        self.lock = Lock()
        self.mode = 'control'   # the agents decide; 'advise' (the simple rule) is for testing only
        self.round = 0
        self.last_round_at = None
        self.view = None                 # the latest round, as shown on the page
        self.agents = [None] * 4
        self.crops = [None] * 4
        self.delivered = [0.0] * 4       # mL reported delivered since the last round
        self.delivered_this_round = [0.0] * 4
        self.waits = [0] * 4             # rounds below the stress line without water
        self.last_level = [None] * 4
        self.pot_rounds = 0
        self.seen_events = deque(maxlen=500)   # pulse events already counted, so resends don't add water
        self.inputs = []                        # this round's readings and water, for the log
        self.book = ReservationBook(MAX_DOSE_ML)
        self.manager = ManagerAgent(POT_AGENT_CONFIG)
        self.manager.unit = 'mL'
        self.manager.track_waits = False
        self.bus = MessageBus(keep=200)
        for name in (MANAGER, *ZONES):
            self.bus.register(name)

    # ---------- events from the page ----------
    def pulse_result(self, pot, estimated_ml, event_id=None):
        """A finished pulse. Interrupted pulses report None and count as no known water."""
        if type(pot) is not int or not 0 <= pot <= 3:
            return
        if type(estimated_ml) not in (int, float) or not 0 < estimated_ml <= MAX_DOSE_ML:
            return
        with self.lock:
            if event_id is not None:
                if event_id in self.seen_events:
                    return
                self.seen_events.append(event_id)
            if estimated_ml:
                self.delivered[pot] += estimated_ml
                self.delivered_this_round[pot] += estimated_ml
                self.book.deliver(pot, self.round, estimated_ml)

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError('Mode must be advise or control')
        with self.lock:
            self.mode = mode
        return mode

    # ---------- advice ----------
    def advise(self, data, result, now=None):
        """Run a round if one is due, then return the agents' view and (in control) the new advice."""
        now = time.time() if now is None else now
        if data.get('source') != 'live':
            return result, None
        with self.lock:
            crops = [self.crop_of(pot) for pot in data['pots']]
            # A pot's first valid reading (just calibrated) also starts a round, so it doesn't wait 5 minutes.
            new_reading = any(agent and agent.sees_first_reading(pot) for agent, pot in zip(self.agents, data['pots']))
            due = (self.last_round_at is None or now - self.last_round_at >= ROUND_SECONDS
                   or crops != self.crops or new_reading)
            if due:
                if self.last_round_at is not None and now - self.last_round_at > GAP_RESET * ROUND_SECONDS:
                    self.agents = [None] * 4     # too long without readings: start fresh trends
                self.run_round(data, result, crops, now)
            view = dict(self.view, mode=self.mode, seconds_to_next_round=max(0, round(ROUND_SECONDS - (now - self.last_round_at))))
            if self.mode == 'control':
                result = self.control(data, result)
            return result, view

    @staticmethod
    def crop_of(pot):
        """The crop name and group on the pot's tag, or None if the pot has no crop."""
        crop = pot.get('crop') if isinstance(pot, dict) else None
        if not isinstance(crop, str) or not crop.strip():
            return None
        group = pot.get('crop_group')
        return crop, group if isinstance(group, str) and group else None

    def run_round(self, data, result, crops, now):
        self.round += 1
        cycle = self.round
        self.last_round_at = now
        budget = float(data.get('budget_ml') or 0)
        limit = data.get('budget_limit_ml')
        limit = float(limit) if type(limit) in (int, float) and 0 <= limit <= 1000 else budget
        # Slots: this round has what is left of the budget; later rounds get the full per-round budget.
        self.book.close_before(cycle)
        for later in range(cycle + 1, cycle + HORIZON + MAX_RETRIES + 2):
            self.book.capacity.setdefault(later, limit)
        self.book.set_capacity(cycle, budget)
        self.book.trim(cycle, cycle)
        for i, crop in enumerate(crops):
            if crop != self.crops[i]:
                for r in self.book.active(pot=i):
                    r['state'] = 'released'
                self.agents[i] = PotZoneAgent(ZONES[i], *crop) if crop else None
                self.waits[i], self.last_level[i] = 0, None
                self.bus.inboxes[ZONES[i]] = []
            elif self.agents[i] is None and crop:
                self.agents[i] = PotZoneAgent(ZONES[i], *crop)
        self.crops = crops
        for agent in filter(None, self.agents):
            agent.introduce(self.bus, cycle)

        active, self.inputs = [], []
        for i, pot in enumerate(data['pots']):
            agent = self.agents[i]
            # Waiting: the pot was below its stress line last round and received no water since.
            if self.last_level[i] is not None and agent is not None and agent.trigger is not None:
                below = self.last_level[i] < agent.trigger
                self.waits[i] = self.waits[i] + 1 if below and self.delivered[i] <= 0 else 0
            valid = agent is not None and agent.perceive(pot, data['now'])
            level = agent.level if agent is not None else None
            if agent is not None and agent.seen_valid:
                self.pot_rounds += 1
            if valid:
                agent.remember_time(now)
                config = pot_config(agent, agent.capacity_ml, budget)
                cell = f'{ZONES[i]} pot'
                agent.pending[cell] = self.delivered[i] / config.litres_per_point
                active.append((i, agent, config, cell, level))
            self.inputs.append(dict(pot=i, crop=crops[i][0] if crops[i] else None,
                                    crop_group=crops[i][1] if crops[i] else None, level=level, delivered_ml=self.delivered[i],
                                    capacity_ml=pot.get('capacity_ml') if isinstance(pot, dict) else None))
            self.last_level[i] = level
            self.delivered[i] = 0.0
        self.delivered_this_round = [0.0] * 4
        for zone in ZONES:
            if not any(a[1].name == zone for a in active):
                self.bus.inboxes[zone] = []

        decisions, assessments, negotiation, outlook = {}, {}, None, None
        if active:
            self.manager.announce(self.bus, cycle, budget)
            drafts = [(i, agent, config, agent.report_evidence(
                self.bus, cycle, [dict(id=cell, zone=agent.name, row=0, col=i)], {cell: level}, config))
                for i, agent, config, cell, level in active]
            first = active[0][2]
            outlook = self.manager.collect_outlook(self.bus, budget, 0.0, 0.0, deliverable=min(budget, first.pump_budget))
            self.manager.share_outlook(self.bus, cycle, outlook)
            for i, agent, config, draft in drafts:
                agent.keep_asking = {f'{ZONES[i]} pot'} if self.waits[i] >= MAX_WAIT_ROUNDS else set()
                for a in agent.finalize_proposals(self.bus, cycle, draft, config):
                    assessments[i] = a
            for i in range(4):
                need = assessments[i]['amount'] if i in assessments else 0.0
                if need <= 0 and self.book.active(pot=i):
                    self.book.release(i, cycle, 'the latest reading no longer needs water' if i in assessments
                                      else 'no valid reading')
            # Water reserved for this slot in an earlier round is honoured first.
            honoured = {i: sum(r['amount'] - r['delivered'] for r in self.book.active(cycle, i)) for i in range(4)}
            # Pots with a reservation for this slot are already served, so their requests don't compete
            # again. Long waits count as urgent.
            skip = {f'{ZONES[i]} pot' for i, *_ in active if honoured[i] > 0}
            self.bus.inboxes[MANAGER] = [m for m in self.bus.inboxes[MANAGER]
                                         if not (m['kind'] == 'recommendation' and m['body']['cell'] in skip)]
            for m in self.bus.inboxes[MANAGER]:
                if m['kind'] == 'recommendation':
                    i = ZONES.index(m['body']['zone'])
                    if self.waits[i] >= MAX_WAIT_ROUNDS:
                        m['body']['deadline_cycles'] = 0
                        m['body']['max_wait'] = True
            self.manager.wait_cycles = {f'{ZONES[i]} pot': self.waits[i] for i in range(4)}
            configs = {agent.name: config for _, agent, config, _, _ in active}
            remaining = max(0.0, budget - sum(honoured.values()))
            review = self.manager.review(
                self.bus, cycle, remaining, config=replace(first, round_budget_ml=remaining),
                negotiate=lambda: [agent.respond_to_offer(self.bus, cycle, configs[agent.name]) for _, agent, *_ in active])
            decisions = {d['cell']: d for d in review['decisions']}
            negotiation = review['assessment'].get('negotiation')
            self.reserve(cycle, assessments, decisions, honoured)
            for _, agent, *_ in active:      # decisions are read from the review, not the inbox
                self.bus.inboxes[agent.name] = []

        pots = []
        for i in range(4):
            a, crop = assessments.get(i), crops[i]
            d = decisions.get(f'{ZONES[i]} pot') if a else None
            intention = (a or {}).get('bdi', {}).get('intention', {})
            now_slot = sum(r['amount'] for r in self.book.items if r['pot'] == i and r['slot'] == cycle
                           and r['state'] in ('reserved', 'delivered'))
            later = sorted((r for r in self.book.active(pot=i) if r['slot'] > cycle), key=lambda r: r['slot'])
            if not crop:
                state, reason = 'no crop', 'No crop assigned to this pot.'
            elif self.agents[i].knowledge is None:
                state, reason = 'unknown crop', self.agents[i].crop_belief()
            elif a is None and not self.agents[i].seen_valid:
                state, reason = 'setup', f'No valid reading yet: {self.agents[i].problem}.'
            elif a is None:
                state, reason = 'fallback', (f'I can’t trust this reading: {self.agents[i].problem}. '
                                             f'I ask for no water until {RESUME_AFTER} steady rounds.')
            elif not d and now_slot > 0:
                made = min(r['made_in'] for r in self.book.items if r['pot'] == i and r['slot'] == cycle)
                state, reason = 'reserved', f'Water reserved for this round in round {made} is released now.'
            else:
                state = d['status'] if d else ('deferred' if a.get('bdi', {}).get('shared_evidence') else 'monitoring')
                reason = d['reason'] if d else a['rationale']
                if d and d.get('max_wait'):
                    reason = f'Waited {self.waits[i]} rounds below its stress line, so it is treated as urgent. ' + reason
            if later:
                reason += f" Next dose of {later[0]['amount']:.1f} mL reserved for round {later[0]['slot']}" + \
                          (' (after its deadline).' if later[0]['late'] else '.')
            agent = self.agents[i]
            pots.append(dict(
                zone=ZONES[i], crop=crop[0] if crop else None, state=state, reason=reason,
                trigger=agent.trigger if agent else None, target=agent.target if agent else None,
                crop_belief=agent.crop_belief() if agent else None,
                level=None if a is None else a['level'], forecast=None if a is None else a['forecast'],
                requested_ml=_ml(d['amount'] if d else (a or {}).get('amount', 0)),
                protective_ml=_ml((a or {}).get('minimum_dose', 0)),
                allocated_ml=_ml(now_slot), priority=(a or {}).get('priority'),
                next_slot=later[0]['slot'] if later else None, next_ml=_ml(later[0]['amount']) if later else 0.0,
                deadline_rounds=(a or {}).get('deadline_cycles'), wait_rounds=self.waits[i],
                goal=intention.get('goal'), transition=intention.get('transition'),
                negotiation=(a or {}).get('negotiation', {}).get('action'), recovering=bool(a) and agent.lost,
                raw=agent.raw if agent else None, soak_left_s=round(agent.soak_left) if agent else 0))
        messages = sorted((m for m in self.bus.feed if m['cycle'] == cycle), key=lambda m: m['id'])
        self.view = dict(round=cycle, started=now, budget_ml=budget, pots=pots,
                         outlook=None if outlook is None else outlook['message'],
                         negotiation=None if negotiation is None else negotiation['rule'],
                         fallbacks=sum(a.fallbacks for a in self.agents if a), pot_rounds=self.pot_rounds,
                         reservations=dict(self.book.metrics(), changes=[e for e in self.book.log if e['slot'] >= cycle][-12:]),
                         messages=[dict(sender=m['sender'], recipient=m['recipient'], kind=m['kind'], text=m['text'])
                                   for m in messages])

    def reserve(self, cycle, assessments, decisions, honoured):
        """Turn this round's allocations into reservations, then book each pot's next dose."""
        wanting = []
        for i, a in assessments.items():
            d = decisions.get(f'{ZONES[i]} pot')
            request = dict(pot=i, priority=a['priority'], wait=self.waits[i],
                           latest=None if a.get('deadline_cycles') is None else cycle + max(1, ceil(a['deadline_cycles'])))
            if d and d['allocated'] > 0:
                self.book.reserve(dict(request, now=cycle), cycle, min(d['allocated'], MAX_DOSE_ML))
            given = honoured[i] + (d['allocated'] if d else 0.0)
            request['served'] = given > 0
            rest = a['amount'] - given
            if rest > 0.01 and not any(r['slot'] > cycle for r in self.book.active(pot=i)):
                wanting.append(dict(request, amount=min(rest, MAX_DOSE_ML), earliest=cycle + 1))
        for request in sorted(wanting, key=rank):
            self.book.book(request, cycle)
        self.book.check()

    def restore(self, rounds, now=None):
        """Rebuild each agent's reading history from logged rounds (oldest first) after a restart.
        Intentions and negotiation history are not restored; the next round starts them afresh."""
        now = time.time() if now is None else now
        recent = [r for r in rounds if now - r['time'] <= GAP_RESET * ROUND_SECONDS * 4]
        if not recent or now - recent[-1]['time'] > GAP_RESET * ROUND_SECONDS:
            return 0
        with self.lock:
            for stored in recent:
                for item in stored['inputs']:
                    i, crop = item['pot'], (item['crop'], item.get('crop_group'))
                    if look_up(*crop) is None:
                        continue
                    if self.crops[i] != crop:
                        self.crops[i], self.agents[i] = crop, PotZoneAgent(ZONES[i], *crop)
                    if item['level'] is None or not item.get('capacity_ml'):
                        continue
                    agent = self.agents[i]
                    history = agent.memory.setdefault(f'{ZONES[i]} pot', [])
                    agent.remember_time(stored['time'])
                    history.append((item['level'], item['delivered_ml'] / (item['capacity_ml'] / 100)))
                    del history[:-agent.ac.forecast_window]
                    self.last_level[i] = item['level']
            self.round = recent[-1]['round']
            self.last_round_at = recent[-1]['time']
        return len(recent)

    def control(self, data, result):
        """The agents' water for the page. The outside guard can block a pot's dose, never add to it."""
        budget = float(data.get('budget_ml') or 0)
        rows = [dict(row) for row in result['pots']]
        order = []
        for i, (row, agent_row) in enumerate(zip(rows, self.view['pots'])):
            remaining = max(0.0, agent_row['allocated_ml'] - self.delivered_this_round[i])
            safe = not safety_problem(data['pots'][i], data['now']) and agent_row['state'] != 'fallback'
            dose = _ml(min(remaining, budget, MAX_DOSE_ML)) if safe else 0.0
            row.update(requested_ml=agent_row['requested_ml'], allocated_ml=dose,
                       forecast=agent_row['forecast'] if safe else row['forecast'],   # the cards show the agents' forecast
                       status='Agents: ' + (agent_row['state'] if safe else 'wait for a safe reading'))
            if dose:
                order.append((agent_row['priority'] != 'critical',
                              agent_row['deadline_rounds'] if agent_row['deadline_rounds'] is not None else float('inf'),
                              -agent_row['wait_rounds'], i))
        return dict(result, pots=rows, next=min(order)[-1] if order else None)
