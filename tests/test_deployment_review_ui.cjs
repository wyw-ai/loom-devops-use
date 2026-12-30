'use strict';
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(0,'utf8');

async function test(page){
  const here='http://127.0.0.1:8126/',errors=[];
  const app={kind:'project',project:'atlas',display_name:'Atlas',source:'archive',
    update_source:{kind:'manual',mode:'manual',revision:'v1'}};
  const observed={state:'drift',observed_at:1717272000,unit_count:2,units:[
    {name:'api',state:'match',expected:'a'.repeat(64),digest:'a'.repeat(64),reason:'verified',ready:true,rollback_verified:true},
    {name:'worker',state:'drift',expected:'b'.repeat(64),digest:'c'.repeat(64),reason:'image_changed',ready:true,rollback_verified:false}],
    blockers:['unit_drift','rollback_unverified','source_unbound'],source_binding:{state:'matched',source:'stable-ci',hint:'请核对仓库归属。'},
    hint:'请在宿主上重新核对工作负载。'};
  const dep={kind:'deployment',deployment:'first',environment:'prod',name:'main',project:'atlas',state:'running',
    release_id:'rel-1',version:'v1',health:'healthy',unit_count:2,unit_replicas:{api:1,worker:2},
    running_replicas:null,consistency:observed};
  let check=observed,state='manual';
  const choices={sources:[{source:'stable-ci',project:'atlas',registered:false,
    update_source:{kind:'github_release',repository:'https://github.com/example/atlas',mode:'auto'}}]};
  page.setDefaultTimeout(6000);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const request=route.request(),reply=json=>route.fulfill({json});
    if(request.url()===here)return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(request.url()!==here+'v1/call')return route.abort();
    const {action,input}=request.postDataJSON();
    if(action==='browser_resume')return reply({authenticated:true,ref:'test',expires_at:Date.now()+600000});
    if(action==='discover')return reply({items:[app,{...dep,consistency:{...dep.consistency,units:undefined}}],choices});
    if(action==='status'&&input.target.project==='atlas')return reply(app);
    if(action==='status'&&input.target.deployment==='first')return reply(dep);
    if(action==='check_updates'&&input.deployment==='first')
      return reply({current:'v1',current_release_id:'rel-1',candidate:'v2',consistency:check,update_state:state});
    if(action==='options'&&input.intent==='update'&&input.deployment==='first')
      return reply({items:[{intent:'update',ref:'stale',deployment:'first',application:'atlas',revision:'v2',current_release:'rel-1',
        title:'构建并更新已有部署',readonly:true,consistency:{state:'unknown',blockers:['observation_stale']}}]});
    if(action==='options'&&input.intent==='switch_source'&&input.application==='atlas')
      return reply({items:[{title:'切换来源',ref:'s1',intent:'switch_source',application:'atlas',source:'stable-ci'},
        {title:'同标识其他应用',ref:'other',intent:'switch_source',application:'demo',source:'stable-ci'},
        {title:'其他来源',ref:'s2',intent:'switch_source',application:'atlas',source:'another-ci'}]});
    if(action==='preview'&&input.ref==='s1')
      return reply({state:'ready',approval:'approved',plan_ref:'binding',source:'stable-ci',application:'atlas'});
    errors.push('unexpected '+action);return route.abort();
  });
  const $=id=>page.locator('#'+id);
  const fits=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth&&
    [...document.querySelectorAll('.table-scroll,dialog[open] .scroll')].every(el=>el.scrollWidth<=el.clientWidth)));
  await page.goto(here);
  await $('list').getByText('实测有差异').waitFor();
  await $('list').locator('.app-name').click();
  await $('overview').getByText('更换来源').waitFor();
  assert.equal(await $('overview').getByText('预览绑定').count(),0);
  assert.equal(await $('list').locator('td[data-caption="单元数"]').innerText(),'2');
  assert.match(await $('list').locator('td[data-caption="运行副本"]').innerText(),/未报告/);
  await fits();
  await $('list').locator('.review-link').click();
  const review=$('details').locator('.deployment-review');
  await review.getByText('镜像已变').waitFor();
  assert.match(await review.innerText(),/回退包未核验/);
  assert.match(await review.innerText(),/stable-ci/);
  assert.match(await review.innerText(),/请核对仓库归属/);
  assert.equal(await review.getByText('c'.repeat(12)).getAttribute('title'),'c'.repeat(64));
  assert.equal(await $('change').isDisabled(),true);
  assert.equal(await $('details').getByText('回滚版本').count(),0);
  assert.equal(await $('details').getByText('各单元登记副本数').count(),1);
  await page.setViewportSize({width:390,height:844});
  await fits();
  await review.getByText('查看更新来源').click();
  await $('overview').getByText('更换来源').click();
  await $('fields').getByText('切换来源').waitFor();
  await page.keyboard.press('Escape');
  const panel=$('overview').locator('.comparison');
  for(const [next,consistency,label] of [
    ['blocked',observed,'升级条件未满足'],['manual',observed,'需手动更新'],['current',observed,'登记版本与推荐版本一致'],
    ['available',{state:'partial',blockers:['observation_stale']},'运行信息已过期'],
    ['available',{state:'verified',blockers:['rollback_unverified']},'暂缓升级'],
    ['available',{state:'verified',blockers:[],source_binding:{state:'bound'}},'有可发布版本']
  ]){
    state=next;check=consistency;
    await $('overview').getByText('检查更新',{exact:true}).click();
    await panel.getByText(label).waitFor();
    assert.equal(await panel.getByText(/预览发布/).count(),label==='有可发布版本'?1:0);
    await fits();
  }
  // A newer response can invalidate the observation shown in the overview.
  await panel.getByText(/预览发布/).click();
  await $('fields').getByText(/运行信息已过期/).waitFor();
  assert.equal(await $('preview').isDisabled(),true);
  await page.keyboard.press('Escape');
  dep.consistency={...observed,state:'verified',blockers:['source_unbound']};
  await $('reload').click();
  await $('overview').getByText('预览绑定').click();
  await $('fields').getByText('切换来源').waitFor();
  assert.equal(await $('fields').getByText('其他来源').count(),0);
  assert.equal(await $('fields').getByText('同标识其他应用').count(),0);
  assert.equal(await $('fields').locator('input:checked').inputValue(),'s1');
  await $('preview').click();
  await $('planView').getByText('预检通过').waitFor();
  assert.ok(await $('confirm').isEnabled());
  await fits();
  await page.keyboard.press('Escape');
  dep.consistency={state:'probe_only',blockers:['probe_only'],hint:'当前适配器只能检查健康。'};
  await $('reload').click();
  await $('list').getByText('仅可探测').waitFor();
  assert.equal(await $('overview').getByText('更换来源').count(),0);
  await $('list').locator('.review-link').click();
  await review.getByText('当前适配器只能检查健康。').waitFor();
  assert.equal(await $('change').isDisabled(),true);
  assert.equal(await $('details').getByText('重启',{exact:true}).count(),0);
  assert.equal(await $('details').getByText('回滚版本').count(),0);
  await fits();
  assert.deepEqual(errors,[]);
}

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{await test(await browser.newPage({viewport:{width:1440,height:1000}}))}
  finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
