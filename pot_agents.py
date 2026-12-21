"""The four BDI zone agents and the Manager, running on the real pots. Volumes are in mL.

One zone agent per pot (North, East, West, South). The agents run themselves by messages:

  1. Each zone agent keeps its own clock. When its next look is due (every ROUND_SECONDS, or as soon
     as a new pot gives its first valid reading) it asks the Manager for a round.
  2. The Manager opens the round by announcing the water and its price. Each agent reads its own
     probe and answers with evidence, or passes if it can't trust the reading.
  3. When the answers are in, the Manager shares the outlook. Each agent sends its request, or
     defers. The Manager makes offers, the agents answer, and the Manager decides, books the
     reservations and chooses which pot is pumped first.

The Manager waits REPLY_TIMEOUT seconds at most for each set of answers, so a silent agent can't
stall the others. PotAgents only connects them to the outside: it hands over readings, the budget
and finished pulses, delivers messages, and shows the result. It decides nothing.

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
from negotiation import KIND as NEGOTIATION
from reservations import HORIZON, MAX_RETRIES, ReservationBook, rank

ZONES = ('North', 'East', 'West', 'South')
ROUND_SECONDS = 300      # one decision round; matches the pumps' 5-minute pause
GAP_RESET = 3            # missed rounds after which old readings no longer make a trend
RESUME_AFTER = 2         # valid rounds a pot needs after a lost reading before it may ask for water
REFILL_BAND = 15         # ASSUMPTION: refill to this many points above the stress line when water is plentiful
POT_SENSOR_NOISE = 2.0   # ASSUMPTION: moisture points of probe noise, until measured from the log
MODES = ('advise', 'control')
REPLY_TIMEOUT = 5        # seconds the Manager waits for answers before going on without the silent agents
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
    """A BDI zone agent for one pot. No air sensor, so forecasts use soil readings only.

    It keeps its own clock, reads its own probe, counts its own waiting and reacts to messages."""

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
        self.pot_rounds = 0
        # Its own clock, waiting and water.
        self.cell = f'{name} pot'
        self.pot, self.page_now, self.now = {}, 0, 0
        self.next_look_at = self.looked_at = None
        self.asked = False         # already asked the Manager for a round
        self.cycle = 0
        self.last_level = None
        self.waits = 0             # rounds below its stress line without water
        self.delivered = self.last_delivered = 0.0
        self.config = self.draft = self.assessment = self.decision = None

    # ---------- its own clock ----------
    def sense(self, pot, page_now, now):
        """The latest probe value and calibration, handed over by the page. Judged at the next look."""
        self.pot, self.page_now, self.now = pot if isinstance(pot, dict) else {}, page_now, now

    def water_delivered(self, ml):
        self.delivered += ml

    def look_due(self):
        return self.next_look_at is None or self.now >= self.next_look_at or self.sees_first_reading(self.pot)

    def tick(self, bus):
        if not self.asked and self.look_due():
            self.asked = True
            bus.send(self.cycle + 1, self.name, MANAGER, 'look', dict(zone=self.name), 'My next look is due. Please open a round.')

    # ---------- reacting to messages ----------
    def react(self, bus):
        """Handle the next message. Returns False when there was nothing to do."""
        inbox = bus.inboxes[self.name]
        if not inbox:
            return False
        message, newest = inbox[0], max(m['cycle'] for m in inbox)
        kind, cycle = message['kind'], message['cycle']
        if cycle == newest and kind == 'tank-status':
            self.look(bus, cycle, message['body']['tank'])
        elif cycle == newest and kind == 'shared-outlook' and self.draft and self.cycle == cycle:
            self.keep_asking = {self.cell} if self.waits >= MAX_WAIT_ROUNDS else set()
            draft, self.draft = self.draft, None
            draft[2][0]['wait_rounds'] = self.waits
            self.finalize_proposals(bus, cycle, draft, self.config)
        elif cycle == newest and kind == NEGOTIATION and self.config:
            self.respond_to_offer(bus, cycle, self.config)
        else:
            if kind == 'decision' and cycle == self.cycle:
                self.decision = message['body']
            inbox.pop(0)      # decisions, and anything left from an older round
        return True

    def look(self, bus, cycle, budget):
        """A round has opened: read the probe, update beliefs and answer with evidence, or pass."""
        if self.looked_at is not None and self.now - self.looked_at > GAP_RESET * ROUND_SECONDS:
            self.forget()
        if self.last_level is not None and self.trigger is not None:
            self.waits = self.waits + 1 if self.last_level < self.trigger and self.delivered <= 0 else 0
        self.cycle, self.looked_at, self.next_look_at, self.asked = cycle, self.now, self.now + ROUND_SECONDS, False
        self.draft = self.assessment = self.decision = None
        self.introduce(bus, cycle)
        usable = self.perceive(self.pot, self.page_now)
        self.pot_rounds += self.seen_valid
        self.last_level, self.last_delivered, self.delivered = self.level, self.delivered, 0.0
        if not usable:
            self.read_inbox(bus, None)
            why = self.crop_belief() if self.knowledge is None else f'I can’t use my reading: {self.problem}.'
            bus.send(cycle, self.name, MANAGER, 'zone-pass', dict(zone=self.name), f'{why} I ask for no water this round.')
            return
        self.remember_time(self.now)
        self.config = pot_config(self, self.capacity_ml, budget)
        self.pending[self.cell] = self.last_delivered / self.config.litres_per_point
        self.draft = self.report_evidence(bus, cycle, [dict(id=self.cell, zone=self.name)], {self.cell: self.level}, self.config)
        self.assessment = self.draft[2][0]

    def forget(self):
        """Too long without readings: old ones no longer make a trend."""
        for store in (self.memory, self.predictions, self.pending, self.intentions, self.forecaster.times):
            store.clear()
        self.outcome_monitor.reset_window(self.cell)
        self.seen_valid = self.lost = False
        self.valid_streak = 0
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


class PotManager(ManagerAgent):
    """The Manager on the pots: runs each round from the messages it receives and decides the water."""

    def __init__(self):
        super().__init__(POT_AGENT_CONFIG)
        self.unit = 'mL'
        self.track_waits = False         # each zone agent reports its own waiting
        self.book = ReservationBook(MAX_DOSE_ML)
        self.members = set()             # zones with an agent that takes part
        self.phase = 'idle'              # idle, evidence, proposals or offers
        self.phase_since = self.opened_at = None
        self.expected = set()            # zones whose answer this phase needs
        self.passed = set()
        self.wanted = False              # an agent asked for a round
        self.round = self.finished = 0
        self.budget = self.limit = 0.0
        self.round_budget = 0.0
        self.delivered = [0.0] * 4       # mL delivered in this round
        self.requests, self.decisions, self.silent = {}, {}, []
        self.outlook = self.negotiation = None

    def sense(self, budget, limit):
        """Water left in this round's budget, and the full budget of a round."""
        self.budget, self.limit = budget, limit

    def water_delivered(self, pot, ml):
        self.delivered[pot] += ml
        self.book.deliver(pot, self.round, ml)

    # ---------- reacting to messages ----------
    def react(self, bus, now):
        """Take in new messages and move the round on if it can. Returns False if nothing changed."""
        keep = []
        for m in bus.receive(MANAGER):
            if m['kind'] == 'look':
                self.members.add(m['sender'])
                self.wanted = True
            elif m['kind'] == 'retire':
                self.members.discard(m['sender'])
                self.expected.discard(m['sender'])
                self.book.release(ZONES.index(m['sender']), self.round, 'the pot’s crop changed')
                self.wanted = True       # its water can go to the others
            elif m['cycle'] != self.round or self.phase == 'idle':
                pass                     # left over from an older round, or too late to count
            elif m['kind'] == 'zone-pass':
                self.passed.add(m['sender'])
            else:
                keep.append(m)
        bus.inboxes[MANAGER] = keep
        if self.phase == 'idle':
            if not self.wanted:
                return False
            self.open_round(bus, now)
            return True
        answer = {'evidence': 'zone-evidence', 'proposals': 'zone-status', 'offers': NEGOTIATION}[self.phase]
        heard = {m['sender'] for m in keep if m['kind'] == answer}
        missing = self.expected - heard - self.passed
        if missing and now - self.phase_since < REPLY_TIMEOUT:
            return False
        self.silent += sorted(missing)
        if self.phase == 'evidence':
            self.share(bus, now, heard)
        elif self.phase == 'proposals':
            self.make_offers(bus, now)
        else:
            self.negotiation = self.read_responses(bus, self.round, self.conversation, self.competing, self.limits)
            self.settle(bus)
        return True

    def wait_for(self, phase, zones, now):
        self.phase, self.expected, self.phase_since = phase, set(zones), now

    def open_round(self, bus, now):
        self.round += 1
        self.wanted, self.opened_at = False, now
        self.passed, self.requests, self.decisions, self.silent = set(), {}, {}, []
        self.outlook = self.negotiation = None
        self.delivered = [0.0] * 4
        self.round_budget = self.budget
        # Slots: this round has what is left of the budget; later rounds get the full per-round budget.
        self.book.close_before(self.round)
        for later in range(self.round + 1, self.round + HORIZON + MAX_RETRIES + 2):
            self.book.capacity.setdefault(later, self.limit)
        self.book.set_capacity(self.round, self.round_budget)
        self.book.trim(self.round, self.round)
        self.announce(bus, self.round, self.round_budget)
        self.wait_for('evidence', self.members, now)

    def share(self, bus, now, zones):
        for zone in ZONES:
            if zone not in zones:
                self.book.release(ZONES.index(zone), self.round, 'no valid reading')
        if not zones:
            self.phase, self.finished = 'idle', self.round
            return
        self.outlook = self.collect_outlook(bus, self.round_budget, 0.0, 0.0, deliverable=self.round_budget)
        self.share_outlook(bus, self.round, self.outlook)
        self.wait_for('proposals', zones, now)

    def make_offers(self, bus, now):
        """Honour water already reserved for this slot, then offer the rest to the other requests."""
        asked = [m['body'] for m in bus.inboxes[MANAGER] if m['kind'] == 'recommendation']
        self.requests = {ZONES.index(r['zone']): r for r in asked}
        for i in range(4):
            if i not in self.requests and self.book.active(pot=i):
                self.book.release(i, self.round, 'the latest reading no longer needs water')
        self.honoured = {i: sum(r['amount'] - r['delivered'] for r in self.book.active(self.round, i)) for i in range(4)}
        self.wait_cycles = {r['cell']: r.get('wait_rounds', 0) for r in asked}
        requests, self.statuses = self.read_proposals(bus)
        # Pots with a reservation for this slot are already served, so they don't compete again.
        self.competing = [r for r in requests if self.honoured[ZONES.index(r['zone'])] <= 0]
        for r in self.competing:
            if r.get('wait_rounds', 0) >= MAX_WAIT_ROUNDS:
                r.update(deadline_cycles=0, max_wait=True)      # a long wait counts as urgent
        self.remaining = max(0.0, self.round_budget - sum(self.honoured.values()))
        self.limits = PotConfig(round_budget_ml=self.remaining, tick_minutes=ROUND_SECONDS // 60)
        if self.competing:
            self.conversation = self.send_offers(bus, self.round, self.competing, self.remaining, self.limits)
            self.wait_for('offers', {r['zone'] for r in self.competing}, now)
        else:
            self.settle(bus)

    def settle(self, bus):
        """Decide every request, reserve the water and close the round."""
        review = self.conclude(bus, self.round, self.remaining, self.competing, self.statuses, self.negotiation, config=self.limits)
        self.decisions = {ZONES.index(d['zone']): d for d in review['decisions']}
        self.reserve()
        self.phase, self.finished = 'idle', self.round

    def reserve(self):
        """Turn this round's allocations into reservations, then book each pot's next dose."""
        wanting, cycle = [], self.round
        for i, a in self.requests.items():
            d = self.decisions.get(i)
            request = dict(pot=i, priority=a['priority'], wait=a.get('wait_rounds', 0),
                           latest=None if a.get('deadline_cycles') is None else cycle + max(1, ceil(a['deadline_cycles'])))
            if d and d['allocated'] > 0:
                self.book.reserve(dict(request, now=cycle), cycle, min(d['allocated'], MAX_DOSE_ML))
            given = self.honoured[i] + (d['allocated'] if d else 0.0)
            request['served'] = given > 0
            rest = a['amount'] - given
            if rest > 0.01 and not any(r['slot'] > cycle for r in self.book.active(pot=i)):
                wanting.append(dict(request, amount=min(rest, MAX_DOSE_ML), earliest=cycle + 1))
        for request in sorted(wanting, key=rank):
            self.book.book(request, cycle)
        self.book.check()

    # ---------- which pot is pumped ----------
    def released(self, pot):
        """mL this round's reservations still allow for a pot. Nothing while a round is being decided."""
        if self.phase != 'idle':
            return 0.0
        slot = sum(r['amount'] for r in self.book.items if r['pot'] == pot and r['slot'] == self.round
                   and r['state'] in ('reserved', 'delivered'))
        return max(0.0, _ml(slot) - self.delivered[pot])

    def choose_next(self, doses):
        """Which of the pots that can be watered now goes first: critical, then deadline, then longest wait."""
        def order(i):
            r = self.requests.get(i, {})
            deadline = r.get('deadline_cycles')
            return (r.get('priority') != 'critical', float('inf') if deadline is None else deadline, -r.get('wait_rounds', 0), i)
        return min((i for i, dose in doses.items() if dose), key=order, default=None)


class PotAgents:
    """Connects the agents to the page: readings, budget and pulses in, messages delivered, water out."""

    def __init__(self):
        self.lock = Lock()
        self.mode = 'control'   # the agents decide; 'advise' (the simple rule) is for testing only
        self.round = 0                   # the latest finished round shown on the page
        self.view = None
        self.agents = [None] * 4
        self.crops = [None] * 4
        self.inputs = []                 # the latest round's readings and water, for the log
        self.seen_events = deque(maxlen=500)   # pulse events already counted, so resends don't add water
        self.manager = PotManager()
        self.bus = MessageBus(keep=200)
        for name in (MANAGER, *ZONES):
            self.bus.register(name)

    @property
    def book(self):
        return self.manager.book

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
            if self.agents[pot]:
                self.agents[pot].water_delivered(estimated_ml)
            self.manager.water_delivered(pot, estimated_ml)

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError('Mode must be advise or control')
        with self.lock:
            self.mode = mode
        return mode

    # ---------- readings in, decisions out ----------
    def advise(self, data, result, now=None):
        """Hand over the latest readings, let the agents talk, and return their view and water."""
        now = time.time() if now is None else now
        if data.get('source') != 'live':
            return result, None
        with self.lock:
            self.connect(data['pots'])
            budget, limit = float(data.get('budget_ml') or 0), data.get('budget_limit_ml')
            self.manager.sense(budget, float(limit) if type(limit) in (int, float) and 0 <= limit <= 1000 else budget)
            for agent, pot in zip(self.agents, data['pots']):
                if agent:
                    agent.sense(pot, data['now'], now)
            self.exchange(now)
            if self.view is None or self.manager.finished != self.round:
                self.round = self.manager.finished
                self.show(now)
            looks = [a.next_look_at for a in self.agents if a and a.next_look_at is not None]
            wait = min(looks) - now if looks else ROUND_SECONDS
            view = dict(self.view, mode=self.mode, seconds_to_next_round=max(0, round(wait)))
            return (self.control(data, result) if self.mode == 'control' else result), view

    @staticmethod
    def crop_of(pot):
        """The crop name and group on the pot's tag, or None if the pot has no crop."""
        crop = pot.get('crop') if isinstance(pot, dict) else None
        if not isinstance(crop, str) or not crop.strip():
            return None
        group = pot.get('crop_group')
        return crop, group if isinstance(group, str) and group else None

    def connect(self, pots):
        """One agent per tagged pot. A new crop on a pot gets a new agent."""
        for i, crop in enumerate(self.crop_of(pot) for pot in pots):
            if crop == self.crops[i]:
                continue
            if self.agents[i]:
                self.bus.send(self.manager.round, ZONES[i], MANAGER, 'retire', dict(zone=ZONES[i]), 'My pot’s crop changed. I leave.')
            self.bus.inboxes[ZONES[i]] = []
            self.crops[i], self.agents[i] = crop, PotZoneAgent(ZONES[i], *crop) if crop else None

    def exchange(self, now):
        """Deliver messages, always in the same order, until nobody has anything left to do."""
        agents = [a for a in self.agents if a]
        for agent in agents:
            agent.tick(self.bus)
        for _ in range(500):             # far more than a round needs; a stuck agent can't hang the page
            moved = self.manager.react(self.bus, now)
            for agent in agents:
                moved = agent.react(self.bus) or moved
            if not moved:
                break

    def show(self, now):
        """The finished round, for the page and the log."""
        manager, cycle, pots = self.manager, self.round, []
        self.inputs = []
        for i, agent in enumerate(self.agents):
            crop = self.crops[i]
            self.inputs.append(dict(pot=i, crop=crop[0] if crop else None, crop_group=crop[1] if crop else None,
                                    level=agent.last_level if agent else None, delivered_ml=agent.last_delivered if agent else 0.0,
                                    capacity_ml=agent.capacity_ml if agent else None))
            a, d = (agent.assessment if agent and agent.cycle == cycle else None), manager.decisions.get(i)
            intention = (a or {}).get('bdi', {}).get('intention', {})
            now_slot = manager.released(i)
            later = sorted((r for r in self.book.active(pot=i) if r['slot'] > cycle), key=lambda r: r['slot'])
            if not agent:
                state, reason = 'no crop', 'No crop assigned to this pot.'
            elif agent.knowledge is None:
                state, reason = 'unknown crop', agent.crop_belief()
            elif ZONES[i] in manager.silent:
                state, reason = 'fallback', 'The agent didn’t answer in time, so the round went on without it.'
            elif a is None and not agent.seen_valid:
                state, reason = 'setup', f'No valid reading yet: {agent.problem}.'
            elif a is None:
                state, reason = 'fallback', (f'I can’t trust this reading: {agent.problem}. '
                                             f'I ask for no water until {RESUME_AFTER} steady rounds.')
            elif not d and now_slot > 0:
                made = min(r['made_in'] for r in self.book.items if r['pot'] == i and r['slot'] == cycle)
                state, reason = 'reserved', f'Water reserved for this round in round {made} is released now.'
            else:
                state = d['status'] if d else ('deferred' if a.get('bdi', {}).get('shared_evidence') else 'monitoring')
                reason = d['reason'] if d else a['rationale']
                if d and d.get('max_wait'):
                    reason = f'Waited {agent.waits} rounds below its stress line, so it is treated as urgent. ' + reason
            if later:
                reason += f" Next dose of {later[0]['amount']:.1f} mL reserved for round {later[0]['slot']}" + \
                          (' (after its deadline).' if later[0]['late'] else '.')
            a = a or {}
            pots.append(dict(
                zone=ZONES[i], crop=crop[0] if crop else None, state=state, reason=reason,
                trigger=agent.trigger if agent else None, target=agent.target if agent else None,
                crop_belief=agent.crop_belief() if agent else None,
                level=a.get('level'), forecast=a.get('forecast'),
                requested_ml=_ml(d['amount'] if d else a.get('amount', 0)), protective_ml=_ml(a.get('minimum_dose', 0)),
                allocated_ml=now_slot, priority=a.get('priority'),
                next_slot=later[0]['slot'] if later else None, next_ml=_ml(later[0]['amount']) if later else 0.0,
                deadline_rounds=a.get('deadline_cycles'), wait_rounds=agent.waits if agent else 0,
                goal=intention.get('goal'), transition=intention.get('transition'),
                negotiation=a.get('negotiation', {}).get('action'), recovering=bool(a) and agent.lost,
                raw=agent.raw if agent else None, soak_left_s=round(agent.soak_left) if agent else 0))
        messages = sorted((m for m in self.bus.feed if m['cycle'] == cycle), key=lambda m: m['id'])
        agents = [a for a in self.agents if a]
        self.view = dict(round=cycle, started=now if manager.opened_at is None else manager.opened_at,
                         budget_ml=manager.round_budget, pots=pots,
                         outlook=manager.outlook['message'] if manager.outlook else None,
                         negotiation=manager.negotiation['rule'] if manager.negotiation else None, silent=manager.silent,
                         fallbacks=sum(a.fallbacks for a in agents), pot_rounds=sum(a.pot_rounds for a in agents),
                         reservations=dict(self.book.metrics(), changes=[e for e in self.book.log if e['slot'] >= cycle][-12:]),
                         messages=[dict(sender=m['sender'], recipient=m['recipient'], kind=m['kind'], text=m['text'])
                                   for m in messages])

    def control(self, data, result):
        """The Manager's water for the page. The outside guard can block a pot's dose, never add to it."""
        budget, rows, doses = float(data.get('budget_ml') or 0), [dict(row) for row in result['pots']], {}
        for i, (row, shown) in enumerate(zip(rows, self.view['pots'])):
            safe = not safety_problem(data['pots'][i], data['now'])
            doses[i] = _ml(min(self.manager.released(i), budget, MAX_DOSE_ML)) if safe else 0.0
            row.update(requested_ml=shown['requested_ml'], allocated_ml=doses[i],
                       forecast=shown['forecast'] if safe else row['forecast'],   # the cards show the agents' forecast
                       status='Agents: ' + (shown['state'] if safe else 'wait for a safe reading'))
        return dict(result, pots=rows, next=self.manager.choose_next(doses))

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
                    agent.remember_time(stored['time'])
                    history = agent.memory.setdefault(agent.cell, [])
                    history.append((item['level'], item['delivered_ml'] / (item['capacity_ml'] / 100)))
                    del history[:-agent.ac.forecast_window]
                    agent.last_level, agent.looked_at = item['level'], stored['time']
            self.round = self.manager.round = self.manager.finished = recent[-1]['round']
        return len(recent)
