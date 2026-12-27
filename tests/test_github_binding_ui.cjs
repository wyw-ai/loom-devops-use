'use strict';
// Browser-only fixtures. Intercept every destination including GitHub.
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(0,'utf8');

async function run(page,mobile){
  const here='http://127.0.0.1:8126/',git='https://github.com';
  const manifest={name:'Example',public:false};
  const install=git+'/apps/example-app/installations/new?state='+'b'.repeat(43);
  const oauth=git+'/login/oauth/authorize?state='+'c'.repeat(43);
  const personal={id:'alpha',owner:'alice',kind:'personal',slug:'personal-app',connected:true,
    settings_url:git+'/settings/installations/12'};
  const team={id:'beta',owner:'sample-team',kind:'organization',slug:'group-app',connected:true,
    settings_url:git+'/organizations/sample-team/settings/installations/61'};
  const first=mobile?personal:team,second=mobile?team:personal;
  const calls=[],errors=[],visits=[],authorizations=[];
  let selected,registration,badUrl=false,expired=false,admin=true,configured=true,problem='',deferred,external;
  page.setDefaultTimeout(6000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>{
    if(location.pathname==='/github/callback')window.saved=JSON.stringify(sessionStorage);
  });
  await page.route('**/*',async route=>{
    const req=route.request(),url=req.url();
    const reply=json=>route.fulfill({json});
    const jump=query=>route.fulfill({status:303,headers:{Location:here+'github/callback?'+query}});
    if(url===here||url.startsWith(here+'github/callback?'))
      return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(url===registration||url===install||url===oauth){
      if(req.headers().referer||req.headers().authorization||req.headers()['x-loom-console'])errors.push('console headers at GitHub');
      visits.push({url,body:req.postData(),method:req.method()});
      if(url===registration)return jump('code=manifest-return&state='+'a'.repeat(43));
      if(url===install)return jump('installation_id=61&setup_action=install&state='+'b'.repeat(43));
      if(!mobile)return route.fulfill({contentType:'text/html',
        body:'<a href="'+here+'github/callback?code=oauth-return&amp;state='+'c'.repeat(43)+'">Authorize</a>'});
      return jump('code=oauth-return&state='+'c'.repeat(43));
    }
    if(url!==here+'v1/call'){
      if(!url.endsWith('/favicon.ico'))errors.push('unexpected navigation '+url);
      return route.abort();
    }
    const {action,input}=req.postDataJSON();
    calls.push({action,input});
    if(!(await req.allHeaders()).cookie?.includes('fixture=stub'))errors.push('Strict session missing for '+action);
    if(req.headers().referer?.includes('callback'))errors.push('callback leaked');
    if(req.headers().origin!==new URL(here).origin)errors.push('missing console origin');
    if(action==='browser_resume')return reply({authenticated:!expired,ref:'console-fixture',expires_at:Date.now()+600000});
    if(action==='discover')return reply({items:[],choices:{sources:[],slots:[],onboarding:{
      projects:[],environments:[{environment:'preview',capacity:2,used:0,domains:[]}]}}});
    if(action==='github.status')return reply({authenticated:false,methods:[]});
    if(action==='interaction.options'&&input.intent==='github_register')return reply({items:[{ref:'register'}]});
    if(action==='interaction.preview')return reply({state:'ready',approval:'approved',plan_ref:'plan',...input.changes});
    if(!action.startsWith('github_app.')){errors.push('unexpected call '+action);return route.abort()}
    if(req.headers()['x-loom-console']!=='console-fixture')errors.push('no browser session');
    if(problem)return route.fulfill({status:409,json:{error:problem}});
    if(!configured)return reply({configured:false,authorizations:[]});
    if(action==='github_app.check'){
      const repository=input.repository.slice(git.length+1).replace(/\.git\/?$/i,'');
      const [owner,name]=repository.split('/');
      const auth=authorizations.find(a=>a.owner===owner);
      const state=name==='public'?'public':!auth?'unmatched':!auth.connected?'disconnected':name==='outside'?'scope':'authorized';
      const response={state,owner,repository:repository.toUpperCase(),can_manage:admin,id:auth?.id,settings_url:auth?.settings_url,
        private:state==='authorized',commit:'a1b2c3d4'.repeat(5)};
      if(name==='slow'){deferred=()=>reply(response);return}
      return reply(response);
    }
    if(action==='github_app.start'){
      if(badUrl)return reply({url:'https://github.com.example.org/login/oauth/authorize'});
      if(input.id){
        selected=authorizations.find(a=>a.id===input.id);
        return reply({url:input.existing?oauth:install});
      }
      selected=input.organization?team:personal;
      const prefix=input.organization?'/organizations/'+input.organization:'';
      registration=git+prefix+'/settings/apps/new?state='+'a'.repeat(43);
      return reply({url:registration,manifest});
    }
    if(action==='github_app.finish'){
      if(input.code==='manifest-return')return reply({url:install});
      if(input.installation_id)return reply({url:oauth});
      selected.connected=true;
      if(!authorizations.includes(selected))authorizations.push(selected);
    }
    if(action==='github_app.disconnect')authorizations.find(a=>a.id===input.id).connected=false;
    return reply({configured:true,can_manage:admin,external:!!external,authorizations:external?[external]:authorizations});
  });
  const inputs=name=>calls.filter(c=>c.action===name).map(c=>c.input);
  const click=name=>page.getByRole('button',{name,exact:true}).click();
  const picker=page.locator('#picker'),editor=page.locator('#editor');
  const card=auth=>picker.getByRole('region',{name:auth.owner,exact:true});
  const connected=auth=>card(auth).getByText('已绑定',{exact:true}).waitFor();
  const settings=async()=>{
    if(mobile)await click('切换导航');
    await click('设置');
  };
  const fits=async root=>assert.ok(await root.locator('.scroll').evaluate(el=>el.scrollWidth<=el.clientWidth));
  const authorize=async()=>{if(!mobile)await page.getByRole('link',{name:'Authorize'}).click()};
  const add=async(auth,prefill=false)=>{
    if(auth===team){
      const org=page.getByLabel('GitHub 组织名');
      if(prefill)assert.equal(await org.inputValue(),auth.owner);
      else await org.fill(auth.owner);
      await click('添加组织授权');
    }else await click('添加个人授权');
    await authorize();
  };
  const noStorage=async()=>assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0);
  await page.context().addCookies([{name:'fixture',value:'stub',url:here,sameSite:'Strict',httpOnly:true}]);
  await page.goto(here);
  await page.locator('#app').waitFor();
  assert.equal(inputs('github_app.status').length,0);
  await settings();
  await picker.getByText(/未绑定/).waitFor();
  await picker.locator('summary').click();
  assert.match(await picker.innerText(),/Only select repositories.*Install/);
  assert.match(await picker.innerText(),/Authorize/);
  assert.match(await picker.innerText(),/组织所有者/);
  await fits(picker);
  await add(first);
  await connected(first);
  assert.equal(page.url(),here);
  assert.deepEqual(inputs('github_app.start'),[mobile?{}:{organization:team.owner}]);
  assert.deepEqual(visits.map(v=>v.url),[registration,install,oauth]);
  assert.equal(visits[0].method,'POST');
  assert.deepEqual(JSON.parse(new URLSearchParams(visits[0].body).get('manifest')),manifest);
  assert.deepEqual(inputs('github_app.finish'),[{state:'a'.repeat(43),code:'manifest-return'},
    {state:'b'.repeat(43),installation_id:61,setup_action:'install'},{state:'c'.repeat(43),code:'oauth-return'}]);
  for(const [i,c] of calls.entries())if(c.action==='github_app.finish')assert.equal(calls[i-1].action,'browser_resume');
  assert.equal(inputs('discover').length,2);
  assert.deepEqual(await page.evaluate(()=>history.state),{githubBinding:true});
  await page.reload();
  await connected(first);
  assert.equal(inputs('github_app.finish').length,3);
  assert.equal(inputs('github_app.status').length,2);
  await noStorage();
  assert.equal(inputs('github_app.check').length,0);
  assert.doesNotMatch(await picker.innerText(),/选择仓库|验证读取|搜索仓库/);
  await fits(picker);
  await page.keyboard.press('Escape');

  // Both intake flows accept just the URL, never a repository or installation picker.
  await page.locator('#create').click();
  await picker.getByText(mobile?'从 GitHub 登记并发布':'GitHub 仓库',{exact:true}).click();
  const repository=editor.locator('[name=repository]'),hint=editor.locator('#githubSource');
  const paste=async value=>{await repository.fill(value);await repository.blur()};
  const shows=text=>hint.filter({hasText:text}).waitFor();
  assert.doesNotMatch(await editor.innerText(),/选择已授权仓库/);
  await paste('https://token@github.com/alice/private?key=secret');
  await shows(/勿附带凭据/);
  assert.equal(inputs('github_app.check').length,0);
  await noStorage();
  await paste(git+'/'+first.owner+'/slow');
  await shows(/正在检查/);
  await repository.fill(git+'/other/public.git/');
  await shows(/公开仓库/);
  await deferred();
  await page.waitForFunction(()=>document.querySelector('#githubSource').innerText.includes('公开仓库'));
  const address=git+'/'+second.owner+'/project';
  await paste(address);
  await shows(/未匹配到/);
  await editor.locator('[name=branch]').fill('unused-private-value');
  await fits(editor);
  await noStorage();
  await click('去绑定 GitHub App');
  await connected(first);
  await add(second,true);
  await shows(/私有仓库.*已匹配.*a1b2c3d4/);
  assert.equal(page.url(),here);
  const saved=await page.evaluate(()=>window.saved);
  assert.ok(saved.includes(address));
  assert.doesNotMatch(saved,/unused-private-value|console-fixture|manifest-return|oauth-return|installation_id|state/);
  await noStorage();
  assert.equal(await page.evaluate(()=>history.state),null);
  assert.equal(await repository.inputValue(),address);
  assert.equal(await editor.locator('[name=branch]').inputValue(),'');
  assert.equal(await page.locator('#action').inputValue(),mobile?'publish_github':'interaction.apply');
  assert.deepEqual(inputs('github_app.start').at(-1),mobile?{organization:team.owner}:{});
  assert.deepEqual(inputs('github_app.check').slice(-2),[{repository:address},{repository:address}]);
  assert.ok(await page.locator('#confirm').isDisabled());
  assert.ok(!calls.some(c=>/preview|apply|publish/.test(c.action)));
  await fits(editor);
  // Scope changes are made at GitHub. Temporary failures never imply a private repository.
  await paste(git+'/'+team.owner+'/outside');
  await shows(/安装范围/);
  assert.equal(await hint.getByRole('link',{name:'管理仓库范围'}).getAttribute('href'),team.settings_url);
  await fits(editor);
  problem='github_rate_limited';
  await click('重新检查');
  await shows(/请求次数/);
  assert.doesNotMatch(await hint.innerText(),/私有|未匹配/);
  problem='github_authorization_pending';
  await click('重新检查');
  await shows(/等待组织批准/);
  problem='';
  admin=false;
  await paste(git+'/unknown/private');
  await shows(/请联系站点管理员/);
  assert.equal(await hint.getByText('去绑定 GitHub App').count(),0);
  admin=true;
  await paste(address);
  await shows(/私有仓库/);
  if(!mobile){
    await page.locator('#preview').click();
    await page.locator('#confirm:enabled').waitFor();
    assert.deepEqual(inputs('interaction.preview'),[{ref:'register',changes:{repository:address}}]);
  }
  await page.keyboard.press('Escape');
  first.scope='legacy';
  await settings();
  await connected(first);
  await connected(second);
  assert.match(await card(first).innerText(),/重新授权后/);
  assert.equal(await card(first).getByRole('link').getAttribute('href'),first.settings_url);
  await fits(picker);
  await card(first).getByText('重新授权',{exact:true}).click();
  await authorize();
  await connected(first);
  assert.deepEqual(inputs('github_app.start').at(-1),{id:first.id,existing:true});
  const remove=()=>card(first).getByText('解除绑定',{exact:true}).click();
  page.once('dialog',d=>d.dismiss());
  await remove();
  assert.equal(inputs('github_app.disconnect').length,0);
  page.once('dialog',d=>d.accept());
  await remove();
  await card(first).getByText('未绑定',{exact:true}).waitFor();
  await connected(second);
  assert.deepEqual(inputs('github_app.disconnect'),[{id:first.id}]);
  await page.keyboard.press('Escape');
  await page.locator('#create').click();
  await picker.getByText('GitHub 仓库',{exact:true}).click();
  await paste(git+'/'+first.owner+'/project');
  await shows(/授权未连接/);
  await click('重新连接');
  await connected(second);
  await click('返回表单');
  await shows(/授权未连接/);
  await page.keyboard.press('Escape');
  external={id:'external',kind:'unknown',connected:false,registration_required:true};
  await settings();
  await picker.getByText('添加个人授权',{exact:true}).waitFor();
  external={...second,id:'external'};
  await click('重新检查');
  await connected(second);
  assert.doesNotMatch(await picker.innerText(),/添加组织授权|添加个人授权/);
  assert.match(await picker.innerText(),/解除绑定/);
  external=null;
  await click('重新检查');
  await card(first).getByText('未绑定',{exact:true}).waitFor();
  badUrl=true;
  await click('关联已有授权');
  await picker.getByRole('alert').waitFor();
  assert.deepEqual(inputs('github_app.start').at(-1),{id:first.id,existing:true});
  assert.equal(page.url(),here);
  problem='github_login_expired';
  await page.goto(here+'github/callback?state='+'e'.repeat(43)+'&code=expired-code');
  await picker.getByRole('alert').filter({hasText:'授权已过期'}).waitFor();
  assert.equal(page.url(),here);
  assert.doesNotMatch(await picker.innerText(),/expired-code/);
  problem='';
  const finishes=inputs('github_app.finish').length;
  admin=false;
  await click('重新检查');
  await picker.getByText(/请联系站点管理员绑定/).waitFor();
  assert.doesNotMatch(await picker.innerText(),/解除绑定|添加组织授权|添加个人授权|继续安装/);
  configured=false;
  await click('重新检查');
  await picker.getByText('无权限',{exact:true}).waitFor();
  assert.doesNotMatch(await picker.innerText(),/启用|添加组织授权|添加个人授权/);
  problem=mobile?'github_https_required':'github_origin_mismatch';
  await click('重新检查');
  await picker.getByRole('alert').filter({hasText:mobile?'HTTPS':'首次注册时使用的管理台地址'}).waitFor();
  problem='';
  await page.goto(here+'github/callback?state='+'z'.repeat(43)+'&code=bad%2Fcode');
  await picker.getByText(/授权回调不完整/).waitFor();
  assert.equal(page.url(),here);
  await page.goto(here+'github/callback?setup_action=request&state='+'p'.repeat(43));
  await picker.getByText(/正在等待组织批准/).waitFor();
  assert.equal(page.url(),here);
  await page.goto(here+'github/callback?error=access_denied');
  await picker.getByText('已取消 GitHub 授权。').waitFor();
  assert.equal(page.url(),here);
  expired=true;
  await page.goto(here+'github/callback?state='+'x'.repeat(43)+'&code=old');
  await page.locator('#login').waitFor();
  assert.equal(page.url(),here);
  assert.equal(await page.evaluate(()=>history.state),null);
  assert.equal(inputs('github_app.finish').length,finishes);
  assert.deepEqual(errors,[]);
}

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{
    for(const mobile of [false,true]){
      const page=await browser.newPage({viewport:mobile?{width:360,height:740}:{width:1280,height:820}});
      await run(page,mobile);
      await page.close();
    }
  }finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
