"""Local-only HTTP application. Run: python server.py"""
import json
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from threading import Lock
from engine import Config, Farm
from environment import EnvironmentConfig
from run_store import RunStore
from pots import assess_pots

DEFAULT_POLICY = 'bdi'
farm=Farm(policy=DEFAULT_POLICY); lock=Lock(); root=Path(__file__).parent/'web'
run_store=RunStore(Path(__file__).with_name('agora_runs.sqlite3'))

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
    handler.end_headers(); handler.wfile.write(payload)

class Handler(BaseHTTPRequestHandler):
    def respond(self, data, status=200):
        payload=json.dumps(data).encode(); self.send_response(status)
        self.send_header('Content-Type','application/json'); self.send_header('Cache-Control','no-store')
        self.end_headers(); self.wfile.write(payload)
    def do_GET(self):
        if self.path=='/api/state':
            with lock: return self.respond(farm.state())
        if self.path=='/api/walkthrough':
            return self.respond(walkthrough())
        if self.path=='/api/runs':
            return self.respond({'runs':run_store.list_runs()})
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
               '/pot-vision.js':'pot-vision.js'}
        if self.path not in paths: return self.respond({'error':'Not found'},404)
        p=root/paths[self.path]; self.send_response(200)
        self.send_header('Content-Type',{'html':'text/html','js':'text/javascript','css':'text/css'}[p.suffix[1:]])
        self.end_headers(); self.wfile.write(p.read_bytes())
    def do_POST(self):
        global farm
        port = self.server.server_port
        if self.headers.get('Origin') not in (None, f'http://127.0.0.1:{port}', f'http://localhost:{port}'):
            return self.respond({'error':'Origin rejected'},403)
        try:
            length=int(self.headers.get('Content-Length',0))
            if not 0 <= length <= (100_000 if self.path == '/api/pots' else 4096):
                raise ValueError('Request too large')
            data=json.loads(self.rfile.read(length) or b'{}')
            if not isinstance(data,dict): raise ValueError('Expected a JSON object')
            if self.path=='/api/pots':
                # Advice only. Never advances the field simulator or communicates with hardware.
                return self.respond(assess_pots(data))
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
    args = parser.parse_args()
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as http:
        print(f'AGORA running at http://127.0.0.1:{http.server_port}', flush=True)
        http.serve_forever()
