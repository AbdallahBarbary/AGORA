'use strict';
if (location.pathname === '/pots') window.history.replaceState(null,'','/relay');
const el = id => document.getElementById(id);
const positions = ['North', 'East', 'West', 'South'];
const crops = ['Tomato', 'Lettuce', 'Pepper', 'Wheat'];
// The full FAO-56 list and the groups for unlisted plants come from the server (loadCrops).
let cropNames = [...crops], cropGroups = {};
const OTHER = 'Other…';
function cropOptions(first, selected = '') {
  const names = selected && !cropNames.includes(selected) ? [selected, ...cropNames] : cropNames;
  return '<option value="">' + first + '</option>' + names.map(c => '<option>' + esc(c) + '</option>').join('');
}
function fillRegister() {
  const keep = el('register').value;
  el('register').innerHTML = cropOptions('Look up tag') + '<option>' + OTHER + '</option>';
  el('register').value = keep;
  el('other-group').innerHTML = '<option value="">Closest group…</option>' + Object.entries(cropGroups).map(([g, line]) =>
    '<option value="' + esc(g) + '">' + esc(g) + ' (stress below ' + line + '%)</option>').join('');
}
async function loadCrops() {
  try {
    const r = await fetch('/api/pots/crops'), data = await r.json();
    if (!r.ok) return;
    cropNames = data.crops; cropGroups = data.groups;
    fillRegister();
  } catch { /* The four original crops stay available. */ }
}
const now = () => Math.floor(Date.now() / 1000);
const pct = x => x == null ? '—' : Number(x.toFixed(1)) + '%';
const ml = x => Number(x.toFixed(2)) + ' mL';
const key = 'agora.relay.v1';
let settings = {pots: positions.map(() => ({tests: []}))};
try { settings = JSON.parse(localStorage.getItem(key)) || settings; } catch {}
let serial = null, preview = true, frame = null, advice = null, job = null;
let history = positions.map(() => []), generation = 0;
function save() {
  try { localStorage.setItem(key, JSON.stringify(settings)); return true; }
  catch { el('feedback').textContent = 'Cannot save locally. Pump commands are blocked.'; return false; }
}
function numeric(id) {
  const n = el(id).valueAsNumber;
  return Number.isFinite(n) ? n : null;
}
const calibration = {dry:'Dry ADC', wet:'Drained ADC', capacity_ml:'Span (mL)', rate:'Flow (mL/s)'};
function field(id, label, step = 'any') {
  return '<label>' + label + '<input type="number" id="' + id + '" step="' + step + '"></label>';
}

