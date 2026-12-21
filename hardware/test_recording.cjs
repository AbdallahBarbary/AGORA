// Browser test for recording the real pots. Run from the repository root with Playwright installed,
// like test_relay.cjs. A private server records into a temporary file; the fake Uno never moves water.
// Checks: sample data is never recorded, a live pulse is stored with the decision behind it,
// measured volumes and germination counts are stored, and the browser setup can be saved and restored.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {mkdtempSync, rmSync} = require('node:fs');
const {tmpdir} = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright-core');

async function test() {
  const folder = mkdtempSync(path.join(tmpdir(), 'agora-recording-'));
  const database = path.join(folder, 'pots.sqlite3');
  const server = spawn('python', ['-c', [
    'import sys, server',
    'from pot_log import PotLog',
    'server.pot_log = PotLog(sys.argv[1])',
    'http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)',
    'print(http.server_port, flush=True)',
    'http.serve_forever()'
  ].join('\n'), database], {stdio: ['ignore', 'pipe', 'ignore']});
  let browser;
  try {
    const [port] = await once(server.stdout, 'data');
    const base = 'http://127.0.0.1:' + String(port).trim();
    // These checks use the simple rule's exact doses, so they run in its testing mode (the agents decide by default).
    await fetch(base + '/api/pots/mode', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: 'advise'})});
    browser = await chromium.launch({executablePath: process.env.CHROME_PATH});
    const context = await browser.newContext({viewport: {width: 1100, height: 900}});
    const page = await context.newPage();
    page.setDefaultTimeout(30000);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('https://**', route => route.abort());
    await page.addInitScript(() => {
      window.sent = [];
      let seq = 0, active = 0, timer, send;
      const port = {
        async open() {
          this.readable = new ReadableStream({start(c) {
            send = line => c.enqueue(new TextEncoder().encode(line + '\r\n'));
            timer = setInterval(() => send('RELAY ' + (++seq) + ' 575 560 500 500 1 ' + active), 250);
          }, cancel() { clearInterval(timer); }});
          this.writable = new WritableStream({write(bytes) {
            const s = new TextDecoder().decode(bytes).trim();
            window.sent.push(s);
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
    const api = async p => (await fetch(base + p)).json();
    const csv = async table => (await (await fetch(base + '/api/pots/export/' + table + '.csv')).text()).trim().split('\n');
    async function scan(i, tag, crop = '') {
      await page.selectOption('#station', String(i));
      await page.selectOption('#register', crop);
      await page.fill('#uid', tag);
      await page.press('#uid', 'Enter');
    }

    // Sample readings are advised but never recorded.
    await page.goto(base + '/relay');
    await page.waitForFunction(() => document.querySelector('#rec-status').textContent.includes('never recorded'));
    await page.waitForTimeout(1500);
    assert.equal((await api('/api/pots/summary')).counts.readings, 0);

    // Live readings, decisions and a pulse are recorded with one trace number.
    await page.click('#connect');
    await page.waitForFunction(() => document.querySelector('#mode').textContent === 'USB live');
    await scan(1, '000123', 'Lettuce');
    await page.locator('#pot1 summary').first().click();
    for (const [name, value] of Object.entries({dry: 900, wet: 400, capacity_ml: 200, rate: 10}))
      await page.fill('#' + name + '1', String(value));
    await page.locator('#rate1').blur();
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('Pump ran 400 ms'));
    assert.match(await page.innerText('#rec-status'), /Recording live/);
    await page.waitForFunction(() => !document.querySelector('#rec-outbox').textContent);
    const events = (await csv('events')).filter(line => !line.includes(',mode,'));   // the testing-mode switch is recorded too
    const kinds = events.slice(1).map(line => line.split(',')[5]);
    assert.deepEqual(kinds, ['pulse-start', 'pulse-end']);
    const traces = events.slice(1).map(line => line.split(',')[7]);
    assert.equal(traces[0], traces[1]);
    const decisions = await csv('decisions');
    const header = decisions[0].split(',');
    const traceColumn = header.indexOf('trace'), potColumn = header.indexOf('pot');
    const pulseDecision = decisions.find(line =>
      line.split(',')[traceColumn] === traces[0] && line.split(',')[potColumn] === '1');
    assert.ok(pulseDecision, 'the decision behind the pulse is stored');
    assert.match(pulseDecision, /,Lettuce,/);
    assert.ok((await csv('readings')).length > 4);

    // Measured volume and germination are linked to the right pot.
    await page.locator('#recording summary').click();
    await page.selectOption('#measure-pot', '1');
    await page.fill('#measure-ml', '3.6');
    await page.click('#measure-save');
    await page.selectOption('#germ-pot', '1');
    await page.fill('#germ-seed', 'Lettuce');
    await page.fill('#germ-sown', '10');
    await page.fill('#germ-up', '4');
    await page.click('#germ-save');
    await page.fill('#germ-up', '11');
    await page.click('#germ-save');
    assert.match(await page.innerText('#germ-result'), /no more than sown/);
    await page.waitForFunction(() => !document.querySelector('#rec-outbox').textContent);
    const all = await csv('events');
    const measured = all.find(line => line.includes(',measured,'));
    assert.ok(measured.includes(',1,' + traces[0] + ','), 'measured volume uses the last pulse trace');
    assert.ok(all.some(line => line.includes(',germination,') && line.includes('sprouted')));

    // A trial runs and ends with a recorded outcome.
    await page.fill('#trial-name', 'Bench check');
    await page.click('#trial-start');
    await page.waitForFunction(() => document.querySelector('#trial-state').textContent.includes('Running: Bench check'));
    await page.selectOption('#trial-outcome', 'failed');
    await page.fill('#trial-notes', 'tube slipped');
    await page.click('#trial-end');
    await page.waitForFunction(() => document.querySelector('#trial-state').textContent === 'No trial running.');
    assert.match((await csv('trials'))[1], /Bench check,current-rule,.*tube slipped,failed/);

    // Save the setup, then restore it in a fresh browser that has none.
    await page.click('#backup-save');
    await page.waitForFunction(() => document.querySelector('#backup-result').textContent.includes('Saved to the project'));
    assert.match(await page.innerText('#backup-result'), /1 tags with crops · 0 tag links · 1 calibrated stations · 1 pump flow rates/);
    await page.click('#connect');
    const fresh = await (await browser.newContext()).newPage();
    fresh.on('pageerror', err => errors.push(err.message));
    await fresh.route('https://**', route => route.abort());
    await fresh.goto(base + '/relay');
    await fresh.locator('#recording summary').click();
    fresh.once('dialog', dialog => dialog.dismiss());
    await fresh.click('#backup-restore');
    await fresh.waitForFunction(() => document.querySelector('#backup-result').textContent === 'Restore cancelled.');
    assert.equal(await fresh.evaluate(() => localStorage.getItem('agora.relay.v1')), null);
    fresh.once('dialog', dialog => dialog.accept());
    await Promise.all([fresh.waitForEvent('load'), fresh.click('#backup-restore')]);
    const restored = await fresh.evaluate(() => JSON.parse(localStorage.getItem('agora.relay.v1')));
    assert.equal(restored.registry['000123'].crop, 'Lettuce');
    assert.deepEqual([restored.pots[1].dry, restored.pots[1].wet, restored.pots[1].capacity_ml, restored.pots[1].rate],
                     [900, 400, 200, 10]);
    assert.equal(restored.locked, false);

    assert.deepEqual(errors, []);
    console.log('Sample exclusion, live pulse trace, measurements, trials and setup backup passed.');
  } finally {
    server.kill();
    await browser?.close();
    try { rmSync(folder, {recursive: true, force: true}); } catch {}
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
