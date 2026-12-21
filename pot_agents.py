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

Between looks, each agent still watches its probe. If its soil gets wetter than the pump's doses
explain, it asks the Manager to hold its water, checks a few more readings, starts its belief afresh
and gives its water back. The Manager then shares the water again in a new round.

Once the page says how much is in the tank, the Manager also keeps count of it: every pulse is taken
off, water gets dearer as the tank empties, promises never exceed what is left, and the last part is
kept for critical pots. It is an estimate from pump time; the float switch still has the final say.

Agents tell the Manager only what it needs to decide: their condition, how much water they would
like and need at least, how soon, and how long they have waited. Moisture, stress lines and
forecasts stay with the agent, on the pot cards and in the log.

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
from bdi import BDIZoneAgent, Intention
from crop_table import look_up
from engine import Config
from messaging import MessageBus
from pots import MAX_DOSE_ML, MIN_SPAN_ADC, SOAK_SECONDS, WET_MARGIN, safety_problem
from negotiation import KIND as NEGOTIATION, opening_offer
from reservations import HORIZON, MAX_RETRIES, ReservationBook, rank
from units import volume_text

ZONES = ('North', 'East', 'West', 'South')
ROUND_SECONDS = 300      # one decision round; matches the pumps' 5-minute pause
GAP_RESET = 3            # missed rounds after which old readings no longer make a trend
RESUME_AFTER = 2         # valid rounds a pot needs after a lost reading before it may ask for water
REFILL_BAND = 15         # ASSUMPTION: refill to this many points above the stress line when water is plentiful
POT_SENSOR_NOISE = 2.0   # ASSUMPTION: moisture points of probe noise, until measured from the log
MODES = ('advise', 'control')
REPLY_TIMEOUT = 5        # seconds the Manager waits for answers before going on without the silent agents
MAX_WAIT_ROUNDS = 3      # ASSUMPTION: a pot below its stress line this many rounds without water is treated as urgent

# Noticing water the pump didn't give, for example poured in by hand.
JUMP_POINTS = 10         # ASSUMPTION: a rise this large is not probe noise (about 2 points)
JUMP_CHECKS = 3          # further readings that must agree before the agent believes the rise
JUMP_CHECKS_MAX = 10     # after this many it believes the rise even if the reading is still climbing
DOSE_SPREAD = 3          # ASSUMPTION: near the probe, a dose can read up to 3 times its calibrated rise
SETTLE_SECONDS = 3       # look again this long after the last calibration change
HOLD_LIMIT = 30          # seconds the Manager waits for a pot that is checking a sudden rise

# The tank.
MAX_TANK_ML = 10_000
CRITICAL_SHARE = .2      # ASSUMPTION: last share of the tank kept for critical pots; 0 turns this off