// Physical tag access is separate from local pot assignment.
let pendingTag = null;
function finishTag(message) {
  clearTimeout(pendingTag?.timer);
  pendingTag = null;
  el('tag-status').textContent = message;
  controls();
}
// Local project defaults. Browser links override these without changing tag memory.
const projectTags = {'599CBDDF':'32'};
function requestTag(linking) {
  if (!serial || !frame || job || frame.running || pendingTag) return;
  const id = el('uid').value.trim().toUpperCase();
  if (linking && !/^[A-Z0-9]{1,32}$/.test(id)) return finishTag('Enter 1–32 letters or digits in Tag ID.');
  if (!paused) el('stop').click();
  el('scan-result').textContent = '';
  if (!linking) el('uid').value = '';
  el('tag-status').textContent = 'Reading keychain…';
  pendingTag = {linking,id,timer:setTimeout(()=>finishTag('No reply. Check the Uno has the UID sketch and read again.'),2500)};
  controls();
  write('TAGUID');
}
el('tag-read').onclick = () => requestTag(false);
el('tag-link').onclick = () => requestTag(true);
function tagReply(line) {
  if (!pendingTag) return;
  const match = /^TAG UID ([A-F0-9]{8}|[A-F0-9]{14}|[A-F0-9]{20})$/.exec(line.trim());
  if (!match) {
    return finishTag(({
      MISSING:'Hold one tag flat on the reader and try again.',
      READER:'Reader not detected. Check 3.3V, GND and SPI wiring with USB disconnected.',
      BUSY:'Wait for the pump to stop.'
    })[line.trim().split(' ')[1]] || 'No valid UID received. Try reading again.');
  }
  const uid = match[1];
  const links = {...projectTags,...settings.tagLinks};
  let id = links[uid] || uid;
  if (pendingTag.linking) {
    id = pendingTag.id;
    if (Object.entries(links).some(([other,value])=>other!==uid && value===id))
      return finishTag('That ID belongs to another keychain. Choose a different ID.');
    if (!confirm('Link keychain '+uid+' to ID '+id+' in this browser? The keychain stays unchanged.'))
      return finishTag('Link cancelled.');
    const old = settings.tagLinks;
    settings.tagLinks = {...old,[uid]:id};
    if (!save()) {
      settings.tagLinks = old;
      return finishTag('Could not save this link in the browser.');
    }
  }
  el('uid').value = id;
  const crop = settings.registry[id]?.crop;
  if (crop) el('register').value = '';
  finishTag('Tag ID '+id+' · UID '+uid+(crop ? ' · '+crop : '')+'. Watering paused.');
}
const assigned = Array(4).fill('');
let paused = false, readyAfter = 0, spent = 0, roundStart = 0;
function settle() { readyAfter = Date.now()+4000; }
function renderLog() {
  const list = el('watering-log');
  list.replaceChildren();
  for (const entry of settings.log) {
    const li = document.createElement('li');
    li.textContent = new Date(entry.time).toLocaleString()+' · '+entry.text;
    list.append(li);
  }
}
function record(i, text) {
  settings.log.unshift({time:Date.now(),text:positions[i]+' / '+el('crop'+i).value+' · '+text});
  settings.log.length = Math.min(settings.log.length,50);
  renderLog();
  save();
}
function automatic() {
  return !paused && Date.now()>=readyAfter && !document.activeElement?.matches('#tags input,#tags select,#pots input,#budget,#tank-ml');
}
function assign(i, uid) {
  const p = settings.pots[i];
  assigned[i] = uid;
  // A different pot at this station needs recalibrating (RELAY.md). Clearing the
  // station or a failed scan (uid '') keeps the calibration for when the pot returns.
  if (uid && p.tag !== uid) {
    p.tag = uid;
    p.dry = p.wet = p.capacity_ml = null;
    delete p.response;
  }
  p.tests = settings.registry[uid]?.tests ?? [];
  history[i] = [];
}
function initReader() {
  el('tags').hidden = false;
  el('station').innerHTML = positions.map((name,i) => '<option value="'+i+'">'+(i+1)+' · '+name+'</option>').join('');
  fillRegister();
  loadCrops();
  const showOther = () => { el('other-crop').hidden = el('register').value !== OTHER; };
  el('register').onchange = showOther;
  el('uid').oninput = () => { settle(); controls(); };
  el('station').onchange = () => { el('uid').value=''; el('uid').focus(); };
  function update(clear) {
    settle();
    if (job || pendingTag) return;
    const i = Number(el('station').value);
    const uid = el('uid').value.trim().toUpperCase();
    let choice = el('register').value, group = '';
    if (choice === OTHER && !clear) {
      choice = el('other-name').value.trim().slice(0, 40);
      group = el('other-group').value;
      if (!choice || !group) {
        el('scan-result').textContent = 'Type the plant’s name and choose the closest group.';
        return;
      }
    }
    const note = el('scan-result');
    const registry = preview ? practice : settings.registry;
    if (!clear && !/^[A-Z0-9]{1,32}$/.test(uid)) {
      if (!preview) { assign(i,''); drawCards(); controls(); assess(); }
      note.textContent = 'Scan a valid ID (1–32 letters or digits).'; return;
    }
    const found = registry[uid];
    if (!clear && (!found && !choice || found && choice && found.crop !== choice)) {
      if (!preview) { assign(i,''); drawCards(); controls(); assess(); }
      note.textContent = found ? 'Tag already registered. Select Look up tag and scan again.' :
        'Unknown tag. Select its crop and press Assign tag again.';
      return;
    }
    if (!clear && !found) registry[uid] = group ? {crop:choice,group,tests:[]} : {crop:choice,tests:[]};
    if (!clear) {
      const old = assigned.indexOf(uid);
      if (old >= 0 && old !== i) {
        if (preview) { assigned[old]=''; el('crop'+old).value=''; }
        else assign(old,'');
      }
    }
    const id = clear ? '' : uid;
    if (preview) {
      assigned[i] = id;
      if (!clear) el('crop'+i).innerHTML = cropOptions('Confirm crop…', registry[id].crop);
      el('crop'+i).value = clear ? '' : registry[id].crop;
      positions.forEach((_,j) => { el('tag'+j).textContent = assigned[j]; });
    } else {
      assign(i,id);
      if (!save()) assigned.fill('');
      drawCards();
      controls();
    }
    note.textContent = (preview ? 'Practice only · ' : '') + positions[i] +
      (clear ? ' cleared.' : ' · '+ registry[id].crop+' · '+uid);
    el('register').value = el('uid').value = el('other-name').value = '';
    showOther();
    el('uid').blur();
    assess();
  }
  const practice = {};
  el('scan').onsubmit = e => { e.preventDefault(); update(false); };
  el('remove').onclick = () => update(true);
}
// The Uno reported a reading after our command without starting the pump, so no water
// ran (for example it had moved on to a newer reading, or its own pause had not ended).
// Undo the bookkeeping and allow a retry, but lock after three refusals in a row.
const MAX_REFUSALS = 3;
function notStarted() {
  const p = job;
  job = null;
  const pot = settings.pots[p.i], tag = settings.registry[assigned[p.i]];
  if (p.undo.potLast === undefined) delete pot.last_water_s; else pot.last_water_s = p.undo.potLast;
  if (tag) { if (p.undo.tagLast === undefined) delete tag.last; else tag.last = p.undo.tagLast; }
  if (p.undo.response === undefined) delete pot.response; else pot.response = p.undo.response;
  spent = Math.max(0, spent - p.amount);
  roundStart = p.undo.roundStart;
  refusals++;
  settings.locked = refusals >= MAX_REFUSALS;
  logEvent('not-started',p.i,{pulse_ms:p.ms,refusals,locked:settings.locked},p.trace);
  write('STOP');
  record(p.i,p.reason+' · Not started by the Uno · no water'+
    (settings.locked ? ' · refused '+MAX_REFUSALS+' times in a row, check the Uno before retrying' : ''));
  el('feedback').textContent = positions[p.i] + (settings.locked ?
    ' · the Uno refused '+MAX_REFUSALS+' pulses in a row. Check the float, probe and USB before continuing.' :
    ' · the Uno did not start this pulse, so no water ran. AGORA will try again.');
  settle(); save(); controls();
}
function endPulse(ok) {
  const p = job;
  if (!p) return;
  job = null;
  refusals = 0;
  settings.locked = !ok;
  if (p.manual) {
    const message = ok ? 'Pump 1 test pulse complete. Check the cup for water and confirm flow stopped.' :
      'Pump 1 test interrupted. Inspect the pump and float.';
    record(0,message);
    el('feedback').textContent = message+' Automatic watering remains paused.';
    save(); controls(); assess(); return;
  }
  logEvent(ok ? 'pulse-end' : 'interrupted',p.i,{pulse_ms:p.ms,estimated_ml:ok ? p.amount : null,planned_ml:p.amount,
    result:ok ? 'complete' : 'stopped by the Uno'},p.trace);
  record(p.i,p.reason+' · '+(ok ? 'Pump ran '+p.ms+' ms · estimated '+ml(p.amount) : 'Interrupted · volume unknown'));
  el('feedback').textContent = positions[p.i] + (ok ?
    ' · pulse complete. Estimated ' + ml(p.amount) + '. Check soil again after five minutes.' :
    ' · stopped early. Inspect before retrying.');
  save(); controls(); assess();
}

