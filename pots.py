"""Outside safety guard for four real pots, ordered North, East, West, South, plus a testing rule.

The zone agents (pot_agents.py) read their own probes and decide the watering. safety_problem() is
an independent guard around them: it can block a dose (invalid or out-of-range reading, missing or
too narrow calibration, the 5-minute soak after a dose) and never gives one. assess_pots() is a
simple threshold rule (water when a pot is below or about to cross its stress line). It decides
only in the testing mode; otherwise the page uses it just to show readings.

The caller supplies a fresh ADC reading per pot at 'now' (Unix seconds).
Percentages describe the locally measured water span. They only approximate
available water if the dry reference is not the plant's wilting point.
The simulator's weather, plot areas and assumed deliveries never enter here.
"""
from math import floor

from agents import ManagerAgent
from crop_table import look_up


MAX_DOSE_ML = 10
SOAK_SECONDS = 300
SOAK_MESSAGE = 'Wait 5 minutes after watering'
MIN_SPAN_ADC = 50
MAX_HISTORY = 512
HOUR = 3600
WET_MARGIN = 10   # percentage points of the calibrated span accepted past the wet reference


def _number(value, low, high):
    # Bounds reject NaN, infinities and oversized integers. Booleans are not ADC values.
    return type(value) in (int, float) and low <= value <= high


def _adc(value):
    return type(value) is int and 0 <= value <= 1023


def _level(raw, dry, wet):
    if not _adc(raw) or raw in (0, 1023):
        raise ValueError('Check probe and calibration range')
    level = 100 * (raw - dry) / (wet - dry) + 0.0   # + 0.0 turns -0.0 into 0.0
    # Soil just after watering can read a little wetter than the drained reference.
    # Treat a small overshoot as fully wet. The dry side stays strict.
    if 100 < level <= 100 + WET_MARGIN:
        return 100.0
    if not 0 <= level <= 100:
        raise ValueError('Check probe and calibration range')
    return level


def _drying_rate(history, now, current, dry, wet, last_water):
    """Estimate points lost per hour from the latest continuous, unwatered segment."""
    if not isinstance(history, list) or len(history) > MAX_HISTORY:
        raise ValueError('Check reading history')
    cutoff = now - 4 * HOUR
    if last_water is not None:
        cutoff = max(cutoff, last_water + SOAK_SECONDS)
    samples = []
    previous = -1
    for pair in history:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError('Check reading history')
        stamp, raw = pair
        if not _number(stamp, 0, now) or stamp <= previous or not _adc(raw):
            raise ValueError('Check history timestamps and readings')
        previous = stamp
        if cutoff <= stamp < now:
            samples.append((stamp, _level(raw, dry, wet)))
    # The live reading is authoritative if the sender already included this timestamp.
    samples.append((now, current))
    start = 0
    for i in range(1, len(samples)):
        seconds = samples[i][0] - samples[i - 1][0]
        rise = samples[i][1] - samples[i - 1][1]
        if seconds > HOUR or rise > 2:
            start = i  # A gap or apparent wetting event breaks the drying trend.
    samples = samples[start:]
    if len(samples) < 3 or now - samples[0][0] < 900 or samples[0][1] - current < 2:
        return None

    # Least squares in elapsed hours handles uneven sample intervals.
    hours = [(stamp - now) / HOUR for stamp, _ in samples]
    mean = sum(hours) / len(hours)
    variance = sum((t - mean) ** 2 for t in hours)
    slope = sum((t - mean) * (level - current)
                for t, (_, level) in zip(hours, samples)) / variance
    return -slope if slope < 0 else None


def _ml(value):
    """Round down to hundredths of a mL so shared allocations stay within budget."""
    return floor(value * 100 + 1e-9) / 100


def _calibrated(pot):
    """Moisture level and water span from a pot's raw reading, or ValueError."""
    dry, wet, capacity = pot.get('dry'), pot.get('wet'), pot.get('capacity_ml')
    if not _adc(dry) or not _adc(wet) or abs(wet - dry) < MIN_SPAN_ADC:
        raise ValueError('Calibrate dry and wet references')
    if not _number(capacity, 1, 10000):
        raise ValueError('Check usable water capacity')
    return _level(pot.get('raw'), dry, wet), capacity


