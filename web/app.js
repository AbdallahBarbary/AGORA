// AGORA dashboard. Simulation settings and decisions come from the server.
'use strict';
let state = null, view = 'farm', selected = null, flash = '', timer = null, busy = false, pending = Promise.resolve();
let speedIdx = 0, msgFilter = 'all';
let runHistory = [], selectedRunIds = new Set();
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const num = n => Math.round(n).toLocaleString('en-US');
const L = n => num(n) + ' L';
const pct = n => Math.round(n) + '%';
const plural = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;
const list = xs => xs.length < 2 ? xs.join('') : xs.slice(0, -1).join(', ') + ' and ' + xs[xs.length - 1];
const cfg = () => state.config;
const DAY = () => Math.round(24 * 60 / cfg().tick_minutes);
const clockAt = t => { const m = t * cfg().tick_minutes;
  return `Day ${1 + Math.floor(m / 1440)} · ${String(Math.floor(m / 60) % 24).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`; };
const duration = ticks => { const h = ticks * cfg().tick_minutes / 60; return h % 24 === 0 ? plural(h / 24, 'day') : plural(h, 'hour'); };
const left = ticks => { const h = Math.ceil(ticks * cfg().tick_minutes / 60), d = Math.floor(h / 24), r = h % 24; return `${d ? d + ' d ' : ''}${r || !d ? r + ' h' : ''} left`.trim(); };
const dailyUse = () => state.cells.length * state.environment.base_drying_rate * DAY() * cfg().litres_per_point;
const decisionFor = id => state.requests.find(r => r.cell === id);
const stateOf = m => m < cfg().critical ? 'crit' : m < cfg().trigger ? 'need' : 'ok';
const STATE_LABEL = {ok: 'Healthy', need: 'Needs water', crit: 'Critical'};
const ZONE_VAR = ['--z-north', '--z-east', '--z-west', '--z-south'];   // fixed order, never cycled
const zoneColor = z => `var(${ZONE_VAR[state.zone_names.indexOf(z)]})`;
const agentName = n => n === 'Manager' ? 'Manager' : n === 'all' ? 'All agents' : `${n} agent`;
const POLICY_LABELS = {baseline: 'Baseline', bdi: 'BDI', planning: 'BDI + planning'};
const SPEEDS = [{label: 'Slow', hint: '1 cycle every 3 seconds', ms: 3000, cycles: 1}, {label: 'Normal', hint: '4 cycles a second', ms: 250, cycles: 1},
                {label: 'Fast', hint: 'a day in about 4 seconds', ms: 250, cycles: 3}];