function drawCards() {
  el('pots').innerHTML = positions.map((zone, i) => `
    <article class="card" id="pot${i}">
      <div class="card-head"><h2>${zone}<span>Pot ${i + 1} · A${i} / D${2 + i}</span></h2>
        <span id="tag${i}"></span><select aria-label="Confirm crop for pot ${i + 1}" id="crop${i}">
          ${cropOptions('Confirm crop…', preview ? crops[i] : settings.registry[assigned[i]]?.crop)}
        </select>
      </div>
      <div class="station-meta" id="station-meta${i}" role="group" aria-label="Station assignment, calibration, sensor and dose status"></div>
      <div class="card-head"><strong class="value" id="level${i}">—</strong><span class="soft" id="line${i}"></span></div>
      <div class="bar"><span id="fill${i}"></span><i id="mark${i}"></i></div>
      <div class="metrics">
        <div><small>In one hour</small><strong id="forecast${i}">—</strong></div>
        <div><small>Requested</small><strong id="request${i}">—</strong></div>
        <div><small>Allocated</small><strong id="allocated${i}">—</strong></div>
      </div>
      <p id="reason${i}"></p><p class="observation" id="seen${i}"></p>
      <p class="observation" id="response${i}"></p>
      <p class="observation agent-advice" id="agent${i}"></p>
      <div class="live-card" id="live${i}"></div>
      ${preview ? '<div class="ctl-row">' + field('sample'+i,'Sample moisture %',1) + '</div>' :
        `<details class="disclosure"><summary>Calibrate pot · <span id="raw${i}">Waiting</span></summary>
          <div class="ctl-row">${Object.entries(calibration).map(([k,v]) => field(k+i,v)).join('')}</div>
          <p>Enter two probe references, the measured water difference between them, and this line’s measured flow. An empty field blocks watering.</p>
        </details>
        <details class="disclosure"><summary>Soil tests and trends</summary>
          <p>Use a separate test kit and the same sampling method each time. EC measures conductivity.</p>
          <div class="ctl-row">${field('ph'+i,'pH')}${field('ec'+i,'EC (mS/cm)')}
            <button class="btn" id="add${i}">Record</button></div>
          <p id="tests${i}"></p><p id="trend${i}"></p>
        </details>
        <details class="disclosure"><summary>Check this value</summary><div id="check${i}"></div></details>`}
    </article>`).join('');
  positions.forEach((_, i) => {
    const pot = settings.pots[i];
    el('crop'+i).value = preview ? crops[i] : '';
    el('tag'+i).textContent = assigned[i];
    if (!preview) {
      el('crop'+i).value = settings.registry[assigned[i]]?.crop || '';
      el('crop'+i).disabled = true;
    }
    el('crop'+i).onchange = () => { history[i] = []; assess(); };
    if (preview) {
      el('sample'+i).value = [65,68,80,80][i];
      el('sample'+i).oninput = assess;
    } else {
      for (const name in calibration) {
        const input = el(name+i);
        input.value = pot[name] ?? '';
        input.oninput = () => {
          pot[name] = numeric(name+i);
          history[i] = [];
          if (name !== 'rate') delete pot.response;
          save(); assess();
        };
      }
      const log = () => {
        el('trend'+i).textContent = soilTrend(pot.tests);
        el('tests'+i).textContent = pot.tests.slice(-4).map(t =>
          new Date(t.time).toLocaleDateString() + ' · pH ' + t.ph + ' · EC ' + t.ec + ' mS/cm').reverse().join(' / ') || 'No soil tests recorded.';
      };
      log();
      setupCheck(i);
      el('add'+i).onclick = () => {
        const ph = numeric('ph'+i), ec = numeric('ec'+i);
        if (ph == null || ec == null || ph < 0 || ph > 14 || ec < 0) {
          el('tests'+i).textContent = 'Enter a pH from 0 to 14 and nonnegative EC.'; return;
        }
        pot.tests.push({time:Date.now(), ph, ec});
        save(); log();
      };
    }
  });
  updateStationMeta();
  el('pump-controls').hidden = preview;
}
// Experimental one-day extrapolation from recent tests of the same pot.
// Use at most one reading per day so repeated clicks cannot create a trend.
function soilTrend(tests) {
  const day = 86400000;
  const latest = tests.at(-1);
  const recent = [];
  for (const t of tests.slice().reverse()) {
    if (Date.now()-t.time > day*8) break;
    if (!recent.length || recent.at(-1).time-t.time >= day*.8) recent.push(t);
  }
  if (recent.length < 3 || Date.now()-latest.time > day) {
    return 'Record at least three recent daily tests for a next-day estimate.';
  }
  const offsets = recent.map(t => (t.time-latest.time)/day);
  const average = offsets.reduce((a,b) => a+b,0)/offsets.length;
  const spread = offsets.reduce((s,x) => s + (x-average)**2,0);
  const estimate = key => latest[key] + recent.reduce((s,t,i) =>
    s + (offsets[i]-average)*(t[key]-latest[key]),0)/spread;
  const ph = estimate('ph'), ec = estimate('ec');
  if (ph<0 || ph>14 || ec<0) return 'Check test consistency before estimating a trend.';
  return 'If the trend continues for one day · pH ' + ph.toFixed(1) + ' · EC ' + ec.toFixed(2) +
    ' mS/cm. Experimental estimate only. Repeat the test before acting.';
}

