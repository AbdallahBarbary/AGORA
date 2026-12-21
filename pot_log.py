"""Record what happens on the real pots, for the trials and the report.

Only requests marked source='live' are stored. Sample (practice) requests never are.
Recording must never stop watering: callers catch errors and carry on.

Tables
  readings   one row per pot when its raw value changes by READING_STEP or more, its validity
             changes, or READING_EVERY seconds have passed
  decisions  one row per pot when the advice for it changes, or whenever its reading is stored
  events     anything the page reports (pulse start and end, refused pulses, follow-up checks,
             measured volumes, germination counts, faults) and each tank amount typed in;
             each event_id is stored once
  setups     copies of the browser's saved setup (tags, crops, calibration, flow, log)
  trials     named trial periods with the schedule used and the outcome, including failures
"""
from contextlib import closing, contextmanager
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import sqlite3
import subprocess
from threading import Lock
import time

READING_EVERY = 60       # seconds between stored readings of a steady pot
READING_STEP = 3         # ADC counts that count as a change worth storing
KEEP_TRACES = 300        # recent advice kept in memory so a pulse can be tied to its advice
EVENT_KINDS = ('pulse-start', 'pulse-end', 'not-started', 'interrupted', 'follow-up', 'measured',
               'germination', 'usb-lost', 'float-low', 'float-ok', 'sensor-check', 'note', 'mode', 'tank')
SCHEDULES = ('current-rule', 'fixed', 'independent', 'cooperative', 'other')
OUTCOMES = ('completed', 'failed', 'stopped')
TABLES = ('readings', 'decisions', 'events', 'trials', 'setups', 'agent_rounds')

SCHEMA = '''
CREATE TABLE IF NOT EXISTS readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT, server_utc TEXT NOT NULL, page_time INTEGER,
    session TEXT, trace INTEGER, pot INTEGER, crop TEXT, raw INTEGER, level REAL, valid INTEGER,
    status TEXT);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, server_utc TEXT NOT NULL, page_time INTEGER,
    session TEXT, trace INTEGER, pot INTEGER, crop TEXT, level REAL, trigger_level REAL,
    forecast REAL, hours_to_stress REAL, requested_ml REAL, allocated_ml REAL, first INTEGER,
    budget_ml REAL, status TEXT, decided_by TEXT);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, server_utc TEXT NOT NULL, page_utc TEXT,
    session TEXT, event_id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, pot INTEGER, trace INTEGER,
    data_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS trials (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, schedule TEXT NOT NULL,
    started_utc TEXT NOT NULL, ended_utc TEXT, code_version TEXT, notes TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS agent_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT, server_utc TEXT NOT NULL, unix_time REAL NOT NULL,
    round INTEGER NOT NULL, mode TEXT NOT NULL, inputs_json TEXT NOT NULL, view_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS setups (
    id INTEGER PRIMARY KEY AUTOINCREMENT, saved_utc TEXT NOT NULL, note TEXT, data_json TEXT NOT NULL);
'''


def _utc(seconds=None):
    moment = datetime.now(timezone.utc) if seconds is None else datetime.fromtimestamp(seconds, timezone.utc)
    return moment.isoformat(timespec='milliseconds')


def _text(value, limit=200):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError('Expected text')
    return value.strip()[:limit]


def _pot(value):
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= 3:
        raise ValueError('Pot must be 0 to 3')
    return value


def code_version(root=Path(__file__).parent):
    try:
        out = subprocess.run(['git', 'describe', '--always', '--dirty'], cwd=root, capture_output=True,
                             text=True, timeout=5)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


