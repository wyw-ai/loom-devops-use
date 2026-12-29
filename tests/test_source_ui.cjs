'use strict';
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(0,'utf8');

async function test(page){
  const here='http://127.0.0.1:8126/';
  const checks=[],errors=[],previews=[],writes=[];
  const old={kind:'github_release',repository:'https://github.com/example/original',
    label:'历史仓库',artifact:'server-linux.tar.gz',platform:'linux/amd64',run_id:2141,dependencies:{server:'v0.9.2'},commit:'a'.repeat(40),sha256:'b'.repeat(64),verified:true};
  const source={kind:'github_release',delivery:'ci_receipt',label:'官方稳定版',repository:'https://github.com/example/current',
    ref:'main',artifact:'server-linux.tar.gz',revision:'v2.0.2',mode:'auto'};
  const newer={...old,repository:source.repository,commit:'c'.repeat(40),sha256:'d'.repeat(64),label:source.label};
  const app={kind:'project',project:'atlas',display_name:'Atlas',description:'团队协作服务',source:'site-7',update_source:source};
  const prod={kind:'deployment',deployment:'first',environment:'prod',name:'main',project:app.project,
    version:'v1.2.5',release_id:'r-one',state:'running',running_replicas:2,origin:old};
  const staging={...prod,environment:'preview',name:'canary',deployment:'second',release_id:'r-two',origin:undefined};
  const items=[app,prod,staging];
  const release={release_id:'r-one',application:'atlas',state:'ready',artifacts:[],delivery:['deployment'],source:'site-1',revision:'v1.2.5',origin:old,created:1700000000000};
  let state='available',stale=false,wrongPreview=false,code;
  page.setDefaultTimeout(6000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async r=>{
    const req=r.request(),reply=json=>r.fulfill({json});
    if(req.url()===here)return r.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(req.url()!==here+'v1/call')return r.abort();
    const {action,input}=req.postDataJSON();
    if(action==='browser_resume')return reply({authenticated:true,ref:'test',expires_at:Date.now()+600000});
    if(action==='discover')return reply({items,choices:{intents:['start','stop','restart','scale']}});
    if(action==='status'&&input.target.project==='atlas')return reply(app);
    if(action==='interaction.inspect'&&input.view==='releases'){
      assert.equal(input.application,'atlas');
      if(input.release_id==='r-one')return reply({items:[release],total:1});
      return reply({items:[release,{...release,revision:'v0',release_id:'unused',origin:undefined}],total:2});
    }
    if(action==='check_updates'){
      checks.push(input);
      const dep=input.deployment==='first'?prod:staging;
      return reply({current:dep.version,current_release_id:dep.release_id,current_source:'site-1',source:app.source,
        origin:dep.origin,update_source:app.update_source,update_state:state,code,
        candidate:state==='available'?'v2.1.1':undefined,candidate_origin:state==='available'?newer:undefined});
    }
    if(action==='options'&&input.intent==='update'){
      const choice={intent:'update',deployment:'first',environment:'prod',application:'atlas',name:'main',source:app.source,
        current_release:'r-one',revision:'v3.0',revisions:['v2.1.1','v3.0'],title:'构建并更新已有部署'};
      return reply({items:[{...choice,ref:'different-env',deployment:'second'},
        {...choice,ref:'different-feed',source:'site-3'},{...choice,ref:'old-release',current_release:'r-x'},
        {...choice,ref:'correct',revisions:stale?['v3.0']:choice.revisions}]});
    }
    if(action==='preview'){
      previews.push(input);
      return reply({state:'ready',approval:'approved',plan_ref:'new-release',source:'site-7',deployment:'first',current_release:'r-one',revision:wrongPreview?'v3.0':input.revision});
    }
    if(action==='apply'){
      writes.push(input);
      return reply({status:'succeeded',operation_id:'op1',deployment:prod.deployment,action:'publish'});
    }
    errors.push('unexpected '+action);return r.abort();
  });
  const $=id=>page.locator('#'+id);
  const click=name=>page.getByRole('button',{name,exact:true}).click();
  const close=async id=>{await page.keyboard.press('Escape');await $(id).waitFor({state:'hidden'})};
  const fits=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth&&
    [...document.querySelectorAll('.table-scroll,dialog[open] .scroll')].every(el=>el.scrollWidth<=el.clientWidth)));
  await page.goto(here);
  await $('list').locator('.app-name').click();
  await $('overview').getByText(source.repository).waitFor();
  assert.ok((await $('overview').innerText()).includes('站点已登记'));
  await $('overview').getByText('CI 签收',{exact:true}).waitFor();
  assert.equal(await $('overview').getByText('GitHub Release',{exact:true}).count(),0);
  assert.ok((await $('list').innerText()).includes('example/original'));
  assert.ok(!(await $('list').innerText()).includes('example/current'));
  assert.equal(await $('list').getByText('未记录版本出处').count(),1);
  assert.deepEqual(checks,[]);
  const select=page.getByLabel('选择检查更新的部署');
  const run=page.getByRole('button',{name:'检查更新',exact:true});
  assert.ok(await run.isDisabled());
  await select.selectOption('second');
  for(const [value,label] of [['unavailable','无法确认上游版本'],['manual','需手动更新'],['diverged','版本存在分歧'],
      ['current','与推荐版本一致'],['unbound','未绑定更新源']]){
    state=value;
    await run.click();
    await $('overview').getByText(label,{exact:true}).waitFor();
    assert.equal(await $('overview').getByText(/预览发布/).count(),0);
    if(value!=='current')assert.equal(await $('overview').getByText('上游推荐',{exact:true}).count(),0);
    assert.deepEqual(checks.at(-1),{deployment:'second'});
  }
  await select.selectOption('first');
  assert.equal(await $('overview').locator('.comparison').count(),0);
  state='available';
  await run.click();
  await $('overview').getByText('有可发布版本').waitFor();
  assert.deepEqual(checks.at(-1),{deployment:'first'});
  assert.deepEqual(writes,[]);
  const preview='预览发布到 prod / main';
  stale=true;
  await click(preview);
  await $('fields').getByText(/推荐版本不再可用/).waitFor();
  assert.ok(await $('preview').isDisabled());await close('editor');
  stale=false;wrongPreview=true;
  await click(preview);
  await $('preview').click();
  await $('message').getByText(/预览版本与已检查的版本不一致/).waitFor();
  assert.ok(await $('confirm').isDisabled());await close('editor');
  wrongPreview=false;
  await page.setViewportSize({width:390,height:844});
  await fits();
  await $('list').getByTitle('查看 Release 出处').first().click();
  await $('taskBody').getByText(old.commit,{exact:true}).waitFor();
  assert.ok(!(await $('taskBody').innerText()).includes('example/current'));
  assert.equal(await $('taskBody').getByText('#2141').getAttribute('href'),old.repository+'/actions/runs/2141');
  await $('taskBody').getByText('构建依赖').click();
  await $('taskBody').getByText('v0.9.2',{exact:true}).waitFor();
  await fits();await close('picker');
  await $('sections').getByText('版本与制品',{exact:true}).click();
  await $('list').getByText('v1.2.5',{exact:true}).first().click();
  await $('taskBody').getByText(old.sha256,{exact:true}).waitFor();
  await close('picker');
  await $('list').getByText('v0',{exact:true}).click();
  await $('taskBody').getByText('未记录版本出处').waitFor();
  await close('picker');
  app.update_source={kind:'unbound',label:'未绑定更新源',mode:'unbound'};
  await $('sections').getByText('详情').click();
  await $('overview').getByText(/请让站点管理员登记/).waitFor();
  assert.ok(await $('overview').getByText('更换来源',{exact:true}).isVisible());
  assert.equal(checks.length,6);
  app.update_source={...source,delivery:'github_use',authorization:'github_app',build_provider:'devops'};
  await $('reload').click();
  await $('overview').getByText('无人值守 · GitHub App',{exact:true}).waitFor();
  assert.equal(await $('overview').locator('.github-login').count(),0);
  const guide=$('overview').locator('.github-guide');
  await guide.locator('summary').click();
  assert.equal(await guide.getByText(/GitHub App 安装向导/).getAttribute('href'),
    'https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/github-use/REGISTER.md');
  assert.equal(await guide.getByText(/接入主干 CI 签收/).getAttribute('href'),
    'https://github.com/wyw-ai/loom-devops-use/blob/main/docs/update-sources.md#server-ci');
  await fits();
  await select.selectOption('first');
  state='unavailable';code='github_service_authorization_required';
  await run.click();
  await $('overview').getByText(/请联系仓库管理员按安装向导授权/).waitFor();
  assert.equal(await $('overview').getByText(/预览发布到/).count(),0);
  code='github_build_pending';
  await run.click();
  await $('overview').getByText('后台构建中',{exact:true}).waitFor();
  await $('overview').getByText(/请稍后再次检查更新，当前运行版本未变更/).waitFor();
  await fits();
  app.update_source={...source,kind:'github',delivery:undefined,authorization:'github_app',build_provider:'devops'};
  await $('reload').click();
  await $('overview').getByText('GitHub App',{exact:true}).waitFor();
  assert.equal(await $('overview').getByText('无人值守 · GitHub App',{exact:true}).count(),0);
  assert.equal(await $('overview').locator('.github-login').count(),0);
  state='available';code=undefined;
  app.update_source=source;
  await $('reload').click();
  await $('overview').getByText('CI 签收',{exact:true}).waitFor();
  await $('overview').getByText(source.repository).waitFor();
  await select.selectOption('first');await run.click();
  await click(preview);
  await $('fields').getByText('v2.1.1',{exact:true}).waitFor();
  assert.equal(await $('fields').locator('[name=revision]').count(),0);
  await $('preview').click();await $('confirm').waitFor();
  await fits();
  assert.deepEqual(previews,[{ref:'correct',revision:'v2.1.1'},{ref:'correct',revision:'v2.1.1'}]);
  assert.deepEqual(writes,[]);
  await $('confirm').click();
  await $('record').getByText('已完成').waitFor();
  assert.deepEqual(writes,[{plan_ref:'new-release',confirm:true}]);
  assert.deepEqual(errors,[]);
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{await test(await browser.newPage({viewport:{width:1440,height:1000}}))}
  finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