// ---------- server calls (queued so playback, buttons and the demo never overlap) ----------
function api(path, body) { pending = pending.then(() => call(path, body)); return pending; }
async function call(path, body) {
  busy = true;
  try {
    const r = await fetch('/api/' + path, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    const data = await r.json();
    if (!r.ok) throw Error(data.error);
    state = data; $('error').hidden = true; render();
  } catch (e) {
    pause(); $('error').textContent = `Connection problem: ${e.message}. Check that the Python server is running.`; $('error').hidden = false;
  } finally { busy = false; }
}

// ---------- playback ----------
const PLAY_ICON = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="currentColor"><path d="M4.5 3l8 5-8 5z"/></svg>Play';
const PAUSE_ICON = '<svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M5.5 3.5v9M10.5 3.5v9"/></svg>Pause';
function showPlay() { $('run').innerHTML = timer ? PAUSE_ICON : PLAY_ICON; $('run').setAttribute('aria-label', timer ? 'Pause' : 'Play'); }
function pause() { clearInterval(timer); timer = null; showPlay(); }
function play() {
  if (timer) return pause();
  const s = SPEEDS[speedIdx];
  timer = setInterval(() => { if (!busy) api('step', {cycles: s.cycles}); }, s.ms);
  showPlay();
}

// ---------- render ----------
function render() {
  if (!$('scenario').options.length) {                          // first load: lists come from the server
    $('scenario').innerHTML = Object.entries(state.scenarios).map(([k, n]) => `<option value="${esc(k)}">${esc(n)}</option>`).join('');
    $('zone-filter').innerHTML = '<option value="all">All zones</option>' + state.zone_names.map(z => `<option>${esc(z)}</option>`).join('');
  }
  $('scenario').value = state.scenario;
  $('policy').value = state.policy;
  renderControls();
  if (view === 'farm') { renderField(); renderManager(); renderTank(); renderPlot(); renderPlan(); if ($('moisture-history').open) drawChart(); }
  else if (view === 'details') { renderMessages(); renderRows(); }
  else if (view === 'runs') renderRunsView();
}

function renderControls() {
  const e = state.environment, w = state.weather;
  $('speeds').innerHTML = SPEEDS.map((s, i) => `<button data-speed="${i}" aria-pressed="${i === speedIdx}" title="${s.hint}">${s.label}</button>`).join('');
  $('clock').textContent = clockAt(state.tick);
  $('temp').textContent = `${Math.round(w.temperature)} °C${w.heatwave_left ? ' (heatwave)' : ''}`;
  $('ex-heatwave').textContent = `+${e.heatwave_extra_temp} °C for ${duration(e.heatwave_ticks)}, soil dries faster`;
  $('ex-drought').textContent = `No rain, ${e.drought_drying_factor}× faster drying for ${duration(e.drought_ticks)}`;
  $('ex-refill').textContent = `Adds ${L(e.refill_litres)} to the tank (up to its capacity)`;
  $('ex-pump').textContent = `No supply into the tank for ${duration(e.pump_failure_ticks)}`;
  const chips = [];
  if (w.heatwave_left) chips.push(`<span class="ev-chip"><span class="dot" style="background:var(--heat-icon)"></span>Heatwave · ${left(w.heatwave_left)}</span>`);
  if (w.drought_left) chips.push(`<span class="ev-chip"><span class="dot" style="background:var(--drought-icon)"></span>Drought · ${left(w.drought_left)}</span>`);
  if (state.pump_off_left) chips.push(`<span class="ev-chip"><span class="dot" style="background:var(--pump-icon)"></span>Pump failure · ${left(state.pump_off_left)}</span>`);
  if (w.raining) chips.push(`<span class="ev-chip"><span class="dot" style="background:var(--water)"></span>Raining</span>`);
  $('active-events').innerHTML = chips.join('');
  showPlay();
}

// ---------- the field ----------
function renderField() {
  const c = cfg();
  $('field-tank').textContent = `Tank ${pct(100 * state.tank / state.capacity)} full`;
  $('legend').innerHTML = `<span class="legend-critical">Critical &lt; ${c.critical}%</span>
    <span class="legend-dry">Dry &lt; ${c.trigger}%</span><span>Healthy ≥ ${c.trigger}%</span>
    <span class="legend-watered">Watered</span>`;
  $('field').innerHTML = state.zone_names.map(zoneBlock).join('');
}

function zoneBlock(zone) {
  const cells = state.cells.filter(c => c.zone === zone);
  const average = cells.reduce((sum, cell) => sum + cell.moisture, 0) / cells.length;
  return `<section class="zone" aria-label="${esc(zone)} zone">
    <div class="zone-head"><h3>${esc(zone)}</h3><span class="soft">${pct(average)} avg.</span></div>
    <div class="plots">${cells.map(plotButton).join('')}</div></section>`;
}

function plotButton(cell) {
  const moisture = cell.moisture, status = stateOf(moisture);
  const watered = decisionFor(cell.id)?.allocated > 0;
  return `<button class="plot ${status}${watered ? ' watered' : ''}${cell.id === selected ? ' sel' : ''}"
      data-cell="${esc(cell.id)}" aria-pressed="${cell.id === selected}"
      aria-label="${esc(cell.id)}, ${Math.round(moisture)} percent, ${STATE_LABEL[status].toLowerCase()}${watered ? ', watered this cycle' : ''}">
    <span class="pid">${esc(cell.id)}</span><span class="pct">${pct(moisture)}</span></button>`;
}

// ---------- what the Manager is doing ----------
function renderManager() {
  const s = state, c = cfg(), a = s.assessment, d = s.requests, ac = s.agent_config;
  const zoneSize = s.cells.length / s.zone_names.length, limit = Math.floor(zoneSize * ac.stressed_share);
  $('cycle-label').textContent = s.tick ? `Latest cycle: ${clockAt(s.tick - 1)}` : 'Waiting to start';
  let box;
  if (!a) box = ['ok', 'Not assessed yet', 'The Manager assesses the farm every cycle once the simulation runs.'];
  else if (a.level === 'normal') box = ['ok', 'Normal', `No zone is stressed. A zone is stressed when more than ${limit} of its ${zoneSize} plots are estimated below ${c.trigger}%.`];
  else if (a.level === 'local') box = ['need', 'Local problem', `${plural(a.stressed.length, 'zone')} ${a.stressed.length === 1 ? 'is' : 'are'} stressed: ${list(a.stressed)}. The rest of the farm is fine.`];
  else box = ['crit', 'Farm-wide problem', `${a.stressed.length} of ${s.zone_names.length} zones are stressed: ${list(a.stressed)}.`];
  let html = `<div class="assess ${box[0]}"><div class="k">Farm assessment</div><div class="t">${box[1]}</div><div class="x">${esc(box[2])}</div></div>`;
  if (a?.shared_outlook) html += `<p class="soft">${esc(a.shared_outlook.message)}</p>`;
  const findings = a?.shared_outlook?.findings;
  if (findings?.length) html += findings.map(finding => `<div class="plot-decision">
    <h3>${esc(finding.label)}</h3>
    <p class="soft">${esc(finding.interpretation)}</p>
    <ul class="soft evidence-list">${finding.evidence.map(item => `<li>${esc(item)}</li>`).join('')}</ul>
  </div>`).join('');
  const investigation = a?.shared_outlook?.investigation;
  if (investigation) html += `<div class="plot-decision">
    <h3>Diagnostic investigation · cycle ${investigation.cycle}</h3>
    <p class="soft">${esc(investigation.message)}</p>
    ${investigation.plot_ids?.length ? `<p class="soft">Evidence: ${esc(investigation.plot_ids.join(', '))}.</p>` : ''}
  </div>`;
  if (!s.tick) {
    html += `<p class="soft">No cycles have run yet. Press Play or Step one cycle to start. Each cycle is ${c.tick_minutes} simulated minutes.</p>`;
    $('manager').innerHTML = html; return;
  }
  const ok = d.filter(x => x.status === 'approved').length, cut = d.filter(x => x.status === 'adjusted').length, no = d.filter(x => x.status === 'rejected').length;
  const asked = d.reduce((t, x) => t + x.amount, 0), given = d.reduce((t, x) => t + x.allocated, 0), lines = [];
  if (!d.length) {
    const below = s.cells.filter(x => x.moisture < c.trigger).length;
    lines.push('No plot asked for water this cycle.');
    if (below) lines.push(`<span class="minor">${plural(below, 'plot')} ${below === 1 ? 'is' : 'are'} below ${c.trigger}%, but ${below === 1 ? 'its agent' : 'their agents'} chose to wait (still collecting readings, or water is being rationed).</span>`);
  } else {
    lines.push(`${plural(d.length, 'plot')} asked for water, ${L(asked)} in total.`);
    lines.push(`${ok} approved in full, ${cut} reduced and ${no} rejected${given ? `, ${L(given)} sent out` : ''}.`);
    if (a?.irrigation_plan) lines.push('The Manager authorized only the current step of the irrigation plan.');
    else if (!given && s.tank <= 0) lines.push('The tank was empty, so every request was rejected.');
    else if (a?.shortage) lines.push(`There was not enough water for everyone. Plots below ${c.critical}% were served first; the other requests shared what was left in proportion to what each asked for.`);
    else lines.push('There was enough water, so every request was approved in full.');
  }
  const scarcity = Math.max(0, 1 - s.tank / ac.comfortable_tank);
  if (scarcity > 0) lines.push(`<span class="minor">The tank is below ${L(ac.comfortable_tank)}, so the Manager has raised the water price to ×${(1 + ac.scarcity_price * scarcity).toFixed(1)}: agents weigh water use more heavily.</span>`);
  html += `<div class="lines">${lines.map(t => `<p>${t}</p>`).join('')}</div>
    <div class="stats"><div class="stat"><div class="k">Asked</div><div class="v">${d.length}</div></div>
      <div class="stat"><div class="k"><span class="dot" style="background:#3F7A3A"></span>Approved</div><div class="v">${ok}</div></div>
      <div class="stat"><div class="k"><span class="dot" style="background:#C99A2E"></span>Reduced</div><div class="v">${cut}</div></div>
      <div class="stat"><div class="k"><span class="dot" style="background:#C8664A"></span>Rejected</div><div class="v">${no}</div></div></div>`;
  const sh = a?.shortage;
  if (sh && sh.available > 0) {
    const tags = (label, zones) => zones.length ? `<div><span class="label">${label}</span><div class="zone-tags">${zones.map(z => `<span>${esc(z)}</span>`).join('')}</div></div>` : '';
    html += `<div class="short"><div class="t">Water is short</div>
      <div class="pair"><div><div class="label">Asked for</div><div class="v">${L(sh.requested)}</div></div><div><div class="label">Available in the tank</div><div class="v">${L(sh.available)}</div></div></div>
      ${tags(a.irrigation_plan ? 'Critical requests in' : 'Critical plots served first in', sh.prioritised)}${tags('Normal requests reduced in', sh.reduced)}${tags('Normal requests got nothing in', sh.delayed)}</div>`;
  }
  $('manager').innerHTML = html;
}

function renderPlan() {
  $('plan-panel').hidden = state.policy !== 'planning';
  if (state.policy !== 'planning') return;
  const plan = state.assessment?.irrigation_plan;
  $('plan-status').textContent = plan ? plan.status : 'Waiting to start';
  if (!plan) {
    $('plan-content').innerHTML = '<p class="soft">Step one cycle to see the schedule.</p>';
    return;
  }
  $('plan-content').innerHTML = `<p>${esc(plan.reason)}</p>
    <p class="soft">Strategy: ${esc(plan.strategy)}. Expected supply: ${L(plan.inflow_per_cycle)} per cycle.</p>
    ${plan.previous_pending_litres !== undefined ? `<p class="soft">Previous unfinished schedule: ${L(plan.previous_pending_litres)}.</p>` : ''}
    <div class="table-box"><table>
      <thead><tr><th scope="col">Cycle</th><th scope="col">Water by zone</th><th scope="col">Tank after</th></tr></thead>
      <tbody>${plan.steps.map((step, index) => `<tr>
        <td>${step.cycle} · ${index ? 'Projected' : 'Released'}</td>
        <td>${Object.entries(step.zones).map(([zone, amount]) => `${esc(zone)} ${L(amount)}`).join(', ') || 'None'}</td>
        <td>${L(step.tank_after)}</td></tr>`).join('')}</tbody>
    </table></div>`;
}

// ---------- water tank ----------
function renderTank() {
  const s = state, full = s.capacity, share = s.tank / full, use = dailyUse();
  $('tank-ref').innerHTML = `Capacity <b style="color:var(--text)">${L(full)}</b>`;
  $('tank').innerHTML = `<div class="tank-level"><b>${L(s.tank)}</b><span class="soft">${share > 1 ? 'more than a full tank' : `of ${L(full)} · ${Math.round(share * 100)}% full`}</span></div>
    <div class="meter${share < .1 ? ' low' : ''}" role="meter" aria-label="Tank level" aria-valuemin="0" aria-valuemax="${full}" aria-valuenow="${Math.round(Math.min(s.tank, full))}"><span style="width:${Math.min(100, share * 100).toFixed(1)}%"></span></div>
    <div class="scale"><span>0 L</span><span>${L(full)} (full)</span></div>
    <div class="pair-loose"><div><div class="label">Covers about</div><div class="v">${s.tank > 0 ? `${(s.tank / use).toFixed(1)} days of average use` : 'Nothing'}</div><div class="label">The farm uses about ${L(Math.round(use / 1000) * 1000)} a day on average</div></div>
      <div><div class="label">Supply into the tank</div><div class="v">${s.pump_off_left ? 'Stopped' : `${L(s.supply_per_day)} a day`}</div>
        <div class="label">${s.pump_off_left ? `Pump failure, ${left(s.pump_off_left)}` : `The farm's daily water quota`}</div></div></div>
    <div class="label">Used so far ${L(s.used)} · supplied ${L(s.supplied)}${s.added ? ` · topped up ${L(s.added)}` : ''}${s.spilled ? ` · overflowed ${L(s.spilled)} while full` : ''}</div>
    ${s.tank <= 0 ? `<div class="empty-tank"><span class="strong">The tank is empty. Requests are rejected until the supply or a top-up refills it.</span><button class="btn water" data-action="refill">Top up ${L(s.environment.refill_litres)}</button></div>` : ''}`;
}

// ---------- selected plot ----------
function renderPlot() {
  const s = state, c = cfg();
  const cell = selected && s.cells.find(x => x.id === selected);
  if (!cell) {
    $('plot').innerHTML = `<h2 id="plot-title">Selected plot</h2><p class="muted">Select a plot in the field to see its history, what its zone agent asked for and what the Manager decided.</p>`;
    return;
  }
  const p = cell.plan, r = decisionFor(cell.id), st = stateOf(cell.moisture), zone = esc(cell.zone);
  const expanded = $('plot-context')?.open;
  const h = cell.history, n = Math.max(1, h.length - 1), x = i => i * 220 / n, y = v => (100 - v) * .72;
  const path = h.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(' ');
  const hours = (h.length - 1) * c.tick_minutes / 60;
  const est = p && `estimated it at ${pct(p.level)} and expected about ${pct(p.forecast)} in an hour`;
  let agent, mgr = 'Nothing to decide for this plot this cycle.';
  const bdi = p?.bdi;
  if (!p) agent = `No cycles have run yet, so the ${zone} agent has not looked at this plot.`;
  else if (bdi) agent = `${bdi.intention.reason} ${p.amount ? `Requested ${L(p.amount)}.` : 'Monitoring this cycle.'}`;
  else if (p.warming_up) agent = `The ${zone} agent has ${plural(p.readings, 'reading')} of this plot so far and waits for ${s.agent_config.min_readings} before acting, because one reading can be off by ±${c.sensor_noise.toFixed(1)} points.`;
  else if (p.option === 'wait') agent = Object.keys(p.options).length === 1 ? `The ${zone} agent ${est}, at field capacity, so it did not ask for water.`
    : p.forecast >= c.trigger ? `The ${zone} agent ${est}, above the ${c.trigger}% line, so it did not ask for water.`
    : `The ${zone} agent ${est}. That is below the line, but at the current water price waiting still scored better than watering.`;
  else agent = `The ${zone} agent ${est}, so it asked for ${L(p.amount)}: ` + (p.option === 'full' ? `enough to refill it to field capacity (${c.target}%)` : 'half of a full refill, to save water') +
    (p.priority === 'critical' ? `. Below ${c.critical}%, so it marked the request critical.` : '.');
  if (r) mgr = r.status === 'approved' ? (s.assessment?.shortage ? 'Approved in full. Critical plots are served first, and there was enough left for this one.' : 'Approved in full. There was enough water for every request.')
    : r.status === 'adjusted' ? `Reduced to ${L(r.allocated)}. Water was short, so ${r.priority === 'critical' ? 'the critical plots shared what was in the tank' : 'critical plots were served first and the rest shared what was left'}.`
    : /empty/.test(r.reason) ? 'Rejected. The tank was empty.' : `Rejected. Water was short, and plots below ${c.critical}% needed all of it.`;
  if (r && s.assessment?.irrigation_plan) mgr = r.reason;
  $('plot').innerHTML = `<div class="plot-head"><h2 id="plot-title" tabindex="-1">${esc(cell.id)} <span class="sub">${zone}</span></h2>
    <span class="badge ${st}">${STATE_LABEL[st]}</span></div>
    <div class="plot-summary">
      <div><div class="label">Soil moisture</div><strong>${pct(cell.moisture)}</strong></div>
      ${p ? `<div><div class="label">Forecast before watering</div><strong>${pct(p.forecast)}</strong></div>` : ''}
    </div>
    ${bdi ? `<div class="plot-decision">
      <h3>Intention</h3>
      <p><strong>${esc(bdi.intention.goal)}${bdi.intention.target == null ? '' : ` to ${pct(bdi.intention.target)}`}</strong> · ${esc(bdi.intention.transition)}</p>
      <p class="soft">${esc(bdi.intention.reason)}</p>
      ${bdi.shared_evidence ? `<p class="soft">Original proposal: ${L(bdi.proposed_litres)}. Revised after reports from ${esc(bdi.shared_evidence.zones.join(', '))}.</p>` : ''}
    </div>` : `<p class="soft">${esc(agent)}</p>`}
    ${p ? `<div class="plot-allocation"><span>Requested <b>${L(p.amount)}</b></span><span>Delivered <b>${L(r?.allocated || 0)}</b></span></div>` : ''}
    <details class="disclosure" id="plot-context" ${expanded ? 'open' : ''}>
      <summary>Plot history and readings</summary>
      ${p ? `<p class="soft">Start of cycle: sensor ${pct(p.reading)}, estimate ${pct(p.level)} from ${plural(p.readings, 'reading')}.</p>` : ''}
      ${bdi ? `<p class="soft">Goals: ${esc(bdi.desires.join(' · '))}. Active since cycle ${bdi.intention.since}; review at cycle ${bdi.intention.review_at}.</p>
        ${bdi.belief.previous_allocation != null ? `<p class="soft">Previous allocation: ${L(bdi.belief.previous_allocation)}.</p>` : ''}` : ''}
      ${r ? `<p class="soft">${esc(mgr)}</p>` : ''}
      <div><svg class="spark" role="img" viewBox="0 0 220 72" preserveAspectRatio="none" aria-label="${esc(cell.id)} over the last ${hours} hours">
        <path d="${path}" fill="none" stroke="var(--text)" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>
        <div class="spark-cap">${hours ? `Last ${hours} h: ${pct(h[0])} → ${pct(cell.moisture)}` : 'No history yet'}</div></div>
      <button class="btn" data-event="water">Water by hand · ${L(s.environment.manual_water_litres)}</button>
      ${flash ? `<p class="flash">${esc(flash)}</p>` : ''}
    </details>`;
}

// ---------- moisture over time ----------
function drawChart() {
  const box = $('chart'), tip = $('chart-tip'), hist = state.zone_history, c = cfg(), zones = state.zone_names, last = hist[hist.length - 1];
  $('chart-legend').innerHTML = zones.map((z, i) => `<span><span style="width:16px;height:2px;border-radius:1px;background:${zoneColor(z)}"></span>${esc(z)} <b>${pct(last[i + 1])}</b></span>`).join('') +
    `<span><span class="band" style="background:var(--heat-band)"></span>Heatwave</span><span><span class="band" style="background:var(--drought-band)"></span>Drought</span>
     <span><span class="band" style="background:var(--pump-band)"></span>Pump failure</span><span><span style="width:2px;height:12px;background:var(--water)"></span>Tank topped up</span>`;
  box.querySelector('svg')?.remove(); box.querySelector('.chart-empty')?.remove();
  const W = box.clientWidth, H = box.clientHeight;
  if (!W) return;
  const m = {l: 44, r: 14, t: 8, b: 24}, t0 = hist[0][0], t1 = Math.max(last[0], t0 + DAY());
  const X = t => m.l + (t - t0) * (W - m.l - m.r) / (t1 - t0), Y = v => m.t + (100 - v) * (H - m.t - m.b) / 100;
  const pw = W - m.l - m.r, ph = H - m.t - m.b;
  const HALO = 'stroke="var(--chart)" stroke-width="4" paint-order="stroke" stroke-linejoin="round"';
  let labels = '';
  let g = `<rect x="${m.l}" y="${m.t}" width="${pw}" height="${ph}" rx="8" fill="var(--chart)" stroke="var(--hair)"/>`;
  for (const e of [...state.events].reverse()) {                           // heatwaves and droughts as shaded bands
    if (e.until == null) continue;
    const a = Math.max(t0, e.tick), b = Math.min(t1, e.until, last[0]);
    const band = {heatwave: ['heat', 'Heatwave'], drought: ['drought', 'Drought'], pump: ['pump', 'Pump failure']}[e.kind];
    if (b > a) { const row = {heatwave: 0, drought: 1, pump: 2}[e.kind];        // overlapping events get their own label row
      g += `<rect x="${X(a)}" y="${m.t}" width="${X(b) - X(a)}" height="${ph}" fill="var(--${band[0]}-band)" fill-opacity="${e.kind === 'drought' ? .7 : 1}"/>`;
      const edge = X(a) > W - m.r - 90;                                     // near the right edge: keep the label inside
      labels += `<text x="${edge ? W - m.r - 6 : X(a) + 8}" y="${m.t + 16 + row * 14}" text-anchor="${edge ? 'end' : 'start'}" font-size="11" fill="#D9B58A" ${HALO}>${band[1]}</text>`; }
  }
  for (const v of [c.target, c.trigger, c.critical, 0]) g += `<text x="${m.l - 6}" y="${Y(v) + 4}" text-anchor="end" font-size="11" class="mono" fill="var(--muted)">${v}%</text>`;
  for (const [v, col, label, txt] of [[c.trigger, 'var(--line-trigger)', `Irrigation line ${c.trigger}%`, 'var(--soft)'], [c.critical, 'var(--line-critical)', `Critical line ${c.critical}%`, '#E09A82']])
    { g += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="${col}" stroke-dasharray="4 4"/>`;
      labels += `<text x="${W - m.r - 8}" y="${Y(v) - 6}" text-anchor="end" font-size="11" fill="${txt}" ${HALO}>${label}</text>`; }
  for (let t = Math.ceil(t0 / DAY()) * DAY(); t <= t1; t += DAY())
    g += `<text x="${X(t)}" y="${H - 6}" text-anchor="${t === t0 ? 'start' : 'middle'}" font-size="11" class="mono" fill="var(--muted)">Day ${t / DAY() + 1}</text>`;
  for (const e of state.events) {                                           // refills as hairline markers
    if (e.kind !== 'refill' || e.tick < t0) continue;
    const label = '+' + (e.text.match(/([\d,]+) L/) || [, ''])[1] + ' L';
    const right = X(e.tick) > W - m.r - 70;                                 // near the right edge: label on the left
    g += `<line x1="${X(e.tick)}" x2="${X(e.tick)}" y1="${m.t}" y2="${m.t + ph}" stroke="var(--water)" stroke-width="2"/>`;
    labels += `<text x="${X(e.tick) + (right ? -5 : 5)}" y="${m.t + ph - 6}" text-anchor="${right ? 'end' : 'start'}" font-size="11" fill="var(--water-text)" ${HALO}>${label}</text>`;
  }
  if (hist.length > 1) zones.forEach((z, i) => {
    g += `<polyline points="${hist.map(row => `${X(row[0]).toFixed(1)},${Y(row[i + 1]).toFixed(1)}`).join(' ')}" fill="none" stroke="${zoneColor(z)}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>
      <circle cx="${X(last[0])}" cy="${Y(last[i + 1])}" r="4" fill="${zoneColor(z)}" stroke="var(--chart)" stroke-width="2"/>`;
  });
  g += labels;                                                              // labels on top of lines and markers
  g += `<line id="cross" y1="${m.t}" y2="${m.t + ph}" stroke="var(--muted)" visibility="hidden"/>`;
  box.insertAdjacentHTML('afterbegin', `<svg viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="Average moisture of each zone over time, with heatwaves, droughts and water added marked">${g}
    <rect x="${m.l}" y="${m.t}" width="${pw}" height="${ph}" fill="transparent"/></svg>`);
  if (hist.length <= 1) {
    box.insertAdjacentHTML('beforeend', '<div class="chart-empty"><b>Nothing to show yet</b><span>Start the simulation to draw one line per zone. Events you trigger appear here as shaded bands.</span></div>');
    return;
  }
  const svg = box.querySelector('svg'), cross = svg.querySelector('#cross');
  let idx = hist.length - 1;
  const show = i => {                                                       // crosshair snaps to the nearest cycle
    idx = Math.max(0, Math.min(hist.length - 1, i)); const row = hist[idx], x = X(row[0]);
    cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
    tip.replaceChildren();
    const when = document.createElement('div'); when.className = 'when'; when.textContent = clockAt(row[0]); tip.append(when);
    zones.forEach((z, i) => { const r = document.createElement('div'); r.className = 'row';
      const k = document.createElement('span'); k.style.cssText = `width:12px;height:2px;background:${zoneColor(z)}`;
      const v = document.createElement('b'); v.textContent = pct(row[i + 1]); const n = document.createElement('span'); n.textContent = z;
      r.append(k, v, n); tip.append(r); });
    state.events.filter(e => e.until != null ? e.tick <= row[0] && row[0] < e.until : e.kind === 'refill' && Math.abs(e.tick - row[0]) < 1)
      .forEach(e => { const d = document.createElement('div'); d.className = 'ev'; d.textContent = e.text; tip.append(d); });
    tip.hidden = false; tip.style.left = Math.min(x + 12, W - tip.offsetWidth - 4) + 'px'; tip.style.top = m.t + 8 + 'px';
  };
  const nearest = px => { let b = 0; hist.forEach((row, i) => { if (Math.abs(X(row[0]) - px) < Math.abs(X(hist[b][0]) - px)) b = i; }); return b; };
  const hide = () => { tip.hidden = true; cross.setAttribute('visibility', 'hidden'); };
  svg.addEventListener('pointermove', e => show(nearest(e.clientX - svg.getBoundingClientRect().left)));
  svg.addEventListener('pointerleave', hide); svg.addEventListener('blur', hide);
  svg.addEventListener('focus', () => show(hist.length - 1));
  svg.addEventListener('keydown', e => { if (e.key === 'ArrowLeft') show(idx - 1); if (e.key === 'ArrowRight') show(idx + 1); });
}

