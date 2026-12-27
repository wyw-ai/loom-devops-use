// Run from test_github_app.py. Never connect to an external host.
const assert=require('node:assert/strict');
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE || 'playwright');
const {origin,credential}=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
assert.match(origin,/^http:\/\/127\.0\.0\.1:\d+$/);

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{
    const page=await browser.newPage();
    page.setDefaultTimeout(9500);
    const calls=[],servers=new Set(),errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('response',async r=>{
      if(r.url()!==origin+'/v1/call')return;
      const action=r.request().postDataJSON().action;
      if(action.startsWith('github_app.'))servers.add(r.headers()['x-devops-upstream']);
      calls.push([action,r.status()]);
    });
    await page.route('**/*',route=>{
      const request=route.request(),u=new URL(request.url());
      if(u.origin===origin)return route.continue();
      if(u.origin!=='https://github.com')return route.abort();
      assert.ok(!request.headers().authorization);
      assert.ok(!request.headers().referer);
      const state=u.searchParams.get('state');
      assert.ok(state);
      const callback=origin+'/github/callback';
      const redirect=args=>route.fulfill({status:303,headers:{location:callback+'?'+new URLSearchParams({state,...args})}});
      if(u.pathname==='/organizations/Acme/settings/apps/new'){
        assert.equal(request.method(),'POST');
        const form=JSON.parse(new URLSearchParams(request.postData()).get('manifest'));
        assert.equal(form.redirect_url,callback);
        assert.equal(form.setup_url,callback);
        return redirect({code:'f'.repeat(32)});
      }
      if(u.pathname==='/apps/test-reader/installations/new')
        return redirect({installation_id:'99',setup_action:'install'});
      assert.equal(u.pathname,'/login/oauth/authorize');
      assert.equal(u.searchParams.get('redirect_uri'),callback);
      assert.equal(u.searchParams.get('code_challenge_method'),'S256');
      return redirect({code:'oauth-fixture'});
    });
    const click=name=>page.getByRole('button',{name,exact:true}).click();
    try{
      await page.goto(origin);
      await page.locator('#credential').fill(credential);
      await page.locator('#login button').click();
      await click('设置');
      await page.getByLabel('GitHub 组织名').fill('Acme');
      await click('添加组织授权');
      const account=page.locator('#picker .gh-card').filter({hasText:'Acme'});
      await account.getByText('已绑定',{exact:true}).waitFor();
      assert.equal(calls.filter(([a])=>a==='github_app.check').length,0);
      assert.ok(!calls.some(([a])=>a.startsWith('interaction.')));
      assert.doesNotMatch(await page.locator('#picker').innerText(),/Acme\/Private/);
      assert.equal(page.url(),origin+'/');
      await page.keyboard.press('Escape');
      await page.locator('#create').click();
      await page.locator('#taskBody').getByText('GitHub 仓库',{exact:true}).click();
      await page.locator('#fields [name=repository]').fill('https://github.com/Acme/Private');
      await page.locator('#githubSource').filter({hasText:/私有仓库.*Acme/}).waitFor();
      assert.equal(calls.filter(([a])=>a==='github_app.check').length,1);
      assert.ok(!calls.some(([a])=>a==='interaction.preview'));
      const preview=page.waitForResponse(r=>r.url()===origin+'/v1/call' &&
        r.request().postDataJSON().action==='interaction.preview');
      await page.locator('#preview').click();
      const data=await (await preview).json();
      assert.equal(data.state,'ready',data.code||data.error);
      assert.equal(data.candidate_origin.authorization,'github_app');
      assert.equal(data.candidate_origin.private,true);
      await page.locator('#confirm:enabled').waitFor();
      await page.keyboard.press('Escape');
      await click('设置');
      page.once('dialog',d=>d.accept());
      await click('解除绑定');
      await page.locator('#picker .gh-card').getByText('未绑定',{exact:true}).waitFor();
      assert.equal(servers.size,2);
      assert.equal(calls.filter(([a])=>a==='github_app.finish').length,3);
      assert.deepEqual(errors,[]);
    }catch(e){
      console.error('calls',JSON.stringify(calls),errors,await page.locator('#picker [role=alert]').allTextContents());
      throw e;
    }
  }finally{await browser.close()}
})().catch(e=>{console.error(e.message);process.exitCode=1;});
