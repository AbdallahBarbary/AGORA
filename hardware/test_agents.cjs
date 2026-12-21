// Browser test for the zone agents on the pots page. Run from the repository root with Playwright
// installed, like test_relay.cjs. A private server and a fake Uno; no real pumps.
// Checks: the agents decide by default and show their messages, they run a pulse, the simple rule
// can be chosen for testing (the agents' decisions are still shown) and switching back works.
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright-core');

async function test() {
  const server = spawn('python', ['-c', [
    'from server import Handler, ThreadingHTTPServer',
    'http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)',
    'print(http.server_port, flush=True)',
    'http.serve_forever()'
  ].join('\n')], {stdio: ['ignore', 'pipe', 'ignore']});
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
      let seq = 0, active = 0, timer, send;
      const port = {
        async open() {
          this.readable = new ReadableStream({start(c) {
            send = line => c.enqueue(new TextEncoder().encode(line + '\r\n'));
            // North (A0) reads 650: 50% with the calibration below, under the tomato's 60% line.
            timer = setInterval(() => send('RELAY ' + (++seq) + ' 650 560 500 500 1 ' + active), 250);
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
    async function scan(i, tag, crop = '') {
      await page.selectOption('#station', String(i));
      await page.selectOption('#register', crop);
      await page.fill('#uid', tag);
      await page.press('#uid', 'Enter');
    }

    await page.goto(base + '/relay');
    assert.equal(await page.isVisible('#agent-controls'), false);   // sample readings: no agents
    await page.click('#connect');
    await page.waitForFunction(() => document.querySelector('#mode').classList.contains('live'));
    // Pause first so nothing waters while the pot is set up.
    await page.click('#stop');
    await scan(0, '000321', 'Tomato');
    await page.locator('#pot0 summary').first().click();
    for (const [name, value] of Object.entries({dry: 900, wet: 400, capacity_ml: 200, rate: 10}))
      await page.fill('#' + name + '0', String(value));
    await page.locator('#rate0').blur();

    // The agents decide by default and show their conversation.
    assert.equal(await page.inputValue('#decider'), 'control');
    await page.waitForFunction(() => document.querySelector('#agent0').textContent.startsWith('Agents decide: water'));
    assert.match(await page.innerText('#agent0'), /water reduced · asked [\d.]+ mL, given 10 mL/);
    assert.match(await page.innerText('#agent-round'), /Agent round \d+ · next in \d+ min · agents decide/);
    assert.match(await page.innerText('#reason0'), /^Agents: adjusted/);
    await page.locator('#agent-messages summary').click();
    const feed = await page.innerText('#agent-feed');
    assert.match(feed, /Manager → all agents · Tank 10 mL/);
    assert.match(feed, /North → Manager · I’m 10% below my limit, and I don’t know yet where I’ll be in an hour\. I can’t wait\. I’d like 50 mL and need at least 20 mL\./);
    assert.doesNotMatch(feed.split('\n').filter(line => line.includes('→ Manager')).join('\n'), /\b50%|\b60%|FAO/);
    assert.doesNotMatch(feed, / L\b/);

    // With the agents deciding, resume: the pulse follows the agents' allocation.
    await page.click('#stop');
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('Pump ran'));
    const sent = await pulses();
    assert.equal(sent.length, 1);
    assert.match(sent[0], /^PULSE \d+ 1 1000$/);   // 10 mL at 10 mL/s
    assert.match(await page.innerText('#watering-log'), /Agents: adjusted · requested [\d.]+ mL · allocated 10 mL/);

    // The simple rule can be chosen for testing, with no dialog; the agents' decisions stay visible.
    await page.selectOption('#decider', 'advise');
    await page.waitForFunction(() => document.querySelector('#agent0').textContent.startsWith('Agents would:'));
    assert.match(await page.innerText('#feedback'), /Testing mode: the simple rule decides/);
    assert.match(await page.innerText('#agent-round'), /testing mode/);
    await page.selectOption('#decider', 'control');
    await page.waitForFunction(() => document.querySelector('#agent0').textContent.startsWith('Agents decide'));
    assert.match(await page.innerText('#feedback'), /agents decide the watering/);
    await page.click('#connect');
    assert.deepEqual(errors, []);
    console.log('Agents decide by default, messages, agent-run pulse, testing mode and switch back passed.');
  } finally {
    server.kill();
    await browser?.close();
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