// ---------- details: messages and decisions ----------
const KINDS = [['all', 'All'], ['recommendation', 'Recommendations'], ['decision', 'Manager decisions'], ['intention', 'Intention changes'], ['zone-evidence', 'Zone evidence'], ['shared-outlook', 'Shared outlook'], ['diagnostic-task', 'Diagnostic tasks'], ['irrigation-plan', 'Irrigation plans'], ['zone-status', 'Zone status'], ['tank-status', 'Tank broadcasts']];
const KIND_DOT = {recommendation: '#8D99A5', decision: '#5FA37E', intention: '#8D99A5', 'zone-evidence': '#B5AC98', 'shared-outlook': 'var(--water)', 'diagnostic-task': '#B5AC98', 'irrigation-plan': 'var(--water)', 'zone-status': '#B5AC98', 'tank-status': 'var(--water)'};
const KIND_ONE = {recommendation: 'Recommendation', decision: 'Manager decision', intention: 'Intention change', 'zone-evidence': 'Zone evidence', 'shared-outlook': 'Shared outlook', 'diagnostic-task': 'Diagnostic task', 'irrigation-plan': 'Irrigation plan', 'zone-status': 'Zone status', 'tank-status': 'Tank broadcast'};
function renderMessages() {
  $('msg-filters').innerHTML = KINDS.map(([k, label]) => `<button data-filter="${k}" aria-pressed="${k === msgFilter}">${label}</button>`).join('');
  const ms = state.messages.filter(m => msgFilter === 'all' || m.kind === msgFilter);
  $('messages').innerHTML = ms.length ? ms.map(m => `<li class="msg"><div class="msg-meta">
      <span class="msg-tag"><span class="dot" style="background:${KIND_DOT[m.kind]}" aria-hidden="true"></span>${KIND_ONE[m.kind]}</span>
      <span class="msg-route">${esc(agentName(m.sender))} → ${esc(agentName(m.recipient))}</span>
      <span class="msg-when">${m.repeats > 1 ? `Cycles ${m.first_cycle}–${m.cycle}` : `Cycle ${m.cycle}`}</span>
      ${m.repeats > 1 ? `<span class="msg-rep">Repeated ${m.repeats} times</span>` : ''}</div><p>${esc(m.text)}</p></li>`).join('')
    : `<li class="empty">${state.tick ? 'No messages of this kind yet.' : 'Start the simulation to see the agents talk.'}</li>`;
}
function decisionText(r) {
  return r.status === 'approved' ? ['ok', `Approved, ${L(r.allocated)}`] : r.status === 'adjusted' ? ['need', `Reduced to ${L(r.allocated)}`]
    : ['crit', /empty/.test(r.reason) ? 'Rejected, tank empty' : 'Rejected'];
}
function filteredRows() {
  const q = $('search').value.trim().toUpperCase(), pr = $('priority').value, zone = $('zone-filter').value;
  return state.logs.filter(r => (!q || r.cell.includes(q)) && (pr === 'all' || r.priority === pr) && (zone === 'all' || r.zone === zone));
}
function renderRows() {
  const rows = filteredRows();
  $('row-count').textContent = `${rows.length} of ${state.logs.length} rows`;
  $('no-rows').hidden = rows.length > 0;
  $('rows').innerHTML = rows.map(r => { const [cls, dec] = decisionText(r);
    return `<tr><td>${r.tick}</td><td class="time">${clockAt(r.tick - 1)}</td><td class="cell-id">${esc(r.cell)}</td><td>${esc(r.zone)}</td>
      <td class="num">${pct(r.level)}</td><td class="num">${pct(r.forecast)}</td>
      <td>${r.priority === 'critical' ? '<span class="pill crit">Critical</span>' : '<span class="soft">Normal</span>'}</td>
      <td>${({full: 'Full refill', part: 'Half refill', protect: 'Protective dose'})[r.option]}, ${L(r.amount)}</td><td><span class="pill ${cls}">${dec}</span></td></tr>`; }).join('');
}
function exportCsv() {
  const q = v => `"${String(v).replace(/"/g, '""')}"`;
  const lines = [['cycle', 'time', 'cell', 'zone', 'estimate_pct', 'forecast_pct', 'priority', 'recommended', 'litres_asked', 'decision', 'litres_given', 'manager_reason'].join(',')]
    .concat(filteredRows().map(r => [r.tick, clockAt(r.tick - 1), r.cell, r.zone, r.level.toFixed(1), r.forecast.toFixed(1), r.priority, r.option, Math.round(r.amount), r.status, Math.round(r.allocated), r.reason].map(q).join(',')));
  const url = URL.createObjectURL(new Blob([lines.join('\n')], {type: 'text/csv'})), a = document.createElement('a');
  a.href = url; a.download = 'agora-decisions.csv'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}
