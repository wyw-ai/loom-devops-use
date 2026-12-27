'use strict';
// Browser-only fixtures. Intercept every destination including GitHub.
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(0,'utf8');

async function run(page,mobile){
  const here='http://127.0.0.1:8126/',git='https://github.com';
  const draft={name:'Example',public:false},slug='example-app',owner='sample-team';
  const registration=git+'/organizations/'+owner+'/settings/apps/new?state='+'a'.repeat(43);
  const install=git+'/apps/'+slug+'/installations/new?state='+'b'.repeat(43);
  const oauth=git+'/login/oauth/authorize?state='+'c'.repeat(43);
  const repos=['one','two','long'.repeat(23)].map(name=>({full_name:owner+'/'+name,default_branch:'trunk'}));
  const calls=[],errors=[],visits=[];
  let connected=false,first=!mobile,badUrl=false,expired=false,admin=true;
  page.setDefaultTimeout(6000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),url=req.url();
    const reply=json=>route.fulfill({json});
    const jump=query=>route.fulfill({status:303,headers:{Location:here+'github/callback?'+query}});
    if(url===here||url.startsWith(here+'github/callback?'))
      return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(url===registration||url===install||url===oauth){
      visits.push({url,body:req.postData(),method:req.method()});
      if(url===registration)return jump('code=manifest-return&state='+'a'.repeat(43));
      if(url===install)return jump('installation_id=61&setup_action=install&state='+'b'.repeat(43));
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
    if(action==='browser_resume')return reply({authenticated:!expired,ref:'test',expires_at:Date.now()+600000});
    if(action==='discover')return reply({items:[],choices:{sources:[],slots:[]}});
    if(action==='github.status')return reply({authenticated:false,methods:[]});
    if(action==='interaction.options'&&input.intent==='github_register')return reply({items:[{ref:'register'}]});
    if(action==='interaction.preview')return reply({state:'ready',approval:'approved',plan_ref:'plan',...input.changes});
    if(!action.startsWith('github_app.')){errors.push('unexpected call '+action);return route.abort()}
    if(req.headers()['x-loom-console']!=='test')errors.push('no browser session');
    if(action==='github_app.start'){
      if(badUrl)return reply({url:'https://github.com.example.org/login/oauth/authorize'});
      if(first)return reply({url:registration,manifest:draft});
      return reply({url:input.existing?oauth:install});
    }
    if(action==='github_app.finish'){
      if(input.code==='manifest-return'){first=false;return reply({url:install})}
      if(input.installation_id)return reply({url:oauth});
      connected=true;
    }
    if(action==='github_app.disconnect')connected=false;
    return reply({configured:true,registration_required:first,can_manage:admin,connected,
      owner:connected?owner:undefined,slug:first?undefined:slug,repositories:connected?repos:[]});
  });
  const inputs=name=>calls.filter(c=>c.action===name).map(c=>c.input);
  const click=name=>page.getByRole('button',{name,exact:true}).click();
  const picker=page.locator('#picker');
  const settings=async()=>{
    if(mobile)await click('切换导航');
    await click('设置');
  };
  const fits=async()=>assert.ok(await picker.locator('.scroll').evaluate(el=>el.scrollWidth<=el.clientWidth));
  await page.context().addCookies([{name:'fixture',value:'stub',url:here,sameSite:'Strict',httpOnly:true}]);
  await page.goto(here);
  await page.locator('#app').waitFor();
  assert.equal(inputs('github_app.status').length,0);
  await settings();
  await picker.getByText('未绑定',{exact:true}).waitFor();
  await fits();
  if(mobile)await click('前往 GitHub 绑定');
  else{
    await page.getByLabel('GitHub 组织名（可选）').fill(owner);
    await click('创建并绑定 GitHub App');
  }
  await picker.getByText('已绑定',{exact:true}).waitFor();
  assert.equal(page.url(),here);
  assert.deepEqual(inputs('github_app.start'),[mobile?{}:{organization:owner}]);
  assert.deepEqual(visits.map(v=>v.url),mobile?[install,oauth]:[registration,install,oauth]);
  if(!mobile){
    assert.equal(visits[0].method,'POST');
    assert.deepEqual(JSON.parse(new URLSearchParams(visits[0].body).get('manifest')),draft);
    assert.deepEqual(inputs('github_app.finish')[0],{state:'a'.repeat(43),code:'manifest-return'});
  }
  assert.deepEqual(inputs('github_app.finish').slice(-2),[
    {state:'b'.repeat(43),installation_id:61,setup_action:'install'},{state:'c'.repeat(43),code:'oauth-return'}]);
  assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0);
  assert.equal(inputs('interaction.preview').length,0);
  await fits();
  await page.getByLabel('搜索仓库名称').fill('TWO');
  assert.equal(await picker.locator('.gh-repo').count(),1);
  await picker.locator('.gh-repo').click();
  const repository=page.locator('#fields [name=repository]');
  await repository.waitFor();
  assert.equal(await repository.inputValue(),git+'/'+owner+'/two');
  assert.ok(await page.locator('#fields .github-login').isHidden());
  admin=false;
  await click('选择已授权仓库');
  await picker.getByText('已绑定',{exact:true}).waitFor();
  assert.equal(await picker.getByText('解除绑定').count(),0);
  assert.equal(await picker.getByText('重新授权').count(),0);
  await picker.getByText(owner+'/one',{exact:true}).click();
  admin=true;
  assert.equal(await repository.inputValue(),git+'/'+owner+'/one');
  await page.locator('#preview').click();
  await page.locator('#confirm:enabled').waitFor();
  assert.deepEqual(inputs('interaction.preview'),[{ref:'register',changes:{repository:git+'/'+owner+'/one'}}]);
  await page.keyboard.press('Escape');
  await settings();
  page.once('dialog',d=>d.dismiss());
  await click('解除绑定');
  assert.equal(inputs('github_app.disconnect').length,0);
  page.once('dialog',d=>d.accept());
  await click('解除绑定');
  await picker.getByText('未绑定',{exact:true}).waitFor();
  assert.deepEqual(inputs('github_app.disconnect'),[{}]);
  badUrl=true;
  await click('关联已有授权');
  await picker.getByRole('alert').waitFor();
  assert.deepEqual(inputs('github_app.start').at(-1),{existing:true});
  assert.equal(page.url(),here);
  const finishes=inputs('github_app.finish').length;
  admin=false;
  await click('重新检查');
  await picker.getByText(/请联系站点管理员绑定/).waitFor();
  assert.equal(await picker.getByText('前往 GitHub 绑定').count(),0);
  await page.goto(here+'github/callback?setup_action=request&state='+'p'.repeat(43));
  await picker.getByText(/正在等待组织批准/).waitFor();
  assert.equal(page.url(),here);
  await page.goto(here+'github/callback?error=access_denied');
  await picker.getByText('已取消 GitHub 授权。').waitFor();
  assert.equal(page.url(),here);
  expired=true;
  await page.goto(here+'github/callback?state=old&code=old');
  await page.locator('#login').waitFor();
  assert.equal(page.url(),here);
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