// Judge the rise against what the dose should cause. A dose too small to measure is
// recorded as inconclusive instead of locking the pumps. Older records without an
// expected rise keep the original 2-point rule.
const MEASURABLE_RISE = 2;
function followUp(check) {
  const change = check.after - check.before, expected = check.expected;
  if (!Number.isFinite(expected)) return change >= MEASURABLE_RISE ? 'rose' : 'weak';
  if (expected < MEASURABLE_RISE) return change >= expected / 2 ? 'rose' : 'small';
  return change >= Math.max(1, expected / 2) ? 'rose' : 'weak';
}
const FOLLOW_UP = {
  rose: [' · moisture rose', 'Moisture rose at this probe.'],
  weak: [' · inspect before retrying', 'No clear rise. Check the tube and sensor before repeating.'],
  small: [' · dose too small to measure, no lock', 'The dose was too small to measure reliably at this probe.'],
};
function showResponse(i, row) {
  const p = settings.pots[i], check = p.response;
  if (!check || check.crop !== row.crop) return '';
  const age = now() - p.last_water_s;
  if (age < 300) return 'Waiting for water to soak in. Check again in ' + Math.ceil((300-age)/60) + ' min.';
  if (check.after == null && age <= 900 && row.level != null) {
    check.after = row.level;
    const verdict = followUp(check);
    if (verdict === 'weak') settings.locked = true;
    logEvent('follow-up',i,{before:check.before,after:check.after,expected:check.expected ?? null,verdict,
      seconds_after:age},check.trace ?? null);
    record(i,'Follow-up '+pct(check.before)+' → '+pct(check.after)+
      (Number.isFinite(check.expected) ? ' (expected +'+check.expected.toFixed(1)+')' : '')+FOLLOW_UP[verdict][0]);
    save();
  }
  if (check.after == null && !check.missed) {
    check.missed = true;
    settings.locked = true;
    logEvent('follow-up',i,{before:check.before,after:null,expected:check.expected ?? null,verdict:'missing'},check.trace ?? null);
    record(i,'Missing follow-up · inspect before retrying');
  }
  if (check.after == null) return 'No valid follow-up reading in the 5–15 minute window.';
  return 'Last pulse · ' + pct(check.before) + ' → ' + pct(check.after) + ' · ' + FOLLOW_UP[followUp(check)][1];
}
function showDecision(result) {
  result.pots.forEach((p,i) => {
    if (!preview) el('response'+i).textContent = showResponse(i,p);
    el('level'+i).textContent = pct(p.level);
    el('line'+i).textContent = 'Stress line ' + pct(p.trigger);
    el('fill'+i).style.width = (p.level ?? 0) + '%';
    el('mark'+i).hidden = p.trigger == null;
    el('mark'+i).style.left = (p.trigger ?? 0) + '%';
    el('forecast'+i).textContent = pct(p.forecast);
    el('request'+i).textContent = ml(p.requested_ml);
    el('allocated'+i).textContent = ml(p.allocated_ml);
    el('reason'+i).textContent = p.status + (p.hours_to_stress > 0 && p.hours_to_stress <= 4
      ? ' · At stress in about ' + Math.round(p.hours_to_stress * 60) + ' min' : '');
    el('pot'+i).dataset.first = String(i === result.next);
  });
  // Display only. A problem here must never stop the advice, and so the watering.
  try { showAgents(result.agents); } catch (e) { console.error('Agent display failed', e); }
  try { showLive(result); } catch (e) { console.error('Card details failed', e); }
  const i = result.next;
  el('priority').textContent = i === null ? 'No dose authorized' :
    'First · ' + positions[i] + ' / ' + result.pots[i].crop + ' · ' + ml(result.pots[i].allocated_ml);
  updateStationMeta();
}
function updateStationMeta() {
  positions.forEach((_,i) => {
    const p = settings.pots[i] || {};
    const calibrated = [p.dry,p.wet,p.capacity_ml,p.rate].every(Number.isFinite) &&
      Math.abs(p.dry-p.wet) >= 50 && p.capacity_ml > 0 && p.rate >= .2 && p.rate <= 60;
    const row = el('station-meta'+i);
    if (!row) return;
    if (preview) {
      row.innerHTML = '<span class="station-state sample-state">Sample input</span><span class="station-detail">No physical sensor or pump status</span>';
      return;
    }
    const tag = assigned[i];
    const followup = p.response?.after != null
      ? 'Follow-up ' + pct(p.response.before) + ' → ' + pct(p.response.after)
      : p.last_water_s ? 'Pulse recorded · follow-up pending' : 'No pulse recorded';
    row.innerHTML = `<span class="station-state ${tag ? 'assigned-state' : 'pending-state'}">${tag ? 'Tag assigned' : 'No tag assigned'}</span>
      <span class="station-state ${calibrated ? 'assigned-state' : 'pending-state'}">${calibrated ? 'Calibrated' : 'Calibration needed'}</span>
      <span class="station-detail">${p.rate >= .2 && p.rate <= 60 ? 'Pump flow ' + Number(p.rate).toFixed(1) + ' mL/s' : 'Pump flow not set'}</span>
      <span class="station-detail">${frame ? 'A' + i + ' · ADC ' + frame.raw[i] + ' · read ' + new Date(frame.time).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'}) : 'Waiting for valid sensor frame'}</span>
      <span class="station-detail">Dose · ${job?.i === i ? 'pulse running' : settings.locked ? 'paused for inspection' : followup}</span>`;
  });
}
function budget() {
  const limit = Math.max(0,Math.min(40,numeric('budget') ?? 0));
  if (Date.now()-roundStart >= 300000) { spent = 0; roundStart = 0; }
  return preview ? limit : frame?.wet ? Math.max(0,limit-spent) : 0;
}

