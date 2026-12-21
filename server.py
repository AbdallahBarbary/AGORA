"""Local-only HTTP application. Run: python server.py"""
import json
from http.server import ThreadingHTTPServer as _ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from threading import Lock
from engine import Config, Farm
from environment import EnvironmentConfig
from run_store import RunStore
from pots import assess_pots
from pot_log import PotLog
from pot_agents import PotAgents
from crop_table import GROUPS, TABLE
import sqlite3

class ThreadingHTTPServer(_ThreadingHTTPServer):
    # Python lets only 5 connections wait by default. A page loads more files than that at once,
    # so on a busy computer some were refused and the page opened without its scripts.
    request_queue_size = 128


DEFAULT_POLICY = 'bdi'
farm=Farm(policy=DEFAULT_POLICY); lock=Lock(); root=Path(__file__).parent/'web'
run_store=RunStore(Path(__file__).with_name('agora_runs.sqlite3'))
# Real-pot recording starts only when this file is run as the server (see __main__), so
# test servers that import Handler never write to the project's pot log.
pot_log=None
pot_agents=PotAgents()   # the four zone agents and Manager for the real pots (the agents decide at start)
POT_LOG_PATH=Path(__file__).with_name('agora_pots.sqlite3')


def pot_advice(data):
    """Advice for the real pots, plus a trace number and whether it was recorded.
    Recording problems never stop the advice from being returned."""
    result=assess_pots(data)
    logged_round=pot_agents.round
    result,view=pot_agents.advise(data,result)
    result['agents']=view
    if pot_log is None:
        result.update(trace=None, recording='off')
        return result
    result['trace']=pot_log.next_trace()
    if data.get('source')!='live':
        result['recording']='sample'
        return result
    try:
        decided_by='agents' if view and view['mode']=='control' else 'current-rule'
        pot_log.record_advice(data,result,result['trace'],decided_by=decided_by)
        result['saved_traces']=pot_log.saved_traces(data.get('session'))
        if view and view['round']!=logged_round:
            pot_log.record_round(view,pot_agents.inputs,view['mode'],data.get('session'))
        result['recording']='on'
    except (sqlite3.Error,OSError):
        result['recording']='error'
    return result


def _pot_log_get(handler):
    """GET addresses for the pot log. Returns True when the path was handled."""
    path=handler.path
    if not path.startswith('/api/pots/'):
        return False
    if path=='/api/pots/crops':
        handler.respond({'crops':sorted(TABLE),'groups':{g:round(100*(1-p),6) for g,p in GROUPS.items()}}); return True
    if pot_log is None:
        handler.respond({'error':'Recording is off. Start the dashboard with: python server.py'},503); return True
    try:
        if path=='/api/pots/summary':
            handler.respond(pot_log.summary()); return True
        if path=='/api/pots/setup':
            handler.respond({'setup':pot_log.latest_setup()}); return True
        prefix='/api/pots/export/'
        if path.startswith(prefix) and path.endswith('.csv'):
            table=path[len(prefix):-4]
            payload=pot_log.export_csv(table).encode('utf-8')
            handler.send_response(200)
            handler.send_header('Content-Type','text/csv; charset=utf-8')
            handler.send_header('Content-Disposition',f'attachment; filename="agora-pots-{table}.csv"')
            handler.send_header('Cache-Control','no-store')
            handler.finish_with(payload); return True
    except ValueError as e:
        handler.respond({'error':str(e)},404); return True
    except (sqlite3.Error,OSError) as e:
        handler.respond({'error':f'Pot log unavailable: {e}'},503); return True
    return False


