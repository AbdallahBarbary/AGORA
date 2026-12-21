'use strict';
if (location.pathname === '/pots') window.history.replaceState(null,'','/relay');
const el = id => document.getElementById(id);
const positions = ['North', 'East', 'West', 'South'];
const crops = ['Tomato', 'Lettuce', 'Pepper', 'Wheat'];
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
  return !paused && Date.now()>=readyAfter && !document.activeElement?.matches('#tags input,#tags select,#pots input,#budget');
}
function assign(i, uid) {
  const p = settings.pots[i];
  assigned[i] = uid;
  if (p.tag !== uid) {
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
  el('register').innerHTML = '<option value="">Look up tag</option>'+crops.map(c=>'<option>'+c+'</option>').join('');
  el('uid').oninput = () => { settle(); controls(); };
  el('station').onchange = () => { el('uid').value=''; el('uid').focus(); };
  function update(clear) {
    settle();
    if (job || pendingTag) return;
    const i = Number(el('station').value);
    const uid = el('uid').value.trim().toUpperCase();
    const choice = el('register').value;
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
    if (!clear && !found) registry[uid] = {crop:choice,tests:[]};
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
    el('register').value = el('uid').value = '';
    el('uid').blur();
    assess();
  }
  const practice = {};
  el('scan').onsubmit = e => { e.preventDefault(); update(false); };
  el('remove').onclick = () => update(true);
}
function endPulse(ok) {
  const p = job;
  if (!p) return;
  job = null;
  settings.locked = !ok;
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
          <option value="">Confirm crop…</option>${crops.map(c => '<option>' + c + '</option>').join('')}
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
        </details>`}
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

function showResponse(i, row) {
  const p = settings.pots[i], check = p.response;
  if (!check || check.crop !== row.crop) return '';
  const age = now() - p.last_water_s;
  if (age < 300) return 'Waiting for water to soak in. Check again in ' + Math.ceil((300-age)/60) + ' min.';
  if (check.after == null && age <= 900 && row.level != null) {
    check.after = row.level;
    if (check.after - check.before < 2) settings.locked = true;
    record(i,'Follow-up '+pct(check.before)+' → '+pct(check.after)+(settings.locked ? ' · inspect before retrying' : ' · moisture rose'));
    save();
  }
  if (check.after == null && !check.missed) {
    check.missed = true;
    settings.locked = true;
    record(i,'Missing follow-up · inspect before retrying');
  }
  if (check.after == null) return 'No valid follow-up reading in the 5–15 minute window.';
  const change = check.after - check.before;
  return 'Last pulse · ' + pct(check.before) + ' → ' + pct(check.after) + ' · ' +
    (change >= 2 ? 'Moisture rose at this probe.' : 'No clear rise. Check the tube and sensor before repeating.');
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
    return {crop,raw,dry:p.dry,wet:p.wet,capacity_ml:p.capacity_ml,last_water_s:Math.max(p.last_water_s || 0, settings.registry[assigned[i]]?.last || 0),history:history[i]};
  });
  try {
    const r = await fetch('/api/pots',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({pots,now:stamp,budget_ml:budget()})});
    if (!r.ok) throw Error();
    const result = await r.json();
    if (seq !== generation) return;
    showDecision(result);
    advice = {result,pots,time:Date.now()};
    if (!preview && plan()) startPulse();
    controls();
  } catch {
    if (seq === generation) el('priority').textContent = 'Manager unavailable. Check the local server.';
  }
}

// The browser may authorize one pulse only. The board independently checks
// the float switch, cooldown, sequence and maximum time.
function plan() {
  if (!serial || !frame || Date.now()-frame.time > 900 || job || frame.running || settings.locked || document.hidden) return null;
  const i = advice?.result.next;
  if (i == null || !frame.wet || Date.now()-advice.time > 2500) return null;
  const p = advice.pots[i], rate = settings.pots[i].rate;
  if (Math.abs(frame.raw[i]-p.raw) > 3 || frame.raw[i] < Math.min(p.dry,p.wet) ||
      frame.raw[i] > Math.max(p.dry,p.wet) || frame.raw[i] <= 0 || frame.raw[i] >= 1023 ||
      el('crop'+i).value !== p.crop || !Number.isFinite(rate) || rate < 0.2 || rate > 60) return null;
  const dose = Math.min(advice.result.pots[i].allocated_ml, budget(), 10);
  const ms = Math.min(2000, Math.floor(1000*dose/rate));
  if (el('uid').value || !assigned[i] || ms < 200 || !automatic()) return null;
  return {i,ms,amount:ms*rate/1000};
}
function controls() {
  if (preview) return;
  document.querySelectorAll('#setup input, #pots input, #pots select, #budget').forEach(input => {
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
      !automatic() ? 'Waiting for setup to finish.' : 'Automatic · monitoring calibrated stations';
}
function write(command) {
  const link = serial;
  if (link) link.writer.write(new TextEncoder().encode(command+'\n')).catch(() => disconnect(link));
}
function stop(message) {
  if (serial && frame) write('STOP');
  if (job) {
    record(job.i,message+' Volume unknown. Inspect the line.');
    job = null;
    el('feedback').textContent = message + ' Withdrawal unverified. Inspect the line before retrying.';
  }
  controls();
}
function startPulse() {
  const p = plan();
  if (!p) return;
  const row = advice.result.pots[p.i];
  const adviceReason = pct(row.level)+' vs '+pct(row.trigger)+' stress line · '+row.status+' · requested '+ml(row.requested_ml)+' · allocated '+ml(row.allocated_ml);
  settings.locked = true;
  settings.pots[p.i].last_water_s = now();
  settings.registry[assigned[p.i]].last = now();
  settle();
  settings.pots[p.i].response = {crop:advice.pots[p.i].crop,before:advice.result.pots[p.i].level};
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
  el('feedback').textContent = 'Requested a pulse at '+positions[p.i]+'. Watch the outlet.';
  write('PULSE ' + frame.id + ' ' + (p.i+1) + ' ' + p.ms);
  controls();
};
el('stop').onclick = () => {
  paused = !paused;
  el('stop').textContent = paused ? 'Resume automatic watering' : 'Pause / stop';
  settle();
  if (!paused) { assess(); return; }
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
  if (line.startsWith('TAG ')) return tagReply(line);
  if (job && line.startsWith('END ')) {
    const [_,token,pin,result] = line.trim().split(' ');
    if (+token === job.token && +pin === job.i+1) endPulse(result === 'OK');
    return;
  }
  const f = parseFrame(line);
  if (!f || (frame && f.id <= frame.id && !(frame.id > 65520 && f.id < 16))) return;
  const first = !frame;
  frame = f;
  el('mode').textContent = 'Live frame verified';
  el('mode').classList.add('live');
  f.raw.forEach((v,i) => { el('raw'+i).textContent = 'ADC ' + v; });
  el('connection').textContent = 'Verified live data · valid moisture frame received from AgoraRelay.';
  el('tank').textContent = f.wet ? 'Water above float' : 'Water low or float disconnected';
  updateStationMeta();
  if (!f.wet) settle();
  if (job) {
    if (!f.wet || Date.now()-job.start > job.ms+900 || (f.running && f.running !== job.i+1)) stop('Pulse interrupted.');
    else if (f.running) write('KEEP');
  } else if (first) assess();
  controls();
}
async function disconnect(link) {
  if (!link || link !== serial) return;
  stop('USB connection lost.');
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
