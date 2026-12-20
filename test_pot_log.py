import json
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import pot_log as log_module
import server
from pot_log import PotLog
from pots import assess_pots

NOW = 1800000000


def request(source='live', raw=650, session='s1', budget=10):
    pot = dict(crop='Tomato', raw=raw, dry=900, wet=400, capacity_ml=200)
    return dict(now=NOW, budget_ml=budget, source=source, session=session, pots=[pot] + [dict(crop='')] * 3)


class PotLogTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.log = PotLog(Path(self.folder.name) / 'pots.sqlite3')

    def tearDown(self):
        self.folder.cleanup()

    def rows(self, table):
        with self.log._connect() as db:
            return [dict(r) for r in db.execute(f'SELECT * FROM {table} ORDER BY id')]

    def advise(self, data, **kwargs):
        result = assess_pots(data)
        trace = self.log.next_trace()
        return trace, self.log.record_advice(data, result, trace, **kwargs)

    def test_sample_and_unmarked_requests_are_never_stored(self):
        for source in ('sample', None, 'LIVE'):
            self.assertFalse(self.advise(request(source))[1])
        self.assertEqual(self.rows('readings'), [])
        self.assertEqual(self.rows('decisions'), [])

    def test_live_readings_are_stored_when_they_change(self):
        trace, wrote = self.advise(request())
        self.assertTrue(wrote)
        first = self.rows('readings')
        self.assertEqual(len(first), 4)
        self.assertEqual((first[0]['raw'], first[0]['level'], first[0]['valid'], first[0]['trace']), (650, 50, 1, trace))
        self.assertEqual(first[1]['valid'], 0)   # an empty station is stored as invalid
        decision = self.rows('decisions')[0]
        self.assertEqual((decision['requested_ml'], decision['allocated_ml'], decision['first']), (10, 10, 1))
        self.assertFalse(self.advise(request(raw=651))[1])           # a 1-count wobble is not stored
        self.assertTrue(self.advise(request(raw=650 + log_module.READING_STEP))[1])
        self.assertEqual(len(self.rows('readings')), 5)
        self.assertTrue(self.advise(request(raw=653, budget=0))[1])    # the advice changed, the reading did not
        self.assertEqual(len(self.rows('readings')), 5)
        self.assertEqual(self.rows('decisions')[-1]['allocated_ml'], 0)

    def test_steady_readings_are_stored_once_a_minute(self):
        self.advise(request())
        with mock.patch.object(log_module.time, 'time', return_value=time.time() + log_module.READING_EVERY + 1):
            self.assertTrue(self.advise(request())[1])

    def test_sessions_are_kept_apart(self):
        self.advise(request(session='a'))
        self.assertTrue(self.advise(request(session='b'))[1])

    def test_traces_increase(self):
        traces = [self.log.next_trace() for _ in range(50)]
        self.assertEqual(traces, sorted(set(traces)))

    def test_a_pulse_always_keeps_its_decision_and_events_are_stored_once(self):
        self.advise(request())
        trace, wrote = self.advise(request(raw=651))
        self.assertFalse(wrote)
        event = dict(event_id='e1', kind='pulse-start', pot=0, trace=trace, time=NOW, session='s1', data={'pulse_ms': 400})
        self.assertEqual(self.log.record_event(event), 'stored')
        self.assertEqual(self.log.record_event(event), 'duplicate')
        self.assertIn(trace, [row['trace'] for row in self.rows('decisions')])
        stored = self.rows('events')
        self.assertEqual(len(stored), 1)
        self.assertEqual((stored[0]['kind'], stored[0]['trace'], json.loads(stored[0]['data_json'])),
                         ('pulse-start', trace, {'pulse_ms': 400}))

    def test_bad_events_are_rejected(self):
        good = dict(event_id='x', kind='note', pot=None, trace=None, data={})
        for bad in ({**good, 'event_id': ''}, {**good, 'kind': 'explode'}, {**good, 'pot': 4},
                    {**good, 'pot': True}, {**good, 'trace': 1.5}, {**good, 'data': []},
                    {**good, 'time': -1}, 'not an object'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.log.record_event(bad)

    def test_setup_copies_and_trials(self):
        self.assertIsNone(self.log.latest_setup())
        setup = dict(pots=[dict(dry=900, wet=400, capacity_ml=200, rate=10)], registry={'32': {'crop': 'Tomato'}})
        self.log.save_setup(setup, 'after calibration')
        self.assertEqual(self.log.latest_setup()['data'], setup)
        with self.assertRaises(ValueError):
            self.log.save_setup({'registry': {}})
        with self.assertRaises(ValueError):
            self.log.end_trial('completed')
        self.log.start_trial('Two pots', 'cooperative', 'first try')
        with self.assertRaises(ValueError):
            self.log.start_trial('Overlap', 'fixed')
        self.log.end_trial('failed', 'probe came loose')
        trial = self.rows('trials')[0]
        self.assertEqual((trial['outcome'], trial['notes']), ('failed', 'first try\nprobe came loose'))
        for bad in (('', 'fixed'), ('Name', 'random')):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.log.start_trial(*bad)
        csv_text = self.log.export_csv('trials')
        self.assertTrue(csv_text.startswith('id,name,schedule,started_utc'))
        self.assertIn('probe came loose', csv_text)
        with self.assertRaises(ValueError):
            self.log.export_csv('sqlite_master')


class ServerRecordingTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.original = server.pot_log
        server.pot_log = PotLog(Path(self.folder.name) / 'pots.sqlite3')
        self.http = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.http.RequestHandlerClass.log_message = lambda *a: None
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.base = f'http://127.0.0.1:{self.http.server_port}'

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        server.pot_log = self.original
        self.folder.cleanup()

    def call(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data, {'Content-Type': 'application/json'})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()

    def test_advice_keeps_its_fields_and_reports_recording(self):
        status, body = self.call('/api/pots', request())
        answer = json.loads(body)
        self.assertEqual(status, 200)
        self.assertTrue({'pots', 'next'} <= set(answer))
        self.assertEqual(answer['recording'], 'on')
        self.assertIsInstance(answer['trace'], int)
        self.assertEqual(json.loads(self.call('/api/pots', request('sample'))[1])['recording'], 'sample')

    def test_a_database_failure_still_returns_advice(self):
        with mock.patch.object(server.pot_log, 'record_advice', side_effect=sqlite3.OperationalError('locked')):
            status, body = self.call('/api/pots', request())
        answer = json.loads(body)
        self.assertEqual((status, answer['recording'], answer['next']), (200, 'error', 0))

    def test_recording_off_when_not_started_as_the_server(self):
        server.pot_log = None
        answer = json.loads(self.call('/api/pots', request())[1])
        self.assertEqual((answer['recording'], answer['trace']), ('off', None))
        self.assertEqual(json.loads(self.call('/api/pots/event', dict(event_id='a', kind='note'))[1]), {'status': 'off'})
        self.assertEqual(self.call('/api/pots/summary')[0], 503)

    def test_events_setup_trials_and_exports(self):
        event = dict(event_id='e1', kind='measured', pot=2, data={'measured_ml': 3.8})
        self.assertEqual(json.loads(self.call('/api/pots/event', event)[1]), {'status': 'stored'})
        self.assertEqual(json.loads(self.call('/api/pots/event', event)[1]), {'status': 'duplicate'})
        self.assertEqual(self.call('/api/pots/event', dict(event, kind='bad'))[0], 400)
        big = dict(pots=[{}] * 4, log=[{'time': 1, 'text': 'x' * 300}] * 50)
        self.assertEqual(self.call('/api/pots/setup', {'setup': big})[0], 201)
        self.assertEqual(json.loads(self.call('/api/pots/setup')[1])['setup']['data'], big)
        self.assertEqual(self.call('/api/pots/trial', dict(action='start', name='Bench', schedule='current-rule'))[0], 201)
        self.assertEqual(self.call('/api/pots/trial', dict(action='end', outcome='completed'))[0], 200)
        summary = json.loads(self.call('/api/pots/summary')[1])
        self.assertEqual((summary['counts']['events'], summary['counts']['trials'], summary['trial']), (1, 1, None))
        status, body = self.call('/api/pots/export/events.csv')
        self.assertEqual(status, 200)
        self.assertIn('measured_ml', body.decode())
        self.assertEqual(self.call('/api/pots/export/secrets.csv')[0], 404)

    def test_advice_stays_fast_while_recording(self):
        times = []
        for raw in range(600, 700, 4):
            start = time.perf_counter()
            self.call('/api/pots', request(raw=raw))
            times.append(time.perf_counter() - start)
        self.assertLess(sorted(times)[len(times) // 2], .3)


if __name__ == '__main__':
    unittest.main()
