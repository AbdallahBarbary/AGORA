'use strict';
// Recording for the real pots: events, setup backup and restore, trials and manual measurements.
// Loaded before pots.js. Uses its globals (settings, preview, serial, save, positions) only when
// called. Never writes to agora.relay.v1 except through Restore, which asks first.
const liveSession = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random()).slice(0, 36);
const OUTBOX_KEY = 'agora.relay.outbox.v1', TRACE_KEY = 'agora.relay.traces.v1', OUTBOX_MAX = 500;
const $live = id => document.getElementById(id);
let outbox = [], pulseTraces = {}, flushing = false, eventCount = 0;
try { outbox = JSON.parse(localStorage.getItem(OUTBOX_KEY)) || []; } catch {}
try { pulseTraces = JSON.parse(localStorage.getItem(TRACE_KEY)) || {}; } catch {}

function keepOutbox() {
  try { localStorage.setItem(OUTBOX_KEY, JSON.stringify(outbox.slice(-OUTBOX_MAX))); } catch {}
}
// Record one live event. Sent at once, or kept in this browser until the server accepts it.
function logEvent(kind, pot, data = {}, trace = null) {
  if (preview) return;
  if (kind === 'pulse-start' && pot != null && trace != null) {
    pulseTraces[pot] = trace;
    try { localStorage.setItem(TRACE_KEY, JSON.stringify(pulseTraces)); } catch {}
  }
  rememberPulse(kind, pot, data, trace);
  outbox.push({event_id: liveSession + '-' + (++eventCount) + '-' + Date.now(), session: liveSession,
               kind, pot, trace, time: Date.now() / 1000, data});
  keepOutbox();
  showOutbox();
  flushOutbox();
}
async function flushOutbox() {
  if (flushing || !outbox.length) return;
  flushing = true;
  try {
    while (outbox.length) {
      const r = await fetch('/api/pots/event', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(outbox[0])});
      if (r.status === 400) console.warn('Event rejected', await r.text());   // bad event: drop it
      else if (!r.ok) break;                                                  // server problem: keep and retry
      outbox.shift();
      keepOutbox();
    }
  } catch { /* offline: retry later */ }
  finally { flushing = false; showOutbox(); }
}
setInterval(flushOutbox, 10000);

const RECORDING = {
  on: ['Recording live readings, decisions and pulses.', 'ok'],
  sample: ['Sample readings are never recorded.', ''],
  off: ['Not recording. Start the dashboard with python server.py to record.', 'warn'],
  error: ['Recording stopped: the pot log is unavailable. Watering continues.', 'warn'],
};
function showRecording(state) {
  const [text, kind] = RECORDING[state] || RECORDING.off;
  const node = $live('rec-status');
  if (!node) return;
  node.textContent = text;
  node.dataset.state = kind;
}
function showOutbox() {
  const node = $live('rec-outbox');
  if (node) node.textContent = outbox.length ? outbox.length + ' events waiting to be sent.' : '';
}

async function postJson(path, body) {
  const r = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await r.json();
  if (!r.ok || data.status === 'off') throw Error(data.error || 'Recording is off. Start the dashboard with python server.py.');
  return data;
}
function note(id, text) { $live(id).textContent = text; }

// ---------- setup backup ----------
function setupCounts(data) {
  const pots = data?.pots || [];
  return [
    Object.keys(data?.registry || {}).length + ' tags with crops',
    Object.keys(data?.tagLinks || {}).length + ' tag links',
    pots.filter(p => p && p.dry != null && p.wet != null).length + ' calibrated stations',
    pots.filter(p => p && Number.isFinite(p.rate)).length + ' pump flow rates',
    (data?.log || []).length + ' log entries',
  ].join(' · ');
}
async function saveSetup() {
  try {
    const result = await postJson('/api/pots/setup', {setup: settings, note: $live('backup-note').value});
    note('backup-result', 'Saved to the project (copy ' + result.saved.id + '): ' + setupCounts(settings) + '.');
  } catch (e) { note('backup-result', 'Could not save: ' + e.message); }
}
async function restoreSetup() {
  if (serial) return note('backup-result', 'Disconnect the Uno before restoring.');
  try {
    const r = await fetch('/api/pots/setup'), data = await r.json();
    if (!r.ok) throw Error(data.error);
    if (!data.setup) return note('backup-result', 'No saved setup in the project yet.');
    const saved = data.setup;
    if (!confirm('Replace this browser’s pot setup with the copy saved on ' + new Date(saved.saved_utc).toLocaleString() +
                 '?\n\nThis browser now: ' + setupCounts(settings) + '\nSaved copy: ' + setupCounts(saved.data) +
                 '\n\nThe page reloads afterwards.')) return note('backup-result', 'Restore cancelled.');
    settings = saved.data;
    settings.locked = false;   // a restored copy should not carry an old pulse lock
    if (!save()) return;
    location.reload();
  } catch (e) { note('backup-result', 'Could not restore: ' + e.message); }
}