async function exportReport() {
  const button = $('report-export'), label = button.textContent;
  button.disabled = true; button.textContent = 'Preparing PDF...';
  try {
    const response = await fetch('/api/report.pdf');
    if (!response.ok) {
      let message = 'The report could not be generated.';
      try { message = (await response.json()).error || message; } catch (_) {}
      throw new Error(message);
    }
    const blob = await response.blob(), url = URL.createObjectURL(blob), a = document.createElement('a');
    const disposition = response.headers.get('Content-Disposition') || '';
    a.href = url; a.download = (disposition.match(/filename="?([^";]+)"?/i) || [,'agora-simulation-report.pdf'])[1];
    a.click(); setTimeout(() => URL.revokeObjectURL(url), 1500);
  } catch (error) {
    $('error').textContent = `Report export problem: ${error.message}`; $('error').hidden = false;
  } finally { button.disabled = false; button.textContent = label; }
}

// ---------- saved runs and side-by-side comparison ----------
function runHours(hours) {
  const minutes = Math.round(Number(hours || 0) * 60);
  return minutes % 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : `${minutes / 60} h`;
}
function savedAt(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}
function renderRunsView() {
  if (!state) return;
  $('save-run').disabled = state.tick < 1;
  if (state.tick > 0 && $('run-feedback').textContent === 'Advance at least one cycle to save a run.')
    $('run-feedback').textContent = 'Save a snapshot of the current simulation. You can name it or use the suggested name.';
  const runs = runHistory;
  $('no-saved-runs').hidden = runs.length > 0;
  $('saved-runs').innerHTML = runs.map(run => {
    const s = run.summary, d = s.latest_decisions || {};
    return `<tr><td><input type="checkbox" data-run-select="${run.id}" aria-label="Select ${esc(run.name)} for comparison" ${selectedRunIds.has(run.id) ? 'checked' : ''}></td>
      <td><strong>${esc(run.name)}</strong></td><td>${esc(s.scenario_name || run.scenario)} · ${POLICY_LABELS[s.policy] || 'Baseline'}</td><td>${esc(savedAt(run.saved_at_utc))}</td>
      <td class="num">${esc(runHours(s.simulated_hours))}</td><td class="num">${pct(s.average_moisture)}</td>
      <td class="num">${s.critical_plots} / ${s.plot_count}</td><td class="num">${L(s.used)}</td>
      <td class="num">${L(s.tank)}</td><td>${d.approved || 0} approved · ${d.adjusted || 0} adjusted · ${d.rejected || 0} rejected</td>
      <td><button class="btn small-btn" data-run-pdf="${run.id}" aria-label="Download report for ${esc(run.name)}">PDF</button></td></tr>`;
  }).join('');
  $('compare-runs').disabled = selectedRunIds.size < 2;
  $('compare-runs').textContent = selectedRunIds.size > 0 ? `Compare selected (${selectedRunIds.size}/4)` : 'Compare selected';
  if (!$('compare-panel').hidden) renderRunComparison();
}
async function loadRuns() {
  try {
    const response = await fetch('/api/runs'), data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Could not load saved runs.');
    runHistory = data.runs || [];
    selectedRunIds = new Set([...selectedRunIds].filter(id => runHistory.some(r => r.id === id)));
    renderRunsView();
  } catch (error) {
    $('run-feedback').textContent = `Could not load saved runs: ${error.message}`;
  }
}
async function saveCurrentRun() {
  const button = $('save-run'); button.disabled = true; $('run-feedback').textContent = 'Saving a snapshot of the current run...';
  try {
    const response = await fetch('/api/runs', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({name:$('run-name').value.trim()})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Could not save this run.');
    runHistory = [data.run, ...runHistory.filter(r => r.id !== data.run.id)];
    if (selectedRunIds.size >= 4) selectedRunIds.clear();
    selectedRunIds.add(data.run.id); $('run-name').value = '';
    $('run-feedback').textContent = `Saved "${data.run.name}". Select another saved run to compare them.`;
    renderRunsView();
  } catch (error) {
    $('run-feedback').textContent = `Could not save this run: ${error.message}`;
  } finally { button.disabled = state.tick < 1; }
}
function renderCompareChart(metric, label, maximum, formatter, colorIndex) {
  const colors = ['var(--z-north)', 'var(--z-east)', 'var(--z-west)', 'var(--z-south)'];
  const max = Math.max(maximum, 1);
  return `<section class="compare-chart"><h3>${label}</h3>${comparisonRuns.map((run, i) => {
    const value = Number(run.summary[metric] || 0), width = Math.min(100, value / max * 100);
    return `<div class="compare-bar-row"><span class="compare-bar-name" title="${esc(run.name)}">${esc(run.name)}</span>
      <span class="compare-bar-track"><i style="width:${width}%;background:${colors[i % colors.length]}"></i></span>
      <b>${formatter(value)}</b></div>`;
  }).join('')}</section>`;
}
let comparisonRuns = [];
function renderRunComparison() {
  comparisonRuns = runHistory.filter(run => selectedRunIds.has(run.id)).slice(0, 4);
  $('compare-panel').hidden = comparisonRuns.length < 2;
  if (comparisonRuns.length < 2) return;
  const maxUsed = Math.max(...comparisonRuns.map(r => Number(r.summary.used || 0)));
  $('compare-charts').innerHTML = renderCompareChart('average_moisture', 'Average plot moisture', 100, v => `${pct(v)}`, 0) +
    renderCompareChart('used', 'Irrigation applied', maxUsed, L, 0);
  $('compare-head').innerHTML = `<tr><th>Measure</th>${comparisonRuns.map(r => `<th>${esc(r.name)}<small>${esc(r.summary.scenario_name || r.scenario)}</small></th>`).join('')}</tr>`;
  const rows = [
    ['Agent policy', r => POLICY_LABELS[r.summary.policy] || 'Baseline'],
    ['Duration', r => runHours(r.summary.simulated_hours)],
    ['Average moisture', r => pct(r.summary.average_moisture)],
    ['Plots below critical', r => `${r.summary.critical_plots} / ${r.summary.plot_count}`],
    ['Final tank', r => `${L(r.summary.tank)} / ${L(r.summary.capacity)}`],
    ['Irrigation applied', r => L(r.summary.used)],
    ['Water supplied', r => L(r.summary.supplied)],
    ['Evaporation', r => L(r.summary.evaporated)],
    ['Latest-cycle decisions', r => { const d=r.summary.latest_decisions||{}; return `${d.approved||0} approved / ${d.adjusted||0} adjusted / ${d.rejected||0} rejected`; }],
  ];
  $('compare-body').innerHTML = rows.map(([label, value]) => `<tr><th>${label}</th>${comparisonRuns.map(r => `<td>${value(r)}</td>`).join('')}</tr>`).join('');
}
async function downloadSavedReport(id, button) {
  const old = button.textContent; button.disabled = true; button.textContent = '...';
  try {
    const response = await fetch(`/api/runs/${id}/report.pdf`);
    if (!response.ok) { let d={}; try {d=await response.json()} catch (_) {} throw new Error(d.error || 'PDF export failed.'); }
    const url = URL.createObjectURL(await response.blob()), a = document.createElement('a');
    a.href = url; a.download = `agora-saved-run-${id}.pdf`; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1500);
  } catch (error) { $('run-feedback').textContent = error.message; }
  finally { button.disabled = false; button.textContent = old; }
}

