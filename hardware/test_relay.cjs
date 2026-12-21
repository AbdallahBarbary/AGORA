// Optional browser integration test. Run from the repository root with Playwright installed.
// Uses a private in-memory farm on a temporary loopback port, never the user's dashboard.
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
  ].join('\n')], {stdio: ['ignore', 'pipe', 'inherit']});
  let browser;
  try {
    const [port] = await once(server.stdout, 'data');
    browser = await chromium.launch({executablePath: process.env.CHROME_PATH});
    const page = await browser.newPage({viewport: {width: 1100, height: 800}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.route('https://**', route => route.abort());
    await page.addInitScript(() => {
      window.sent = [];
      window.water = 1;
      let seq=0, active=0, timer, send;
      const port = {
        async open() {
          this.readable = new ReadableStream({start(c) {
            send = line => c.enqueue(new TextEncoder().encode(line+'\r\n'));
            // Reconnecting can deliver one frame from before the Uno resets.
            send('RELAY 123 575 560 500 500 1 0');
            timer = setInterval(() => {
              send('TEST1 0');
              send('RELAY '+(++seq)+' '+(window.soil ?? 575)+' 560 500 500 '+window.water+' '+active);
            },250);
          },cancel(){clearInterval(timer);}});
          this.writable = new WritableStream({write(bytes){
            const s = new TextDecoder().decode(bytes).trim();
            window.sent.push(s);
            if (s.startsWith('TEST1 ')) {
              if (s !== 'TEST1 '+seq || !window.water || active) throw Error('Unsafe manual command');
              const token = seq;
              active = 1;
              setTimeout(()=>{active=0;send('END '+token+' 1 OK');},1000);
            }
            if (s==='TAGUID') send(window.testTag ? 'TAG UID '+window.testTag : 'TAG MISSING');
            if (s.startsWith('PULSE ')) {
              const [,id,pin,ms] = s.split(' ');
              active = +pin;
              setTimeout(()=>{active=0;send('END '+id+' '+pin+' OK');},Number(ms));
            }
          }});
        },
        async close(){clearInterval(timer);}
      };
      Object.defineProperty(navigator,'serial',{value:{requestPort:async()=>port}});
    });
    const base = 'http://127.0.0.1:'+String(port).trim();
    // These checks use the simple rule's exact doses, so they run in its testing mode (the agents decide by default).
    await fetch(base + '/api/pots/mode', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: 'advise'})});
    // The first load of a fresh browser can take over 5 s on a busy machine.
    await page.goto(base+'/',{waitUntil:'domcontentloaded',timeout:20000});
    await page.waitForSelector('#scenario option',{state:'attached'});
    assert.equal(await page.locator('#tabletop').count(),0);
    await page.goto(base+'/pots');
    await page.waitForURL(base+'/relay');
    assert.equal(await page.locator('#other, #tare, #loaded').count(),0);
    assert.equal(await page.evaluate(()=>parseFrame('POTS 10 400 400 400 400 100 0 1 1 0')),null);
    async function scan(i,tag,crop='') {
      await page.selectOption('#station',String(i));
      await page.selectOption('#register',crop);
      await page.fill('#uid',tag);
      await page.press('#uid','Enter');
    }
    await scan(0,'000123','Lettuce');
    assert.equal(await page.inputValue('#crop0'),'Lettuce');
    await page.click('#connect');
    await page.waitForFunction(()=>document.querySelector('#mode').classList.contains('live'));
    await scan(1,'000123');
    assert.equal(await page.inputValue('#crop1'),'');
    await scan(0,'000123','Lettuce');
    await scan(1,'000123');
    assert.equal(await page.inputValue('#crop0'),'');
    assert.equal(await page.inputValue('#crop1'),'Lettuce');
    await page.locator('#pot1 summary').first().click();
    for(const [name,value] of Object.entries({dry:900,wet:400,capacity_ml:200,rate:10}))
      await page.fill('#'+name+'1',String(value));
    await page.waitForFunction(()=>document.querySelector('#allocated1').textContent==='4 mL');
    assert.equal(await page.locator('#dose').count(),0);
    await page.evaluate(()=>window.water=0);
    await page.waitForFunction(()=>document.querySelector('#tank').textContent.includes('low'));
    await page.locator('#rate1').blur();
    await page.click('#stop');
    await page.evaluate(()=>window.water=1);
    await page.waitForFunction(()=>document.querySelector('#tank').textContent.includes('above'));
    assert.deepEqual(await page.evaluate(()=>window.sent),['STOP']);
    await page.click('#stop');
    await page.waitForFunction(()=>document.querySelector('#watering-log').textContent.includes('400 ms'),null,{timeout:10000});
    assert.match(await page.innerText('#watering-log'),/Lettuce.*estimated 4 mL/);
    assert.equal(await page.evaluate(()=>window.sent.filter(s=>s.startsWith('PULSE')).length),1);
    assert.match(await page.evaluate(()=>window.sent.find(s=>s.startsWith('PULSE'))),/^PULSE \d+ 2 400$/);
    await scan(1,'123456');
    assert.equal(await page.inputValue('#crop1'),'');
    await page.click('#tag-read');
    await page.waitForFunction(()=>document.querySelector('#tag-status').textContent.includes('Hold one'));
    await page.evaluate(()=>window.testTag='599CBDDF');
    await page.click('#tag-read');
    await page.waitForFunction(()=>document.querySelector('#uid').value==='32');
    assert.equal(await page.inputValue('#crop0'),'');
    await scan(0,'32','Tomato');
    assert.equal(await page.inputValue('#crop0'),'Tomato');
    await page.click('#tag-read');
    await page.waitForFunction(()=>document.querySelector('#tag-status').textContent.includes('Tomato'));
    await page.evaluate(()=>window.testTag='00112233');
    await page.fill('#uid','33');
    page.once('dialog',dialog=>dialog.accept());
    await page.click('#tag-link');
    await page.waitForFunction(()=>document.querySelector('#tag-status').textContent.includes('Tag ID 33'));
    await page.fill('#uid','');
    await page.click('#tag-read');
    await page.waitForFunction(()=>document.querySelector('#uid').value==='33');
    assert.equal(await page.evaluate(()=>window.sent.some(s=>s.startsWith('TAGWRITE'))),false);
    assert.equal(await page.evaluate(()=>paused),true);
    assert.equal(await page.evaluate(()=>window.sent.filter(s=>s.startsWith('PULSE')).length),1);
    await page.evaluate(()=>{window.water=0; window.soil=1023;});
    await page.waitForFunction(()=>document.querySelector('#test-hint').textContent.includes('Low water'));
    assert.equal(await page.isDisabled('#test1'),true);
    await page.evaluate(()=>window.water=1);
    await page.waitForSelector('#test-ready',{state:'visible'});
    assert.equal(await page.isDisabled('#test1'),true);
    await page.check('#test-ready');
    await page.click('#test1');
    await page.waitForFunction(()=>document.querySelector('#feedback').textContent.includes('test pulse complete'));
    assert.equal(await page.evaluate(()=>window.sent.filter(s=>s.startsWith('TEST1 ')).length),1);
    assert.equal(await page.evaluate(()=>paused),true);
    assert.equal(await page.isDisabled('#test1'),true);
    // END can arrive before the next idle telemetry frame.
    await page.waitForFunction(()=>document.querySelector('#test-hint').textContent.includes('cooldown'));
    assert.equal(await page.isDisabled('#test1'),true);
    await page.evaluate(()=>settings.pots[0].last_water_s=0);
    await page.check('#test-ready');
    await page.click('#test1');
    await page.waitForFunction(()=>window.sent.filter(s=>s.startsWith('TEST1 ')).length===2);
    await page.evaluate(()=>window.water=0);
    await page.waitForFunction(()=>window.sent.at(-1)==='STOP');
    assert.equal(await page.evaluate(()=>paused && !job && settings.locked),true);
    await page.click('#connect');
    assert.deepEqual(errors,[]);
    console.log('RFID, startup, float, pulse, unknown tag and manual pump test passed.');
  } finally {
    server.kill();
    await browser?.close();
  }
}
test().catch(e => { console.error(e); process.exitCode = 1; });
