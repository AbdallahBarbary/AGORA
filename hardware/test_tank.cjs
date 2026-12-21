// Browser test for the shared tank and hand watering. Run from the repository root with Playwright
// installed, like test_relay.cjs. A private server and a fake Uno; no real pumps.
// Checks: the tank amount is set and saved, a pulse comes off it, water poured into a pot moves its
// reserved water to the other dry pot and the page says so, and hand watering leaves the tank alone.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {mkdtempSync, rmSync} = require('node:fs');
const {tmpdir} = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright-core');

async function test() {
  const folder = mkdtempSync(path.join(tmpdir(), 'agora-tank-'));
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
    browser = await chromium.launch({executablePath: process.env.CHROME_PATH});
    const page = await browser.newPage({viewport: {width: 1100, height: 900}});
    page.setDefaultTimeout(30000);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('https://**', route => route.abort());
    await page.addInitScript(() => {
      window.sent = [];
      window.raw = [650, 575, 500, 500];   // North 50% (tomato, line 60%), East 65% (lettuce, line 70%)
      let seq = 0, active = 0, timer, send;
      const port = {
        async open() {
          this.readable = new ReadableStream({start(c) {
            send = line => c.enqueue(new TextEncoder().encode(line + '\r\n'));
            timer = setInterval(() => send('RELAY ' + (++seq) + ' ' + window.raw.join(' ') + ' 1 ' + active), 250);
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
    const pulses = () => page.evaluate(() => window.sent.filter(s => s.startsWith('PULSE')));
    async function setUp(i, tag, crop) {
      await page.selectOption('#station', String(i));
      await page.selectOption('#register', crop);
      await page.fill('#uid', tag);
      await page.press('#uid', 'Enter');
      await page.locator('#pot' + i + ' summary').first().click();
      for (const [name, value] of Object.entries({dry: 900, wet: 400, capacity_ml: 200, rate: 10}))
        await page.fill('#' + name + i, String(value));
      await page.locator('#rate' + i).blur();
    }

    await page.goto(base + '/relay');
    assert.equal(await page.isVisible('#tank-panel'), false);   // sample readings: no tank
    await page.click('#connect');
    await page.waitForFunction(() => document.querySelector('#mode').textContent === 'USB live');
    await page.click('#stop');                                 // pause while setting up
    await setUp(0, 'NORTH1', 'Tomato');
    await setUp(1, 'EAST1', 'Lettuce');

    // Set the tank. Bad amounts are refused.
    await page.waitForFunction(() => document.querySelector('#tank-note').textContent.startsWith('Not set.'));
    await page.fill('#tank-ml', '0');
    await page.click('#tank-set');
    assert.match(await page.innerText('#feedback'), /1–10000 mL/);
    await page.fill('#tank-ml', '100');
    await page.press('#tank-ml', 'Enter');
    await page.waitForFunction(() => /About 100 mL of 100 mL left/.test(document.querySelector('#tank-left').textContent));
    assert.match(await page.innerText('#tank-note'), /Water price ×1\.00\. The last 20 mL is kept for critical pots\..*float reads low/);
    await page.waitForFunction(() => /given 10 mL/.test(document.querySelector('#agent0').textContent) &&
      /reserved for round/.test(document.querySelector('#agent1').textContent));
    assert.equal(await page.isVisible('#agent-story'), false);

    // Someone pours water into North: 50% → 90%.
    await page.evaluate(() => { window.raw[0] = 450; });
    await page.waitForFunction(() => /checking its reading/.test(document.querySelector('#reason0').textContent));
    await page.waitForFunction(() => /got wetter/.test(document.querySelector('#agent-story').textContent));
    assert.match(await page.innerText('#agent-story'), /North got wetter: 50% → 90%\. It gave up its [\d.]+ mL, and East gets (it|10 mL now)\./);
    assert.match(await page.innerText('#agent1'), /given 10 mL/);
    assert.doesNotMatch(await page.innerText('#agent0'), /given 10 mL/);
    assert.match(await page.innerText('#tank-left'), /About 100 mL/);   // hand watering is not tank water
    await page.locator('#agent-messages summary').click();
    assert.match(await page.innerText('#agent-feed'), /North → Manager · I got wetter without the pump\. I no longer need my water\./);
    if (process.env.SCREENSHOT) await page.locator('#manager-pots').screenshot({path: process.env.SCREENSHOT});

    // Resume: the one pulse goes to East, and comes off the tank.
    await page.click('#stop');
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('Pump ran'));
    const sent = await pulses();
    assert.equal(sent.length, 1);
    assert.match(sent[0], /^PULSE \d+ 2 1000$/);
    await page.waitForFunction(() => /About 90 mL of 100 mL left/.test(document.querySelector('#tank-left').textContent));
    const events = await (await fetch(base + '/api/pots/export/events.csv')).text();
    assert.match(events, /,tank,.*ml""?:100/);

    await page.click('#connect');
    assert.deepEqual(errors, []);
    console.log('Tank amount, hand watering, the water moving to East, and the pulse off the tank passed.');
  } finally {
    server.kill();
    await browser?.close();
    try { rmSync(folder, {recursive: true, force: true}); } catch {}
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