// ---------- views ----------
function showView(v) {
  view = v;
  $('demo').hidden = v !== 'walkthrough';
  $('farm-view').hidden = v !== 'farm'; $('details-view').hidden = v !== 'details'; $('runs-view').hidden = v !== 'runs';
  for (const [id, value] of [['view-farm','farm'],['view-details','details'],['view-runs','runs']]) {
    $(id).toggleAttribute('aria-current', v === value);
    if (v === value) $(id).setAttribute('aria-current', 'page');
  }
  if (state) render();
  if (v === 'runs') loadRuns();
}

// ---------- guided walkthrough: reveal one recorded cycle at the reader's pace ----------
const WALKTHROUGH = [
  {label: 'Meet the farm', title: 'Four zones share one tank',
    caption: 'Every plot has its own soil moisture. A software agent watches each zone and suggests watering. A Manager coordinates the four zones because they all draw from the same tank.',
    takeaway: 'In this example all four zones could use water, but North starts in the most urgent condition.'},
  {label: 'Read the soil', title: 'An agent starts with a sensor reading',
    caption: 'Follow one plot in East. Its sensor gives an imperfect reading. We can see the true soil moisture in the simulator, while East has to estimate it from observations.',
    takeaway: 'The reading is evidence the agent can use. The true moisture shown here is visible to the viewer.'},
  {label: 'Make a plan', title: 'East considers a small refill',
    caption: 'East estimates the plot’s moisture and forecasts where it may be in an hour. Based on that forecast, it initially intends to apply a protective dose.',
    takeaway: 'This is BDI in action: East forms a belief, weighs its goals, and chooses an intention.'},
  {label: 'Share evidence', title: 'North reports a more urgent need',
    caption: 'Each zone sends evidence to the Manager. North reports plots in critical condition. The Manager combines the four reports and tells the agents what the farm can afford.',
    takeaway: 'East can now judge its own request in the context of the whole farm.'},
  {label: 'Revise the plan', title: 'East decides its plot can wait',
    caption: 'East learns that the urgent requests can use the available tank. Its own plot is forecast to stay outside critical moisture until the next review, so East defers its dose for this cycle.',
    takeaway: 'The shared report changes East’s proposal before the Manager allocates water.'},
  {label: 'Allocate water', title: 'The Manager fits the requests to the tank',
    caption: 'The Manager checks the final requests. Critical plots share the water first. When the tank cannot cover all of their requests, the Manager reduces those doses.',
    takeaway: 'Only approved water is applied to the farm.'},
  {label: 'See the result', title: 'The soil changes. The agents observe again.',
    caption: 'Irrigation and weather change the soil over the half-hour. The next sensor readings give each zone fresh evidence, including whether an intention should be kept or revised.',
    takeaway: 'You’ve followed one cycle: observe, plan, share, revise, act, and check the result.'},
];
let demoStep = 0;
let walkthrough = null;

