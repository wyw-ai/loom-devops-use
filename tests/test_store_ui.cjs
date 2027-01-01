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
const second={id:'other',url:'https://github.com/example/second',name:primary.name,private:true,enabled:true,count:1};
const state={sources:[primary,second],can_manage:true,environments:['spare',environment],nodes:[linux,windows],
  standard_oi:{environment,agent_item:'loom/ra',suite_item:'loom/loom-full',
    included:[{name:'工作区',description:'在本机专用目录使用文件、Shell 和技能。'},
      {name:'Code Mode',description:'用程序组合调用已授权的操作。'},
      {name:'DevOps 执行器',description:'执行管理器分配的构建和部署任务。'},
      {name:'DevOps OIApp',description:'供 Agent 查询、预览、提交和跟踪任务。'}],
    components:[{name:'OI Server',item:'loom/ois',state:'running'},{name:'Remote Agent',item:'loom/ra',state:'unknown'},
      {name:'Chat',item:'loom/chat',state:'review'},{name:'PostgreSQL',item:'loom/postgres',state:'linked'}]},
  recommended_environment:environment,environment_hints:{'spare':'只有管理服务', [environment]:'已有可复用的服务'}};
const rows=catalog.items.map(item=>({...item,key:'loom/'+item.id,source_id:'loom',installed:[]}));
const duplicate={...rows.find(x=>x.id==='ra'),key:'other/ra',source_id:'other',description:'<test> 同名软件',
  source:{repository:'https://github.com/example/agent'}};