// ---------- trials ----------
async function refreshSummary() {
  try {
    const r = await fetch('/api/pots/summary'), data = await r.json();
    if (!r.ok) throw Error(data.error);
    const c = data.counts, trial = data.trial;
    note('rec-summary', c.readings + ' readings · ' + c.decisions + ' decisions · ' + c.events + ' events · ' +
      c.trials + ' trials · ' + c.setups + ' setup copies');
    note('trial-state', trial ? 'Running: ' + trial.name + ' (' + trial.schedule + ') since ' +
      new Date(trial.started_utc).toLocaleString() : 'No trial running.');
    $live('trial-start').disabled = !!trial;
    $live('trial-end').disabled = !trial;
  } catch (e) { note('rec-summary', e.message); }
}
async function startTrial() {
  try {
    await postJson('/api/pots/trial', {action: 'start', name: $live('trial-name').value,
      schedule: $live('trial-schedule').value, notes: $live('trial-notes').value});
    $live('trial-notes').value = '';
  } catch (e) { note('trial-state', 'Could not start: ' + e.message); return; }
  refreshSummary();
}
async function endTrial() {
  try {
    await postJson('/api/pots/trial', {action: 'end', outcome: $live('trial-outcome').value, notes: $live('trial-notes').value});
    $live('trial-notes').value = '';
  } catch (e) { note('trial-state', 'Could not end: ' + e.message); return; }
  refreshSummary();
}

// ---------- manual measurements ----------
function numberFrom(id) { const n = $live(id).valueAsNumber; return Number.isFinite(n) ? n : null; }
function saveMeasurement() {
  if (preview) return note('measure-result', 'Connect the Uno first. Sample data is not recorded.');
  const pot = Number($live('measure-pot').value), mlValue = numberFrom('measure-ml');
  if (mlValue == null || mlValue < 0 || mlValue > 100) return note('measure-result', 'Enter the measured volume, 0–100 mL.');
  logEvent('measured', pot, {measured_ml: mlValue, method: $live('measure-method').value}, pulseTraces[pot] ?? null);
  note('measure-result', positions[pot] + ' · ' + mlValue + ' mL recorded for the last pulse' +
    (pulseTraces[pot] == null ? ' (no recorded pulse yet).' : '.'));
  $live('measure-ml').value = '';
}
function saveGermination() {
  if (preview) return note('germ-result', 'Connect the Uno first. Sample data is not recorded.');
  const pot = Number($live('germ-pot').value), sown = numberFrom('germ-sown'), up = numberFrom('germ-up');
  if (sown == null || up == null || sown < 1 || up < 0 || up > sown || !Number.isInteger(sown) || !Number.isInteger(up))
    return note('germ-result', 'Enter whole numbers: seeds sown, and sprouted (no more than sown).');
  logEvent('germination', pot, {seeds_sown: sown, sprouted: up, seed: $live('germ-seed').value.trim()});
  note('germ-result', positions[pot] + ' · ' + up + ' of ' + sown + ' sprouted, recorded.');
}

function setupRecording() {
  const potOptions = positions.map((name, i) => '<option value="' + i + '">' + (i + 1) + ' · ' + name + '</option>').join('');
  $live('measure-pot').innerHTML = $live('germ-pot').innerHTML = potOptions;
  $live('backup-save').onclick = saveSetup;
  $live('backup-restore').onclick = restoreSetup;
  $live('trial-start').onclick = startTrial;
  $live('trial-end').onclick = endTrial;
  $live('measure-save').onclick = saveMeasurement;
  $live('germ-save').onclick = saveGermination;
  $live('recording').addEventListener('toggle', () => { if ($live('recording').open) refreshSummary(); });
  showRecording(null);
  showOutbox();
  flushOutbox();
}

// ---------- the zone agents ----------
const AGENT_STATE = {approved: 'water approved', adjusted: 'water reduced', rejected: 'no water this round',
  deferred: 'deferred to a pot in more need', reserved: 'water reserved for this round', monitoring: 'monitoring', fallback: 'no valid reading', setup: 'not set up yet', 'unknown crop': 'choose a crop', 'no crop': 'no crop'};