async function startWalkthrough() {
  pause();
  demoStep = 0;
  showView('walkthrough');
  renderWalkthrough();
  if (walkthrough) return;
  try {
    const response = await fetch('/api/walkthrough');
    if (!response.ok) throw new Error('The server could not prepare the example.');
    const run = await response.json();
    const after = run.after;
    const east = after.cells.find(cell => cell.zone === 'East' && cell.plan?.bdi?.shared_evidence);
    const northDecision = after.requests.find(request => request.zone === 'North' && request.allocated > 0);
    const north = after.cells.find(cell => cell.id === northDecision?.cell);
    if (!east || !north) throw new Error('The example did not produce the expected decisions.');
    walkthrough = {before: run.before, after, east, north, northDecision};
    if (view === 'walkthrough') renderWalkthrough();
  } catch (error) {
    if (view !== 'walkthrough') return;
    $('demo-figures').textContent = error.message;
    $('demo-next').textContent = 'Retry';
    $('demo-next').disabled = false;
  }
}

function renderWalkthrough() {
  const step = WALKTHROUGH[demoStep];
  const final = demoStep === WALKTHROUGH.length - 1;
  $('demo-step').textContent = `Step ${demoStep + 1} of ${WALKTHROUGH.length}`;
  $('demo-steps').innerHTML = WALKTHROUGH.map(({label}, index) =>
    `<li${index === demoStep ? ' aria-current="step"' : ''}>${esc(label)}</li>`).join('');
  $('demo-title').textContent = step.title;
  $('demo-caption').textContent = step.caption;
  $('demo-takeaway').textContent = step.takeaway;
  $('demo-back').disabled = demoStep === 0;
  $('demo-next').disabled = !walkthrough;
  $('demo-next').textContent = final ? 'Return to farm' : walkthrough ? `Next: ${WALKTHROUGH[demoStep + 1].label}` : 'Preparing example…';
  $('demo-figures').innerHTML = walkthrough ? walkthroughFigures() : '';
  $('demo-title').focus({preventScroll: true});
  window.scrollTo(0, 0);
}

