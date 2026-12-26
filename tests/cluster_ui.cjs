// Disposable Compose test only. Read the lab console credential once from stdin.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {chromium} = require(process.env.LOOM_PLAYWRIGHT_MODULE || 'playwright');
const origin = process.argv[2];
const count = Number(process.argv[3]);
assert.equal(process.env.LOOM_DISPOSABLE_TEST, '1');
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
assert.ok(Number.isInteger(count) && count >= 2);
async function check() {
  const token = readFileSync(0,'utf8').trim();
  assert.ok(token && !token.includes('\n'));
  const browser = await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try {
    const page = await browser.newPage({viewport:{width:1360,height:870}});
    page.setDefaultTimeout(9000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.name));
    await page.goto(origin);
    const field = page.getByLabel('管理凭据');
    await field.fill(token);
    await field.press('Enter');
    await page.locator('#list .app-name').first().click();
    await page.locator('#sections [data-section=locations]').click();
    await page.locator('#list .runtime-name').first().click();
    await page.locator('#nodesTab').click();
    const details = page.locator('#details');
    await details.getByText(/发布负责人 .*任期/).waitFor();
    assert.equal(await details.locator('tbody tr').count(),count);
    assert.equal(await details.getByText('一致',{exact:true}).count(),count);
    assert.equal(await details.getByText('扩缩容',{exact:true}).count(),0);
    for(const width of [1360,390]){
      await page.setViewportSize({width,height:870});
      const header = await details.getByText(/发布负责人 .*任期/).elementHandle();
      await details.getByText('刷新',{exact:true}).click();
      await header.waitForElementState('hidden');
      await details.getByText(/发布负责人 .*任期/).waitFor();
      await details.evaluate(async e=>Promise.all(e.getAnimations({subtree:true}).filter(a=>a.effect.getTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{}))));
      assert.equal(await details.getByText('一致',{exact:true}).count(),count);
      assert.equal(await page.locator('#drawer').evaluate(e=>e.scrollWidth<=e.clientWidth+1),true);
      if(process.env.LOOM_UI_CAPTURE)await page.screenshot({path:process.env.LOOM_UI_CAPTURE+width+'.png'});
    }
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({nodes:count,viewport:[1360,390],errors}));
  } finally { await browser.close(); }
}
check().catch(e=>{console.error(e.message); process.exitCode=1;});
