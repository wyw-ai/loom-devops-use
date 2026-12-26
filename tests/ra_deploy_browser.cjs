// Exercise a blank default RA web session via the real composer.
const {chromium} = require(process.env.LOOM_PLAYWRIGHT_MODULE || 'playwright');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const dir = path.resolve(process.argv[2]);
const access = JSON.parse(fs.readFileSync(path.join(dir,'access.json'),'utf8'));
assert.match(access.url,/^http:\/\/127\.0\.0\.1:\d+$/);
assert.equal(access.model, 'deepseek-flash');
assert.equal(process.argv[3], '--paid');
const message = '把 firefly 部署一下';
(async () => {
 const browser = await chromium.launch({executablePath: process.env.LOOM_BROWSER_EXECUTABLE,headless:true});
 try {
   const page = await browser.newPage({viewport:{width:1400,height:910}});
   page.setDefaultTimeout(16000);
   const url = access.url+'/webui/#agent='+access.agent_id+'&session='+access.session_id;
   await page.goto(url);
   await page.locator('#connection-button').click();
   await page.locator('#token-input').fill(access.token);
   await page.locator('#credential-save').click();
   await page.locator('#credential-dialog').waitFor({state:'hidden'});
   await page.locator('#desk-nav [data-section=runs]').waitFor({state:'attached'});
   await page.goto(url);
   await page.locator('#prompt').waitFor({state:'visible'});
   await page.waitForTimeout(600);
   assert.ok(page.url().includes(access.session_id));
   assert.ok(page.url().includes(access.agent_id));
   const screenshot = name => page.screenshot({path:path.join(dir,name+'.png')});
   await screenshot('before');
   const evidence = path.join(dir,'from-ui.json');
   assert.ok(!fs.existsSync(evidence));
   await page.locator('#prompt').fill(message);
   const receipt = page.waitForResponse(r=>r.request().method()==='POST' && r.url().endsWith('/deliveries'));
   await page.locator('#send').click();
   const r = await receipt;
   assert.ok(r.ok());
   const result = await r.json();
   assert.ok(result.run_id);
   fs.writeFileSync(evidence,JSON.stringify({message,agent_id:access.agent_id,session_id:access.session_id,run_id:result.run_id}));
   console.log(result.run_id);
   for(let attempt=0;attempt<180;attempt++){
      const check = await page.request.get(access.url+'/api/runs/'+result.run_id,{headers:{Authorization:'Bearer '+access.token}});
      const info = await check.json();
      assert.equal(info.session_id, access.session_id);
      if(['completed','failed','waiting','expired','cancelled'].includes(info.status)){
        await page.waitForTimeout(1200);
        console.log(info.status);
        await screenshot('after');
        return;
      }
      await page.waitForTimeout(1200);
   }
   throw new Error('timeout');
 } finally {await browser.close()}
})().catch(e=>{console.error(e.message.replaceAll(access.token,'[redacted]'));process.exitCode=1});
