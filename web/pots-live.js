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
  deferred: 'deferred to a pot in more need', reserved: 'water reserved for this round', monitoring: 'monitoring', fallback: 'no valid reading', setup: 'not set up yet', 'no crop': 'no crop'};
function showAgents(view) {
  const live = !!view && !preview;
  $live('agent-controls').hidden = $live('agent-messages').hidden = !live;
  positions.forEach((_, i) => { const node = $live('agent' + i); if (node && !live) node.textContent = ''; });
  if (!live) return;
  const control = view.mode === 'control';
  if (document.activeElement !== $live('decider')) $live('decider').value = view.mode;
  const r = view.reservations;
  $live('agent-round').textContent = 'Agent round ' + view.round + ' · next in ' + Math.ceil(view.seconds_to_next_round / 60) +
    ' min · ' + (control ? 'agents decide' : 'advising only') +
    (r ? ' · reservations on time ' + r.on_time + ' of ' + r.closed_slots + ', missed ' + r.missed_slots +
         ', moved ' + r.moves + ', unmet ' + r.unmet : '');
  view.pots.forEach((p, i) => {
    const node = $live('agent' + i);
    if (!node) return;
    const amounts = p.requested_ml || p.allocated_ml ? ' · asked ' + ml(p.requested_ml) + ', given ' + ml(p.allocated_ml) : '';
    const wait = (p.wait_rounds ? ' · waited ' + p.wait_rounds + ' rounds' : '') +
      (p.next_slot ? ' · next ' + ml(p.next_ml) + ' reserved for round ' + p.next_slot : '');
    node.textContent = (control ? 'Agents decide: ' : 'Agents advise: ') + (AGENT_STATE[p.state] || p.state) + amounts + wait +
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
function setupAgents() {
  $live('decider').onchange = async event => {
    const mode = event.target.value;
    if (mode === 'control' && !confirm('Let the agents decide the watering?\n\nOnly do this after a measuring cup check with ' +
        'the agents in control. The 10 mL, 2-second and 5-minute limits and the low-water stop still apply.')) {
      event.target.value = 'advise';
      return;
    }
    try {
      const r = await fetch('/api/pots/mode', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode})});
      if (!r.ok) throw Error((await r.json()).error);
      el('feedback').textContent = mode === 'control' ? 'The agents now decide the watering.' : 'The current rule decides the watering. Agents advise.';
    } catch (e) {
      el('feedback').textContent = 'Could not change who decides: ' + e.message;
      event.target.value = mode === 'control' ? 'advise' : 'control';
    }
    event.target.blur();
    assess();
  };
}