def _soaking(pot, now):
    last_water = pot.get('last_water_s')
    if last_water is None:
        return False
    if not _number(last_water, 0, now):
        raise ValueError('Check last watering time')
    return now - last_water < SOAK_SECONDS


def safety_problem(pot, now):
    """Why this pot must not be watered now, or '' if nothing blocks it. It only ever blocks."""
    if not isinstance(pot, dict):
        return 'Check pot settings'
    try:
        _calibrated(pot)
        return SOAK_MESSAGE if _soaking(pot, now) else ''
    except ValueError as error:
        return str(error)


def _proposal(index, pot, now, row):
    if not isinstance(pot, dict):
        raise ValueError('Check pot settings')
    crop = pot.get('crop')
    if crop == '':
        raise ValueError('No crop selected')
    known = look_up(crop, pot.get('crop_group'))
    if known is None:
        raise ValueError('Select a supported crop')
    trigger = known.stress_line
    row.update(crop=crop, trigger=trigger)
    level, capacity = _calibrated(pot)
    row['level'] = level
    if _soaking(pot, now):
        row['status'] = SOAK_MESSAGE
        return None

    rate = _drying_rate(pot.get('history', []), now, level, pot['dry'], pot['wet'], pot.get('last_water_s'))
    predicted = level if rate is None else max(0.0, level - rate)
    deadline = 0.0 if level <= trigger else (level - trigger) / rate if rate else None
    row.update(forecast=predicted if rate else None, hours_to_stress=deadline)
    if predicted >= trigger:
        row['status'] = 'Above stress line' if level > trigger else 'At stress line'
        return None

    # Only cover the expected shortfall. Never add more than fits now.
    points = min(100 - level, trigger - predicted)
    amount = _ml(min(MAX_DOSE_ML, points * capacity / 100))
    if not amount:
        row['status'] = 'No room for a dose'
        return None
    row.update(requested_ml=amount, status='Below stress line' if level < trigger
               else 'Early protection within 1 hour')
    # ManagerAgent uses litres. One deadline cycle here means one real hour.
    return dict(cell=index, trigger=trigger, stress=(trigger - predicted) / trigger,
                priority='critical' if predicted < trigger / 2 else 'normal',
                deadline_cycles=deadline, litres_per_point=capacity / 100000,
                amount=amount / 1000, minimum_dose=amount / 1000)


def assess_pots(data):
    """Return pot recommendations and the first funded pot to attend, if any.

    A malformed shared budget, clock or layout invalidates the whole request.
    A faulty individual pot is isolated so other pots can still be assessed.
    """
    if not isinstance(data, dict) or not isinstance(data.get('pots'), list) or len(data['pots']) != 4:
        raise ValueError('Expected four pots in North, East, West, South order')
    now, budget = data.get('now'), data.get('budget_ml')
    if not _number(now, 0, 253402300799):
        raise ValueError('Expected Unix time in seconds')
    if not _number(budget, 0, 1000):
        raise ValueError('Budget must be between 0 and 1000 mL')

    rows, requests = [], []
    for index, pot in enumerate(data['pots']):
        row = dict(crop='', level=None, trigger=None, forecast=None, hours_to_stress=None,
                   requested_ml=0.0, allocated_ml=0.0, status='')
        rows.append(row)
        try:
            request = _proposal(index, pot, now, row)
        except ValueError as error:
            row['status'] = str(error)
            continue
        if request:
            requests.append(request)

    allocations = ManagerAgent().allocate(requests, budget / 1000)
    funded = []
    for request in requests:
        index = request['cell']
        row = rows[index]
        dose = _ml(1000 * allocations[index])
        row['allocated_ml'] = dose
        if dose < row['requested_ml']:
            row['status'] += ', budget limited' if budget else ', no water left'
        if dose:
            # Among funded pots, attend critical stress first, then imminent
            # deadlines, then the most stress relief per litre.
            benefit = request['stress'] / (request['trigger'] * request['litres_per_point'])
            funded.append((request['priority'] != 'critical', request['deadline_cycles'],
                           -benefit, index))
    return dict(pots=rows, next=min(funded)[-1] if funded else None)