function showAgents(view) {
  const live = !!view && !preview;
  $live('agent-controls').hidden = $live('agent-messages').hidden = $live('tank-panel').hidden = !live;
  showStory(live && view.mode === 'control' ? view.story : null);
  if (live) showTank(view.tank);
  positions.forEach((_, i) => { const node = $live('agent' + i); if (node && !live) node.textContent = ''; });
  if (!live) return;
  const control = view.mode === 'control';
  if (document.activeElement !== $live('decider')) $live('decider').value = view.mode;
  const r = view.reservations;
  $live('agent-round').textContent = 'Agent round ' + view.round + ' · next in ' + Math.ceil(view.seconds_to_next_round / 60) +
    ' min · ' + (control ? 'agents decide' : 'testing mode: the simple rule decides') +
    (r ? ' · reservations on time ' + r.on_time + ' of ' + r.closed_slots + ', missed ' + r.missed_slots +
         ', moved ' + r.moves + ', unmet ' + r.unmet : '');
  view.pots.forEach((p, i) => {
    const node = $live('agent' + i);
    if (!node) return;
    const amounts = p.requested_ml || p.allocated_ml ? ' · asked ' + ml(p.requested_ml) + ', given ' + ml(p.allocated_ml) : '';
    const wait = p.wait_rounds ? ' · waited ' + p.wait_rounds + ' rounds' : '';   // the reason names any next reserved dose
    node.textContent = (control ? 'Agents decide: ' : 'Agents would: ') + (AGENT_STATE[p.state] || p.state) + amounts + wait +
      (p.recovering ? ' · reading recovering' : '') + '. ' + p.reason;
  });
  const feed = $live('agent-feed');
  feed.replaceChildren(...view.messages.map(m => {
    const li = document.createElement('li');
    li.textContent = m.sender + ' → ' + (m.recipient === 'all' ? 'all agents' : m.recipient) + ' · ' + m.text;
    return li;
  }), ...(r?.changes || []).map(c => {
    const li = document.createElement('li');
    li.textContent = 'Reservations · ' + positions[c.pot] + ' · ' + c.text;
    return li;
  }));
}
// What the agents did when a pot got wetter without the pump.
function showStory(story) {
  const node = $live('agent-story'), text = story ? clock(story.at * 1000) + ' ' + story.text : '';
  node.hidden = !story;
  if (node.textContent === text) return;      // screen readers announce it once
  const time = document.createElement('small');
  time.textContent = story ? clock(story.at * 1000) + ' ' : '';
  node.replaceChildren(...(story ? [time, story.text] : []));
}
// The Manager's count of the tank: the amount typed in, less every pulse since.
function showTank(tank) {
  $live('tank-bar').hidden = !tank;
  if (!tank) {
    $live('tank-left').textContent = '';
    note('tank-note', 'Not set. Type how much water is in the tank and the agents will share it out as it runs down.');
    return;
  }
  const share = x => Math.max(0, Math.min(100, 100 * x / tank.start_ml)) + '%', low = tank.left_ml <= tank.reserve_ml;
  $live('tank-left').textContent = 'About ' + ml(tank.left_ml) + ' of ' + ml(tank.start_ml) + ' left · ' + ml(tank.promised_ml) + ' promised to pots';
  $live('tank-fill').style.width = share(tank.left_ml);
  $live('tank-reserve').style.left = share(tank.reserve_ml);
  $live('tank-reserve').hidden = !tank.reserve_ml;
  note('tank-note', (tank.left_ml <= 0 ? 'The tank should be empty. Refill it and set the new amount.' :
    'Water price ×' + tank.price.toFixed(2) + '. ' + (tank.reserve_ml ? (low ? 'What is left is kept for critical pots.' :
      'The last ' + ml(tank.reserve_ml) + ' is kept for critical pots.') : '')) +
    ' Estimated from pump time. If the float reads low, the pumps stop whatever this says.');
}
async function setTank() {
  const amount = numberFrom('tank-ml');
  if (amount == null || amount < 1 || amount > 10000) { el('feedback').textContent = 'Enter the water in the tank, 1–10000 mL.'; return; }
  try {
    const r = await fetch('/api/pots/tank', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ml: amount})});
    const data = await r.json();
    if (!r.ok) throw Error(data.error);
    $live('tank-ml').value = '';
    el('feedback').textContent = 'Tank set to ' + ml(amount) + '.';
    showTank(data.tank);
  } catch (e) { el('feedback').textContent = 'Could not set the tank: ' + e.message; }
  $live('tank-ml').blur();
  $live('tank-set').blur();
  assess();
}
function setupAgents() {
  $live('tank-set').onclick = setTank;
  $live('tank-ml').onkeydown = event => { if (event.key === 'Enter') setTank(); };
  $live('decider').onchange = async event => {
    const mode = event.target.value;
    try {
      const r = await fetch('/api/pots/mode', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode})});
      if (!r.ok) throw Error((await r.json()).error);
      el('feedback').textContent = mode === 'control' ? 'The agents decide the watering.' :
        'Testing mode: the simple rule decides the watering. The agents’ decisions are still shown.';
    } catch (e) {
      el('feedback').textContent = 'Could not change who decides: ' + e.message;
      event.target.value = mode === 'control' ? 'advise' : 'control';
    }
    event.target.blur();
    assess();
  };
}

