'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const html=fs.readFileSync(0,'utf8');
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');

async function check(page) {
  const old={gateway:'existing',host:'shared',roles:['public'],environments:['prod'],
    status:'online',owner:'devops',revision:4,releasable:[],adoptable:['route/a','policy/inbound'],editable:true,
    resources:[
      {kind:'route',id:'a',spec:{host:'example.com',path:'/api',upstream:'backend',token:'never show'},owner:'local'},
      {kind:'listener',id:'ssh',spec:{port:65533,protocol:'tcp'},owner:'external',protected:true},
      {kind:'policy',id:'inbound',spec:{mode:'mTLS'},owner:'external'},
      {kind:'route',id:'unmanaged',spec:{host:'other.example.com'},owner:'other'}
    ]};
  const env={gateway:'env-gateway',host:'shared',roles:['environment'],status:'online',environments:['prod']};
  const standalone={gateway:'unassigned',host:'lonely',roles:[],status:'offline',environments:[]};
  const combo={gateway:'shared-gateway',host:'shared',roles:['public','environment'],status:'drift',environments:['dev'],
    editable:true,drift:['route/a'],adoptable:['route/a'],resources:old.resources};
  let attached=false,last,blocked=false,stale=false;
  const errors=[],calls=[],changes=[];
  page.setDefaultTimeout(5000);
  page.on('pageerror',e=>errors.push(String(e)));
  await page.route('**/*',async route=>{
    const rq=route.request();
    if(rq.url()==='http://127.0.0.1:8585/')return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(rq.url()!=='http://127.0.0.1:8585/v1/call')return route.abort();
    const {action,input}=rq.postDataJSON();
    const reply=json=>route.fulfill({json});
    if(action==='browser_resume')return reply({authenticated:false});
    if(action==='browser_login')return reply({authenticated:true,ref:'test',expires_at:Date.now()+600000});
    calls.push({action,input});
    if(action==='discover')return reply({items:[{kind:'environment',environment:'prod'}],choices:{network:true}});
    if(action==='interaction.inspect'&&input.view==='network')return reply({
      intents:['gateway_attach','gateway_detach','gateway_adopt','gateway_release','edge_add'],
      edges:[{edge:'existing',external:true,address:'192.0.2.5',status:'external'}],routes:[],lines:[],
      gateways:[env,standalone,combo,...(attached?[old]:[])],available_gateways:attached?[]:[old]});
    if(action==='interaction.options'){
      if(input.query!=='existing')errors.push('wrong gateway query');
      return reply({items:[{gateway:'wrong',ref:'wrong-ref'},
        {gateway:'existing',ref:input.intent,revision:old.revision+(stale?1:0),adoptable:old.adoptable,releasable:old.releasable}]});
    }
    if(action==='interaction.preview'){
      last=input;
      if(blocked)return reply({state:'blocked',code:'gateway_conflict',hint:'请重新核对归属'});
      return reply({state:'ready',plan_ref:'plan-'+input.ref,approval:'approved',target:{gateway:'existing'},
        effects:{resources:input.changes.resources||[],traffic_changed:false}});
    }
    if(action==='interaction.apply'&&input.confirm&&input.plan_ref==='plan-'+last.ref){
      const intent=last.ref;
      changes.push(last);
      attached=intent!=='gateway_detach';
      old.revision+=1;
      old.history=[{revision:old.revision,owner:'devops',intent,at:1741123456000,changed:last.changes.resources},
        {revision:old.revision-1,owner:'devops',intent:'adopt',timestamp:1741113445,changed:['policy/inbound'],operation_id:'test-op'}];
      for(const r of old.resources){
        const key=r.kind+'/'+r.id;
        if(last.changes.resources?.includes(key))r.owner=intent==='gateway_release'?'local':'devops';
      }
      old.releasable=old.resources.filter(r=>r.owner==='devops').map(r=>r.kind+'/'+r.id);
      old.adoptable=['route/a','policy/inbound'].filter(k=>!old.releasable.includes(k));
      return reply({status:'succeeded',operation_id:'test-op',revision:old.revision});
    }
    errors.push('unexpected '+action);return route.abort();
  });
  const $=id=>page.locator('#'+id);
  const click=async name=>page.getByRole('button',{name,exact:true}).click();
  const noScroll=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth&&
      Array.from(document.querySelectorAll('dialog[open] .scroll')).every(el=>el.scrollWidth<=el.clientWidth)));
  const apply=async()=>{
    await $('preview').click();
    await $('planView').getByText('保持原样').waitFor();
    await $('confirm').click();
    await $('editor').waitFor({state:'hidden'});
  };
  await page.goto('http://127.0.0.1:8585/');
  await $('credential').fill('test');
  await $('credential').press('Enter');
  await $('menu').locator('[data-page=edge]').click();
  await $('list').getByText('公网入口 / 环境网关').waitFor();
  assert.equal(await $('count').textContent(),'4');
  assert.ok(await $('list').getByText('独立使用').isVisible());
  assert.ok(await $('create').getByText('安装网关').isVisible());
  await $('list').getByText('env-gateway').click();
  await $('overview').getByText('环境网关',{exact:true}).waitFor();
  assert.ok(!await $('overview').getByText('解除网关关联').count());
  await click('配置与归属');
  await $('list').getByText('当前仅可查看。',{exact:false}).waitFor();
  await $('back').click();
  await $('list').getByText('shared-gateway').click();
  await click('配置与归属');
  await $('list').getByText('现场配置已经变化。',{exact:false}).waitFor();
  assert.ok(!await $('list').getByText('接管配置').count());
  assert.ok((await $('list').innerText()).includes('已变化'));
  await $('back').click();
  await $('linkGateway').click();
  await $('taskBody').getByText('existing',{exact:true}).click();
  const field=v=>$('fields').locator('input[value="'+v+'"]');
  await field('route/a').waitFor();
  assert.ok(await field('listener/ssh').isDisabled());
  assert.ok(await field('route/unmanaged').isDisabled());
  assert.equal(await $('fields').locator(':checked').count(),0);
  assert.ok(!(await $('fields').innerText()).includes('never show'));
  await $('preview').click();
  await $('revise').waitFor();
  assert.deepEqual(last,{ref:'gateway_attach',changes:{resources:[]}});
  await $('revise').click();
  await page.setViewportSize({width:390,height:844});
  await field('route/a').check();await noScroll();
  blocked=true;
  await $('preview').click();
  await $('planView').getByText('请重新核对归属',{exact:true}).waitFor();
  assert.ok(await $('confirm').isDisabled());
  assert.ok(!changes.length);
  blocked=false;await apply();
  await $('list').getByText('本站托管',{exact:true}).waitFor();
  assert.deepEqual(changes[0],{ref:'gateway_attach',changes:{resources:['route/a']}});
  await noScroll();
  assert.ok((await $('list').innerText()).includes('受保护'));
  assert.ok(!(await $('list').innerText()).includes('never show'));
  await page.getByLabel('筛选配置类型').selectOption('policy');
  await $('list').getByText('mTLS',{exact:true}).waitFor();
  assert.equal(await $('count').textContent(),'1');
  await click('变更历史');
  await $('list').getByText('关联已有网关').waitFor();
  await $('list').getByText('test-op').waitFor();
  assert.ok(!(await $('list').innerText()).includes('Invalid Date'));
  await noScroll();
  await click('配置与归属');
  stale=true;
  await click('接管配置');
  await $('purpose').getByText('网关版本已变化',{exact:false}).waitFor();
  assert.ok(await $('preview').isDisabled());
  await page.keyboard.press('Escape');
  await $('editor').waitFor({state:'hidden'});
  stale=false;
  await click('接管配置');
  await field('policy/inbound').waitFor();
  assert.ok(await $('preview').isDisabled());
  await field('policy/inbound').check();await apply();
  await $('list').getByText('本站托管',{exact:true}).nth(1).waitFor();
  await click('归还配置');
  await field('route/a').check();await apply();
  await $('list').getByText('本机管理').waitFor();
  await click('概览');
  await click('解除网关关联');await apply();
  await $('list').getByText('existing',{exact:true}).waitFor();
  await noScroll();
  assert.equal(await $('count').textContent(),'4');
  assert.equal(await $('list').getByText('existing',{exact:true}).count(),1);
  assert.deepEqual(changes.map(c=>c.ref),['gateway_attach','gateway_adopt','gateway_release','gateway_detach']);
  assert.deepEqual(errors,[]);
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{await check(await browser.newPage({viewport:{width:1380,height:865}}))}
  finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