class PotLog:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = Lock()
        self.last_reading = {}      # (session, pot) -> (time, raw, valid)
        self.last_decision = {}     # (session, pot) -> tuple of the advice fields
        self.saved_trace = {}       # (session, pot) -> trace of that pot's latest saved reading
        self.recent = {}            # trace -> (data, result, time), the latest KEEP_TRACES
        self.last_trace = int(time.time() * 1000)
        with self._connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript(SCHEMA)
        self.version = code_version()

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path, timeout=.25)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def next_trace(self):
        """A trace number for one piece of advice. Increasing, and unique across restarts."""
        with self.lock:
            self.last_trace = max(self.last_trace + 1, int(time.time() * 1000))
            return self.last_trace

    # ---------- advice from /api/pots ----------
    def record_advice(self, data, result, trace, *, decided_by='current-rule', force=False):
        """Store changed readings and decisions for live advice. Returns True if anything was written."""
        if data.get('source') != 'live':
            return False
        session = _text(data.get('session'), 64)
        now = time.time()
        reading_rows, decision_rows = [], []
        with self.lock:
            self.recent[trace] = (data, result, now)
            while len(self.recent) > KEEP_TRACES:
                self.recent.pop(next(iter(self.recent)))
            for index, (pot, row) in enumerate(zip(data['pots'], result['pots'])):
                raw = pot.get('raw') if isinstance(pot, dict) else None
                raw = raw if type(raw) is int else None
                valid = row['level'] is not None
                key = (session, index)
                last = self.last_reading.get(key)
                changed_reading = force or last is None or now - last[0] >= READING_EVERY or last[2] != valid or (
                    raw is not None and last[1] is not None and abs(raw - last[1]) >= READING_STEP)
                advice = (row['crop'], row['requested_ml'], row['allocated_ml'], row['status'], result['next'] == index)
                changed_decision = changed_reading or self.last_decision.get(key) != advice
                if changed_reading:
                    self.last_reading[key] = (now, raw, valid)
                    self.saved_trace[key] = trace
                    reading_rows.append((_utc(now), data.get('now'), session, trace, index, row['crop'], raw,
                                         row['level'], int(valid), row['status']))
                if changed_decision:
                    self.last_decision[key] = advice
                    decision_rows.append((_utc(now), data.get('now'), session, trace, index, row['crop'], row['level'],
                                          row['trigger'], row['forecast'], row['hours_to_stress'], row['requested_ml'],
                                          row['allocated_ml'], int(result['next'] == index), data.get('budget_ml'),
                                          row['status'], decided_by))
        if not reading_rows and not decision_rows:
            return False
        with self._connect() as db:
            db.executemany('INSERT INTO readings (server_utc, page_time, session, trace, pot, crop, raw, level, valid, status) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?)', reading_rows)
            db.executemany('INSERT INTO decisions (server_utc, page_time, session, trace, pot, crop, level, trigger_level, '
                           'forecast, hours_to_stress, requested_ml, allocated_ml, first, budget_ml, status, decided_by) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', decision_rows)
        return True

    def saved_traces(self, session):
        """For each pot, the trace of its latest saved reading (what the card's numbers match)."""
        with self.lock:
            return [self.saved_trace.get((_text(session, 64), pot)) for pot in range(4)]

    # ---------- events from the page ----------
    def record_event(self, event):
        """Store one event once. Returns 'stored' or 'duplicate'."""
        if not isinstance(event, dict):
            raise ValueError('Expected an event object')
        event_id, kind = _text(event.get('event_id'), 80), event.get('kind')
        if not event_id:
            raise ValueError('Event needs an event_id')
        if kind not in EVENT_KINDS:
            raise ValueError('Unknown event kind')
        pot, trace = _pot(event.get('pot')), event.get('trace')
        if trace is not None and type(trace) is not int:
            raise ValueError('Trace must be a whole number')
        page_time = event.get('time')
        if page_time is not None and (type(page_time) not in (int, float) or not 0 <= page_time <= 253402300799):
            raise ValueError('Event time must be Unix seconds')
        details = event.get('data', {})
        if not isinstance(details, dict):
            raise ValueError('Event data must be an object')
        if kind == 'pulse-start' and trace is not None:
            # The decision behind a pulse is always kept, even if it was not stored at the time.
            with self.lock:
                advice = self.recent.get(trace)
            if advice:
                self.record_advice(advice[0], advice[1], trace, force=True)
        with self._connect() as db:
            try:
                db.execute('INSERT INTO events (server_utc, page_utc, session, event_id, kind, pot, trace, data_json) '
                           'VALUES (?,?,?,?,?,?,?,?)',
                           (_utc(), None if page_time is None else _utc(page_time), _text(event.get('session'), 64),
                            event_id, kind, pot, trace, json.dumps(details, separators=(',', ':'))))
            except sqlite3.IntegrityError:
                return 'duplicate'
        return 'stored'

    # ---------- agent rounds ----------
    def record_round(self, view, inputs, mode, session=None):
        """One agent round: its inputs, every pot's decision and the round's messages."""
        rows = [(_utc(view['started']), None, session, None, i, p['crop'], p['level'], None, p['forecast'],
                 None, p['requested_ml'], p['allocated_ml'], 0, view['budget_ml'], p['state'],
                 'agents-' + mode) for i, p in enumerate(view['pots'])]
        with self._connect() as db:
            db.execute('INSERT INTO agent_rounds (server_utc, unix_time, round, mode, inputs_json, view_json) '
                       'VALUES (?,?,?,?,?,?)', (_utc(view['started']), view['started'], view['round'], mode,
                                                json.dumps(inputs, separators=(',', ':')),
                                                json.dumps(view, separators=(',', ':'))))
            db.executemany('INSERT INTO decisions (server_utc, page_time, session, trace, pot, crop, level, trigger_level, '
                           'forecast, hours_to_stress, requested_ml, allocated_ml, first, budget_ml, status, decided_by) '
                           'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', rows)

    def recent_rounds(self, limit=24):
        with self._connect() as db:
            rows = db.execute('SELECT round, unix_time, inputs_json FROM agent_rounds ORDER BY id DESC LIMIT ?',
                              (limit,)).fetchall()
        return [dict(round=r['round'], time=r['unix_time'], inputs=json.loads(r['inputs_json'])) for r in reversed(rows)]

    def tank_state(self):
        """The last tank amount typed in, the mL pumped since, and those pulses' event ids, or None.
        An interrupted pulse has no known volume, so its planned dose counts, as it does live."""
        with self._connect() as db:
            tank = db.execute("SELECT id, data_json FROM events WHERE kind='tank' ORDER BY id DESC LIMIT 1").fetchone()
            if tank is None:
                return None
            pulses = db.execute("SELECT event_id, data_json FROM events WHERE id>? AND kind IN ('pulse-end','interrupted') "
                                'ORDER BY id', (tank['id'],)).fetchall()
        used = 0.0
        for pulse in pulses:
            details = json.loads(pulse['data_json'])
            ml = details.get('estimated_ml')
            ml = details.get('planned_ml') if ml is None else ml
            used += ml if type(ml) in (int, float) and ml > 0 else 0.0
        return dict(ml=json.loads(tank['data_json'])['ml'], used=used, event_ids=[p['event_id'] for p in pulses])

    # ---------- setup copies ----------
    def save_setup(self, data, note=None):
        if not isinstance(data, dict) or not isinstance(data.get('pots'), list):
            raise ValueError('Expected the saved pot setup')
        with self._connect() as db:
            cur = db.execute('INSERT INTO setups (saved_utc, note, data_json) VALUES (?,?,?)',
                             (_utc(), _text(note), json.dumps(data, separators=(',', ':'))))
            return dict(id=cur.lastrowid, saved_utc=_utc())

    def latest_setup(self):
        with self._connect() as db:
            row = db.execute('SELECT id, saved_utc, note, data_json FROM setups ORDER BY id DESC LIMIT 1').fetchone()
        if row is None:
            return None
        return dict(id=row['id'], saved_utc=row['saved_utc'], note=row['note'], data=json.loads(row['data_json']))

    # ---------- trials ----------
    def start_trial(self, name, schedule, notes=None):
        name = _text(name, 80)
        if not name:
            raise ValueError('Give the trial a name')
        if schedule not in SCHEDULES:
            raise ValueError('Unknown schedule')
        if self.open_trial():
            raise ValueError('End the current trial first')
        with self._connect() as db:
            cur = db.execute('INSERT INTO trials (name, schedule, started_utc, code_version, notes) VALUES (?,?,?,?,?)',
                             (name, schedule, _utc(), self.version, _text(notes, 1000)))
            return cur.lastrowid

    def end_trial(self, outcome, notes=None):
        if outcome not in OUTCOMES:
            raise ValueError('Outcome must be completed, failed or stopped')
        trial = self.open_trial()
        if not trial:
            raise ValueError('No trial is running')
        extra = _text(notes, 1000)
        with self._connect() as db:
            db.execute('UPDATE trials SET ended_utc=?, outcome=?, notes=? WHERE id=?',
                       (_utc(), outcome, '\n'.join(filter(None, (trial['notes'], extra))) or None, trial['id']))
        return trial['id']

    def open_trial(self):
        with self._connect() as db:
            row = db.execute('SELECT * FROM trials WHERE ended_utc IS NULL ORDER BY id DESC LIMIT 1').fetchone()
        return dict(row) if row else None

    # ---------- reading back ----------
    def summary(self):
        with self._connect() as db:
            counts = {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0] for table in TABLES}
            last = db.execute('SELECT MAX(server_utc) FROM readings').fetchone()[0]
        return dict(counts=counts, last_reading_utc=last, trial=self.open_trial())

    def export_csv(self, table):
        if table not in TABLES:
            raise ValueError('Unknown table')
        with self._connect() as db:
            cur = db.execute(f'SELECT * FROM {table} ORDER BY id')
            out = io.StringIO()
            writer = csv.writer(out, lineterminator='\n')
            writer.writerow([column[0] for column in cur.description])
            writer.writerows(cur.fetchall())
        return out.getvalue()