def _pot_log_post(path, data):
    """POST addresses for the pot log. Returns (payload, status) or None if not a pot log path."""
    if path not in ('/api/pots/event','/api/pots/setup','/api/pots/trial','/api/pots/mode','/api/pots/tank'):
        return None
    if path=='/api/pots/event' and data.get('kind') in ('pulse-end','interrupted') and isinstance(data.get('data'),dict):
        # The agents count water only from finished pulses; resent events are counted once.
        # An interrupted pulse only takes its planned dose off the tank.
        pot_agents.pulse_result(data.get('pot'),data['data'].get('estimated_ml'),data.get('event_id'),
                                planned_ml=data['data'].get('planned_ml'))
    if path=='/api/pots/tank':
        tank=pot_agents.set_tank(data.get('ml'))
        saved=False
        if pot_log is not None:
            try:
                pot_log.record_event(dict(event_id=f'tank-{pot_log.next_trace()}',kind='tank',data={'ml':data['ml']}))
                saved=True
            except (sqlite3.Error,OSError):
                pass
        return {'tank':tank,'saved':saved},200
    if path=='/api/pots/mode':
        mode=pot_agents.set_mode(data.get('mode'))
        if pot_log is not None:
            try:
                pot_log.record_event(dict(event_id=f'mode-{pot_log.next_trace()}',kind='mode',data={'mode':mode}))
            except (sqlite3.Error,OSError):
                pass
        return {'mode':mode},200
    if pot_log is None:
        return {'status':'off'},200
    try:
        if path=='/api/pots/event':
            return {'status':pot_log.record_event(data)},200
        if path=='/api/pots/setup':
            return {'saved':pot_log.save_setup(data.get('setup'),data.get('note'))},201
        action=data.get('action')
        if action=='start':
            return {'trial':pot_log.start_trial(data.get('name'),data.get('schedule'),data.get('notes'))},201
        if action=='end':
            return {'trial':pot_log.end_trial(data.get('outcome'),data.get('notes'))},200
        raise ValueError('Action must be start or end')
    except (sqlite3.Error,OSError) as e:
        return {'error':f'Pot log unavailable: {e}'},503

def walkthrough():
    """Capture one reproducible BDI cycle in a farm separate from the live dashboard."""
    example = Farm('shared-shortage', policy='bdi')
    before = {cell['id']: cell['moisture'] for cell in example.cells}
    return {'before': before, 'after': example.step(), 'weather_comparison': weather_comparison()}


def weather_comparison():
    """Run one controlled comparison, keeping soil, price, and sensor noise fixed."""
    comparison = []
    for label, event in (('Typical air', None), ('Hotter, drier air', 'heatwave')):
        example = Farm(policy='bdi', config=Config(sensor_noise=0, soil_dropout_rate=0),
                       env=EnvironmentConfig(rain_chance=0))
        example.tick = 720 // example.config.tick_minutes
        plot = next(cell for cell in example.cells if cell['id'] == 'E-01')
        plot['moisture'] = 50.50
        if event:
            example.trigger(event)
        example.step()
        plan = example.assessments[plot['id']]
        air = plan['bdi']['belief']['weather']
        comparison.append(dict(label=label, plot=plot['id'], reading=plan['reading'], forecast=plan['forecast'],
                               temperature=air['temperature'], humidity=air['humidity'], requested=plan['amount']))
    return comparison


def _send_pdf(handler, snapshot, filename):
    try:
        from report import build_report
        payload=build_report(snapshot)
    except ImportError:
        return handler.respond({'error':'PDF export requires the optional dependency. Run: python -m pip install -r requirements.txt'},503)
    except Exception as e:
        return handler.respond({'error':f'Could not create report: {e}'},500)
    handler.send_response(200)
    handler.send_header('Content-Type','application/pdf')
    handler.send_header('Content-Disposition',f'attachment; filename="{filename}"')
    handler.send_header('Cache-Control','no-store')
    handler.finish_with(payload)

