// Browser test for the pump fixes. Run from the repository root with Playwright installed,
// like test_relay.cjs. Uses a private server on a spare port and a fake Uno, never real pumps.
// Checks: a refused pulse unlocks and retries, three refusals lock, the 5-minute pause has a
// margin, a too-short dose is explained, small doses don't lock, and failed scans keep calibration.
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
    browser = await chromium.launch({executablePath: process.env.CHROME_PATH});
    const page = await browser.newPage({viewport: {width: 1100, height: 800}});
    page.setDefaultTimeout(30000);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('https://**', route => route.abort());
    await page.addInitScript(() => {
      // Fake Uno: a numbered reading every 250 ms. With window.refuse set it ignores PULSE,
      // like the real sketch does when the reading it names is no longer its latest.
      window.sent = [];
      window.refuse = false;
      let seq = 0, active = 0, timer, send;
      const port = {
        async open() {
          this.readable = new ReadableStream({start(c) {
            send = line => c.enqueue(new TextEncoder().encode(line+'\r\n'));
            timer = setInterval(() => send('RELAY '+(++seq)+' 575 560 500 500 1 '+active), 250);
          }, cancel() { clearInterval(timer); }});
          this.writable = new WritableStream({write(bytes) {
            const s = new TextDecoder().decode(bytes).trim();
            window.sent.push(s);
            if (s.startsWith('PULSE ') && !window.refuse) {
              const [, id, pin, ms] = s.split(' ');
              active = +pin;
              setTimeout(() => { active = 0; send('END '+id+' '+pin+' OK'); }, Number(ms));
            }
          }});
        },
        async close() { clearInterval(timer); }
      };
      Object.defineProperty(navigator, 'serial', {value: {requestPort: async () => port}});
    });
    const base = 'http://127.0.0.1:'+String(port).trim();
    // These checks use the simple rule's exact doses, so they run in its testing mode (the agents decide by default).
    await fetch(base + '/api/pots/mode', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: 'advise'})});
    const pulses = () => page.evaluate(() => window.sent.filter(s => s.startsWith('PULSE')).length);
    const log = () => page.innerText('#watering-log');
    const permit = () => page.innerText('#permit');
    async function scan(i, tag, crop = '') {
      await page.selectOption('#station', String(i));
      await page.selectOption('#register', crop);
      await page.fill('#uid', tag);
      await page.press('#uid', 'Enter');
    }

    await page.goto(base+'/relay');
    // Pure follow-up rule: judged against the expected rise, old records keep the 2-point rule.
    assert.deepEqual(await page.evaluate(() => [
      followUp({before: 50, after: 50.8, expected: 1}), followUp({before: 50, after: 50.2, expected: 1}),
      followUp({before: 50, after: 53, expected: 4}), followUp({before: 50, after: 50.5, expected: 4}),
      followUp({before: 50, after: 52}), followUp({before: 50, after: 51})]),
      ['rose', 'small', 'rose', 'weak', 'rose', 'weak']);

    await page.click('#connect');
    await page.waitForFunction(() => document.querySelector('#mode').classList.contains('live'));
    await scan(1, '000123', 'Lettuce');
    await page.locator('#pot1 summary').first().click();
    for (const [name, value] of Object.entries({dry: 900, wet: 400, capacity_ml: 200, rate: 10}))
      await page.fill('#'+name+'1', String(value));
    await page.locator('#rate1').blur();
    await page.waitForFunction(() => document.querySelector('#allocated1').textContent === '4 mL');

    // 1. A refused pulse is undone without a lock, and AGORA tries again.
    await page.evaluate(() => { window.refuse = true; });
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('Not started by the Uno'));
    assert.equal(await page.evaluate(() => settings.locked), false);
    assert.equal(await page.evaluate(() => settings.pots[1].last_water_s), undefined);
    assert.match(await page.innerText('#feedback'), /did not start this pulse, so no water ran/);
    // 2. Three refusals in a row lock the pumps.
    // (The page also sets "locked" while any pulse is running, so wait for the message.)
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('refused 3 times in a row'));
    assert.equal(await page.evaluate(() => settings.locked && !job), true);
    assert.equal(await pulses(), 3);
    assert.equal(await page.isVisible('#review'), true);
    // 3. After inspection, the next pulse runs and the refusal count resets.
    await page.evaluate(() => { window.refuse = false; });
    await page.click('#review');
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('Pump ran 400 ms'));
    assert.equal(await pulses(), 4);
    assert.equal(await page.evaluate(() => [settings.locked, refusals]).then(x => x.join()), 'false,0');
    assert.equal(await page.evaluate(() => Math.round(settings.pots[1].response.expected * 10) / 10), 2);

    // 4. Between 300 and 310 seconds after a dose, the page waits for the Uno's own pause.
    await page.evaluate(() => {
      delete settings.pots[1].response;
      settings.pots[1].last_water_s = settings.registry['000123'].last = now() - 303;
    });
    await page.waitForFunction(() => document.querySelector('#permit').textContent.includes('waiting a few more seconds'));
    await page.waitForTimeout(2500);
    assert.equal(await pulses(), 4);

    // 5. A dose below the pump's shortest pulse is explained instead of silently skipped.
    await page.evaluate(() => {
      settings.pots[1].rate = 60;
      settings.pots[1].last_water_s = settings.registry['000123'].last = now() - 400;
    });
    await page.waitForFunction(() => document.querySelector('#permit').textContent.includes('shortest pulse'));
    assert.match(await permit(), /4 mL is less than this pump’s shortest pulse \(12 mL\)/);
    assert.equal(await pulses(), 4);

    // 6. A dose too small to measure doesn't lock; a large one that shows no rise still does.
    await page.click('#stop');   // pause so no new pulse starts during the follow-up checks
    const level = await page.evaluate(() => advice?.result.pots[1].level ?? 68);
    await page.evaluate(l => {
      settings.pots[1].response = {crop: 'Lettuce', before: l, expected: .5};
      settings.pots[1].last_water_s = now() - 400;
    }, level);
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('too small to measure'));
    assert.equal(await page.evaluate(() => settings.locked), false);
    await page.evaluate(l => {
      settings.pots[1].response = {crop: 'Lettuce', before: l, expected: 4};
      settings.pots[1].last_water_s = now() - 400;
    }, level);
    await page.waitForFunction(() => document.querySelector('#watering-log').textContent.includes('inspect before retrying'));
    assert.equal(await page.evaluate(() => settings.locked), true);
    assert.match(await log(), /expected \+4\.0\) · inspect before retrying/);
    await page.click('#review');

    // 7. A failed scan or clearing the station keeps calibration. A different pot still clears it.
    await scan(1, 'bad tag!');
    assert.equal(await page.evaluate(() => settings.pots[1].dry), 900);
    await page.selectOption('#station', '1');
    await page.click('#remove');
    assert.equal(await page.evaluate(() => [settings.pots[1].dry, settings.pots[1].wet, settings.pots[1].capacity_ml].join()), '900,400,200');
    await scan(1, '000123');
    assert.equal(await page.inputValue('#dry1'), '900');
    await scan(1, '000456', 'Wheat');
    assert.equal(await page.evaluate(() => settings.pots[1].dry), null);

    await page.click('#connect');
    assert.deepEqual(errors, []);
    console.log('Refused pulses, repeat wait, short pulses, follow-up checks and calibration passed.');
  } finally {
    server.kill();
    await browser?.close();
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