// ---------- pot card details: time, units, target range, water, trend, warnings ----------
const PULSE_KEY = 'agora.relay.pulses.v1', TREND_EVERY_MS = 60000, TREND_KEEP = 240;
let lastPulses = {};
try { lastPulses = JSON.parse(localStorage.getItem(PULSE_KEY)) || {}; } catch {}
const trends = [0, 1, 2, 3].map(() => ({tag: '', points: []}));   // pots.js (and positions) loads after this file
const clock = ms => new Date(ms).toLocaleTimeString();
function rememberPulse(kind, pot, data, trace) {
  if (pot == null) return;
  if (kind === 'pulse-end' || kind === 'interrupted' || kind === 'not-started') {
    lastPulses[pot] = {time: Date.now(), kind, trace, ms: data.pulse_ms, estimated_ml: data.estimated_ml ?? null, measured_ml: null};
  } else if (kind === 'measured' && lastPulses[pot] && lastPulses[pot].trace === trace) {
    lastPulses[pot].measured_ml = data.measured_ml;
  } else return;
  try { localStorage.setItem(PULSE_KEY, JSON.stringify(lastPulses)); } catch {}
}
function addTrend(i, level) {
  const trend = trends[i];
  if (trend.tag !== assigned[i]) { trend.tag = assigned[i]; trend.points = []; }
  if (level == null) return;
  const last = trend.points.at(-1);
  if (!last || Date.now() - last.t >= TREND_EVERY_MS) trend.points.push({t: Date.now(), level});
  trend.points = trend.points.slice(-TREND_KEEP);
}
// Moisture over the last four hours, with the stress line and the target band.
function sparkline(points, trigger, target) {
  if (points.length < 2) return '<p class="soft small">Trend: collecting readings, one a minute.</p>';
  const w = 260, h = 64, end = points.at(-1).t, start = Math.min(points[0].t, end - 3600000);
  const x = t => (w * (t - start) / (end - start || 1)).toFixed(1), y = v => (h - h * Math.max(0, Math.min(100, v)) / 100).toFixed(1);
  const band = trigger == null ? '' : `<rect x="0" y="${y(target ?? trigger)}" width="${w}" height="${(y(trigger) - y(target ?? trigger)).toFixed(1)}" class="target-band"/>` +
    `<line x1="0" x2="${w}" y1="${y(trigger)}" y2="${y(trigger)}" class="stress-line"/>`;
  const line = points.map(p => x(p.t) + ',' + y(p.level)).join(' ');
  const hours = ((end - start) / 3600000).toFixed(1);
  return `<svg class="pot-trend" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img"
    aria-label="Moisture over the last ${hours} hours, from ${pct(points[0].level)} to ${pct(points.at(-1).level)}">${band}
    <polyline points="${line}" fill="none"/></svg>
    <p class="soft small">Last ${hours} h: ${pct(points[0].level)} → ${pct(points.at(-1).level)} · shaded band is the target range</p>`;
}
function sensorWarning(row, raw, age, pot) {
  if (raw <= 0 || raw >= 1023) return 'Probe disconnected or shorted (ADC ' + raw + '). No water until it reads normally again.';
  if (age > 2) return 'Reading is ' + age.toFixed(1) + ' s old. Check the USB connection.';
  if (row.level == null && /Check probe/.test(row.status))
    return 'Reading outside this pot’s calibration (ADC ' + raw + '; dry ' + pot.dry + ', drained ' + pot.wet + '). No water until it is back in range.';
  return '';
}
function levelFormula(raw, pot) {
  if (!Number.isFinite(pot.dry) || !Number.isFinite(pot.wet) || pot.dry === pot.wet) return 'Calibrate the dry and drained readings first.';
  const level = 100 * (raw - pot.dry) / (pot.wet - pot.dry);
  return 'Moisture = 100 × (ADC − dry) ÷ (drained − dry) = 100 × (' + raw + ' − ' + pot.dry + ') ÷ (' + pot.wet + ' − ' +
    pot.dry + ') = ' + level.toFixed(1) + '%' + (level > 100 ? ', shown as 100% (up to 10 points past drained counts as fully wet)' : '') + '.';
}
function showLive(result) {
  positions.forEach((_, i) => {
    const node = $live('live' + i);
    if (!node) return;
    if (preview || !frame) { node.replaceChildren(); return; }
    const row = result.pots[i], pot = settings.pots[i], raw = frame.raw[i], age = (Date.now() - frame.time) / 1000;
    const agent = result.agents?.pots?.[i], pulse = lastPulses[i];
    addTrend(i, row.level);
    const warning = assigned[i] ? sensorWarning(row, raw, age, pot) : '';
    node.classList.toggle('stale', !!warning);
    const lines = [];
    if (warning) lines.push('<p class="sensor-warning" role="alert">' + esc(warning) + '</p>');
    lines.push('<p>Read ' + clock(frame.time) + ' (' + age.toFixed(1) + ' s ago) · ADC ' + raw +
      (row.level == null ? '' : ' → ' + pct(row.level) + ' of the calibrated span') + '</p>');
    if (row.trigger != null) lines.push('<p>Target range ' + pct(row.trigger) + '–' + pct(agent?.target ?? 100) +
      ' (stress line to the agents’ refill target)</p>');
    if (agent?.crop_belief) lines.push('<p>' + esc(agent.crop_belief) + '</p>');
    if (agent) lines.push('<p>Planned: ' + ml(agent.allocated_ml) + ' this round' +
      (agent.next_slot ? ' · ' + ml(agent.next_ml) + ' reserved for round ' + agent.next_slot : '') + '</p>');
    if (pulse) lines.push('<p>Last pulse ' + clock(pulse.time) + ' · ' + pulseText(pulse) +
      (pulse.measured_ml != null ? ' · measured ' + ml(pulse.measured_ml) : '') + '</p>');
    const saved = result.saved_traces?.[i];
    if (saved != null) lines.push('<p class="small soft">Saved reading ' + saved + ' · the trace column in the readings and decisions downloads</p>');
    node.innerHTML = lines.join('') + sparkline(trends[i].points, row.trigger, agent?.target);
    const formula = $live('formula' + i);
    if (formula) formula.textContent = levelFormula(raw, pot);
  });
}
function pulseText(pulse) {
  if (pulse.kind === 'pulse-end') return 'ran ' + pulse.ms + ' ms · estimated ' + (pulse.estimated_ml == null ? 'unknown' : ml(pulse.estimated_ml));
  if (pulse.kind === 'interrupted') return 'interrupted · volume unknown';
  return 'not started by the Uno · no water';
}
function esc(text) { return String(text).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]); }

