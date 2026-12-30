'use strict';
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(0,'utf8');
const root='http://127.0.0.1:8086/';
const platforms=['windows','linux'],repo='https://github.com/example/oi',registry='north';
const app={application:'filesystem',release_id:'rel-active',can_withdraw:true,kind:'app',registry,publisher:'official',arch:'amd64',
  version:'1.0.0',sha256:'1'.repeat(64),repository:repo,commit:'1'.repeat(40)};
const candidate={release_id:'rel-next',version:'1.1.0',repository:repo,commit:'a'.repeat(40),sha256:'a'.repeat(64)};
const members=['filesystem','workspace','shell','skills'].map(name=>({name,version:'1.0.0',sha256:app.sha256}));
const bundle={...app,application:'workspace',kind:'bundle',device_selector:'bundle:workspace',packages:members};
const registries=[{registry,title:'North Registry'},{registry:'private',title:'Internal Registry'}];
const items=platforms.flatMap(platform=>[{...app,platform,candidate,dependents:['workspace']},{...bundle,platform},
  {...app,application:'workspace',platform}]);
const submitted=platforms.flatMap(platform=>[
  {...app,...candidate,platform,previous:'1.0.0'},
  {...bundle,platform,previous:'1.0.0',version:'2.0.0',sha256:'2'.repeat(64),
    packages:[{...candidate,name:'filesystem'},...members.slice(1)]}
]);
const scope={registry,target:'registry',intent:'distribute',release_id:candidate.release_id,application:'filesystem',version:candidate.version};
const op={...scope,operation_id:'dist-10',status:'succeeded',created:Date.now()};
const recipe={application:app.application,kind:'app',registry,repository:repo,publisher:'official',
  platforms,packages:['app/filesystem'],target:'registry',intent:'build'};