function walkthroughFigures() {
  const {before, after, east, north, northDecision} = walkthrough;
  const plan = east.plan, bdi = plan.bdi, outlook = after.assessment.shared_outlook;
  const card = (label, value, detail = '') => `<div class="walkthrough-metric"><span>${esc(label)}</span>
    <strong>${esc(value)}</strong>${detail ? `<small>${esc(detail)}</small>` : ''}</div>`;
  const cards = (...items) => `<div class="walkthrough-metrics">${items.join('')}</div>`;

  switch (demoStep) {
    case 0:
      return `<figure class="walkthrough-map" aria-label="Four zones and their shared water tank">
        ${after.zone_names.map(zone => `<div class="walkthrough-zone${zone === 'North' ? ' urgent' : ''}">
          <strong>${esc(zone)}</strong><span>${zone === 'North' ? 'Critically dry' : 'Moderately dry'}</span></div>`).join('')}
        <figcaption>Shared tank <strong>${L(outlook.tank)}</strong></figcaption>
      </figure>`;
    case 1:
      return cards(card(`${east.id} · actual soil moisture`, pct(before[east.id]), 'Before watering'),
        card('Sensor reading', pct(plan.reading), 'What East observes'));
    case 2:
      return cards(card('Estimated moisture', pct(plan.level), `Based on ${plural(plan.readings, 'reading')}`),
        card('Forecast in one hour', pct(plan.forecast), 'If no more water is added'),
        card('Initial proposal', L(bdi.proposed_litres), 'Protective dose'));
    case 3:
      return cards(card('North’s urgent requests', L(outlook.reports.find(report => report.zone === 'North').urgent_demand)),
        card('Available in the tank', L(outlook.tank)),
        card('All urgent requests', L(outlook.urgent_demand), 'Reports combined by the Manager'));
    case 4:
      return cards(card(`${east.id} · before sharing`, L(bdi.proposed_litres), 'Apply a protective dose'),
        card(`${east.id} · after sharing`, L(plan.amount), 'Defer and check again next cycle'));
    case 5:
      return cards(card(`${north.id} · requested`, L(northDecision.amount)),
        card(`${north.id} · delivered`, L(northDecision.allocated)),
        card('Water remaining', L(after.tank), 'After allocation'));
    case 6:
      return cards(card(`${north.id} · soil moisture`, `${pct(before[north.id])} → ${pct(north.moisture)}`, `${L(northDecision.allocated)} delivered`),
        card(`${east.id} · soil moisture`, `${pct(before[east.id])} → ${pct(east.moisture)}`, 'Refill deferred'));
  }
}