async function assess() {
  const seq = ++generation;
  advice = null;
  if (!preview && (!frame || job)) return;
  const stamp = now();
  const pots = positions.map((_,i) => {
    const crop = el('crop'+i).value;
    if (preview) {
      const level = numeric('sample'+i);
      const raw = level == null ? null : Math.round(900 - 5*level);
      // Clearly labelled sample trace, never persisted or copied into live mode.
      const past = raw >= 415 ? [[stamp-1800,raw-15],[stamp-900,raw-8]] : [];
      return {crop, raw, dry:900, wet:400, capacity_ml:200, history:past};
    }
    const p = settings.pots[i], raw = frame.raw[i];
    const valid = raw > 0 && raw < 1023 && raw >= Math.min(p.dry,p.wet) && raw <= Math.max(p.dry,p.wet);
    if (!valid) history[i] = [];
    else if (stamp - (history[i].at(-1)?.[0] ?? 0) >= 60) {
      history[i].push([stamp,raw]);
      history[i] = history[i].slice(-241);
    }
    return {crop,crop_group:settings.registry[assigned[i]]?.group,raw,dry:p.dry,wet:p.wet,capacity_ml:p.capacity_ml,last_water_s:Math.max(p.last_water_s || 0, settings.registry[assigned[i]]?.last || 0),history:history[i]};
  });
  try {
    const body = JSON.stringify({pots,now:stamp,budget_ml:budget(),budget_limit_ml:Math.max(0,Math.min(40,numeric('budget') ?? 0)),
        source:preview?'sample':'live',session:liveSession});
    // A busy computer can lose the answer; give up on it after 8 s and ask once more.
    let r;
    for (let attempt = 0; ; attempt++) {
      try {
        r = await fetch('/api/pots',{method:'POST',headers:{'Content-Type':'application/json'},body,signal:AbortSignal.timeout(8000)});
        break;
      } catch (e) { if (attempt >= 1 || seq !== generation) throw e; }
    }
    if (!r.ok) throw Error();
    const result = await r.json();
    if (seq !== generation) return;
    showDecision(result);
    showRecording(result.recording);
    advice = {result,pots,time:Date.now()};
    pulseOnNextFrame = !preview && !!plan();   // sent from receive() when the next reading arrives
    controls();
  } catch {
    if (seq === generation) el('priority').textContent = 'Manager unavailable. Check the local server.';
  }
}