EPSILON = 1e-6
CONDITIONS = dict(critical='I’m critically dry.', dry='I’m dry.', drying='I’ll be dry within the hour.', fine='I’m fine.')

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


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _names(items):
    items = list(items)
    return items[0] if len(items) == 1 else ', '.join(items[:-1]) + ' and ' + items[-1]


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
        self.wait_counted_at = None
        self.delivered = self.last_delivered = 0.0
        self.config = self.draft = self.assessment = self.decision = None
        # Watching for water the pump didn't give.
        self.baseline = None       # the level at its latest look
        self.calibration = None    # the calibration that level was measured with
        self.recent_dose = 0.0     # pumped mL that may still be raising the reading
        self.check = None          # a sudden rise being checked: how many readings agree, and the last one
        self.jump = None           # the latest confirmed rise: (before, after)
        self.sensed_at = None

    # ---------- its own clock ----------
    def sense(self, pot, page_now, now):
        """The latest probe value and calibration, handed over by the page. Judged at the next look."""
        self.pot, self.page_now, self.now = pot if isinstance(pot, dict) else {}, page_now, now

    def water_delivered(self, ml):
        self.delivered += ml
        self.recent_dose += ml

    def look_due(self):
        if self.check:             # find out first whether the sudden rise is real
            return False
        return self.next_look_at is None or self.now >= self.next_look_at or self.sees_first_reading(self.pot)

    def tick(self, bus):
        self.watch(bus)
        if not self.asked and self.look_due():
            self.asked = True
            bus.send(self.cycle + 1, self.name, MANAGER, 'look', dict(zone=self.name), 'My next look is due. Please open a round.')

    # ---------- noticing water the pump didn't give ----------
    @classmethod
    def wetness(cls, pot):
        """The level used to spot a rise. Unlike convert, it can pass 100%: soil flooded by hand reads
        wetter than the drained reference, which convert rejects."""
        level, _ = cls.convert(pot)
        raw, dry, wet = (pot.get(k) for k in ('raw', 'dry', 'wet'))
        if type(raw) is int and 0 < raw < 1023 and cls.convert(dict(pot, raw=wet))[0] is not None:
            beyond = 100 * (raw - dry) / (wet - dry)
            if beyond > 100:
                return beyond
        return level

    def soaking(self):
        last = self.pot.get('last_water_s')
        return max(0, SOAK_SECONDS - (self.page_now - last)) if _number(last, 0, self.page_now) else 0

    def unexplained(self, level, since):
        """Is the soil wetter than `since` by more than probe noise and the pump's doses can explain?"""
        dose = self.recent_dose or (MAX_DOSE_ML if self.soaking() else 0.0)   # an interrupted pulse has no known volume
        return level - since > JUMP_POINTS + DOSE_SPREAD * dose / (self.pot['capacity_ml'] / 100)

    def watch(self, bus):
        """Between looks: react to a sudden rise once a few more readings confirm it."""
        fresh = self.sensed_at is None or self.page_now > self.sensed_at    # a resent reading proves nothing new
        if self.sensed_at is not None and self.page_now - self.sensed_at > GAP_RESET * ROUND_SECONDS:
            self.baseline = self.check = None      # away too long to say what happened meanwhile
        self.sensed_at = self.page_now
        if self.baseline is None or self.knowledge is None:
            return
        level, calibration = self.wetness(self.pot), self.calibration_of(self.pot)
        if level is not None and self.calibration not in (None, calibration):
            # The scale changed, not the soil, so the old percentages mean nothing now.
            self.start_over()
            self.baseline = self.check = None
            self.next_look_at = self.now + SETTLE_SECONDS
            self.tell(bus, 'hold', 'My calibration changed. Hold my water until I look again.')
        elif level is None or not self.unexplained(level, self.baseline):
            if self.check:
                self.check = None
                self.tell(bus, 'resume', 'It was a passing reading. My request stands.')
        elif not self.check:
            self.check = dict(agree=0, level=level)
            self.tell(bus, 'hold', 'My reading jumped. Hold my water while I check it.')
        elif fresh:
            steady = abs(level - self.check['level']) <= 2 * POT_SENSOR_NOISE
            self.check = dict(agree=self.check['agree'] + 1, level=level)
            if self.check['agree'] >= (JUMP_CHECKS if steady else JUMP_CHECKS_MAX):
                self.jump = self.baseline, level
                self.check, self.baseline = None, level
                self.start_over()
                self.tell(bus, 'withdraw', 'I got wetter without the pump. ' + (
                    'I no longer need my water.' if level >= self.trigger else 'I give back my water and will look again.'))

    @staticmethod
    def calibration_of(pot):
        return tuple(pot.get(k) for k in ('dry', 'wet', 'capacity_ml'))

    def tell(self, bus, kind, text):
        """A message between rounds. It is shown with the round that comes next."""
        bus.send(self.cycle + 1, self.name, MANAGER, kind, dict(zone=self.name), text)

    def start_over(self):
        """The old readings no longer describe this soil: drop them, the goal and any open request."""
        for store in (self.memory, self.predictions, self.pending, self.intentions, self.forecaster.times):
            store.clear()
        self.outcome_monitor.reset_window(self.cell)
        self.draft = None

    # ---------- reacting to messages ----------
    def react(self, bus):
        """Handle the next message. Returns False when there was nothing to do."""
        inbox = bus.inboxes[self.name]
        if not inbox:
            return False
        message, newest = inbox[0], max(m['cycle'] for m in inbox)
        kind, cycle = message['kind'], message['cycle']
        if cycle == newest and kind == 'tank-status':
            self.look(bus, cycle, message['body'].get('deliverable', message['body']['tank']))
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
        self.count_waiting()
        self.cycle, self.looked_at, self.next_look_at, self.asked = cycle, self.now, self.now + ROUND_SECONDS, False
        self.draft = self.assessment = self.decision = self.check = None
        self.introduce(bus, cycle)
        usable = self.perceive(self.pot, self.page_now)
        self.pot_rounds += self.seen_valid
        self.last_level, self.last_delivered, self.delivered = self.level, self.delivered, 0.0
        if not usable:
            self.read_inbox(bus, None)
            self.baseline = None
            why = self.crop_belief() if self.knowledge is None else f'I can’t use my reading: {self.problem}.'
            bus.send(cycle, self.name, MANAGER, 'zone-pass', dict(zone=self.name), f'{why} I ask for no water this round.')
            return
        history = self.memory.get(self.cell)
        if history and self.unexplained(self.level, history[-1][0]):
            self.start_over()          # never average a wet reading with the dry ones before it
        self.baseline, self.calibration = self.level, self.calibration_of(self.pot)
        if not self.soaking():
            self.recent_dose = 0.0
        self.remember_time(self.now)
        self.config = pot_config(self, self.capacity_ml, budget)
        self.pending[self.cell] = self.last_delivered / self.config.litres_per_point
        self.draft = self.report_evidence(bus, cycle, [dict(id=self.cell, zone=self.name)], {self.cell: self.level}, self.config)
        self.assessment = self.draft[2][0]

    def count_waiting(self):
        """Rounds below its stress line without water. A round that starts early doesn't add one."""
        if self.last_level is None or self.trigger is None:
            self.wait_counted_at = self.now
        elif self.last_level >= self.trigger or self.delivered > 0:
            self.waits, self.wait_counted_at = 0, self.now
        elif self.wait_counted_at is None or self.now - self.wait_counted_at >= ROUND_SECONDS:
            self.waits, self.wait_counted_at = self.waits + 1, self.now

    def forget(self):
        """Too long without readings: old ones no longer make a trend."""
        self.start_over()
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
            return None, ('my soil reads wetter than my drained reference' if level > 100 else
                          'my reading is outside its calibration')
        return level, ''

    def perceive(self, pot, now):
        """Read the probe and update beliefs: the level, or why the reading can't be trusted."""
        pot = pot if isinstance(pot, dict) else {}
        self.raw, self.capacity_ml = pot.get('raw'), pot.get('capacity_ml')
        self.level, self.problem = self.convert(pot)
        self.pot, self.page_now = pot, now
        self.soak_left = self.soaking()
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
        # The estimate averages several readings, so it can lag behind. Never ask for more than the
        # latest reading leaves room for.
        room = max(0.0, config.target - reading) * config.litres_per_point
        if assessment['amount'] > room:
            assessment['amount'] = room
            if room <= EPSILON:
                why = f'My latest reading, {reading:.1f}%, already reaches my refill target. No water needed.'
                self.intentions[cell] = Intention('Monitor plot', cycle)
                assessment.update(option='wait', amount=0.0, rationale=why)
                assessment['bdi']['intention'].update(goal='Monitor plot', since=cycle, target=None,
                                                      transition='revised', reason=why)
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
        """Tell the Manager once what this pot grows. The numbers behind it stay on the pot's card."""
        if not self.introduced:
            self.introduced = True
            bus.send(cycle, self.name, MANAGER, 'crop-profile', dict(zone=self.name, crop=self.crop_name),
                     f'I look after the {self.crop_name.lower()} pot.')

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
        a = assessments[0]
        state, need = self.condition(a, config), max(0.0, config.trigger - a['level']) * config.litres_per_point
        bus.send(cycle, self.name, MANAGER, 'zone-evidence',
                 dict(zone=self.name, condition=state, want_ml=a['amount'], need_ml=need),
                 CONDITIONS[state] + (f' I need about {volume_text(need, self.unit)}.' if need > .05 else ''))
        return mine, previous, assessments

    @staticmethod
    def condition(a, config):
        if a['priority'] == 'critical':
            return 'critical'
        if a['level'] < config.trigger:
            return 'dry'
        return 'drying' if a['forecast'] < config.trigger else 'fine'

    def publish_recommendations(self, bus, cycle, mine, assessments, config):
        """One short answer: what it would like, what it needs at least and how soon, or no request."""
        a = assessments[0]
        state, waited = self.condition(a, config), a.get('wait_rounds', 0)
        if a['option'] == 'wait':
            peers = a['bdi'].get('shared_evidence', {}).get('zones')
            why = (f'I’ll wait so {_names(peers)} can go first.' if peers else
                   'My reading only just came back, so I’ll watch it before I ask.' if self.lost else
                   'I need no water this round.')
            bus.send(cycle, self.name, MANAGER, 'zone-status', dict(zone=self.name, condition=state), f'{CONDITIONS[state]} {why}')
        else:
            due, least = a['deadline_cycles'], a['minimum_dose']
            when = ('no hurry' if due is None else 'now' if due == 0 else
                    f'within {max(1, round(due * ROUND_SECONDS / 60))} minutes')
            bus.send(cycle, self.name, MANAGER, 'recommendation',
                     dict(cell=a['cell'], zone=self.name, condition=state, want_ml=a['amount'], need_ml=least,
                          due_rounds=due, wait_rounds=waited),
                     f"{CONDITIONS[state]} I’d like {volume_text(a['amount'], self.unit)}" +
                     (f' and need at least {volume_text(least, self.unit)}, {when}.' if least > .05 else
                      f' to finish my refill, {when}.') +
                     (f" I’ve waited {waited} round{'' if waited == 1 else 's'}." if waited else ''))
        status = a.get('outcome', {}).get('status')
        if status in ('suspect', 'investigate', 'recovered'):
            bus.send(cycle, self.name, MANAGER, 'irrigation-outcome', dict(zone=self.name, status=status),
                     'My soil responds to water normally again.' if status == 'recovered' else
                     'My last doses raised my moisture less than they should. Please check my pump, tube and probe.')

    def publish_intentions(self, bus, cycle, assessments):
        """Its goals are its own business: they are shown on the card and saved in the log."""


