// Browser test for the pot card details. Run from the repository root with Playwright installed,
// like test_relay.cjs. A private server records into a temporary file; the fake Uno never moves water.
// Checks: reading time and units, target range, planned water, trend, formula, sensor check,
// last pulse with measured volume, warnings for a disconnected or out-of-range probe, saved record.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {mkdtempSync, rmSync} = require('node:fs');
const {tmpdir} = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright-core');

async function test() {
  const folder = mkdtempSync(path.join(tmpdir(), 'agora-page-'));
  const server = spawn('python', ['-c', [
    'import sys, server',
    'from pot_log import PotLog',
    'server.pot_log = PotLog(sys.argv[1])',
    'http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)',
    'print(http.server_port, flush=True)',
    'http.serve_forever()'
  ].join('\n'), path.join(folder, 'pots.sqlite3')], {stdio: ['ignore', 'pipe', 'ignore']});
  let browser;
  try {
    const [port] = await once(server.stdout, 'data');
    const base = 'http://127.0.0.1:' + String(port).trim();
    // These checks use the simple rule's exact doses, so they run in its testing mode (the agents decide by default).
    await fetch(base + '/api/pots/mode', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: 'advise'})});
    browser = await chromium.launch({executablePath: process.env.CHROME_PATH});
    const page = await browser.newPage({viewport: {width: 1100, height: 1000}});
    page.setDefaultTimeout(30000);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('https://**', route => route.abort());
    await page.addInitScript(() => {
      window.raw = [650, 560, 500, 500];
      let seq = 0, active = 0, timer, send;
      const port = {
        async open() {
          this.readable = new ReadableStream({start(c) {
            send = line => c.enqueue(new TextEncoder().encode(line + '\r\n'));
            timer = setInterval(() => send('RELAY ' + (++seq) + ' ' + window.raw.join(' ') + ' 1 ' + active), 250);
          }, cancel() { clearInterval(timer); }});
          this.writable = new WritableStream({write(bytes) {
            const s = new TextDecoder().decode(bytes).trim();
            if (s.startsWith('PULSE ')) {
              const [, id, pin, ms] = s.split(' ');
              active = +pin;
              setTimeout(() => { active = 0; send('END ' + id + ' ' + pin + ' OK'); }, Number(ms));
            }
          }});
        },
        async close() { clearInterval(timer); }
      };
      Object.defineProperty(navigator, 'serial', {value: {requestPort: async () => port}});
    });
    const card = () => page.innerText('#live0');
    const csv = async table => (await (await fetch(base + '/api/pots/export/' + table + '.csv')).text()).trim().split('\n');
    async function scan(i, tag, crop = '') {
      await page.selectOption('#station', String(i));
      await page.selectOption('#register', crop);
      await page.fill('#uid', tag);
      await page.press('#uid', 'Enter');
    }

    await page.goto(base + '/relay');
    assert.equal(await page.locator('#live0').innerText(), '');   // sample mode: no live details
    await page.click('#connect');
    await page.waitForFunction(() => document.querySelector('#mode').textContent === 'USB live');
    await page.click('#stop');                                   // pause while setting up
    await scan(0, '000777', 'Tomato');
    await page.locator('#pot0 summary').first().click();
    for (const [name, value] of Object.entries({dry: 900, wet: 400, capacity_ml: 200, rate: 10}))
      await page.fill('#' + name + '0', String(value));
    await page.locator('#rate0').blur();

    // Time, units, target range, planned water and the saved record.
    await page.waitForFunction(() => /50% of the calibrated span[\s\S]*Saved reading \d+/.test(document.querySelector('#live0').textContent));
    const text = await card();
    assert.match(text, /Read \d{1,2}:\d{2}:\d{2}.* \([\d.]+ s ago\) · ADC 650 → 50% of the calibrated span/);
    assert.match(text, /Target range 60%–75% \(stress line to the agents’ refill target\)/);
    assert.match(text, /Planned: 10 mL this round/);
    assert.match(text, /Trend: collecting readings/);
    const saved = text.match(/Saved reading (\d+)/)[1];
    const readings = await csv('readings');
    const cols = readings[0].split(',');
    const row = readings.find(line => line.split(',')[cols.indexOf('trace')] === saved && line.split(',')[cols.indexOf('pot')] === '0');
    assert.ok(row, 'the card’s saved reading is in the log');
    assert.equal(row.split(',')[cols.indexOf('raw')], '650');
    assert.equal(Number(row.split(',')[cols.indexOf('level')]), 50);

    // Trend over time, with the stress line and target band.
    await page.evaluate(() => {
      trends[0].points = [{t: Date.now() - 7200000, level: 62}, {t: Date.now() - 3600000, level: 56}, {t: Date.now() - 60000, level: 51}];
    });
    await page.waitForFunction(() => document.querySelector('#live0 svg.pot-trend polyline'));
    assert.match(await card(), /Last 2\.0 h: 62% → 5\d%/);
    assert.equal(await page.locator('#live0 .stress-line').count(), 1);

    // The formula from raw value to percentage, and a recorded manual check.
    await page.locator('#pot0 summary', {hasText: 'Check this value'}).click();
    await page.waitForFunction(() => document.querySelector('#formula0').textContent.includes('= 50.0%'));
    assert.match(await page.innerText('#formula0'), /100 × \(650 − 900\) ÷ \(400 − 900\) = 50\.0%/);
    await page.fill('#manual0', '47');
    await page.click('#manual-save0');
    assert.match(await page.innerText('#manual-result0'), /dashboard 50%, yours 47% \(-3\.0 points\)/);

    // After a pulse, the card shows it, and the measured volume once recorded.
    await page.click('#stop');
    await page.waitForFunction(() => /Last pulse .* ran 1000 ms · estimated 10 mL/.test(document.querySelector('#live0').textContent));
    await page.locator('#recording summary').click();
    await page.selectOption('#measure-pot', '0');
    await page.fill('#measure-ml', '9.2');
    await page.click('#measure-save');
    await page.waitForFunction(() => document.querySelector('#live0').textContent.includes('measured 9.2 mL'));
    await page.waitForFunction(() => !document.querySelector('#rec-outbox').textContent);
    const events = (await csv('events')).join('\n');
    assert.match(events, /sensor-check.*manual_level""?:47/);
    assert.match(events, /measured.*measured_ml""?:9\.2/);

    if (process.env.SCREENSHOT) await page.locator('#pot0').screenshot({path: process.env.SCREENSHOT});

    // Every kind of last pulse can be shown, including ones with no volume.
    for (const kind of ['not-started', 'interrupted', 'pulse-end']) {
      await page.evaluate(k => { lastPulses[0] = {time: Date.now(), kind: k, ms: 400, estimated_ml: null, measured_ml: null}; }, kind);
      await page.waitForFunction(k => document.querySelector('#live0').textContent.includes(
        {'not-started': 'not started by the Uno', interrupted: 'volume unknown', 'pulse-end': 'estimated unknown'}[k]), kind);
    }
    assert.doesNotMatch(await page.innerText('#priority'), /Manager unavailable/);

    // Warnings: a disconnected probe, then a reading outside calibration, then back to normal.
    await page.evaluate(() => { window.raw[0] = 0; });
    await page.waitForFunction(() => document.querySelector('#live0 .sensor-warning')?.textContent.includes('Probe disconnected'));
    await page.evaluate(() => { window.raw[0] = 950; });
    await page.waitForFunction(() => document.querySelector('#live0 .sensor-warning')?.textContent.includes('outside this pot’s calibration'));
    await page.evaluate(() => { window.raw[0] = 650; });
    await page.waitForFunction(() => !document.querySelector('#live0 .sensor-warning'));

    await page.click('#connect');
    assert.deepEqual(errors, []);
    console.log('Card times and units, target range, trend, formula, sensor check, pulse, warnings and saved record passed.');
  } finally {
    server.kill();
    await browser?.close();
    try { rmSync(folder, {recursive: true, force: true}); } catch {}
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
