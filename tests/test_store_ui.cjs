'use strict';
// Intercept every browser request, including installation previews and applies.
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const html=readFileSync(0,'utf8');
const catalog=JSON.parse(readFileSync('../catalog/official.json','utf8'));
const origin='http://127.0.0.1:8585';
const environment='test-only';
const linux={node:'node-1',name:'Linux 构建机',platform:'linux',environment};
const windows={node:'node-2',name:'Windows 工作站',platform:'windows',environment};
const primary={id:catalog.id,url:'https://github.com/wyw-ai/loom-app-center',name:catalog.name,
  official:true,enabled:true,bundled:true,count:catalog.items.length};
const second={id:'other',url:'https://github.com/example/second',name:'社区软件源',enabled:true,count:1};
const state={sources:[primary,second],can_manage:true,environments:[environment,'spare'],nodes:[linux,windows]};
const rows=catalog.items.map(item=>({...item,key:'loom/'+item.id,source_id:'loom',installed:[]}));
const duplicate={...rows.find(x=>x.id==='ra'),key:'other/ra',source_id:'other',name:'<test> 同名软件',source:{repository:second.url}};
const updates=[],options=[],previews=[],errors=[],operationLog=[];
let selection,offer,op;
async function mock(route){
  const req=route.request();
  if(req.url()===origin+'/'&&req.method()==='GET')
    return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
  const fail=why=>{errors.push(why);return route.fulfill({status:400,json:{error:why}})};
  if(req.url()!==origin+'/v1/call'||req.method()!=='POST')return fail(req.url());
  const {action,input}=req.postDataJSON(),reply=json=>route.fulfill({json});
  const success={status:'succeeded',created_at:Date.now()};
  if(action==='browser_resume')return reply({authenticated:true,ref:'tab',expires_at:Date.now()+600000});
  if(action==='discover')return reply({items:[{kind:'environment',environment}],choices:{sources:[]}});
  if(action==='interaction.inspect'&&input.view==='store')
    return reply(input.cursor?{...state,items:[duplicate]}:{...state,items:rows,cursor:'more'});
  if(action==='interaction.options'){
    selection=input;
    options.push(input);
    const version=rows.find(x=>x.key===input.item)?.version;
    return reply({items:[{...input,version,ref:'candidate'}]});
  }
  if(action==='interaction.preview'){
    if(input.ref!=='candidate')return fail('misdirected preview');
    previews.push(input);
    const changes=input.changes||{};
    const ready={state:'ready',approval:'approved',plan_ref:'store-plan-ref'};
    if(selection.intent==='install'){
      const steps=[{id:'dependency',name:'资源',action:'reuse',status:'reuse'},
        {id:'provided',name:'应用',action:'install',status:'install'}];
      if(selection.item==='loom/loom-full'){
        const blocked=!changes.allow_partial;
        steps.push({id:'missing',name:'服务',action:blocked?'blocked':'skipped',code:'source_or_slot_required'});
        if(blocked)return reply({state:'blocked',steps});
      }
      offer={...ready,...selection,steps,source:primary,partial:!!changes.allow_partial};
    }else{
      const source=selection.source_id?{...state.sources.find(s=>s.id===selection.source_id)}:
        {...second,id:'added',name:'其他',url:changes.url};
      if('revision' in changes)source.revision=changes.revision;
      if(selection.intent==='store_disable')source.enabled=false;
      if(selection.intent==='store_enable')source.enabled=true;
      if(selection.intent==='store_remove')source.removed=true;
      offer={...ready,...selection,source};
    }
    return reply(offer);
  }
  if(action==='interaction.apply'){
    if(input.plan_ref!==offer.plan_ref||!input.confirm)return fail('apply not pinned');
    updates.push(selection);
    if(selection.intent==='install'){
      op={...selection,...success,operation_id:'receipt-'+updates.length,steps:offer.steps,partial:offer.partial};
      operationLog.push(op);
      const x=rows.find(i=>i.key===selection.item);
      x.installed=[{environment,node:selection.node,version:x.version,status:offer.partial?'partial':'succeeded',operation_id:op.operation_id}];
      return reply({operation_id:op.operation_id,status:'queued'});
    }
    state.sources=state.sources.filter(s=>s.id!==offer.source.id);
    if(!offer.source.removed)state.sources.push(offer.source);
    return reply({...success,...selection,source:offer.source,operation_id:'updated'});
  }
  if(action==='interaction.get_operation'){
    const item=operationLog.find(op=>op.operation_id===input.operation_id);
    return item?reply(item):fail('unexpected operation');
  }
  if(action==='interaction.history'&&input.view==='store')return reply({items:operationLog});
  return fail(action);
}

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{
    const page=await browser.newPage({viewport:{width:1440,height:960}});
    page.setDefaultTimeout(4200);
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/*',mock);
    const el=selector=>page.locator(selector);
    const btn=(name,root=page)=>root.getByRole('button',{name,exact:true});
    const item=key=>el('[data-item="'+key+'"]');
    const dialog=el('#picker');
    const close=()=>dialog.locator('.close').click();
    const click=name=>btn(name,dialog).click();
    const fits=async()=>{
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'page overflow');
      if(await dialog.isVisible())assert.ok(await el('#taskBody').evaluate(e=>e.scrollWidth<=e.clientWidth),'dialog overflow');
    };
    async function snapshot(name){
      if(process.env.LOOM_STORE_SCREENSHOTS){
        await page.waitForTimeout(400);
        await page.screenshot({path:process.env.LOOM_STORE_SCREENSHOTS+'-'+name+'.png'});
      }
    }
    await page.goto(origin);
    await el('#menu [data-page=store]').click();
    await item('loom/loom-full').waitFor();
    await item('other/ra').waitFor();
    assert.equal(await el('[data-service]').count(),18);
    assert.equal(await item('other/ra').getAttribute('data-service'),null);
    await fits();await snapshot('store');
    await btn('社区软件源').click();
    assert.equal(await el('[data-item]').count(),1);
    assert.match(await item('other/ra').innerText(),/<test> 同名软件/);
    await btn('全部软件源').click();
    await el('.store-tabs [data-kind=toolkit]').click();
    await page.getByLabel('搜索商店').fill('Docker');
    await item('loom/docker-host').locator('.store-title').click();
    await page.getByLabel('安装环境').selectOption('spare');
    assert.equal(await btn('预览安装',dialog).count(),0);
    await page.getByLabel('安装环境').selectOption(environment);
    const previous=primary.commit;
    primary.commit='f'.repeat(40);
    await click('预览安装');
    await dialog.getByText(/软件源已变化/).waitFor();
    assert.equal(await btn('确认安装',dialog).count(),0);
    primary.commit=previous;
    await click('返回修改');
    await click('预览安装');
    await btn('确认安装',dialog).waitFor();
    assert.deepEqual(options.at(-1),{intent:'install',environment,node:linux.node,item:'loom/docker-host'});
    assert.equal(updates.length,0);
    await snapshot('preview');await click('确认安装');
    await dialog.getByText('receipt-1').waitFor();
    await click('返回并刷新');
    await item('loom/docker-host').waitFor();
    await page.getByLabel('搜索商店').clear();
    await btn('检查更新与修复',item('loom/docker-host')).click();
    await click('预览升级');await btn('确认升级',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{mode:'update'});
    await click('返回修改');await click('预览修复');await btn('确认修复',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{mode:'repair'});await close();
    await page.setViewportSize({width:390,height:844});
    await fits();await snapshot('mobile');
    await item('loom/windows-builder').locator('.store-title').click();
    await fits();await click('预览安装');
    await btn('确认安装',dialog).waitFor();
    assert.equal(options.at(-1).node,windows.node);
    await click('确认安装');await dialog.getByText('receipt-2').waitFor();await close();
    await btn('检查更新与修复',item('loom/windows-builder')).waitFor();
    await btn('安装记录').click();
    await dialog.getByText('loom/docker-host').click();
    await dialog.getByText('receipt-1').waitFor();await close();
    await el('.store-tabs [data-kind=suite]').click();
    await item('loom/loom-full').locator('.store-title').click();
    await click('预览安装');await btn('仅预览可安装项',dialog).waitFor();
    await fits();await snapshot('blocked');
    assert.equal(await btn('确认安装',dialog).count(),0);
    await click('仅预览可安装项');await btn('确认部分安装',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{allow_partial:true});
    await click('确认部分安装');await dialog.getByText('receipt-3').waitFor();
    await dialog.getByText('部分安装',{exact:true}).waitFor();await close();
    await btn('软件源管理').click();
    await btn('添加软件源',dialog).waitFor();
    await fits();await snapshot('settings');await click('添加软件源');
    await page.getByLabel('GitHub 仓库地址').fill('https://example.org/other/repo');
    await click('预览添加');await dialog.getByText(/请填写 GitHub/).waitFor();
    const url='https://github.com/other/repo',pin='a'.repeat(40);
    await page.getByLabel('GitHub 仓库地址').fill(url);
    await page.getByLabel(/分支或完整提交号/).fill(pin);
    await click('预览添加');await btn('确认添加',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{url,revision:pin});
    await click('确认添加');await click('返回软件源');
    const added=el('.store-origin').filter({hasText:'其他'});
    await btn('跟踪版本',added).click();
    await page.getByLabel(/分支或完整提交号/).fill('stable');
    await click('预览同步');await btn('确认同步',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{revision:'stable'});
    await click('确认同步');await click('返回软件源');
    for(const label of ['停用','启用','移除']){
      await btn(label,added).click();
      await click('确认'+label);await click('返回软件源');
    }
    await btn('添加软件源',dialog).waitFor();
    assert.equal(await added.count(),0);
    assert.deepEqual(updates.map(i=>i.intent),['install','install','install','store_add','store_sync','store_disable','store_enable','store_remove']);
    await close();
    state.can_manage=false;
    await btn('软件源管理').click();
    await dialog.getByText(/仅可查看已获授权的软件源/).waitFor();
    assert.equal(await btn('添加软件源',dialog).count(),0);
    assert.equal(await btn('移除',dialog).count(),0);
    assert.deepEqual(errors,[]);
  }finally{await browser.close()}
})().catch(e=>{console.error(e.stack,errors);process.exitCode=1});