class PotManager(ManagerAgent):
    """The Manager on the pots: runs each round from the messages it receives and decides the water."""

    def __init__(self):
        super().__init__(POT_AGENT_CONFIG)
        self.unit = 'mL'
        self.track_waits = False         # each zone agent reports its own waiting
        self.book = ReservationBook(MAX_DOSE_ML)
        self.members = set()             # zones with an agent that takes part
        self.crops = {}                  # zone -> crop, from each agent's introduction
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
        self.honoured, self.competing = {}, []
        self.tank_start = self.tank_left = None   # mL, once the page says how much is in the tank
        self.held = {}                   # zone -> since when: nothing is released while it checks its reading
        self.withdrawn = []              # pots that gave their water back since the last round
        self.reaction = None             # who has that water now, for the page

    # ---------- the tank ----------
    def set_tank(self, ml, used=0.0):
        self.tank_start, self.tank_left = ml, max(0.0, ml - used)
        self.fit_tank()
        self.wanted = self.wanted or bool(self.members)     # new terms for everyone

    @property
    def reserve_ml(self):
        """The last water in the tank, kept for critical pots."""
        return CRITICAL_SHARE * self.tank_start

    def fit_tank(self):
        """Keep every promise within what is left; other needs stop at the critical reserve."""
        if self.tank_left is not None:
            self.book.fit(self.round, self.tank_left, max(0.0, self.tank_left - self.reserve_ml))

    def unpromised(self, critical):
        """mL that can still be promised to a pot in a later round."""
        if self.tank_left is None:
            return float('inf')
        left = self.tank_left - self.book.promised()
        if not critical:
            left = min(left, self.tank_left - self.reserve_ml - self.book.promised(critical=False))
        return max(0.0, left)

    def tank_price(self):
        return 1 + self.ac.scarcity_price * (1 - self.tank_left / self.tank_start)

    def tank_view(self):
        if self.tank_left is None:
            return None
        return dict(start_ml=_ml(self.tank_start), left_ml=_ml(self.tank_left), promised_ml=_ml(self.book.promised()),
                    reserve_ml=_ml(self.reserve_ml), price=self.tank_price())

    def announce_round(self, bus):
        """Announce the water and its price. With a known tank, the price rises as it empties."""
        if self.tank_left is None:
            self.announce(bus, self.round, self.round_budget)
            return
        price = self.tank_price()
        why = ('The tank is empty.' if self.tank_left <= EPSILON else 'What is left is for critical pots only.'
               if self.tank_left <= self.reserve_ml else 'Water gets dearer as the tank empties.')
        bus.send(self.round, MANAGER, 'all', 'tank-status',
                 dict(tank=self.tank_left, start=self.tank_start, deliverable=self.round_budget, price=price),
                 f'Tank about {volume_text(self.tank_left, self.unit)} of {volume_text(self.tank_start, self.unit)}, '
                 f'up to {volume_text(self.round_budget, self.unit)} this round. Water price ×{price:.2f}. {why}')

    # ---------- what the page reports ----------
    def sense(self, budget, limit):
        """Water left in this round's budget, and the full budget of a round."""
        self.budget, self.limit = budget, limit

    def water_delivered(self, pot, ml):
        self.delivered[pot] += ml
        self.book.deliver(pot, self.round, ml)
        self.water_left_tank(ml)

    def water_left_tank(self, ml):
        if self.tank_left is not None:
            self.tank_left = max(0.0, self.tank_left - ml)
            self.fit_tank()

    # ---------- reacting to messages ----------
    def react(self, bus, now):
        """Take in new messages and move the round on if it can. Returns False if nothing changed."""
        keep, gone = [], set()
        for m in bus.receive(MANAGER):
            if m['kind'] == 'look':
                self.held.pop(m['sender'], None)
                self.members.add(m['sender'])
                self.wanted = True
            elif m['kind'] == 'retire':
                self.members.discard(m['sender'])
                self.expected.discard(m['sender'])
                self.book.release(ZONES.index(m['sender']), self.round, 'the pot’s crop changed')
                self.held.pop(m['sender'], None)
                self.wanted = True       # its water can go to the others
            elif m['kind'] == 'crop-profile':
                self.crops[m['sender']] = m['body']['crop']
            elif m['kind'] == 'hold':
                self.held[m['sender']] = now
            elif m['kind'] == 'resume':
                self.held.pop(m['sender'], None)
            elif m['kind'] == 'withdraw':
                gone.add(m['sender'])
                self.withdraw(ZONES.index(m['sender']))
            elif m['cycle'] != self.round or self.phase == 'idle':
                pass                     # left over from an older round, or too late to count
            elif m['kind'] == 'zone-pass':
                self.passed.add(m['sender'])
            else:
                keep.append(m)
        bus.inboxes[MANAGER] = keep = [m for m in keep if m['sender'] not in gone]
        if self.phase == 'idle':
            # A pot checking a sudden rise will know in a few seconds, so wait for its answer.
            if not self.wanted or any(now - since < HOLD_LIMIT for since in self.held.values()):
                return False
            self.open_round(bus, now)
            return True
        answers = dict(evidence=('zone-evidence',), proposals=('recommendation', 'zone-status'), offers=(NEGOTIATION,))[self.phase]
        heard = {m['sender'] for m in keep if m['kind'] in answers}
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

    def withdraw(self, i):
        """A pot got wet without the pump: cancel its reservations and share the water again."""
        zone, freed = ZONES[i], self.book.promised(pot=i)
        self.held.pop(zone, None)
        self.withdrawn.append(dict(pot=i, freed=freed, had=[self.released(j) for j in range(4)]))
        self.wanted = self.wanted or freed > EPSILON or i in self.requests
        self.book.release(i, self.round, 'it got wetter without the pump')
        # A round that is still open goes on without it.
        self.expected.discard(zone)
        self.requests.pop(i, None)
        self.competing = [r for r in self.competing if r['zone'] != zone]
        if self.phase == 'idle' and not self.wanted:
            self.close()                 # it wasn't waiting for water, so there is nothing to share again

    def close(self):
        """The round is over. If pots gave water back, note who has it now."""
        self.phase = 'idle'
        if not self.withdrawn:
            return
        had, gone = self.withdrawn[0]['had'], {w['pot']: w['freed'] for w in self.withdrawn}
        others = [i for i in range(4) if i not in gone]
        self.reaction = dict(
            round=self.round, freed=gone,
            gets={i: self.released(i) - had[i] for i in others if self.released(i) - had[i] > .01},
            booked={i: min(r['slot'] for r in self.book.active(pot=i)) for i in others if self.book.active(pot=i)},
            others_ask=any(i in self.requests for i in others),
            again=any(self.book.active(pot=i) for i in gone))
        self.withdrawn = []

    def open_round(self, bus, now):
        early = self.opened_at is not None and now - self.opened_at < ROUND_SECONDS
        self.round += 1
        if early:
            self.book.start_early(self.round - 1)
        self.held.clear()                # every pot answers for itself in the new round
        self.wanted, self.opened_at = False, now
        self.passed, self.requests, self.decisions, self.silent = set(), {}, {}, []
        self.outlook = self.negotiation = None
        self.delivered = [0.0] * 4
        self.round_budget = self.budget if self.tank_left is None else min(self.budget, self.tank_left)
        # Slots: this round has what is left of the budget; later rounds get the full per-round budget.
        self.book.close_before(self.round)
        for later in range(self.round + 1, self.round + HORIZON + MAX_RETRIES + 2):
            self.book.capacity.setdefault(later, self.limit)
        self.book.set_capacity(self.round, self.round_budget)
        self.book.trim(self.round, self.round)
        self.announce_round(bus)
        self.wait_for('evidence', self.members, now)

    def share(self, bus, now, zones):
        for zone in ZONES:
            if zone not in zones:
                self.book.release(ZONES.index(zone), self.round, 'no valid reading')
        if not zones:
            self.finished = self.round
            self.close()
            return
        self.outlook = self.collect_outlook(bus, self.round_budget, 0.0, 0.0, deliverable=self.round_budget)
        # An early round may have little budget left, but later rounds get the full budget again,
        # so the pressure on the pump is judged against that.
        deficit, soon = sum(r['deficit'] for r in self.outlook['reports']), self.limit * self.ac.delivery_horizon_cycles
        self.delivery_scarcity = min(1.0, deficit / soon) if soon > EPSILON else float(deficit > 0)
        self.share_outlook(bus, self.round, self.outlook)
        self.wait_for('proposals', zones, now)

    def collect_outlook(self, bus, *args, **kwargs):
        """Put the agents' short reports into the form the shared outlook uses."""
        def read(short):
            urgent = short['want_ml'] if short['condition'] == 'critical' else 0.0
            return dict(zone=short['zone'], stressed=short['condition'] in ('critical', 'dry'), deficit=short['need_ml'],
                        urgent_demand=urgent, urgent_deliverable=min(urgent, MAX_DOSE_ML), drying_plots=[],
                        urgent_plots=[short['zone'] + ' pot'] if urgent else [])
        bus.inboxes[MANAGER] = [dict(m, body=read(m['body'])) if m['kind'] == 'zone-evidence' else m
                                for m in bus.inboxes[MANAGER]]
        return super().collect_outlook(bus, *args, **kwargs)

    def read_request(self, short):
        long_wait = short['wait_rounds'] >= MAX_WAIT_ROUNDS      # a long wait counts as urgent
        return dict(cell=short['cell'], zone=short['zone'], crop=self.crops.get(short['zone']), condition=short['condition'],
                    priority='critical' if short['condition'] == 'critical' else 'normal',
                    amount=short['want_ml'], minimum_dose=short['need_ml'], wait_rounds=short['wait_rounds'],
                    deadline_cycles=0 if long_wait else short['due_rounds'], max_wait=long_wait)

    def make_offers(self, bus, now):
        """Honour water already reserved for this slot, then offer the rest to the other requests."""
        asked = [self.read_request(m['body']) for m in bus.receive(MANAGER) if m['kind'] == 'recommendation']
        self.requests = {ZONES.index(r['zone']): r for r in asked}
        for i in range(4):
            if i not in self.requests and self.book.active(pot=i):
                self.book.release(i, self.round, 'the latest reading no longer needs water')
        for i, r in self.requests.items():
            self.book.shrink(i, self.round, r['amount'])
            for held in self.book.active(pot=i) if self.tank_left is not None else ():
                held['priority'] = r['priority']     # it may have become critical since it booked, or stopped being so
        self.fit_tank()
        self.honoured = {i: sum(r['amount'] - r['delivered'] for r in self.book.active(self.round, i)) for i in range(4)}
        # Pots with a reservation for this slot are already served, so they don't compete again.
        self.competing = [r for r in asked if self.honoured[ZONES.index(r['zone'])] <= 0]
        self.remaining = max(0.0, self.round_budget - sum(self.honoured.values()))
        self.limits = PotConfig(round_budget_ml=self.remaining, tick_minutes=ROUND_SECONDS // 60)
        if self.competing:
            self.conversation = self.send_offers(bus, self.round, self.competing, self.remaining, self.limits)
            self.wait_for('offers', {r['zone'] for r in self.competing}, now)
        else:
            self.settle(bus)

    def settle(self, bus):
        """Decide every request, reserve the water and close the round."""
        review = self.conclude(bus, self.round, self.remaining, self.competing, [], self.negotiation, config=self.limits)
        self.decisions = {ZONES.index(d['zone']): d for d in review['decisions']}
        self.reserve()
        self.finished = self.round
        self.close()

    # ---------- who gets the water ----------
    @staticmethod
    def rank_need(r):
        """Lower goes first: critical condition, sooner need, a long wait, more doses needed, longer wait, pot."""
        due = r['deadline_cycles']
        return (r['priority'] != 'critical', float('inf') if due is None else ceil(due), not r['max_wait'],
                -ceil(r['minimum_dose'] / MAX_DOSE_ML - EPSILON), -r['wait_rounds'], ZONES.index(r['zone']))

    def for_normal(self):
        """mL that pots which aren't critical may still get this round, keeping the critical reserve."""
        if self.tank_left is None:
            return float('inf')
        taken = sum(ml for i, ml in self.honoured.items() if self.requests.get(i, {}).get('priority') != 'critical')
        return max(0.0, self.tank_left - self.reserve_ml - taken)

    def allocate(self, requests, water, config=None):
        """Rank by condition, urgency, amount and waiting time, within what the tank has left."""
        given, spare = self.share_out(requests, water), self.for_normal()
        normal = [r for r in requests if r['priority'] != 'critical']
        if sum(given[r['cell']] for r in normal) > spare + EPSILON:
            given.update(self.share_out(normal, min(water, spare)))
            critical = [r for r in requests if r['priority'] == 'critical']
            given.update(self.share_out(critical, water - sum(given[r['cell']] for r in normal)))
        return given

    def share_out(self, requests, water):
        """First what pots need at least, then what they would like. Critical pots share in proportion
        to their need, so one can't take it all."""
        given = {r['cell']: 0.0 for r in requests}
        cap = {r['cell']: min(MAX_DOSE_ML, r['amount'], r.get('current_cap', MAX_DOSE_ML)) for r in requests}
        least = {r['cell']: min(cap[r['cell']], r['minimum_dose']) for r in requests}
        severe = [r for r in requests if r['priority'] == 'critical' and least[r['cell']] > EPSILON]
        while severe and water > EPSILON:
            total, pool = sum(r['minimum_dose'] for r in severe), water
            for r in severe:
                dose = min(least[r['cell']] - given[r['cell']], pool * r['minimum_dose'] / total)
                given[r['cell']] += dose
                water -= dose
            severe = [r for r in severe if given[r['cell']] < least[r['cell']] - EPSILON]
        for wanted in (least, cap):
            for r in sorted(requests, key=self.rank_need):
                dose = min(max(0.0, water), max(0.0, wanted[r['cell']] - given[r['cell']]))
                given[r['cell']] += dose
                water -= dose
        return given

    def opening_offers(self, requests, tank, config):
        """Never offer other needs the water kept for critical pots."""
        offers, spare = opening_offer(requests, tank, config), self.for_normal()
        normal = [r['cell'] for r in requests if r['priority'] != 'critical']
        total = sum(offers[cell] for cell in normal)
        if total > spare:
            offers.update({cell: offers[cell] * spare / total for cell in normal})
        return offers

    def explain(self, d, tank, config):
        due, unit, most = d['deadline_cycles'], self.unit, min(d['amount'], MAX_DOSE_ML)
        state = ('Critically dry' if d['condition'] == 'critical' else 'Dry now' if d['condition'] == 'dry' else
                 'Topping up' if due is None else
                 f'Dry in about {max(1, round(due * ROUND_SECONDS / 60))} min' if due else 'At its stress line')
        why = ('Request covered.' if d['allocated'] >= d['amount'] - EPSILON else
               'That is the most a pot can get in one round.' if d['allocated'] >= MAX_DOSE_ML - EPSILON else
               'The tank is empty.' if (tank if self.tank_left is None else self.tank_left) <= EPSILON else
               f'The last {volume_text(self.reserve_ml, unit)} in the tank is kept for critical pots.'
               if d['priority'] != 'critical' and self.for_normal() + EPSILON < most else
               'This round’s water is already used.' if tank <= EPSILON else 'Other pots’ needs came first.')
        return (f"{state}. Asked for {volume_text(d['amount'], unit)}, needs at least {volume_text(d['minimum_dose'], unit)}, "
                f"gets {volume_text(d['allocated'], unit)}. {why}")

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
        self.fit_tank()                  # this round's water comes first; later promises get what remains
        for request in sorted(wanting, key=rank):
            asked = request['amount']
            request['amount'] = min(asked, self.unpromised(request['priority'] == 'critical'))
            if request['amount'] > .01:
                self.book.book(request, cycle)
            else:
                self.book.unmet.append(dict(pot=request['pot'], amount=asked, slot=cycle, priority=request['priority']))
                self.book.note(cycle, 'unmet', request['pot'], 'No later dose: the tank has no water left to promise it. '
                               'It asks again next round.', amount=asked)
        self.book.check()

    # ---------- which pot is pumped ----------
    def released(self, pot):
        """mL this round's reservations still allow for a pot. Nothing while a round is being decided."""
        if self.phase != 'idle' or ZONES[pot] in self.held:
            return 0.0
        slot = sum(r['amount'] for r in self.book.items if r['pot'] == pot and r['slot'] == self.round
                   and r['state'] in ('reserved', 'delivered'))
        water = max(0.0, _ml(slot) - self.delivered[pot])
        return water if self.tank_left is None else min(water, _ml(self.tank_left))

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
        self.story = None                # the latest reaction to water the pump didn't give
        self.manager = PotManager()
        self.bus = MessageBus(keep=200, fold_cycles=-1)   # never fold repeats: the page shows each round in order
        for name in (MANAGER, *ZONES):
            self.bus.register(name)

    @property
    def book(self):
        return self.manager.book

    # ---------- events from the page ----------
    def pulse_result(self, pot, estimated_ml, event_id=None, *, planned_ml=None):
        """A finished pulse. An interrupted one reports None: the pot counts no known water, but its whole
        planned dose is taken off the tank, so the Manager never promises water that may be gone."""
        interrupted = estimated_ml is None
        ml = planned_ml if interrupted else estimated_ml
        if type(pot) is not int or not 0 <= pot <= 3:
            return
        if type(ml) not in (int, float) or not 0 < ml <= MAX_DOSE_ML:
            return
        with self.lock:
            if event_id is not None:
                if event_id in self.seen_events:
                    return
                self.seen_events.append(event_id)
            if interrupted:
                self.manager.water_left_tank(ml)
                return
            if self.agents[pot]:
                self.agents[pot].water_delivered(estimated_ml)
            self.manager.water_delivered(pot, estimated_ml)

    def set_tank(self, ml):
        """How much water is in the tank now, as typed on the page. That amount counts as full."""
        if not _number(ml, 1, MAX_TANK_ML):
            raise ValueError(f'Tank must be 1 to {MAX_TANK_ML} mL')
        with self.lock:
            self.manager.set_tank(float(ml))
            return self.manager.tank_view()

    def restore_tank(self, ml, used, event_ids=()):
        """After a restart: the last amount typed, less the pulses logged since."""
        with self.lock:
            self.manager.set_tank(float(ml), used)
            self.seen_events.extend(event_ids)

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
            self.tell_story(now)
            if self.view is None or self.manager.finished != self.round:
                self.round = self.manager.finished
                self.show(now)
            looks = [a.next_look_at for a in self.agents if a and a.next_look_at is not None]
            wait = min(looks) - now if looks else ROUND_SECONDS
            view = dict(self.view, mode=self.mode, seconds_to_next_round=max(0, round(wait)),
                        tank=self.manager.tank_view(), story=self.story)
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

    def tell_story(self, now):
        """Put a reaction into words: which pot got wetter, and where its water went."""
        r, self.manager.reaction = self.manager.reaction, None
        if not r:
            return
        def level(x):
            return 'over 100%' if x > 100 + WET_MARGIN else f'{min(100, x):.0f}%'
        parts = []
        for i, ml in r['freed'].items():
            if self.agents[i] is None or self.agents[i].jump is None:
                return                   # its tag was cleared in the meantime
            before, after = self.agents[i].jump
            parts.append(f'{ZONES[i]} got wetter: {level(before)} → {level(after)}. ' +
                         (f'It gave up its {volume_text(ml, "mL")}' if ml > .01 else 'It had no water reserved'))
        freed, gets, booked = sum(r['freed'].values()), r['gets'], r['booked']
        if freed <= .01:
            end = '.'
        elif len(gets) == 1:
            (i, ml), = gets.items()
            end = f', and {ZONES[i]} gets ' + ('it.' if abs(ml - freed) < .05 else f'{volume_text(ml, "mL")} now.')
        elif gets:
            end = ', and ' + _names(f'{ZONES[i]} gets {volume_text(ml, "mL")}' for i, ml in gets.items()) + ' now.'
        elif booked:
            end = ', and ' + _names(f'{ZONES[i]} is next, in round {slot}' for i, slot in booked.items()) + '.'
        elif r['others_ask']:
            end = '. It stays in the tank for now.'
        elif r['again']:
            end = ', then asked again because it is still dry.'
        else:
            end = '. No other pot needs it now, so it stays in the tank.'
        self.story = dict(text='. '.join(parts) + end, round=r['round'], at=now)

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
                         budget_ml=manager.round_budget, pots=pots, tank=manager.tank_view(), story=self.story,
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
            state = 'checking its reading' if ZONES[i] in self.manager.held else shown['state']
            row.update(requested_ml=shown['requested_ml'], allocated_ml=doses[i],
                       forecast=shown['forecast'] if safe else row['forecast'],   # the cards show the agents' forecast
                       status='Agents: ' + (state if safe else 'wait for a safe reading'))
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
                    agent.baseline = item['level']       # a pot watered during the restart is noticed too
            self.round = self.manager.round = self.manager.finished = recent[-1]['round']
        return len(recent)
