// Browser test for choosing a crop. Run from the repository root with Playwright installed, like
// test_relay.cjs. Checks: the FAO-56 list is offered, Other needs a name and a group, and the
// pot's agent uses the group's stress line. The fake Uno never moves water.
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
    const page = await browser.newPage({viewport: {width: 1100, height: 900}});
    page.setDefaultTimeout(20000);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('https://**', route => route.abort());
    await page.addInitScript(() => {
      let seq = 0, timer;
      const port = {
        async open() {
          this.readable = new ReadableStream({start(c) {
            timer = setInterval(() => c.enqueue(new TextEncoder().encode('RELAY ' + (++seq) + ' 575 560 500 500 1 0\r\n')), 250);
          }, cancel() { clearInterval(timer); }});
          this.writable = new WritableStream({write() {}});
        },
        async close() { clearInterval(timer); }
      };
      Object.defineProperty(navigator, 'serial', {value: {requestPort: async () => port}});
    });
    await page.goto('http://127.0.0.1:' + String(port).trim() + '/relay');
    await page.click('#connect');
    await page.waitForFunction(() => document.querySelector('#mode').textContent === 'USB live');
    await page.click('#stop');
    await page.waitForFunction(() => document.querySelectorAll('#register option').length > 80);

    // A listed crop.
    await page.selectOption('#station', '1');
    await page.selectOption('#register', 'Cucumber');
    await page.fill('#uid', 'CUC1');
    await page.press('#uid', 'Enter');
    assert.equal(await page.inputValue('#crop1'), 'Cucumber');

    // Other: refused without a group, then registered with one.
    await page.selectOption('#station', '0');
    await page.selectOption('#register', 'Other…');
    assert.equal(await page.isVisible('#other-name'), true);
    await page.fill('#other-name', '<b>Basil</b>');
    await page.fill('#uid', 'BAS1');
    await page.press('#uid', 'Enter');
    assert.match(await page.innerText('#scan-result'), /choose the closest group/);
    await page.selectOption('#other-group', 'Leafy plants and herbs');
    await page.press('#uid', 'Enter');
    assert.equal(await page.inputValue('#crop0'), '<b>Basil</b>');   // shown as text, never as markup
    assert.equal(await page.isVisible('#other-name'), false);
    assert.equal(await page.evaluate(() => settings.registry.BAS1.group), 'Leafy plants and herbs');
    await page.locator('#pot0 summary').first().click();
    for (const [name, value] of Object.entries({dry: 900, wet: 400, capacity_ml: 200, rate: 10}))
      await page.fill('#' + name + '0', String(value));
    await page.locator('#rate0').blur();
    await page.waitForFunction(() => document.querySelector('#live0').textContent.includes('leafy plants and herbs group: stress below 70%'));
    assert.equal(await page.innerText('#line0'), 'Stress line 70%');
    await page.click('#connect');
    assert.deepEqual(errors, []);
    console.log('Crop list, unlisted plant with a group, and the agent’s crop lookup passed.');
  } finally {
    server.kill();
    await browser?.close();
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