class Handler(BaseHTTPRequestHandler):
    def respond(self, data, status=200):
        payload=json.dumps(data).encode(); self.send_response(status)
        self.send_header('Content-Type','application/json'); self.send_header('Cache-Control','no-store')
        self.finish_with(payload)
    def finish_with(self, payload):
        # Say how long the answer is, so a browser never has to wait for the connection to close.
        self.send_header('Content-Length',str(len(payload)))
        # Headers and body leave in ONE write. As two writes, the body was a separate small
        # packet that this computer's network layer sometimes dropped under load, so the page
        # got its 200 status and then waited until the connection was reset.
        self._headers_buffer.append(b'\r\n'); self._headers_buffer.append(payload)
        self.flush_headers()
    def do_GET(self):
        if self.path=='/api/state':
            with lock: return self.respond(farm.state())
        if self.path=='/api/walkthrough':
            return self.respond(walkthrough())
        if self.path=='/api/runs':
            return self.respond({'runs':run_store.list_runs()})
        if _pot_log_get(self): return
        if self.path=='/api/report.pdf':
            with lock: snapshot=farm.state()
            day=1+(snapshot['tick']*snapshot['config']['tick_minutes'])//1440
            filename=f"agora-simulation-report-{snapshot['scenario']}-day-{day}.pdf"
            return _send_pdf(self,snapshot,filename)
        saved_report_prefix='/api/runs/'
        if self.path.startswith(saved_report_prefix) and self.path.endswith('/report.pdf'):
            run_id_text=self.path[len(saved_report_prefix):-len('/report.pdf')]
            if run_id_text.isdigit():
                run_id=int(run_id_text)
                snapshot=run_store.get_state(run_id)
                if snapshot is None: return self.respond({'error':'Saved run not found'},404)
                return _send_pdf(self,snapshot,f"agora-saved-run-{run_id}.pdf")
        paths={'/':'index.html','/app.js':'app.js','/style.css':'style.css',
               '/relay':'pots.html','/pots':'pots.html','/pots.js':'pots.js','/pots.css':'pots.css',
               '/pot-vision.js':'pot-vision.js','/pots-live.js':'pots-live.js'}
        if self.path not in paths: return self.respond({'error':'Not found'},404)
        p=root/paths[self.path]; self.send_response(200)
        self.send_header('Content-Type',{'html':'text/html','js':'text/javascript','css':'text/css'}[p.suffix[1:]])
        self.finish_with(p.read_bytes())
    def do_POST(self):
        global farm
        port = self.server.server_port
        if self.headers.get('Origin') not in (None, f'http://127.0.0.1:{port}', f'http://localhost:{port}'):
            return self.respond({'error':'Origin rejected'},403)
        try:
            length=int(self.headers.get('Content-Length',0))
            if not 0 <= length <= (100_000 if self.path == '/api/pots' else 300_000 if self.path == '/api/pots/setup' else 4096):
                raise ValueError('Request too large')
            data=json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(data,dict): raise ValueError('Expected a JSON object')
            if self.path=='/api/pots':
                # Advice only. Never advances the field simulator or communicates with hardware.
                return self.respond(pot_advice(data))
            answer=_pot_log_post(self.path,data)
            if answer is not None:
                return self.respond(*answer)
            if self.path=='/api/runs':
                if 'name' in data and not isinstance(data['name'],str): raise ValueError('Run name must be text')
                with lock: saved=run_store.save(farm.state(),data.get('name'))
                return self.respond({'run':saved},201)
            with lock:
                if self.path=='/api/step': farm.advance(data.get('cycles',1))
                elif self.path=='/api/reset':
                    farm = Farm(data.get('scenario', 'healthy'), policy=data.get('policy', DEFAULT_POLICY),
                                pricing=data.get('pricing'))
                elif self.path=='/api/refill': farm.refill(_litres(data.get('litres')))
                elif self.path=='/api/event': farm.trigger(data.get('type'),data.get('cell'))
                else: return self.respond({'error':'Not found'},404)
                self.respond(farm.state())
        except (ValueError,TypeError) as e: self.respond({'error':str(e)},400)
def _litres(value):
    """Optional refill amount from a request: a positive number, or None for the default."""
    if value is None: return None
    if isinstance(value,bool) or not isinstance(value,(int,float)): raise ValueError('Litres must be a number')
    return value
if __name__=='__main__':
    from argparse import ArgumentParser

    parser = ArgumentParser(description='Serve the local AGORA dashboard.')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-pot-log', action='store_true', help='Do not record the real pots.')
    args = parser.parse_args()
    if not args.no_pot_log:
        pot_log = PotLog(POT_LOG_PATH)
        restored = pot_agents.restore(pot_log.recent_rounds())
        if restored:
            print(f'Pot agents resumed from {restored} logged rounds.', flush=True)
        tank = pot_log.tank_state()
        if tank:
            pot_agents.restore_tank(tank['ml'], tank['used'], tank['event_ids'])
            print(f"Tank resumed at about {max(0, tank['ml'] - tank['used']):.0f} of {tank['ml']:g} mL.", flush=True)
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as http:
        print(f'AGORA running at http://127.0.0.1:{http.server_port}', flush=True)
        http.serve_forever()
