// AGORA dashboard. Simulation settings and decisions come from the server.
'use strict';
let state = null, view = 'farm', selected = null, flash = '', timer = null, busy = false, pending = Promise.resolve();
let speedIdx = 0, msgFilter = 'all', fieldLayer = 'moisture';
const seenNetworkEvents = new Set();
let runHistory = [], selectedRunIds = new Set();
const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const num = n => Math.round(n).toLocaleString('en-US');
const L = n => num(n) + ' L';
const pct = n => Math.round(n) + '%';
const precisePct = n => n.toFixed(2) + '%';
const thresholdPct = n => Number(n.toFixed(1)) + '%';
const plural = (n, one, many = one + 's') => `${n} ${n === 1 ? one : many}`;
const list = xs => xs.length < 2 ? xs.join('') : xs.slice(0, -1).join(', ') + ' and ' + xs[xs.length - 1];
const cfg = () => state.config;
const DAY = () => Math.round(24 * 60 / cfg().tick_minutes);
const clockAt = t => { const m = t * cfg().tick_minutes;
  return `Day ${1 + Math.floor(m / 1440)} · ${String(Math.floor(m / 60) % 24).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`; };
const duration = ticks => { const h = ticks * cfg().tick_minutes / 60; return h % 24 === 0 ? plural(h / 24, 'day') : plural(h, 'hour'); };
const left = ticks => { const h = Math.ceil(ticks * cfg().tick_minutes / 60), d = Math.floor(h / 24), r = h % 24; return `${d ? d + ' d ' : ''}${r || !d ? r + ' h' : ''} left`.trim(); };
const referenceDailyDemand = () => state.reference_daily_demand ?? state.cells.length * state.environment.base_drying_rate * DAY() * cfg().litres_per_point;
const zoneProfile = zone => state.zones.find(z => z.name === zone);
const deadlineLabel = cycles => cycles == null ? 'No falling trend' : cycles <= 0 ? 'At stress line' : `${(cycles * cfg().tick_minutes / 60).toFixed(1)} h to stress`;
const decisionFor = id => state.requests.find(r => r.cell === id);
const stateOf = (m, profile = cfg()) => m < profile.critical ? 'crit' : m < profile.trigger ? 'need' : 'ok';
const STATE_LABEL = {ok: 'Healthy', need: 'Needs water', crit: 'Critical'};
const ZONE_VAR = ['--z-north', '--z-east', '--z-west', '--z-south'];   // fixed order, never cycled
const zoneColor = z => `var(${ZONE_VAR[state.zone_names.indexOf(z)]})`;
const agentName = n => n === 'Manager' ? 'Manager' : n === 'all' ? 'All agents' : `${n} agent`;
const POLICY_LABELS = {baseline: 'Baseline', bdi: 'BDI + shared diagnosis', planning: 'BDI + planning (experimental)'};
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
  $('pricing-control').hidden = state.policy !== 'planning';
  $('pricing').value = state.pricing || 'current';
  renderControls();
  renderOverview();
  if (view === 'farm') { renderField(); renderAgentNetwork(); renderDecisionBoard(); renderOutcomes(); renderManager(); renderTank(); renderPlot(); renderPlan(); if ($('moisture-history').open) drawChart(); }
  else if (view === 'details') { renderMessages(); renderRows(); }
  else if (view === 'runs') renderRunsView();
}