const lookup=key=>key===duplicate.key?duplicate:rows.find(x=>x.key===key);
const updates=[],options=[],previews=[],errors=[],operationLog=[];
let selection,offer,op,denyPreview=false,checkingOIS=false;
const addon={package_kind:'app',registry:'internal',application:'notifier'};
const mixed=[
  {id:'db',kind:'app',name:'数据服务',source:{image:'postgres:17'}},
  {id:'api',kind:'app',name:'接口服务',source:{image:'example/api:2'}},
  {id:'notify',kind:'app',name:'通知工具',source:{...addon,repository:'https://github.com/example/notifier'},
    requires:['api','db'],inputs:{agent_id:'目标 Agent'}},
  {id:'combined',kind:'suite',name:'通知套件',members:['api','notify']}
].map(x=>({...x,key:'other/'+x.id,source_id:'other',category:'扩展',platforms:['linux'],version:'1',description:x.name,installed:[]}));
function mixedPlan(changes){
  const value=changes.inputs?.notify?.agent_id;
  const selected=changes.selections?.db;
  const action=value?'install':changes.allow_partial?'skipped':'blocked';
  const steps=[
    {id:'db',name:'数据服务',kind:'app',action:'reuse',selected,candidates:[{ref:'pool1',name:'主库'},{ref:'pool2',name:'备用库'}]},
    {id:'api',name:'接口服务',kind:'app',action:'install',status:'waiting',image:'example/api:2',requires:['db'],
      placement:{strategy:changes.placement?.api?.strategy||'auto',options:['auto','reuse','new'],
        candidates:[{ref:'reuse-api',name:'现有接口'}],state_choices:[
          {unit:'server',key:'db',kind:'data',options:['auto','new','reuse'],candidates:[{ref:'saved',name:'历史数据'}]},
          {unit:'server',key:'id',kind:'identity',options:['auto','new','reuse'],candidates:[{ref:'old',name:'原身份'}]}]},
      assembly:[{action:'reuse',dependency:'data',provider_name:'主库'}]},
    {id:'registry/notify',name:'通知工具',kind:'registry',...addon,action:value?'build':action,status:action,publisher:'example'},
    {id:'notify',name:'通知工具',kind:'oiapp',...addon,action,selected:'oic1',
      requires:['api','db'],node:'desktop',inputs:[{key:'agent_id',label:'目标 Agent',value}]}
  ];
  if(!value&&!changes.allow_partial)return {state:'blocked',steps,hint:'请补充 changes.inputs。'};
  return {state:'ready',approval:'approved',plan_ref:'mixed-plan-ref',steps,partial:!value};
}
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
    const version=lookup(input.item)?.version;
    return reply({items:[{...input,version,ref:'candidate'}]});
  }
  if(action==='interaction.preview'){
    if(input.ref!=='candidate')return fail('misdirected preview');
    previews.push(input);
    if(denyPreview)return reply({state:'blocked',code:'read_only',hint:'请核对 changes.selections。'});
    const changes=input.changes||{};
    const ready={state:'ready',approval:'approved',plan_ref:'store-plan-ref'};
    if(changes.url==='https://github.com/example/locked')
      return reply({state:'blocked',code:'github_app_required',hint:'请先核对来源。'});
    if(selection.intent==='install'){
      if(selection.item==='other/combined'){
        offer={...selection,...mixedPlan(changes),source:second};
        return reply(offer);
      }
      if(selection.item===duplicate.key){
        return reply({...selection,state:'blocked',source:second,steps:[{id:duplicate.id,name:duplicate.name,
          state:'blocked',code:'github_app_scope',hint:'请先核对来源。',repository:duplicate.source.repository}]});
      }
      if(selection.item==='loom/loom-minimal'){
        const targets=[
          {id:'database',name:'数据库',candidates:[{ref:'db1',name:'业务库'},{ref:'db2',name:'测试库'}]},
          {id:'worker',name:'工作节点',candidates:[{ref:'w1',name:'运行主机'},{ref:'w2',name:'开发机'}]},
        ];
        if(selection.environment==='spare'){
          const hint='这个环境没有可用的运行位置，请选择其他环境。';
          return reply({state:'blocked',hint,steps:targets.map(({id,name})=>({id,name,state:'blocked',hint}))});
        }
        const steps=targets.map(t=>{
          const selected=changes.selections?.[t.id],match=t.candidates.find(c=>c.ref===selected);
          return match?{...t,state:'reuse',selected,hint:'复用 '+match.name}:{...t,state:'blocked',hint:'请选择要复用的服务。'};
        });
        steps.push({id:'shared',name:'缓存',state:'reuse',hint:'已确认两个外部服务可用',
          candidates:[{ref:'c1',name:'主缓存'},{ref:'c2',name:'备用缓存'}]});
        steps.push({id:'app',name:'业务应用',state:'install',repository:second.url,slot:'internal-1',application:'business'});
        if(steps.some(s=>s.state==='blocked'))return reply({state:'blocked',steps,hint:'请填写 changes.selections。'});
        if(changes.selections.database==='db2')return reply({state:'no_change',steps:steps.slice(0,3)});
        return reply({...ready,...selection,steps,source:primary});
      }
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
      if(selection.intent==='store_sync')source.local_recipes=[{id:'other-app',commit:'a'.repeat(40),
        repository:'https://github.com/example/other-app',driver:'process'}];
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
      if(selection.item==='other/combined'){
        assert.deepEqual(input,{plan_ref:'mixed-plan-ref',confirm:true});
        checkingOIS=true;
        op.steps=op.steps.map(s=>({...s,status:s.action==='reuse'?'reuse':'succeeded',
          ...(s.kind==='oiapp'?{instance_ref:'inst-example',registered:true}:{}),
          ...(s.kind==='registry'?{distribution_version:'v1.2.3',release_id:'release-r23'}:{})}));
      }
      operationLog.push(op);
      const x=lookup(selection.item);
      x.installed=[{environment,node:selection.node,version:x.version,status:offer.partial?'partial':'succeeded',operation_id:op.operation_id}];
      return reply({operation_id:op.operation_id,status:'queued'});
    }
    state.sources=state.sources.filter(s=>s.id!==offer.source.id);
    if(!offer.source.removed)state.sources.push(offer.source);
    return reply({...success,...selection,source:offer.source,operation_id:'updated'});
  }
  if(action==='interaction.get_operation'){
    const item=operationLog.find(op=>op.operation_id===input.operation_id);
    if(item?.item==='other/combined'&&checkingOIS){
      checkingOIS=false;
      return reply({...item,status:'running',steps:item.steps.map(s=>s.kind==='oiapp'?{...s,status:'running',registered:false}:s)});
    }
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
    const target=page.getByLabel('选择运行环境');
    assert.equal(await target.inputValue(),environment);
    await el('.store-filters').getByText(/已有可复用的服务/).waitFor();
    await el('.store-bootstrap').getByText('运行记录 · OI Server').waitFor();
    await el('.store-bootstrap').getByText('待核对 · Chat').waitFor();
    await el('.store-bootstrap').getByText('已关联 · PostgreSQL').waitFor();
    await el('.store-bootstrap').getByText(/唯一获准的提供方/).waitFor();
    const summary=el('.store-included summary');
    assert.match(await summary.innerText(),/工作区、Code Mode、DevOps 执行器、DevOps OIApp/);
    await summary.click();
    await el('.store-included').getByText(/文件、Shell 和技能/).waitFor();
    await el('.store-included').getByText(/以当前授权和调用结果为准/).waitFor();
    await page.setViewportSize({width:375,height:720});
    await fits();await snapshot('included');
    await page.setViewportSize({width:1440,height:960});
    await summary.click();
    assert.equal(options.length,0);
    assert.equal(previews.length,0);
    await btn('预览安装 RA').click();
    await btn('确认安装',dialog).waitFor();
    assert.deepEqual(options.at(-1),{intent:'install',item:'loom/ra',environment});
    assert.equal(previews.at(-1).changes,undefined);
    await close();
    state.standard_oi.components[1].state='running';
    await target.selectOption('spare');
    await page.reload();
    await el('.store-filters').getByText(/只有管理服务/).waitFor();
    assert.equal(await target.inputValue(),'spare');
    assert.equal(await el('.store-bootstrap').count(),0);
    await target.selectOption(environment);
    await btn('核对 RA 复用').waitFor();
    await btn('预览全家桶').click();
    await dialog.getByText(/资源/).first().waitFor();
    assert.deepEqual(options.at(-1),{intent:'install',item:'loom/loom-full',environment});
    assert.equal(previews.at(-1).changes,undefined);
    assert.equal(updates.length,0);
    await close();
    assert.equal(await item('loom/ra').getByText('待接入').count(),0);
    await btn('查看详情',item('loom/ra')).waitFor();
    assert.equal(await el('[data-service]').count(),catalog.items.filter(i=>i.kind==='app').length);
    assert.equal(await item('other/ra').getAttribute('data-service'),null);
    for(const key of ['loom/ra','other/ra']){
      assert.equal(await item(key).locator('.store-title b').innerText(),duplicate.name);
      assert.ok((await item(key).locator('.store-title small').innerText()).includes(key));
    }
    await fits();await snapshot('store');
    const team=el('.store-source[data-source=other]');
    assert.ok((await team.innerText()).includes(primary.name+' (other)'));
    await team.getByText('私有').waitFor();
    await team.click();
    assert.equal(await el('.store-bootstrap').count(),0);
    assert.equal(await el('[data-item]').count(),1);
    assert.match(await item('other/ra').innerText(),/<test> 同名软件/);
    await item('other/ra').locator('.store-title').click();
    assert.match(await el('#taskScope').innerText(),/other\/ra/);
    await click('预览安装');
    await dialog.getByText(/设置 → GitHub App 绑定/).waitFor();
    await dialog.getByText('仓库 '+duplicate.source.repository).waitFor();
    assert.deepEqual(options.at(-1),{intent:'install',item:'other/ra',environment});
    assert.equal(await btn('确认安装',dialog).count(),0);
    await close();
    await el('.store-source[data-source=loom]').click();
    assert.equal(await item('other/ra').count(),0);
    await item('loom/ra').locator('.store-title').click();
    await click('预览安装');await btn('确认安装',dialog).waitFor();
    assert.deepEqual(options.at(-1),{intent:'install',item:'loom/ra',environment});
    assert.equal(updates.length,0);
    await close();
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
    await item('loom/loom-minimal').locator('.store-title').click();
    await dialog.getByText('已有可复用的服务').waitFor();
    denyPreview=true;
    await click('预览安装');
    await dialog.getByText('当前站点只允许读取').waitFor();
    assert.equal(await btn('确认安装',dialog).count(),0);
    assert.equal(await dialog.getByText(/changes.selections/).count(),0);
    denyPreview=false;
    await click('返回修改');
    await click('预览安装');
    const db=dialog.getByLabel('选择 数据库 的目标'),worker=dialog.getByLabel('选择 工作节点 的目标');
    await db.waitFor();
    assert.equal(await dialog.getByText('请选择要复用的服务。').count(),1);
    assert.equal(await dialog.getByText(/changes.selections/).count(),0);
    assert.equal(await dialog.getByText('待选择',{exact:true}).count(),2);
    assert.ok(await btn('重新预览',dialog).isDisabled());
    await fits();await snapshot('choose');
    await db.selectOption('db1');
    assert.ok(await btn('重新预览',dialog).isDisabled());
    await worker.selectOption('w2');
    await click('重新预览');await btn('确认安装',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{selections:{database:'db1',worker:'w2'}});
    await dialog.getByText('复用 业务库').waitFor();
    await dialog.getByText('复用 开发机').waitFor();
    await dialog.getByText('business / internal-1').waitFor();
    await dialog.getByText('仓库 '+second.url).waitFor();
    await fits();await snapshot('reuse');
    await db.selectOption('db2');
    assert.equal(await btn('确认安装',dialog).count(),0);
    await click('重新预览');await dialog.getByText('无需变更').waitFor();
    assert.equal(await btn('确认安装',dialog).count(),0);
    assert.deepEqual(previews.at(-1).changes,{selections:{database:'db2',worker:'w2'}});
    await click('返回修改');
    await dialog.getByLabel('安装环境').selectOption('spare');
    await dialog.getByText('只有管理服务').waitFor();
    await click('预览安装');await dialog.getByText(/这个环境没有可用的运行位置/).waitFor();
    assert.equal(options.at(-1).environment,'spare');
    assert.equal(previews.at(-1).changes,undefined);
    assert.equal(updates.length,2);
    await close();
    await item('loom/loom-full').locator('.store-title').click();
    await click('预览安装');await btn('仅预览可安装项',dialog).waitFor();
    await fits();await snapshot('blocked');
    assert.equal(await btn('确认安装',dialog).count(),0);
    await click('仅预览可安装项');await btn('确认部分安装',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{allow_partial:true});
    await click('确认部分安装');await dialog.getByText('receipt-3').waitFor();
    await dialog.getByText('部分安装',{exact:true}).waitFor();await close();
    // A dependency outside the explicit suite and a Registry package share a single preview.
    rows.push(...mixed);
    await page.reload();
    await el('.store-tabs [data-kind=app]').click();
    await item('other/notify').getByText(/Registry OIApp/).waitFor();
    await item('other/notify').locator('.store-title').click();
    await dialog.getByText('Registry OIApp',{exact:true}).waitFor();
    await dialog.getByText('接口服务、数据服务',{exact:true}).waitFor();
    await dialog.getByText('目标 Agent',{exact:true}).waitFor();
    await dialog.getByText('internal',{exact:true}).waitFor();await close();
    await el('.store-tabs [data-kind=suite]').click();
    await item('other/combined').locator('.store-title').click();
    await dialog.getByText(/通知工具（Registry OIApp）/).waitFor();
    await click('预览安装');
    const agent=dialog.getByLabel('目标 Agent');
    await agent.waitFor();
    assert.equal(await dialog.getByText(/changes.inputs/).count(),0);
    assert.ok(await btn('重新预览',dialog).isDisabled());
    assert.equal(await btn('确认安装',dialog).count(),0);
    await dialog.getByText('部署 · 等待依赖').waitFor();
    await dialog.getByText('依赖 数据服务').waitFor();
    await dialog.getByText('复用 · data · 主库').waitFor();
    await dialog.getByText('发布者 example').waitFor();
    await dialog.getByText('目标节点 desktop').waitFor();
    await dialog.getByText('依赖 接口服务、数据服务').waitFor();
    await dialog.getByText('OIC 安装、绑定与 OIS 验证').waitFor();
    await fits();await snapshot('mixed');
    await click('仅预览可安装项');await btn('确认部分安装',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{allow_partial:true,selections:{notify:'oic1'}});
    await click('返回修改');await click('预览安装');
    await dialog.getByLabel('选择 数据服务 的目标').selectOption('pool1');
    for(const invalid of ['-starts-with-dash','a b','a'.repeat(97)]){
      await agent.fill(invalid);
      assert.ok(await btn('重新预览',dialog).isDisabled());
    }
    await agent.fill('runner_a-1.0');
    await click('重新预览');await btn('确认安装',dialog).waitFor();
    await dialog.getByText('构建并上架',{exact:true}).waitFor();
    assert.deepEqual(previews.at(-1).changes,{inputs:{notify:{agent_id:'runner_a-1.0'}},selections:{db:'pool1',notify:'oic1'}});
    assert.equal(await agent.inputValue(),'runner_a-1.0');
    await agent.fill('runner2');
    assert.equal(await btn('确认安装',dialog).count(),0);
    await click('重新预览');await btn('确认安装',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes,{inputs:{notify:{agent_id:'runner2'}},selections:{db:'pool1',notify:'oic1'}});
    await dialog.getByLabel('接口服务 的装配方式').selectOption('new');
    assert.equal(await btn('确认安装',dialog).count(),0);
    await click('重新预览');await btn('确认安装',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes.placement,{api:{strategy:'new'}});
    await dialog.getByLabel('接口服务 的数据卷 · server / db').selectOption('reuse:saved');
    await dialog.getByLabel('接口服务 的设备身份 · server / id').selectOption('new');
    assert.equal(await btn('确认安装',dialog).count(),0);
    await click('重新预览');await btn('确认安装',dialog).waitFor();
    assert.deepEqual(previews.at(-1).changes.placement,{api:{strategy:'new',state_mounts:{
      server:{db:{strategy:'reuse',ref:'saved'},id:{strategy:'new'}}}}});
    assert.equal(await dialog.getByLabel('接口服务 的数据卷 · server / db').inputValue(),'reuse:saved');
    assert.equal(updates.length,3);
    await click('确认安装');
    await dialog.getByText('构建并上架 · 已完成').waitFor();
    await dialog.getByText('安装 · 执行中').waitFor();
    assert.equal(await dialog.getByText(/OIS 验证通过/).count(),0);
    await dialog.getByText('已安装并绑定，OIS 验证通过').waitFor();
    await dialog.getByText('实例 inst-example').waitFor();
    await dialog.getByText('Registry internal · OIApp · v1.2.3').waitFor();
    await dialog.getByText('发布编号 release-r23').waitFor();
    await dialog.getByText('目标 Agent · runner2').waitFor();
    assert.equal(await agent.count(),0);
    await fits();await snapshot('mixed-done');await close();
    await btn('安装记录').click();await dialog.getByText('other/combined').click();
    await dialog.getByText('已安装并绑定，OIS 验证通过').waitFor();await close();
    await btn('核对安装',item('other/combined')).click();
    await btn('预览安装',dialog).waitFor();
    assert.equal(await btn('预览升级',dialog).count(),0);
    await close();
    rows.splice(-mixed.length);
    // A standard installation may also mount an operator-supplied delivery.
    const delivery={id:'delivery',name:'本机交付包',url:'',commit:'',revision:'',synced_at:0,
      local_delivery:true,private:true,official:false,enabled:true,count:1};
    state.sources.push(delivery);
    rows.push({id:'sample',key:'delivery/sample',source_id:delivery.id,kind:'app',name:'Sample',version:'r001',
      category:'本机交付',description:'本机软件',platforms:['linux'],source:{manifest:'deployment.yaml'},installed:[]});
    await page.reload();
    await el('.store-tabs [data-kind=app]').click();
    await item('delivery/sample').locator('.store-title').click();
    await dialog.getByText('来源与版本',{exact:true}).click();
    await dialog.getByText('本机交付快照',{exact:true}).waitFor();
    await dialog.getByText('deployment.yaml',{exact:true}).waitFor();
    await close();
    await el('.store-tabs [data-kind=suite]').click();
    await btn('软件源管理').click();
    await btn('添加软件源',dialog).waitFor();
    const local=dialog.locator('.store-origin').filter({hasText:delivery.name});
    for(const label of ['私有','已启用','由标准安装提供，只读','1 项 · 按交付版本固定'])
      await local.getByText(label,{exact:true}).waitFor();
    assert.equal(await local.locator('button,a').count(),0);
    assert.doesNotMatch(await local.innerText(),/默认分支|同步于|GitHub/);
    const upstream=dialog.locator('.store-origin').filter({hasText:second.name+' (other)'});
    for(const label of ['同步','跟踪版本','停用','移除'])await btn(label,upstream).waitFor();
    await fits();await snapshot('settings');await click('添加软件源');
    await dialog.getByText(/订阅不会启动应用/).waitFor();
    await page.getByLabel('GitHub 仓库地址').fill('https://example.org/other/repo');
    await click('预览添加');await dialog.getByText(/请填写 GitHub/).waitFor();
    await page.getByLabel('GitHub 仓库地址').fill('https://github.com/example/locked');
    await click('预览添加');
    await dialog.getByText(/设置 → GitHub App 绑定/).waitFor();
    assert.equal(await btn('确认添加',dialog).count(),0);
    await click('返回修改');
    const url='https://github.com/other/repo',pin='a'.repeat(40);
    await page.getByLabel('GitHub 仓库地址').fill(url);
    await page.getByLabel(/分支或完整提交号/).fill(pin);
    await click('预览添加');await btn('确认添加',dialog).waitFor();
    await dialog.getByText(/不会安装或升级任何应用/).waitFor();
    assert.deepEqual(previews.at(-1).changes,{url,revision:pin});
    await click('确认添加');await click('返回软件源');
    const added=el('.store-origin').filter({hasText:'其他'});
    await btn('跟踪版本',added).click();
    await page.getByLabel(/分支或完整提交号/).fill('stable');
    await click('预览同步');await btn('确认并信任本机配方',dialog).waitFor();
    await dialog.getByText('本机按需构建 · 1 项').waitFor();
    await fits();
    assert.deepEqual(previews.at(-1).changes,{revision:'stable'});
    await click('确认并信任本机配方');await click('返回软件源');
    for(const label of ['停用','启用','移除']){
      await btn(label,added).click();
      await click('确认'+label);await click('返回软件源');
    }
    await btn('添加软件源',dialog).waitFor();
    assert.equal(await added.count(),0);
    assert.deepEqual(updates.map(i=>i.intent),['install','install','install','install','store_add','store_sync','store_disable','store_enable','store_remove']);
    await close();
    state.can_manage=false;
    await btn('软件源管理').click();
    await dialog.getByText(/仅可查看已获授权的软件源/).waitFor();
    assert.equal(await btn('添加软件源',dialog).count(),0);
    assert.equal(await btn('移除',dialog).count(),0);
    await close();
    state.sources=state.sources.filter(s=>s.id!==delivery.id);
    rows.pop();
    state.environments=[];
    await page.reload();
    await item('loom/loom-minimal').locator('.store-title').click();
    await dialog.getByText(/暂无可用环境/).waitFor();
    assert.ok(await dialog.getByLabel('安装环境').isDisabled());
    assert.equal(await btn('预览安装',dialog).count(),0);
    await fits();await close();
    for(const src of state.sources)src.enabled=false;
    await page.reload();
    await el('.store').getByText('暂无已启用的软件源').waitFor();
    await el('.store').getByText('查看软件源').click();
    await dialog.getByText(/仅可查看已获授权的软件源/).waitFor();
    assert.equal(await btn('启用',dialog).count(),0);
    assert.equal(updates.length,9);
    assert.deepEqual(errors,[]);
  }finally{await browser.close()}
})().catch(e=>{console.error(e.stack,errors);process.exitCode=1});