function advanceWalkthrough() {
  if (!walkthrough) return startWalkthrough();
  if (demoStep === WALKTHROUGH.length - 1) return exitWalkthrough();
  demoStep++;
  renderWalkthrough();
}

function exitWalkthrough() {
  showView('farm');
  $('demo-start').focus();
}

// ---------- wiring ----------
document.addEventListener('click', e => {
  const runPdf = e.target.closest('[data-run-pdf]');
  if (runPdf) return downloadSavedReport(runPdf.dataset.runPdf, runPdf);
  const t = e.target.closest('[data-event],[data-cell],[data-speed],[data-filter],[data-action]');
  if (!t) return;
  if (t.dataset.event) {
    const kind = t.dataset.event;
    return api('event', {type: kind, cell: selected}).then(() => { if (kind === 'water' && state.events[0]?.kind === 'water') { flash = state.events[0].text; renderPlot(); } });
  }
  if (t.dataset.cell) {
    selected = t.dataset.cell;
    flash = '';
    render();
    const plot = $('plot-title');
    plot.focus({preventScroll: true});
    plot.scrollIntoView({block: 'nearest'});
  }
  if (t.dataset.speed) { speedIdx = +t.dataset.speed; if (timer) { pause(); play(); } else renderControls(); }
  if (t.dataset.filter) { msgFilter = t.dataset.filter; renderMessages(); }
  if (t.dataset.action === 'refill') api('refill', {});
});
const reset = () => { pause(); selected = null; flash = ''; api('reset', {scenario: $('scenario').value, policy: $('policy').value}); };
$('run').onclick = play;
$('step').onclick = () => { pause(); api('step', {cycles: 1}); };
$('skip').onclick = () => { pause(); api('step', {cycles: DAY()}); };
$('reset').onclick = reset; $('scenario').onchange = reset; $('policy').onchange = reset;
$('refill').onclick = () => api('refill', {});
$('demo-start').onclick = startWalkthrough;
$('demo-next').onclick = advanceWalkthrough;
$('demo-back').onclick = () => { if (demoStep > 0) { demoStep--; renderWalkthrough(); } };
$('demo-exit').onclick = exitWalkthrough;
$('view-farm').onclick = () => showView('farm'); $('view-details').onclick = () => showView('details'); $('view-runs').onclick = () => showView('runs');
$('save-run').onclick = saveCurrentRun; $('refresh-runs').onclick = loadRuns;
$('compare-runs').onclick = () => { renderRunComparison(); $('compare-panel').scrollIntoView({behavior:'smooth',block:'start'}); };
$('close-comparison').onclick = () => { $('compare-panel').hidden = true; };
document.addEventListener('change', e => {
  const box = e.target.closest('[data-run-select]');
  if (!box) return;
  const id = Number(box.dataset.runSelect);
  if (box.checked && selectedRunIds.size >= 4) {
    box.checked = false; $('run-feedback').textContent = 'Select up to four runs at a time.'; return;
  }
  if (box.checked) selectedRunIds.add(id); else selectedRunIds.delete(id);
  renderRunsView();
});
for (const id of ['search', 'priority', 'zone-filter']) $(id).addEventListener('input', renderRows);
$('export').onclick = exportCsv;
$('report-export').onclick = exportReport;
$('moisture-history').addEventListener('toggle', () => { if (state && $('moisture-history').open) drawChart(); });
let resizeTimer; window.addEventListener('resize', () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(() => { if (state && view === 'farm' && $('moisture-history').open) drawChart(); }, 100); });
showPlay(); api('state');