// The browser may authorize one pulse only. The board independently checks
// the float switch, cooldown, sequence and maximum time.
// The Uno accepts a pulse only while the reading it names is still its latest
// (a new one every 250 ms), so a pulse is sent straight after a fresh reading.
const FRESH_FRAME_MS = 60;
// The page and the Uno time the 5-minute wait separately. Wait 10 s longer here so
// the Uno's own wait has ended (whole-second timestamps, a slightly slow clock).
const REPEAT_WAIT_MS = 310000;
let holdNote = '', pulseOnNextFrame = false, refusals = 0;
function plan(fresh = false) {
  holdNote = '';
  if (!serial || !frame || Date.now()-frame.time > (fresh ? FRESH_FRAME_MS : 900) || job || frame.running || settings.locked || document.hidden) return null;
  const i = advice?.result.next;
  if (i == null || !frame.wet || Date.now()-advice.time > 2500) return null;
  const p = advice.pots[i], rate = settings.pots[i].rate;
  if (Math.abs(frame.raw[i]-p.raw) > 3 || frame.raw[i] < Math.min(p.dry,p.wet) ||
      frame.raw[i] > Math.max(p.dry,p.wet) || frame.raw[i] <= 0 || frame.raw[i] >= 1023 ||
      el('crop'+i).value !== p.crop || !Number.isFinite(rate) || rate < 0.2 || rate > 60) return null;
  const last = 1000*Math.max(settings.pots[i].last_water_s || 0, settings.registry[assigned[i]]?.last || 0);
  if (Date.now()-last < REPEAT_WAIT_MS) {
    holdNote = positions[i]+' · waiting a few more seconds for the Uno’s 5-minute pause.';
    return null;
  }
  const dose = Math.min(advice.result.pots[i].allocated_ml, budget(), 10);
  const ms = Math.min(2000, Math.floor(1000*dose/rate));
  if (ms < 200 && dose > 0) holdNote = positions[i]+' · '+ml(dose)+' is less than this pump’s shortest pulse ('+
    ml(rate*.2)+'). Pump stays off.';
  if (el('uid').value || !assigned[i] || ms < 200 || !automatic()) return null;
  return {i,ms,amount:ms*rate/1000};
}
function testBlock() {
  if (!serial || !frame) return 'Connect the Uno to test.';
  if (job) return job.manual ? 'Testing Pump 1…' : 'Wait for watering to finish.';
  if (frame.running || pendingTag) return 'Wait for the current operation to finish.';
  if (!frame.wet) return 'Low water or float disconnected. Test blocked.';
  if (settings.locked) return 'Inspect the previous pulse before testing.';
  if (!paused) return 'Click Pause / stop before testing.';
  if (document.hidden || Date.now()-frame.time > 900) return 'Waiting for live readings.';
  if (serial.cooldown == null) return 'Update the Uno sketch for manual tests.';
  const seconds = Math.max(serial.cooldown, (settings.pots[0].last_water_s || 0)+300-now());
  if (seconds > 0) return 'Pump 1 cooldown · '+seconds+' s remaining';
  return '';
}
function testControls() {
  const block = testBlock();
  if (block) el('test-ready').checked = false;
  el('test-confirm').hidden = !!block;
  el('test1').disabled = !!block || !el('test-ready').checked;
  el('test-hint').textContent = block || 'North · D2 · No soil reading required. Five-minute cooldown.';
  el('stop').textContent = job?.manual ? 'Stop test' : paused ? 'Resume automatic watering' : 'Pause / stop';
}
el('test-ready').onchange = testControls;
el('test1').onclick = () => {
  if (testBlock() || !el('test-ready').checked) return;
  // Send once on the next fresh frame, avoiding a stale frame ID near a boundary.
  job = {manual:true, i:0, ms:1000, start:Date.now(), token:null};
  generation++;
  advice = null;
  el('feedback').textContent = 'Waiting for the next live reading…';
  controls();
};
function controls() {
  testControls();
  if (preview) return;
  document.querySelectorAll('#setup input, #pots input, #pots select, #budget, #tank-ml, #tank-set').forEach(input => {
    input.disabled = !!job;
  });
  positions.forEach((_,i) => el('crop'+i).disabled = true);
  document.querySelectorAll('#tags input,#tags select,#tags button').forEach(node => node.disabled = !!job || !!pendingTag);
  el('tag-read').disabled = el('tag-link').disabled = !serial || !frame || !!frame.running || !!job || !!pendingTag;
  el('stop').disabled = !!pendingTag && paused;
  el('review').hidden = !settings.locked || !!job;
  el('permit').textContent = job ? 'Checking pulse…' :
    settings.locked ? 'Check the last pulse before continuing.' :
    paused ? 'Paused' : !frame?.wet ? 'Low water or disconnected float. Pumps off.' :
      !automatic() ? 'Waiting for setup to finish.' : holdNote || 'Automatic · monitoring calibrated stations';
}
function write(command) {
  const link = serial;
  if (link) link.writer.write(new TextEncoder().encode(command+'\n')).catch(() => disconnect(link));
}
function stop(message) {
  if (serial && frame) write('STOP');
  if (job) {
    logEvent('interrupted',job.i,{pulse_ms:job.ms,estimated_ml:null,planned_ml:job.amount,result:message},job.trace);
    record(job.i,message+' Volume unknown. Inspect the line.');
    job = null;
    el('feedback').textContent = message + ' Withdrawal unverified. Inspect the line before retrying.';
  }
  controls();
}
function startPulse() {
  const p = plan(true);
  if (!p) return;
  const row = advice.result.pots[p.i];
  const adviceReason = pct(row.level)+' vs '+pct(row.trigger)+' stress line · '+row.status+' · requested '+ml(row.requested_ml)+' · allocated '+ml(row.allocated_ml);
  // Kept so a pulse the Uno never starts can be undone without a lock.
  const undo = {potLast:settings.pots[p.i].last_water_s, tagLast:settings.registry[assigned[p.i]].last,
                response:settings.pots[p.i].response, roundStart};
  settings.locked = true;
  settings.pots[p.i].last_water_s = now();
  settings.registry[assigned[p.i]].last = now();
  settle();
  // Expected rise in moisture points from the estimated volume and this pot's calibrated span.
  const trace = advice.result.trace ?? null;
  settings.pots[p.i].response = {crop:advice.pots[p.i].crop,before:advice.result.pots[p.i].level,
                                 expected:100*p.amount/advice.pots[p.i].capacity_ml,trace};
  if (!save()) { controls(); return; }
  history[p.i] = [];
  job = {...p, start:Date.now(),
    crop:advice.pots[p.i].crop};
  generation++;
  advice = null;
  if (!roundStart) roundStart = Date.now();
  spent += p.amount;
  job.token = frame.id;
  job.reason = adviceReason;
  job.undo = undo;
  job.started = false;
  job.trace = trace;
  logEvent('pulse-start',p.i,{crop:job.crop,pulse_ms:p.ms,estimated_ml:p.amount,flow_ml_s:settings.pots[p.i].rate,
    frame:frame.id,level:row.level,requested_ml:row.requested_ml,allocated_ml:row.allocated_ml,reason:row.status},trace);
  el('feedback').textContent = 'Requested a pulse at '+positions[p.i]+'. Watch the outlet.';
  write('PULSE ' + frame.id + ' ' + (p.i+1) + ' ' + p.ms);
  controls();
};
el('stop').onclick = () => {
  if (job?.manual) { stop('Pump 1 test stopped.'); return; }
  paused = !paused;
  el('stop').textContent = paused ? 'Resume automatic watering' : 'Pause / stop';
  settle();
  if (!paused) { controls(); assess(); return; }
  stop('Stopped.');
};
el('review').onclick = () => {
  if (job || frame?.running) return;
  settings.locked = false;
  el('feedback').textContent = 'Inspection acknowledged. Cooldowns still apply.';
  save(); assess();
};
function parseFrame(line) {
  const a = line.trim().split(' ');
  if (a.length !== 8 || a.shift() !== 'RELAY' || !a.every(s => /^[0-9]{1,5}$/.test(s))) return null;
  const [id,n,e,w,s,wet,running] = a.map(Number);
  const raw = [n,e,w,s];
  if (!id || id > 65535 || raw.some(r => r > 1023) || wet > 1 || running > 4) return null;
  return {id,raw,wet,running,time:Date.now()};
}
function receive(line) {
  const testStatus = /^TEST1 (\d{1,3})$/.exec(line.trim());
  if (testStatus && serial) { serial.cooldown = Number(testStatus[1]); return; }
  if (line.startsWith('TAG ')) return tagReply(line);
  if (job && line.startsWith('END ')) {
    const [_,token,pin,result] = line.trim().split(' ');
    if (+token === job.token && +pin === job.i+1) endPulse(result === 'OK');
    return;
  }
  const f = parseFrame(line);
  if (!f || (frame && f.id <= frame.id && !(frame.id > 65520 && f.id < 16))) return;
  const first = !frame;
  if (frame && frame.wet !== f.wet) logEvent(f.wet ? 'float-ok' : 'float-low',null,{frame:f.id});
  frame = f;
  el('mode').textContent = 'Live frame verified';
  el('mode').classList.add('live');
  f.raw.forEach((v,i) => { el('raw'+i).textContent = 'ADC ' + v; });
  el('connection').textContent = 'Verified live data · valid moisture frame received from AgoraRelay.';
  el('tank').textContent = f.wet ? 'Water above float' : 'Water low or float disconnected';
  updateStationMeta();
  if (!f.wet) settle();
  if (job) {
    if (job.manual && job.token === null) {
      if (!paused || !f.wet || f.running || document.hidden || serial.cooldown !== 0 ||
          Date.now()-job.start > 800 || settings.locked) {
        job = null;
        el('feedback').textContent = 'Test cancelled before start. Check the float and connection.';
      } else {
        settings.locked = true;
        settings.pots[0].last_water_s = now();
        if (save()) {
          job.token = f.id;
          job.start = Date.now();
          el('feedback').textContent = 'Pump 1 test requested. Watch the outlet.';
          write('TEST1 '+f.id);
        } else job = null;
      }
    } else {
      if (f.running === job.i+1) job.started = true;
      // Only automatic doses have a reservation and an undo record.
      if (!job.manual && !job.started && !f.running && f.id !== job.token) notStarted();
      else if (!f.wet || Date.now()-job.start > job.ms+900 || (f.running && f.running !== job.i+1)) stop('Pulse interrupted.');
      else if (f.running) write('KEEP');
    }
  } else if (first) assess();
  else if (pulseOnNextFrame) { pulseOnNextFrame = false; startPulse(); }
  controls();
}
async function disconnect(link) {
  if (!link || link !== serial) return;
  stop('USB connection lost.');
  logEvent('usb-lost',null,{});
  serial = null;
  frame = advice = null;
  finishTag('Disconnected. Reconnect and read the tag to check its contents.');
  generation++;
  el('connect').disabled = true;
  el('mode').classList.remove('live');
  el('mode').textContent = 'Offline';
  el('connection').textContent = 'Disconnected. Connect the matching Uno sketch, or reload for sample readings.';
  el('priority').textContent = 'No live decision';
  el('tank').textContent = '';
  assigned.fill('');
  drawCards(); controls();
  try { await link.reader.cancel(); } catch {}
  try { link.reader.releaseLock(); } catch {}
  try { link.writer.releaseLock(); } catch {}
  try { await link.port.close(); } catch {}
  el('connect').textContent = 'Connect Uno · automatic';
  el('connect').disabled = false;
}
el('connect').onclick = async () => {
  if (serial) return disconnect(serial);
  el('connect').disabled = true;
  let port;
  try {
    port = await navigator.serial.requestPort();
    await port.open({baudRate:115200});
  } catch (e) {
    if (e.name !== 'NotFoundError') el('connection').textContent = 'Could not open the Uno. Close Serial Monitor and retry.';
    el('connect').disabled = false;
    return;
  }
  const link = {port,reader:port.readable.getReader(),writer:port.writable.getWriter(),start:Date.now()};
  serial = link;
  preview = false;
  assigned.fill('');
  el('scan').reset();
  el('tag-status').textContent = 'Hold one keychain on the reader and click Read tag. To give it a local ID, enter the ID and click Link ID.';
  settle();
  el('scan-result').textContent = 'Scan the real pots now.';
  generation++;
  advice = null;
  history = positions.map(() => []);
  el('connect').disabled = false;
  el('connect').textContent = 'Disconnect';
  el('connection').textContent = 'Waiting for the Uno to start…';
  el('mode').textContent = 'Connecting';
  el('tank').textContent = el('priority').textContent = '';
  drawCards(); controls();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (link === serial) {
      const {done,value} = await link.reader.read();
      if (done || link !== serial) break;
      buffer += decoder.decode(value,{stream:true});
      const lines = buffer.split('\n');
      buffer = lines.pop();
      if (buffer.length > 128) break;
      // The Uno can send old frame IDs before opening USB serial resets it.
      // Drain those bytes during startup so the reset starts a fresh sequence.
      if (Date.now()-link.start >= 1800) {
        for (const line of lines) receive(line);
      }
    }
  } finally { await disconnect(link); }
};
setInterval(() => {
  if (!serial) return;
  if (frame ? Date.now()-frame.time > 1200 : Date.now()-serial.start > 8000) disconnect(serial);
  else if (!job && frame) assess();
},1200);
window.addEventListener('pagehide', () => disconnect(serial));
document.addEventListener('visibilitychange', () => { if (document.hidden && job) stop('Tab hidden.'); });
settings.registry ||= {};
settings.log ||= [];
el('stop').textContent = 'Pause / stop';
el('connect').textContent = 'Connect Uno · automatic';
el('tags').insertAdjacentHTML('beforeend','<strong>Automatic watering starts after a live scan and calibration. Pause before moving pots. Keep this tab visible.</strong>');
el('manager-pots').insertAdjacentHTML('afterend','<section class="card"><h2>Watering log</h2><p class="soft">Last 50 results on this browser. Volumes are estimated from pump time.</p><ol id="watering-log"></ol></section>');
renderLog();
document.addEventListener('input',settle);
document.addEventListener('focusout',settle);
initReader();
setupRecording();
setupAgents();
el('budget').oninput = assess;
drawCards();
el('tank').textContent = 'Sample readings · no pump commands';
if (!navigator.serial) {
  el('connect').disabled = true;
  el('connection').textContent = 'Preview only. For USB use desktop Chrome or Edge on this computer.';
}
assess();
setupPotVision(el('vision'), ({index,crop,note}) => {
  el('seen'+index).textContent = (crop ? 'Possible ' + crop : 'No confident match') + ' · ' + note;
});