function renderOverview() {
  const cells = state.cells || [];
  const mean = cells.length ? cells.reduce((sum, cell) => sum + cell.moisture, 0) / cells.length : null;
  const criticalCells = cells.filter(cell => cell.moisture < (cell.critical ?? cfg().critical));
  const critical = criticalCells.length;
  const delivered = state.requests?.reduce((sum, row) => sum + (row.delivered ?? 0), 0) ?? 0;
  $('overview-moisture').textContent = mean == null ? '—' : pct(mean);
  const history = state.zone_history || [];
  const lastMean = history.length > 1 ? history.at(-1).slice(1).reduce((sum, value) => sum + value, 0) / state.zone_names.length : null;
  const previousMean = history.length > 1 ? history.at(-2).slice(1).reduce((sum, value) => sum + value, 0) / state.zone_names.length : null;
  const change = lastMean == null ? null : lastMean - previousMean;
  $('overview-moisture-note').textContent = change == null ? `${cells.length} plots · simulated soil state` : `${change > 0 ? '+' : ''}${change.toFixed(1)} points since prior cycle`;
  $('overview-critical').textContent = `${critical} / ${cells.length}`;
  $('overview-critical-note').textContent = critical ? `Urgent: ${criticalCells.slice(0,4).map(cell => cell.id).join(' · ')}${critical > 4 ? ` · +${critical - 4} more` : ''}` : 'No plots below critical lines';
  $('overview-tank').textContent = `${num(state.tank)} L`;
  $('overview-tank-note').textContent = `${pct(100 * state.tank / state.capacity)} of ${L(state.capacity)} capacity`;
  $('overview-delivered').textContent = state.tick ? L(delivered) : '—';
  $('overview-cycle').textContent = state.tick ? `${clockAt(state.tick)}` : 'Step once to record delivery';
  const level = state.assessment?.level;
  const status = level === 'farm-wide' ? ['attention', 'Agent assessment · Farm-wide concern']
    : level === 'local' ? ['watch', 'Agent assessment · Local concern']
      : level === 'normal' ? ['steady', 'Agent assessment · Normal']
        : ['pending', 'Awaiting first agent assessment'];
  $('farm-status').className = `farm-status ${status[0]}`;
  $('farm-status').lastElementChild.textContent = status[1];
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
  const share = Math.max(0, Math.min(1, state.tank / state.capacity));
  const fill = $('tank-fill');
  const height = 27 * share;
  fill.setAttribute('y', String(41 - height));
  fill.setAttribute('height', String(height));
  $('reservoir-hero').classList.toggle('low', share < .1);
  $('field-tank').textContent = `${share < .1 ? 'LOW · ' : ''}${L(state.tank)} · ${pct(100 * share)} · simulated`;
  $('reservoir-vessel')?.setAttribute('aria-label', `Simulated reservoir ${L(state.tank)} of ${L(state.capacity)}, ${pct(100 * share)} full`);
  $('field').dataset.layer = fieldLayer;
  document.querySelectorAll('[data-field-layer]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.fieldLayer === fieldLayer)));
  $('legend').innerHTML = fieldLayer === 'forecast'
    ? `<span class="legend-critical">Forecast below critical line</span><span class="legend-dry">Forecast below stress line</span><span>Forecast above stress line</span><span>— Agent forecast unavailable</span>`
    : fieldLayer === 'water'
      ? `<span class="legend-watered">Water delivered this cycle</span><span>No delivery recorded this cycle</span><span>Amounts show recorded delivery</span>`
      : fieldLayer === 'demand'
        ? `<span>Agent demand · litres requested</span><span>— No request available</span>`
        : `<span class="legend-critical">Critical for crop</span><span class="legend-dry">Below crop stress line</span><span>Above crop stress line</span><span class="legend-watered">Watered this cycle</span>`;
  $('field').innerHTML = state.zone_names.map(zoneBlock).join('');
}

function zoneBlock(zone) {
  const cells = state.cells.filter(c => c.zone === zone);
  const profile = zoneProfile(zone);
  const average = cells.reduce((sum, cell) => sum + cell.moisture, 0) / cells.length;
  const delivered = state.requests.filter(r => r.zone === zone).reduce((sum, r) => sum + (r.delivered ?? 0), 0);
  const critical = cells.filter(cell => cell.moisture < (cell.critical ?? profile.critical ?? cfg().critical)).length;
  const dry = cells.filter(cell => cell.moisture < (cell.trigger ?? profile.trigger ?? cfg().trigger)).length;
  return `<section class="zone" data-zone="${esc(zone.toLowerCase())}" data-irrigating="${delivered > 0}" aria-label="${esc(zone)} zone${delivered > 0 ? ', water delivered this cycle' : ''}">
    <div class="zone-head"><h3>${esc(zone)} <span class="crop-name">${esc(profile.crop || 'Tomato')}</span></h3><span class="soft">${pct(average)} avg.</span></div>
    <p class="crop-profile">${esc(profile.stage || 'Reference crop')} · ${profile.root_depth_m ?? .7} m roots<br>Stress below ${thresholdPct(profile.trigger ?? cfg().trigger)} · Critical below ${thresholdPct(profile.critical ?? cfg().critical)}</p>
    ${profile.kc != null ? `<p class="crop-profile">Kc ${profile.kc.toFixed(3)} · ${profile.etc_mm_day.toFixed(2)} mm/day potential use</p>` : ''}
    <div class="zone-flags"><span>${critical ? `${critical} critical` : 'No critical plots'}</span><span>${dry} below stress</span>${delivered > 0 ? `<span class="flow-tag">${L(delivered)} delivered this cycle</span>` : ''}</div>
    <div class="plots">${cells.map(plotButton).join('')}</div></section>`;
}

function renderAgentNetwork() {
  const zones = state.zone_names;
  const points = {North:[300,42], East:[500,160], South:[300,278], West:[100,160], Manager:[300,160]};
  const current = (state.messages || []).filter(message => message.cycle === state.tick);
  const fresh = current.filter(message => {
    const key = `${message.id}:${message.cycle}`;
    if (seenNetworkEvents.has(key)) return false;
    seenNetworkEvents.add(key);
    return true;
  });
  while (seenNetworkEvents.size > 300) seenNetworkEvents.delete(seenNetworkEvents.values().next().value);
  $('network-cycle').textContent = state.tick ? `Cycle ${state.tick} · ${current.length} recorded messages` : 'Waiting for a cycle';
  const nodeFor = name => name === 'Manager' ? 'Manager' : zones.find(zone => zone === name) || null;
  const edgeCounts = new Map();
  for (const message of current) {
    const sender = nodeFor(message.sender), recipient = nodeFor(message.recipient);
    const targets = recipient ? [recipient] : message.recipient === 'all' ? zones.filter(zone => zone !== sender) : [];
    if (!sender) continue;
    for (const target of targets) {
      if (sender === target) continue;
      const key = `${sender}|${target}|${message.kind}`;
      edgeCounts.set(key, (edgeCounts.get(key) || 0) + 1);
    }
  }
  const edges = [...edgeCounts].map(([key,count]) => {
    const [from,to,kind] = key.split('|'), [x1,y1] = points[from], [x2,y2] = points[to];
    const category = /negotiat|offer|counter/i.test(kind) ? 'negotiation' : /diagnos|task|evidence/i.test(kind) ? 'diagnostic' : /decision|allocation/i.test(kind) ? 'decision' : 'message';
    return `<path class="network-edge ${category}${fresh.length ? ' fresh' : ''}" d="M${x1} ${y1} Q300 160 ${x2} ${y2}" marker-end="url(#edge-arrow)"><title>${esc(from)} to ${esc(to)} · ${esc(kind)} · ${count} message${count === 1 ? '' : 's'}</title></path>`;
  }).join('');
  const nodes = [...zones,'Manager'].map(name => {
    const [x,y] = points[name], manager = name === 'Manager', profile = manager ? null : zoneProfile(name);
    const request = manager ? null : state.requests.find(row => row.zone === name);
    const result = request ? `${L(request.allocated)} approved · ${L(request.delivered ?? 0)} delivered` : '';
    return `<g class="network-node ${manager ? 'manager-node' : 'zone-node'}" transform="translate(${x} ${y})"><circle r="${manager ? 31 : 26}"/><text class="network-node-title" y="-2">${esc(manager ? 'Manager' : name)}</text><text class="network-node-sub" y="12">${esc(manager ? 'Coordinator' : profile?.crop || 'Zone agent')}</text>${result ? `<text class="network-node-data" y="43">${result}</text>` : ''}</g>`;
  }).join('');
  const recent = current.slice(0,5);
  $('agent-network').innerHTML = `<div class="network-visual"><svg viewBox="0 0 600 320" role="img" aria-label="Configured zone agents and Manager. Colored lines show messages recorded during the current simulation cycle.">
      <defs><marker id="edge-arrow" markerWidth="7" markerHeight="7" refX="6" refY="3.5" orient="auto"><path d="M0 0L7 3.5L0 7z" fill="#a9b9ad"/></marker></defs>
      <path class="network-link" d="M300 42Q300 100 300 129M500 160Q420 160 331 160M300 278Q300 220 300 191M100 160Q180 160 269 160"/>${edges}${nodes}</svg>
      <div class="network-legend"><span><i class="legend-message"></i>Message</span><span><i class="legend-negotiation"></i>Negotiation</span><span><i class="legend-diagnostic"></i>Diagnosis</span></div></div>
    <ol class="network-events">${recent.length ? recent.map(message => `<li><span class="network-event-kind">${esc(message.kind)}</span><span class="network-event-route">${esc(message.sender)} → ${esc(message.recipient)}</span><span class="network-event-text">${esc(message.text)}</span></li>`).join('') : `<li class="network-empty">${state.tick ? 'No agent messages were recorded in this cycle.' : 'Step the simulation to see messages recorded by the agents.'}</li>`}</ol>`;
}

function plotButton(cell) {
  const moisture = cell.moisture, status = stateOf(moisture, cell), plan = cell.plan;
  const decision = decisionFor(cell.id);
  const delivered = decision?.delivered ?? 0, watered = delivered > 0;
  const forecastStatus = plan ? stateOf(plan.forecast, cell) : 'unknown';
  const visualStatus = fieldLayer === 'forecast' ? forecastStatus : status;
  const value = fieldLayer === 'forecast' ? (plan ? pct(plan.forecast) : '—')
    : fieldLayer === 'water' ? (state.tick ? L(delivered) : '—')
      : fieldLayer === 'demand' ? (plan ? L(plan.amount) : '—') : pct(moisture);
  const aria = `${cell.id}, ${esc(cell.crop)}, ${Math.round(moisture)} percent simulated soil moisture, ${STATE_LABEL[status].toLowerCase()}${plan ? `, agent forecast ${Math.round(plan.forecast)} percent` : ', no agent forecast yet'}${watered ? `, ${L(delivered)} delivered this cycle` : ''}`;
  return `<button class="plot ${visualStatus}${watered ? ' watered' : ''}${cell.id === selected ? ' sel' : ''}"
      data-cell="${esc(cell.id)}" aria-pressed="${cell.id === selected}"
      aria-label="${aria}" title="${esc(cell.id)} · ${esc(cell.crop)} · ${pct(moisture)} simulated moisture${plan ? ` · ${pct(plan.forecast)} forecast` : ''}${watered ? ` · ${L(delivered)} delivered` : ''}">
    <span class="pid">${esc(cell.id)}</span><span class="pct">${value}</span></button>`;
}

// ---------- decision board and feedback ----------
function renderDecisionBoard() {
  const rows = state.assessment?.decision_board;
  $('decision-board-cycle').textContent = state.tick ? clockAt(state.tick) : 'Waiting to start';
  if (!rows) {
    $('decision-board').innerHTML = '<p class="soft">Step one cycle to compare the four agents’ needs and the Manager’s decisions.</p>';
    $('negotiation').innerHTML = '<p class="soft">Offers, responses, and confirmations appear after a BDI cycle with water requests.</p>';
    return;
  }
  const maxRequest = Math.max(1, ...rows.map(row => row.requested));
  $('decision-board').innerHTML = `<div class="table-box"><table class="decision-table">
    <caption class="small soft">Protection is a forecast need; actual delivery can be lower than authorization when an emitter is blocked.</caption>
    <thead><tr><th scope="col">Zone / crop</th><th scope="col">Time to stress</th><th scope="col">Requested</th><th scope="col">Protection</th><th scope="col">Offered</th><th scope="col">Authorized</th><th scope="col">Delivered</th><th scope="col">Manager’s reason</th></tr></thead>
    <tbody>${rows.map(r => `<tr><th scope="row">${esc(r.zone)}<span class="crop-name">${esc(r.crop)}</span></th>
      <td>${deadlineLabel(r.deadline_cycles)}</td><td class="num">${L(r.requested)}</td><td class="num">${L(r.protective)}</td>
      <td class="num">${r.offered == null ? '—' : L(r.offered)}</td><td class="num">${L(r.allocated)}</td><td class="num">${L(r.delivered)}</td>
      <td class="decision-reason">${esc(r.reason)}${r.deferred ? `<span class="small soft"> ${r.deferred} deferred plots.</span>` : ''}</td></tr>`).join('')}</tbody>
  </table></div>`;
  $('decision-board').insertAdjacentHTML('beforeend', `<div class="allocation-visual" aria-label="Requested, authorized and delivered water by zone">
    <div class="allocation-heading"><h3>Water allocation by zone</h3><div class="allocation-legend"><span><i class="requested-key"></i>Requested</span><span><i class="approved-key"></i>Authorized</span><span><i class="delivered-key"></i>Delivered</span></div></div>
    ${rows.map(row => `<div class="allocation-row"><strong>${esc(row.zone)}</strong><div class="allocation-track" role="img" aria-label="${esc(row.zone)}: ${L(row.requested)} requested, ${L(row.allocated)} authorized, ${L(row.delivered)} delivered"><i class="allocation-request" style="width:${100 * row.requested / maxRequest}%"></i><i class="allocation-approved" style="width:${100 * row.allocated / maxRequest}%"></i><i class="allocation-delivered" style="width:${100 * row.delivered / maxRequest}%"></i></div><span class="mono small">${L(row.delivered)} / ${L(row.requested)}</span></div>`).join('')}
    <p class="small muted">Bars use one shared scale; delivered water can be less than authorized when a simulated emitter is blocked.</p></div>`);
  const round = state.assessment?.negotiation;
  if (!round) {
    $('negotiation').innerHTML = `<p class="soft">${state.policy === 'baseline' ? 'Baseline does not negotiate.' : 'No final water requests to negotiate this cycle.'}</p>`;
    return;
  }
  $('negotiation').innerHTML = `<p class="soft small">${esc(round.rule)}</p><ol class="negotiation-list">${state.zone_names.map(zone => {
    const plots = round.plots.filter(r => r.zone === zone);
    if (!plots.length) return `<li><strong>${esc(zone)}</strong><p class="soft">No active requests in this round; monitoring or already deferred after shared diagnosis.</p></li>`;
    const count = action => plots.filter(r => r.action === action).length;
    const offered = plots.reduce((sum, r) => sum + r.offered, 0), allocated = plots.reduce((sum, r) => sum + r.allocated, 0);
    const unmet = plots.filter(r => !r.minimum_met).length;
    return `<li><strong>${esc(zone)} · ${esc(plots[0].crop)}</strong><p>Manager offered <b>${L(offered)}</b>.</p>
      <p class="soft">Agent accepted ${count('accept')}, countered ${count('counter')}, and deferred ${count('defer')} plot offers.</p>
      <p>Manager confirmed <b>${L(allocated)}</b>${Math.abs(allocated - offered) > .5 ? ` (${allocated > offered ? '+' : '−'}${L(Math.abs(allocated - offered))} from the offer)` : ''}.</p>
      ${unmet ? `<p class="soft small">${unmet} protective needs remain partly unmet and return for review next cycle.</p>` : ''}</li>`;
  }).join('')}</ol>`;
}

function outcomeLabel(o) {
  if (o.investigation) return 'Investigation open';
  return ({waiting:'Waiting for watering', unavailable:'Sensor unavailable', collecting:'Collecting evidence',
           suspect:'Possible shortfall', investigate:'Investigation open', consistent:'Response consistent',
           recovered:'Response recovered', inconclusive:'Inconclusive'})[o.status] || o.status;
}

function renderOutcomes() {
  const checks = state.assessment?.outcomes || [];
  const active = checks.filter(o => o.investigation);
  const suspects = checks.filter(o => !o.investigation && o.failed_windows > 0);
  $('outcomes-summary').textContent = `${active.length} investigations · ${suspects.length} suspicions`;
  const expanded = $('outcome-details')?.open;
  const ordered = [...checks].sort((a, b) => Number(b.investigation) - Number(a.investigation) || b.failed_windows - a.failed_windows || a.cell.localeCompare(b.cell));
  $('outcomes').innerHTML = `${active.length ? `<p class="outcome-alert">${active.map(o => esc(o.cell)).join(', ')}: repeated shortfalls. Inspect the emitter, sensor, and drying conditions. The cause remains unconfirmed.</p>` : `<p class="soft">${checks.length ? 'No response investigation is currently open. A quiet monitor is not proof that every dose worked.' : 'Run a few cycles to collect observations after watering.'}</p>`}
    <p class="small soft">Try “Investigate a blocked emitter”: E-01 starts blocked with ideal soil sensors. Step ten cycles, select E-01, then repair its emitter to watch recovery. In other scenarios, noise can require longer observation windows.</p>
    <details class="disclosure" id="outcome-details" ${expanded ? 'open' : ''}><summary>Observation evidence by plot</summary>
    <div class="table-box"><table><thead><tr><th scope="col">Plot</th><th scope="col">Result</th><th scope="col">Expected</th><th scope="col">Observed</th><th scope="col">Tolerance</th><th scope="col">Failed windows</th></tr></thead>
    <tbody>${ordered.map(o => `<tr><th scope="row"><button class="plot-link" data-cell="${esc(o.cell)}">${esc(o.cell)}</button></th><td>${esc(outcomeLabel(o))}</td>
      <td>${o.expected == null ? '—' : precisePct(o.expected)}</td><td>${o.observed == null ? '—' : precisePct(o.observed)}</td>
      <td>${o.tolerance == null ? '—' : Number(o.tolerance.toFixed(2)) + ' points'}</td><td>${o.failed_windows}</td></tr>`).join('')}</tbody></table></div>
    <p class="small soft">Readings are taken before this cycle’s watering. Comparisons use the agent’s drying estimate and approved doses, not hidden simulator fault flags. Each failed window is counted once; two consistent windows close an investigation.</p></details>`;
}

// ---------- cycle report ----------
function renderManager() {
  const a = state.assessment;
  const report = a?.cycle_report;
  $('cycle-label').textContent = state.tick ? clockAt(state.tick) : 'Waiting to start';
  if (!report) {
    $('manager').innerHTML = '<p class="soft">Step one cycle to see the agents’ decisions and the resulting soil conditions.</p>';
    return;
  }

  const {totals, zones} = report;
  const criticalZones = zones.filter(zone => zone.critical_after > 0).map(zone => zone.zone);
  const deferredZones = zones.filter(zone => zone.deferred > 0).map(zone => zone.zone);
  const recovered = zones.reduce((sum, zone) => sum + zone.recovered.length, 0);
  const newlyCritical = zones.reduce((sum, zone) => sum + zone.newly_critical.length, 0);
  const scope = {'normal': 'Normal', 'local': 'Local problem', 'farm-wide': 'Farm-wide problem'}[a.level];
  const remaining = criticalZones.length ? `Critical plots remain in ${list(criticalZones)}.` : 'No plots ended the cycle in the critical range.';

  let html = `<div class="cycle-report">
    <section><h3>Observed before watering</h3>
      <p><strong>${esc(scope)}.</strong> The agents estimated ${plural(totals.estimated_dry, 'plot')} below their crop’s stress line.
      ${a.stressed.length ? `Stressed zones: ${esc(list(a.stressed))}.` : ''}</p></section>
    <section><h3>Decision</h3>
      <p class="soft">${esc(a.allocation_policy || 'Critical requests are served first.')}</p>
      <p>Final requests totaled <strong>${L(totals.requested)}</strong>.
      ${totals.deferred ? `${esc(list(deferredZones))} deferred ${plural(totals.deferred, 'dose')} after sharing evidence.` : 'No doses were deferred in response to shared evidence.'}</p></section>
    <section><h3>Water delivered</h3>
      <p><strong>${L(totals.delivered)}</strong> reached plots this cycle. The shared pump can deliver up to ${L(report.delivery_limit)}
      and each plot can receive up to ${L(report.plot_limit)}.
      The tank ended the cycle with ${L(report.tank_remaining)}.</p></section>
    ${totals.unfilled > .5 ? `<p class="soft">${L(totals.unfilled)} of the final requests remain unfilled and will be reconsidered next cycle.</p>` : ''}
    ${report.irrigation_drainage > .5 ? `<p class="soft">${L(report.irrigation_drainage)} drained past field capacity.</p>` : ''}
    <section><h3>Soil after irrigation and weather</h3>
      <p><strong>Critical plots: ${totals.critical_before} → ${totals.critical_after}.</strong>
      Plots below the watering threshold: ${totals.dry_before} → ${totals.dry_after}.</p>
      <p>${recovered} left the critical range; ${newlyCritical} entered it. ${esc(remaining)}</p>
      ${state.et_fraction != null ? `<p>Actual water use reached <strong>${pct(100 * state.et_fraction)}</strong> of potential crop demand over this run.</p>` : ''}
    </section>
  </div>`;

  const expanded = $('cycle-breakdown')?.open;
  html += `<details class="disclosure" id="cycle-breakdown" ${expanded ? 'open' : ''}>
    <summary>Zone breakdown and evidence</summary>
    <div class="table-box"><table>
      <caption class="small muted">Simulated soil before → after the cycle</caption>
      <thead><tr><th scope="col">Zone</th><th scope="col">Dry plots</th><th scope="col">Critical plots</th>
        <th scope="col">Final request</th><th scope="col">Delivered</th><th scope="col">Deferred doses</th></tr></thead>
      <tbody>${zones.map(z => `<tr><th scope="row">${esc(z.zone)} · ${esc(z.crop || 'Tomato')}</th><td>${z.dry_before} → ${z.dry_after}</td>
        <td>${z.critical_before} → ${z.critical_after}</td><td>${L(z.requested)}</td>
        <td>${L(z.delivered)}</td><td>${z.deferred}</td></tr>`).join('')}</tbody>
    </table></div>
    ${zones.map(z => {
      const changed = [];
      if (z.recovered.length) changed.push(`Left critical: ${z.recovered.join(', ')}.`);
      if (z.newly_critical.length) changed.push(`Became critical: ${z.newly_critical.join(', ')}.`);
      if (z.still_critical?.length) changed.push(`Still critical: ${z.still_critical.join(', ')}.`);
      return changed.length ? `<p class="soft small">${esc(z.zone)} · ${esc(changed.join(' '))}</p>` : '';
    }).join('')}`;

  const outlook = a.shared_outlook;
  if (outlook) html += `<p class="soft">${esc(outlook.message)}</p>`;
  for (const finding of outlook?.findings || []) {
    html += `<div class="plot-decision">
      <h3>${esc(finding.label)}</h3>
      <p class="soft">${esc(finding.interpretation)}</p>
      <ul class="soft evidence-list">${finding.evidence.map(item => `<li>${esc(item)}</li>`).join('')}</ul>
    </div>`;
  }
  const investigation = outlook?.investigation;
  if (investigation) html += `<div class="plot-decision">
    <h3>Diagnostic investigation · cycle ${investigation.cycle}</h3>
    <p class="soft">${esc(investigation.message)}</p>
    ${investigation.plot_ids?.length ? `<p class="soft">Evidence: ${esc(investigation.plot_ids.join(', '))}.</p>` : ''}
  </div>`;
  const signal = state.water_price;
  if (signal) html += `<p class="soft">Water price ×${signal.price.toFixed(2)}.
    ${signal.projection ? `Next 24 h: ${L(signal.projection.overflow)} projected spill,
      ${L(signal.projection.unmet)} unmet demand, ${L(signal.projection.ending)} projected ending tank balance.` :
      'Price uses the tank level before watering.'}</p>`;
  $('manager').innerHTML = html + '</details>';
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
  const s = state, full = s.capacity, share = s.tank / full, use = referenceDailyDemand();
  $('tank-ref').innerHTML = `Capacity <b style="color:var(--text)">${L(full)}</b>`;
  $('tank').innerHTML = `<div class="tank-level"><b>${L(s.tank)}</b><span class="soft">${share > 1 ? 'more than a full tank' : `of ${L(full)} · ${Math.round(share * 100)}% full`}</span></div>
    <div class="meter${share < .1 ? ' low' : ''}" role="meter" aria-label="Tank level" aria-valuemin="0" aria-valuemax="${full}" aria-valuenow="${Math.round(Math.min(s.tank, full))}"><span style="width:${Math.min(100, share * 100).toFixed(1)}%"></span></div>
    <div class="scale"><span>0 L</span><span>${L(full)} (full)</span></div>
    <div class="pair-loose"><div><div class="label">Covers about</div><div class="v">${s.tank > 0 ? `${(s.tank / use).toFixed(1)} days at reference demand` : 'Nothing'}</div><div class="label">Reference demand is ${L(Math.round(use / 1000) * 1000)} per day</div></div>
      <div><div class="label">Supply into the tank</div><div class="v">${s.pump_off_left ? 'Stopped' : `${L(s.supply_per_day)} a day`}</div>
        <div class="label">${s.pump_off_left ? `Pump failure, ${left(s.pump_off_left)}` : `The farm's daily water quota`}</div></div></div>
    <div class="label">Used so far ${L(s.used)} · supplied ${L(s.supplied)}${s.added ? ` · topped up ${L(s.added)}` : ''}${s.spilled ? ` · overflowed ${L(s.spilled)} while full` : ''}</div>
    ${s.tank <= 0 ? `<div class="empty-tank"><span class="strong">The tank is empty. Requests are rejected until the supply or a top-up refills it.</span><button class="btn water" data-action="refill">Top up ${L(s.environment.refill_litres)}</button></div>` : ''}`;
}

// ---------- selected plot ----------
function renderPlot() {
  const s = state;
  const cell = selected && s.cells.find(x => x.id === selected);
  if (!cell) {
    const lowest = [...s.cells].sort((a, b) => a.moisture - b.moisture).slice(0, 3);
    $('plot').innerHTML = `<div class="plot-empty">
      <span class="plot-empty-mark" aria-hidden="true">⌖</span>
      <p class="eyebrow">PLOT INSPECTOR</p>
      <h2 id="plot-title">Choose a plot</h2>
      <p class="muted">Select a tile to compare soil state, sensor reading, agent estimate, forecast, and the latest decision.</p>
      <div class="plot-shortlist"><span>Lowest moisture now</span>${lowest.map(c => `<button class="plot-shortcut" data-cell="${esc(c.id)}"><span>${esc(c.id)} · ${esc(c.crop)}</span><strong>${pct(c.moisture)}</strong></button>`).join('')}</div>
    </div>`;
    return;
  }
  const c = {...cfg(), ...cell};
  const p = cell.plan, r = decisionFor(cell.id), st = stateOf(cell.moisture, cell), zone = esc(cell.zone);
  const expanded = $('plot-context')?.open;
  const h = cell.history, n = Math.max(1, h.length - 1), x = i => i * 220 / n, y = v => (100 - v) * .72;
  const path = h.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(' ');
  const hours = (h.length - 1) * c.tick_minutes / 60;
  const est = p && `estimated it at ${pct(p.level)} and expected about ${pct(p.forecast)} in an hour`;
  let agent, mgr = 'Nothing to decide for this plot this cycle.';
  const bdi = p?.bdi;
  const air = bdi?.belief.weather;
  if (!p) agent = `No cycles have run yet, so the ${zone} agent has not looked at this plot.`;
  else if (bdi) agent = `${bdi.intention.reason} ${p.amount ? `Requested ${L(p.amount)}.` : 'Monitoring this cycle.'}`;
  else if (p.warming_up) agent = `The ${zone} agent has ${plural(p.readings, 'reading')} of this plot so far and waits for ${s.agent_config.min_readings} before acting, because one reading can be off by ±${c.sensor_noise.toFixed(1)} points.`;
  else if (p.option === 'wait') agent = Object.keys(p.options).length === 1 ? `The ${zone} agent ${est}, at field capacity, so it did not ask for water.`
    : p.forecast >= c.trigger ? `The ${zone} agent ${est}, above the ${c.trigger}% line, so it did not ask for water.`
    : `The ${zone} agent ${est}. That is below the line, but at the current water price waiting still scored better than watering.`;
  else agent = `The ${zone} agent ${est}, so it asked for ${L(p.amount)}: ` + (p.option === 'full' ? `enough to refill it to field capacity (${c.target}%)` : 'half of a full refill, to save water') +
    (p.priority === 'critical' ? `. Below ${c.critical}%, so it marked the request critical.` : '.');
  if (r) mgr = r.reason;
  $('plot').innerHTML = `<div class="plot-head"><h2 id="plot-title" tabindex="-1">${esc(cell.id)} <span class="sub">${zone}</span></h2>
    <span class="badge ${st}">${STATE_LABEL[st]}</span></div>
    <p class="soft">${esc(cell.crop)} · ${esc(cell.stage)} · Shared loam soil<br>Stress below ${pct(c.trigger)} · ${c.root_depth_m} m roots · ${num(c.litres_per_point)} L per moisture point</p>
    ${cell.kc != null ? `<details class="disclosure" id="crop-math" ${$('crop-math')?.open ? 'open' : ''}>
      <summary>How this crop uses water</summary>
      <p>Day ${Math.floor(cell.age_days)} · ${esc(cell.stage)}. The crop coefficient (Kc) changes as the plant grows.</p>
      <p>Reference evaporation and transpiration (ET₀) × Kc = potential crop demand (ETc).</p>
      <p><strong>${cell.eto_mm_day.toFixed(2)} × ${cell.kc.toFixed(3)} ≈ ${cell.etc_mm_day.toFixed(2)} mm/day</strong> · ${L(cell.etc_mm_day * cfg().cell_area_m2)} per plot at standard conditions.</p>
      <p>The root zone stores ${cell.taw_mm.toFixed(1)} mm of available water. The crop can use ${cell.raw_mm.toFixed(1)} mm before stress begins. Current stress factor (Ks) is ${Math.min(1, cell.moisture / cell.trigger).toFixed(2)}.</p>
      <p class="small soft">Tucson 11 W, NOAA 2024–25 monthly temperature averages. FAO-56 Hargreaves estimate with simulated heat. Rain, local drying and water stress change actual use. The irrigation request also considers stored water.</p>
      <p><a href="https://www.fao.org/4/X0490E/x0490e0b.htm" target="_blank" rel="noopener">FAO crop coefficients</a> · <a href="https://www.fao.org/4/X0490E/x0490e0e.htm" target="_blank" rel="noopener">Root storage and stress</a></p>
    </details>` : ''}
    <div class="plot-summary plot-readings" aria-label="Plot readings and forecast">
      <div><div class="label">Simulator soil</div><strong>${pct(cell.moisture)}</strong><small>Model state</small></div>
      ${p ? `<div><div class="label">Sensor</div><strong>${p.reading == null ? '—' : pct(p.reading)}</strong><small>${p.reading == null ? 'Unavailable' : 'Observed input'}</small></div>
        <div><div class="label">Agent estimate</div><strong>${pct(p.level)}</strong><small>Smoothed view</small></div>
        <div><div class="label">1 h forecast</div><strong>${air ? precisePct(p.forecast) : pct(p.forecast)}</strong><small>Before watering</small></div>` : '<div class="plot-reading-empty">Agent reading and forecast appear after a simulation cycle.</div>'}
    </div>
    ${air ? `<p class="soft small">Forecast uses ${air.temperature.toFixed(1)} °C and ${pct(air.humidity)} relative humidity.</p>` : ''}
    <div class="plot-sequence" aria-label="Agent and Manager decision sequence">
      <div class="sequence-step"><span class="step-number">1</span><div><h3>Agent request</h3><p>${p ? p.amount ? `Requested <strong>${L(p.amount)}</strong>${p.priority === 'critical' ? ' · Critical' : ''}` : 'Monitoring · no water requested' : 'Waiting for the first observation'}</p><p class="small soft">${esc(agent)}</p></div></div>
      <div class="sequence-step"><span class="step-number">2</span><div><h3>Manager decision</h3><p>${r ? `${L(r.allocated)} approved` : 'No decision recorded yet'}${p && p.negotiation ? ` · opening offer ${L(p.negotiation.offered)}` : ''}</p><p class="small soft">${esc(mgr)}</p></div></div>
      <div class="sequence-step"><span class="step-number">3</span><div><h3>Water delivered</h3><p>${r ? r.delivered == null ? 'Delivery not recorded' : `<strong>${L(r.delivered)}</strong> delivered` : 'No delivery recorded this cycle'}</p><p class="small soft">Delivery can be lower than approval if the simulated emitter is blocked.</p></div></div>
    </div>
    ${bdi ? `<details class="disclosure plot-decision plot-reason" id="plot-reason" ${$('plot-reason')?.open ? 'open' : ''}>
      <summary>Agent reasoning and shared evidence <span class="small muted">BDI = beliefs, desires, intentions</span></summary>
      <h3>Active intention</h3>
      <p><strong>${esc(bdi.intention.goal)}${bdi.intention.target == null ? '' : ` to ${pct(bdi.intention.target)}`}</strong> · ${esc(bdi.intention.transition)}</p>
      <p class="soft">${esc(bdi.intention.reason)}</p>
      ${bdi.shared_evidence ? `<p class="soft">Original proposal: ${L(bdi.proposed_litres)}. Revised after reports from ${esc(bdi.shared_evidence.zones.join(', '))}.</p>` : ''}
    </details>` : ''}
    ${p?.minimum_dose !== undefined ? `<div class="plot-decision"><h3>Crop needs and Manager decision</h3><p>${deadlineLabel(p.deadline_cycles)} · ${esc(p.confidence)} confidence</p><p>Protective need: <strong>${L(p.minimum_dose)}</strong>. Desired refill: ${L(p.amount)}.</p><p class="soft">${esc(mgr)}</p></div>` : ''}
    ${p?.negotiation ? `<details class="disclosure plot-decision plot-reason" id="plot-negotiation" ${$('plot-negotiation')?.open ? 'open' : ''}><summary>Water negotiation <span class="small muted">Offer and response</span></summary><p>Offered ${L(p.negotiation.offered)} · ${esc(p.negotiation.action)} · feasible protection ${L(p.negotiation.minimum)}</p><p class="soft">${esc(p.negotiation.reason)}</p><p>Confirmed ${L(r?.allocated || 0)} for this cycle. Reconsidered next cycle.</p></details>` : ''}
    ${p?.outcome ? `<details class="disclosure plot-decision plot-reason" id="plot-outcome" ${$('plot-outcome')?.open ? 'open' : ''}><summary>Irrigation response · ${esc(outcomeLabel(p.outcome))}</summary><p class="soft">${esc(p.outcome.reason)}</p>${p.outcome.expected != null ? `<p>Expected ${precisePct(p.outcome.expected)} · observed ${precisePct(p.outcome.observed)} · tolerance ${Number(p.outcome.tolerance.toFixed(2))} points.</p>` : ''}<p class="small soft">Checked before this cycle’s watering; ${p.outcome.failed_windows} failed windows. ${p.outcome.investigation ? 'Investigation open; small test doses while irrigation is needed.' : ''}</p></details>` : ''}
    <div class="plot-decision"><h3>Simulator fault control</h3>
      <p class="small soft">${cell.emitter_blocked ? 'Emitter blocked; no approved water reaches this plot.' : 'Emitter working.'} Agents learn from observations, not this switch.</p>
      <button class="btn" data-event="${cell.emitter_blocked ? 'repair-emitter' : 'block-emitter'}">${cell.emitter_blocked ? 'Repair emitter' : 'Block emitter'}</button>
    </div>
    <details class="disclosure" id="plot-context" ${expanded ? 'open' : ''}>
      <summary>Plot history and readings</summary>
      ${p ? `<p class="soft">Start of cycle: ${p.reading == null ? 'sensor unavailable; estimate carried forward' : `sensor ${pct(p.reading)}`}.
        Agent estimate: ${pct(p.level)}.</p>` : ''}
      ${air ? `<p class="soft">From soil readings alone: <b>${precisePct(air.soil_only_forecast)}</b>.
        With temperature and humidity: <b>${precisePct(p.forecast)}</b>.</p>` : ''}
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
  $('chart-range').textContent = `${clockAt(hist[0][0])} to ${clockAt(last[0])} · percent of available water`;
  $('chart-legend').innerHTML = zones.map((z, i) => `<span><span style="width:16px;height:2px;border-radius:1px;background:${zoneColor(z)}"></span>${esc(z)} · ${esc(zoneProfile(z).crop || 'Tomato')} <b>${pct(last[i + 1])}</b> (stress ${pct(zoneProfile(z).trigger ?? c.trigger)})</span>`).join('') +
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
  for (const v of [100, 75, 50, 25, 0]) g += `<text x="${m.l - 6}" y="${Y(v) + 4}" text-anchor="end" font-size="11" class="mono" fill="var(--muted)">${v}%</text>`;
  for (const z of state.zones) {
    g += `<line x1="${m.l}" x2="${W - m.r}" y1="${Y(z.trigger ?? c.trigger)}" y2="${Y(z.trigger ?? c.trigger)}" stroke="${zoneColor(z.name)}" opacity=".5" stroke-dasharray="4 4"/>`;
  }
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
const KINDS = [['all', 'All'], ['water-negotiation', 'Water negotiation'], ['irrigation-outcome', 'Irrigation response'], ['recommendation', 'Recommendations'], ['decision', 'Manager decisions'], ['intention', 'Intention changes'], ['zone-evidence', 'Zone evidence'], ['shared-outlook', 'Shared outlook'], ['diagnostic-task', 'Diagnostic tasks'], ['irrigation-plan', 'Irrigation plans'], ['zone-status', 'Zone status'], ['tank-status', 'Tank broadcasts']];
const KIND_DOT = {'water-negotiation': 'var(--water)', 'irrigation-outcome': 'var(--crit)', recommendation: '#8D99A5', decision: '#5FA37E', intention: '#8D99A5', 'zone-evidence': '#B5AC98', 'shared-outlook': 'var(--water)', 'diagnostic-task': '#B5AC98', 'irrigation-plan': 'var(--water)', 'zone-status': '#B5AC98', 'tank-status': 'var(--water)'};
const KIND_ONE = {'water-negotiation': 'Water negotiation', 'irrigation-outcome': 'Irrigation response', recommendation: 'Recommendation', decision: 'Manager decision', intention: 'Intention change', 'zone-evidence': 'Zone evidence', 'shared-outlook': 'Shared outlook', 'diagnostic-task': 'Diagnostic task', 'irrigation-plan': 'Irrigation plan', 'zone-status': 'Zone status', 'tank-status': 'Tank broadcast'};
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
      <td>${({full: 'Full refill', part: 'Half refill', protect: 'Protective dose'})[r.option]}, ${L(r.amount)}</td><td><span class="pill ${cls}">${dec}</span>${r.delivered != null && Math.abs(r.delivered - r.allocated) > .5 ? `<div class="small soft">Actually delivered ${L(r.delivered)}</div>` : ''}</td></tr>`; }).join('');
}
function exportCsv() {
  const q = v => `"${String(v).replace(/"/g, '""')}"`;
  const lines = [['cycle', 'time', 'cell', 'zone', 'estimate_pct', 'forecast_pct', 'priority', 'recommended', 'litres_asked', 'decision', 'litres_authorized', 'litres_delivered', 'manager_reason'].join(',')]
    .concat(filteredRows().map(r => [r.tick, clockAt(r.tick - 1), r.cell, r.zone, r.level.toFixed(1), r.forecast.toFixed(1), r.priority, r.option, Math.round(r.amount), r.status, Math.round(r.allocated), Math.round(r.delivered ?? r.allocated), r.reason].map(q).join(',')));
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
function renderCompareChart(runs, metric, label, maximum, formatter) {
  const colors = ['var(--z-north)', 'var(--z-east)', 'var(--z-west)', 'var(--z-south)'];
  const max = Math.max(maximum, 1);
  return `<section class="compare-chart"><h3>${label}</h3>${runs.map((run, i) => {
    const value = Number(run.summary[metric] || 0), width = Math.min(100, value / max * 100);
    return `<div class="compare-bar-row"><span class="compare-bar-name" title="${esc(run.name)}">${esc(run.name)}</span>
      <span class="compare-bar-track"><i style="width:${width}%;background:${colors[i % colors.length]}"></i></span>
      <b>${formatter(value)}</b></div>`;
  }).join('')}</section>`;
}
function renderRunComparison() {
  const comparisonRuns = runHistory.filter(run => selectedRunIds.has(run.id)).slice(0, 4);
  $('compare-panel').hidden = comparisonRuns.length < 2;
  if (comparisonRuns.length < 2) return;
  const summaries = comparisonRuns.map(run => run.summary);
  const matchingConditions = summaries.every(s => s.simulation_model && s.seed != null) &&
    new Set(comparisonRuns.map(({scenario, summary: s}) =>
      JSON.stringify([scenario, s.simulation_model, s.seed, s.pricing, s.simulated_hours]))).size === 1;
  $('compare-context').textContent = matchingConditions
    ? 'Scenario, model, seed, duration, and pricing match. Check for manual events before attributing differences to policy.'
    : 'Runs differ in scenario, model, seed, duration, or pricing, or an older run lacks this information.';
  const maxUsed = Math.max(...summaries.map(s => Number(s.used || 0)));
  $('compare-charts').innerHTML = renderCompareChart(comparisonRuns, 'average_moisture', 'Average plot moisture', 100, pct) +
    renderCompareChart(comparisonRuns, 'used', 'Irrigation applied', maxUsed, L);
  $('compare-head').innerHTML = `<tr><th>Measure</th>${comparisonRuns.map(r => `<th>${esc(r.name)}<small>${esc(r.summary.scenario_name || r.scenario)}</small></th>`).join('')}</tr>`;
  const rows = [
    ['Agent policy', r => POLICY_LABELS[r.summary.policy] || 'Baseline'],
    ['Water pricing', r => r.summary.pricing === 'forecast' ? '24-hour forecast' : 'Current tank level'],
    ['Simulation model', r => ({'mixed-crop-fao56': 'FAO-56 mixed crops', 'mixed-crop-v1': 'Mixed crops v1', 'flow-limited': 'Flow-limited'})[r.summary.simulation_model] || 'Earlier or unrecorded'],
    ['Seed', r => r.summary.seed ?? 'Unrecorded'],
    ['Duration', r => runHours(r.summary.simulated_hours)],
    ['Average moisture', r => pct(r.summary.average_moisture)],
    ['Plots below critical', r => `${r.summary.critical_plots} / ${r.summary.plot_count}`],
    ['Final tank', r => `${L(r.summary.tank)} / ${L(r.summary.capacity)}`],
    ['Irrigation applied', r => L(r.summary.used)],
    ['Water supplied', r => L(r.summary.supplied)],
    ['Tank overflow', r => r.summary.spilled == null ? 'Unrecorded' : L(r.summary.spilled)],
    ['Actual / potential water use', r => r.summary.et_fraction == null ? 'Unrecorded' : pct(100 * r.summary.et_fraction)],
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
    caption: 'Tomatoes, lettuce, peppers and wheat share the same loam soil. Each crop has its own root depth and stress line. A software agent watches each zone and suggests watering. A Manager coordinates the four zones because they all draw from the same tank.',
    takeaway: 'North’s tomatoes start critically dry. Other crops respond according to their own stress thresholds.'},
  {label: 'Read the soil', title: 'An agent starts with a sensor reading',
    caption: 'Follow one plot in East. Its sensor gives an imperfect reading. We can see the true soil moisture in the simulator, while East has to estimate it from observations.',
    takeaway: 'The reading is evidence the agent can use. The true moisture shown here is visible to the viewer.'},
  {label: 'Make a plan', title: 'East considers a small refill',
    caption: 'East estimates the plot’s moisture, then uses temperature and humidity to forecast where it may be in an hour. Based on that forecast, it initially intends to apply a protective dose.',
    takeaway: 'This is BDI in action: East forms a belief, weighs its goals, and chooses an intention.'},
  {label: 'Share evidence', title: 'North reports a more urgent need',
    caption: 'Each zone sends evidence to the Manager. North reports plots in critical condition. The Manager combines the four reports and tells the agents what the farm can afford.',
    takeaway: 'East can now judge its own request in the context of the whole farm.'},
  {label: 'Revise the plan', title: 'East decides its plot can wait',
    caption: 'East learns that urgent requests can use the pump’s delivery capacity this cycle. Its own plot is forecast to stay outside critical moisture until the next review, so East defers its dose.',
    takeaway: 'The shared report changes East’s proposal before the Manager allocates water.'},
  {label: 'Allocate water', title: 'The Manager fits the requests to the pump',
    caption: 'The Manager checks the tank, the shared pump, and each plot’s emitter. Critical plots share what can be delivered this cycle. Unfilled doses have to wait.',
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
    walkthrough = {before: run.before, after, east, north, northDecision, weatherComparison: run.weather_comparison};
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
  const {before, after, east, north, northDecision, weatherComparison} = walkthrough;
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
        card('Sensor reading', plan.reading == null ? 'Unavailable' : pct(plan.reading), 'What East observes'));
    case 2:
      return cards(card('Estimated moisture', pct(plan.level), `Based on ${plural(plan.readings, 'reading')}`),
        card('Forecast in one hour', precisePct(plan.forecast), 'If no more water is added'),
        card('Initial proposal', L(bdi.proposed_litres), 'Protective dose')) +
        (weatherComparison?.length ? `<details class="disclosure weather-comparison">
          <summary>Compare the same soil reading in different weather</summary>
          <p class="soft">In a separate example, both runs start with plot ${esc(weatherComparison[0].plot)} reading
          ${precisePct(weatherComparison[0].reading)} soil moisture. The tank and water price are the same.</p>
          ${cards(...weatherComparison.map(run => card(
            run.label, run.requested ? `Request ${L(run.requested)}` : 'Wait',
            `${run.temperature.toFixed(1)} °C · ${pct(run.humidity)} humidity · ${precisePct(run.forecast)} forecast`)))}
        </details>` : '');
    case 3:
      return cards(card('North’s urgent requests', L(outlook.reports.find(report => report.zone === 'North').urgent_demand)),
        card('Delivery budget this cycle', L(outlook.deliverable), `${L(outlook.tank)} stored in the tank`),
        card('All urgent requests', L(outlook.urgent_demand), 'Reports combined by the Manager'));
    case 4:
      return cards(card(`${east.id} · before sharing`, L(bdi.proposed_litres), 'Apply a protective dose'),
        card(`${east.id} · after sharing`, L(plan.amount), 'Defer and check again next cycle'));
    case 5:
      return cards(card(`${north.id} · requested`, L(northDecision.amount)),
        card(`${north.id} · delivered`, L(northDecision.allocated)),
        card(`${north.id} · unfilled`, L(northDecision.amount - northDecision.allocated), 'For the next review'));
    case 6:
      const totals = after.assessment.cycle_report?.totals;
      return cards(card(`${north.id} · soil moisture`, `${pct(before[north.id])} → ${pct(north.moisture)}`, `${L(northDecision.allocated)} delivered`),
        card(`${east.id} · soil moisture`, `${pct(before[east.id])} → ${pct(east.moisture)}`, 'Refill deferred'),
        ...(totals ? [card('Critical plots across the farm', `${totals.critical_before} → ${totals.critical_after}`,
          'Before → after the cycle')] : []));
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
  const t = e.target.closest('[data-event],[data-cell],[data-speed],[data-filter],[data-action],[data-field-layer]');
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
  if (t.dataset.fieldLayer) { fieldLayer = t.dataset.fieldLayer; renderField(); }
  if (t.dataset.action === 'refill') api('refill', {});
});
const reset = () => {
  pause(); selected = null; flash = '';
  api('reset', {scenario: $('scenario').value, policy: $('policy').value, pricing: $('pricing').value});
};
$('run').onclick = play;
$('step').onclick = () => { pause(); api('step', {cycles: 1}); };
$('skip').onclick = () => { pause(); api('step', {cycles: DAY()}); };
$('reset').onclick = reset; $('scenario').onchange = reset; $('policy').onchange = reset; $('pricing').onchange = reset;
$('refill').onclick = () => api('refill', {});
$('demo-start').onclick = startWalkthrough;
$('demo-next').onclick = advanceWalkthrough;
$('demo-back').onclick = () => { if (demoStep > 0) { demoStep--; renderWalkthrough(); } };
$('demo-exit').onclick = exitWalkthrough;
$('view-farm').onclick = () => showView('farm'); $('view-details').onclick = () => showView('details'); $('view-runs').onclick = () => showView('runs');
const sidebar = document.querySelector('.topbar');
const sidebarToggle = $('sidebar-toggle');
function setSidebar(open, suppressHover = false) {
  sidebar.classList.toggle('expanded', open);
  sidebar.classList.toggle('manually-collapsed', !open && suppressHover);
  sidebarToggle.setAttribute('aria-expanded', String(open));
  sidebarToggle.setAttribute('aria-label', open ? 'Close navigation' : 'Open navigation');
  sidebarToggle.title = open ? 'Close navigation' : 'Open navigation';
}
sidebarToggle.addEventListener('click', () => setSidebar(!sidebar.classList.contains('expanded'), sidebar.classList.contains('expanded')));
sidebar.addEventListener('pointerleave', () => sidebar.classList.remove('manually-collapsed'));
sidebar.addEventListener('keydown', e => { if (e.key === 'Escape' && sidebar.classList.contains('expanded')) { setSidebar(false, true); sidebarToggle.focus(); } });
document.addEventListener('pointerdown', e => { if (!sidebar.contains(e.target) && sidebar.classList.contains('expanded')) setSidebar(false); });
document.querySelector('.views').addEventListener('click', e => { if (e.target.closest('button,a')) setSidebar(false, true); });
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