// ---------- check a value against the sensor ----------
function setupCheck(i) {
  const box = $live('check' + i);
  if (!box) return;
  box.innerHTML = '<p class="soft" id="formula' + i + '">Waiting for a reading.</p>' +
    '<p class="soft">Check the displayed value another way, for example by weighing the pot or with a handheld meter, and record it.</p>' +
    '<div class="ctl-row"><label>Your reading (%) <input type="number" id="manual' + i + '" min="0" max="100" step="0.1"></label>' +
    '<label>Method <select id="manual-method' + i + '"><option value="weighing">Weighing</option>' +
    '<option value="meter">Handheld meter</option><option value="feel">Finger test</option></select></label>' +
    '<button class="btn" id="manual-save' + i + '">Record check</button></div><p class="soft" id="manual-result' + i + '" role="status"></p>';
  $live('manual-save' + i).onclick = () => {
    const manual = $live('manual' + i).valueAsNumber, row = advice?.result.pots[i];
    if (!Number.isFinite(manual) || manual < 0 || manual > 100) return note('manual-result' + i, 'Enter your reading as 0–100%.');
    if (!frame || row?.level == null) return note('manual-result' + i, 'No valid dashboard value to compare right now.');
    const difference = manual - row.level;
    logEvent('sensor-check', i, {raw: frame.raw[i], dashboard_level: row.level, manual_level: manual, difference,
      method: $live('manual-method' + i).value, dry: settings.pots[i].dry, wet: settings.pots[i].wet}, advice.result.trace ?? null);
    note('manual-result' + i, 'Recorded: dashboard ' + pct(row.level) + ', yours ' + pct(manual) + ' (' +
      (difference >= 0 ? '+' : '') + difference.toFixed(1) + ' points).');
    $live('manual' + i).value = '';
    $live('manual' + i).blur();
  };
}