const build={...recipe,version:candidate.version,ref:'source-build',commit:candidate.commit};
async function run(page){
  let mode='ready',writes=0,reads=0,checks=0,history=0,builds=0;
  const errors=[];
  page.setDefaultTimeout(4500);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const r=route.request(),reply=json=>route.fulfill({json});
    if(r.url()===root)return route.fulfill({body:html,contentType:'text/html; charset=utf-8'});
    if(r.url()!==root+'v1/call')return route.abort();
    const {action,input}=r.postDataJSON();
    if(action==='browser_resume')return reply({authenticated:true,ref:'trial',expires_at:Date.now()+360000});
    if(action==='discover')return reply({items:mode==='readonly'?[]:[{kind:'project',project:'workspace'}],
      choices:{distribution:{applications:['filesystem','workspace','workspace']}}});
    if(action==='status')return reply({project:'workspace'});
    if(action==='interaction.inspect'&&input.view==='artifacts')return reply({items:[],total:0});
    if(action==='interaction.inspect'){
      reads++;assert.equal(input.view,'distribution');
      const filtered=items.filter(i=>!input.application||input.application===i.application)
        .map(i=>mode==='build'&&!builds?{...i,candidate:undefined}:i);
      return reply({items:input.cursor?filtered.slice(1):filtered.slice(0,1),
        cursor:input.cursor?undefined:'next',registries,can_publish:mode!=='readonly'});
    }
    if(action==='interaction.options'){
      if(input.intent==='build'){
        assert.equal(input.registry,registry);assert.equal(input.target,'registry');
        if(!input.application)return reply({items:[recipe]});
        assert.equal(input.application,'filesystem');assert.equal(input.package_kind,'app');
        return reply({items:[build]});
      }
      if(input.intent==='withdraw'){
        assert.deepEqual(input,{intent:'withdraw',target:'registry',release_id:app.release_id,application:'filesystem',registry,package_kind:'app'});
        return reply({items:[{...app,target:'registry',ref:'withdraw',intent:'withdraw',previous_version:'0.9.0'}]});
      }
      assert.deepEqual(input,{intent:'distribute',target:'registry',release_id:candidate.release_id,application:'filesystem',registry,package_kind:'app'});
      return reply({items:[{...scope,intent:'distribute',kind:'app',ref:'offer',platforms,dependents:['workspace']}]});
    }
    if(action==='interaction.preview'){
      if(input.ref==='source-build')return reply({...build,state:'ready',approval:'approved',plan_ref:'reg-build-plan-1'});
      if(input.ref==='withdraw')return reply({...app,intent:'withdraw',target:'registry',state:'ready',approval:'approved',
        plan_ref:'withdraw-plan',items:platforms.map(platform=>({...app,platform,previous:app.version,version:'0.9.0',sha256:'9'.repeat(64)}))});
      assert.deepEqual(input,{ref:'offer'});
      return reply({...scope,repository:repo,commit:candidate.commit,platforms,dependents:['workspace'],
        state:'ready',approval:'approved',plan_ref:'plan',items:mode==='stale'?[{...submitted[0],sha256:'changed'}]:submitted});
    }
    if(action==='interaction.apply'){
      if(input.plan_ref==='reg-build-plan-1'){
        assert.equal(input.confirm,true);builds++;
        return reply({...build,status:'queued',operation_id:'reg-build-op-1'});
      }
      assert.deepEqual(input,{plan_ref:'plan',confirm:true});
      writes++;
      if(mode==='disconnect')return route.abort();
      return reply({...op,status:'queued'});
    }
    if(action==='interaction.get_operation'){
      if(input.operation_id==='reg-build-op-1')return reply({...build,operation_id:input.operation_id,
        status:'succeeded',items:submitted.filter(i=>i.kind==='app')});
      assert.deepEqual(input,mode==='disconnect'?{plan_ref:'plan'}:{operation_id:op.operation_id});
      checks++;
      if(mode==='unknown')return reply({...op,status:'unknown',items:submitted.map(i=>({...i,status:'acknowledged'}))});
      if(mode==='failed')return reply({...op,status:'failed',code:'publication_failed',items:submitted.map(i=>({...i,status:'failed'}))});
      return reply({...op,status:checks===1?'running':'succeeded',items:submitted.map(i=>({...i,status:checks===1?'pending':'succeeded'}))});
    }
    if(action==='interaction.history'){
      assert.equal(input.view,'distribution');assert.equal(input.registry,registry);
      history++;return reply({items:[op]});
    }
    errors.push(action);return route.abort();
  });
  const $=id=>page.locator('#'+id);
  const click=label=>page.getByRole('button',{name:label,exact:true}).click();
  const close=async()=>{await page.keyboard.press('Escape');await $('picker').waitFor({state:'hidden'})};
  const fits=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth&&
    [...document.querySelectorAll('.table-scroll,dialog[open] .scroll')].every(e=>e.scrollWidth<=e.clientWidth)));
  await page.goto(root);
  await $('list').getByText('filesystem',{exact:true}).waitFor();
  assert.equal(await $('appCount').textContent(),'2');
  assert.equal(reads,0);
  await $('list').getByText('filesystem',{exact:true}).click();
  await $('list').getByText('预览分发').waitFor();
  assert.equal(await $('sections').getByText('环境').count(),0);
  assert.doesNotMatch(await $('list').innerText(),/域名|副本|部署/);
  assert.equal(await $('list').locator('tbody tr').count(),1);
  await $('back').click();
  await $('list').getByText('workspace',{exact:true}).click();
  await $('sections').getByText('分发',{exact:true}).click();
  await $('list').locator('tbody').waitFor();
  assert.equal(await $('list').locator('tbody tr').count(),2);
  await $('menu').locator('[data-page=artifacts]').click();
  await $('sections').getByText('分发管理',{exact:true}).click();
  await $('list').getByText('预览分发').waitFor();
  assert.equal(await $('list').locator('tbody tr').count(),3);
  await page.getByLabel('选择 Registry').selectOption('private');
  await $('list').getByText(/暂无可见/).waitFor();
  await page.getByLabel('选择 Registry').selectOption(registry);
  await $('list').getByText('Bundle · official').click();
  await $('taskBody').getByText('bundle:workspace',{exact:true}).waitFor();
  assert.match(await $('taskBody').innerText(),/在 RA 的设备页检查更新/);
  await $('taskBody').getByText(/固定子包/).first().click();
  await $('taskBody').getByText('skills',{exact:true}).first().waitFor();
  await close();
  await $('list').getByText('filesystem',{exact:true}).click();
  await click('撤回推荐');
  await $('taskBody').getByText(/恢复上个已核验版本/).waitFor();
  assert.equal(await $('taskBody').getByText('0.9.0',{exact:true}).count(),2);
  await $('taskBody').getByText('确认撤回').waitFor();
  assert.equal(writes,0);await close();
  mode='build';
  await $('reload').click();
  await $('list').getByText('预览分发').waitFor({state:'detached'});
  await page.locator('.dist-tools').getByText('从源码构建').click();
  await click('获取最新提交');
  await $('taskBody').getByText(/产物先进入候选区/).waitFor();
  await page.setViewportSize({width:390,height:844});await fits();
  await click('确认构建');
  await $('taskBody').getByText(/已生成候选/).waitFor();
  assert.equal(builds,1);assert.equal(writes,0);
  await $('taskBody').getByText('预览分发').click();
  await $('taskBody').getByText(/一并发布关联 Bundle/).waitFor();
  assert.equal(writes,0);
  await fits();await close();
  await page.setViewportSize({width:1380,height:920});
  mode='ready';await $('reload').click();
  await $('list').getByText('预览分发').waitFor();
  await click('有更新');
  assert.equal(await $('list').locator('tbody tr').count(),1);
  for(const r of items)if(r.candidate)r.missing_platforms=['windows'];
  await $('reload').click();
  await $('list').getByText('等待 windows 制品').waitFor();
  assert.equal(await $('list').getByText('预览分发').count(),0);
  for(const r of items)delete r.missing_platforms;
  await $('reload').click();
  await $('list').getByText('预览分发').waitFor();
  mode='stale';
  await click('预览分发');await $('taskBody').getByText(/目标已变化/).waitFor();
  assert.equal(await $('taskBody').getByText('确认分发').count(),0);
  await close();
  mode='ready';
  await page.setViewportSize({width:390,height:844});
  await fits();
  await click('预览分发');
  await $('taskBody').getByText(/不会安装或升级设备/).waitFor();
  assert.equal(await $('taskBody').locator('.dist-unit').count(),4);
  await $('taskBody').getByText('版本出处与摘要').first().click();
  assert.equal(await $('taskBody').getByText(candidate.sha256,{exact:true}).first().isVisible(),true);
  assert.equal(await $('taskBody').locator('a').first().getAttribute('href'),repo+'/commit/'+candidate.commit);
  await fits();
  assert.equal(writes,0);
  await click('确认分发');
  await $('taskBody').getByText(/现有设备保持原版本/).waitFor();
  assert.equal(writes,1);assert.equal(checks,2);
  await fits();await close();
  await click('分发记录');
  mode='unknown';
  await click('查看回执');
  await $('taskBody').getByText('dist-10',{exact:true}).waitFor();
  await $('taskBody').getByText('仓库已签收',{exact:true}).first().waitFor();
  mode='failed';
  await click('查询原操作');
  await $('taskBody').getByText(/整批分发未完成/).waitFor();
  assert.equal(writes,1);
  assert.equal(history,1);
  await close();
  mode='disconnect';
  await click('分发管理');await click('预览分发');await click('确认分发');
  await click('查询原计划');
  await $('taskBody').getByText('dist-10',{exact:true}).waitFor();
  assert.equal(writes,2);
  mode='readonly';
  await click('返回并刷新');
  await $('list').getByText('预览分发').waitFor({state:'detached'});
  await $('list').getByText('filesystem',{exact:true}).waitFor();
  await $('message').getByText('已刷新').waitFor();
  assert.equal(await $('list').getByText('预览分发').count(),0);
  await $('toggle').click();
  await $('menu').locator('[data-page=project]').click();
  await $('list').getByText('filesystem',{exact:true}).waitFor();
  assert.doesNotMatch(await $('list').innerText(),/环境|副本|部署/);
  await $('list').getByText('workspace',{exact:true}).click();
  await $('list').getByText('Bundle · official').waitFor();
  assert.equal(await $('sections').getByText('环境').count(),0);
  assert.deepEqual(errors,[]);
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{await run(await browser.newPage({viewport:{width:1380,height:920}}))}
  finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
