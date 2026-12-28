'use strict';
// Every request, including the script link, is intercepted. No agents, hosts
// or live credentials are used by this test.
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const html=readFileSync(0,'utf8'),origin='http://127.0.0.1:8585';
const host={host:'host-1',name:'工作机',platform:'Linux',source:'script',status:'ready',online:true,
  maintenance:false,environments:['prod'],capabilities:['docker','build'],instances:[],
  executor:'worker-1',oi_host:'oi-1',last_seen:Date.now(),resources:{cpu:4,memory_mb:8192,disk_free_mb:12288}};
const deployment={deployment:'dep-api',environment:'prod',application:'api',replicas:2};
const original=()=>({kind:'deployment',name:'service',environment:'prod',deployment:'dep-api',project:'api',state:'running',
  health:'healthy',version:'v1',replicas:deployment.replicas,running_replicas:deployment.replicas,base_replicas:2,
  remote_replicas:host.instances.length,running_remote_replicas:host.instances.length});
const data={enabled:true,items:[host],environments:['prod'],devices:[{name:'工作机',host:'oi-2',online:true}],
  jobs:[],deployments:[deployment]};
const errors=[],changes=[],applied=[],polls=[];
const command='example-worker '+('x'.repeat(180));
let target,plan,blocked=false;
async function mock(route){
  const req=route.request();
  if(req.url()===origin+'/'&&req.method()==='GET')
    return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
  const fail=why=>{errors.push(why);return route.fulfill({status:400,json:{error:why}})};
  if(req.url()!==origin+'/v1/call'||req.method()!=='POST')return fail(req.url());
  const {action,input}=req.postDataJSON(),reply=json=>route.fulfill({json});
  if(action==='browser_resume')return reply({authenticated:true,ref:'tab',expires_at:Date.now()+600000});
  if(action==='discover')return reply({items:[...data.environments.map(environment=>({kind:'environment',environment})),
    {kind:'project',project:'api'},original()],choices:{hosts:true}});
  if(action==='status'&&input.target.deployment==='dep-api')return reply(original());
  if(action==='interaction.inspect'&&input.view==='replicas')return reply({...original(),items:[
    {replica:'first',host:'server',unit:'web',status:'running',actions:[]},
    {replica:'second',host:'server',unit:'web',status:'running',actions:[]}],
    remote_instances:host.instances.map(i=>({...i,host:host.host,actions:[]}))});
  if(action==='interaction.inspect'&&input.view==='hosts')
    return reply({...data,items:[{...host,in_use:host.instances.length>0}],devices:input.include_devices?data.devices:[]});
  if(action==='interaction.options'){
    target=input;
    return reply({items:[{...input,ref:'offer-'+changes.length}]});
  }
  if(action==='interaction.preview'){
    if(input.ref!=='offer-'+changes.length)return fail('wrong offer');
    plan={...target,changes:input.changes};
    changes.push(plan);
    return reply(blocked?{state:'blocked',hint:'请先迁移该环境中的现有实例。'}:
      {state:'ready',plan_ref:'change-'+changes.length,impact:plan.changes,hint:'已核对操作范围。'});
  }
  if(action==='interaction.apply'){
    if(input.plan_ref!=='change-'+changes.length||input.confirm!==true||blocked)return fail('invalid apply');
    const {intent,node,environment}=plan;
    const job={intent,operation_id:'op-'+applied.length,status:'succeeded',host:node,environment};
    applied.push(plan);
    if(intent==='host_environment')data.environments.push(environment);
    if(intent==='host_link')host.environments.push(environment);
    if(intent==='host_unlink')host.environments=host.environments.filter(e=>e!==environment);
    if(intent==='host_maintenance'||intent==='host_resume')host.maintenance=intent==='host_maintenance';
    if(intent==='host_scale')job.status='waiting';
    if(intent==='host_join'){
      Object.assign(job,{name:plan.changes.name,status:'waiting',expires_at:Date.now()+100000});
      data.jobs.unshift(job);
      return reply({...job,download_url:origin+'/example',command});
    }
    return reply(job);
  }
  if(action==='interaction.get_operation'){
    const op=data.jobs.find(j=>j.operation_id===input.operation_id);
    polls.push(input);
    if(op){op.status='succeeded';op.host=host.host;return reply(op)}
    if(applied.at(-1)?.intent==='host_scale'){
      deployment.replicas=applied.at(-1).changes.replicas;
      host.instances=deployment.replicas===2?[]:[{...deployment,replica:'remote-123',status:'running'}];
      return reply({...input,status:'succeeded',host:host.host});
    }
  }
  return fail(action);
}

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{
    const page=await browser.newPage({viewport:{width:1366,height:850}});
    page.setDefaultTimeout(4600);
    page.on('pageerror',error=>errors.push(error.message));
    await page.route('**/*',mock);
    const el=selector=>page.locator(selector),dialog=el('#picker'),menu=el('#menu'),list=el('#list'),details=el('#overview');
    const btn=(name,root=page)=>root.getByRole('button',{name,exact:true});
    const click=name=>btn(name,dialog).click(),close=()=>dialog.locator('.close').click();
    const preview=()=>click('预览影响'),confirm=verb=>click('确认'+verb);
    const fits=async()=>{
      assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'page overflow');
      if(await dialog.isVisible())assert.ok(await el('#taskBody').evaluate(e=>e.scrollWidth<=e.clientWidth),'dialog overflow');
    };
    async function snapshot(name){
      if(process.env.LOOM_HOST_SCREENSHOTS){
        await page.waitForTimeout(380);
        await page.screenshot({path:process.env.LOOM_HOST_SCREENSHOTS+'-'+name+'.png'});
      }
    }
    await page.goto(origin);
    await menu.locator('[data-page=host]').click();
    await list.locator('.host-name').waitFor();
    assert.equal(await list.locator('.host-name').count(),1);
    assert.match(await list.innerText(),/4 核 · 8 GB 内存 · 12 GB 磁盘可用/);
    await snapshot('list');
    await el('#create').click();
    await dialog.getByLabel('主机名称').fill('worker-02');
    await dialog.getByLabel('关联环境').selectOption('prod');
    await dialog.getByLabel('构建').check();
    await snapshot('join');
    await preview();
    await btn('确认添加主机',dialog).waitFor();
    assert.deepEqual(changes.at(-1),{intent:'host_join',environment:'prod',changes:{name:'worker-02',source:'script',capabilities:['docker','build']}});
    assert.deepEqual(applied,[]);
    await click('返回修改');
    assert.equal(await dialog.getByLabel('主机名称').inputValue(),'worker-02');
    await preview();await confirm('添加主机');
    await dialog.getByText(command,{exact:true}).waitFor();
    assert.equal(applied.length,1);
    await page.setViewportSize({width:390,height:844});
    await fits();await snapshot('receipt');
    await click('重新检查');
    await dialog.getByText('已完成',{exact:true}).waitFor();
    assert.ok(polls.length>0);
    assert.equal(await dialog.getByText(command).count(),0);
    await click('完成');
    await btn('查看任务').click();
    await dialog.locator('.host-job').first().click();
    await dialog.getByText('已完成',{exact:true}).waitFor();
    assert.equal(await dialog.getByText(command).count(),0);
    await close();await fits();
    await page.setViewportSize({width:1366,height:850});
    await el('#create').click();
    await dialog.getByLabel('接入方式').selectOption('ois');
    await preview();
    await dialog.getByText(/请先选择可导入/).waitFor();
    await dialog.getByLabel('OIS 主机').selectOption('oi-2');
    await preview();await btn('确认添加主机',dialog).waitFor();
    assert.deepEqual(changes.at(-1).changes,{source:'ois',oi_host:'oi-2',capabilities:['docker']});
    await click('返回修改');
    await dialog.getByLabel('接入方式').selectOption('offline');
    await dialog.getByLabel('Docker 运行').uncheck();
    await dialog.getByLabel('Python 运行').check();
    await preview();await confirm('添加主机');
    assert.deepEqual(applied.at(-1).changes,{source:'offline',capabilities:['python']});
    await dialog.getByText('下载安装脚本').waitFor();
    assert.equal(await dialog.getByText(command).count(),0);
    await close();
    await btn('查看任务').waitFor();
    await el('#taskBody').locator('a').waitFor({state:'detached'});
    await menu.locator('[data-page=environment]').click();
    await el('#create').click();
    await dialog.getByLabel('环境名称').fill('qa');
    await preview();await confirm('新建环境');
    await click('关联主机');
    await btn('关联已有主机').click();
    await preview();await confirm('关联环境');await click('完成');
    await details.locator('.host-name').waitFor();
    assert.deepEqual(applied.at(-1),{intent:'host_link',node:'host-1',environment:'qa',changes:{}});
    await details.locator('.host-name').click();
    await details.getByText('worker-1').waitFor();
    await snapshot('detail');
    await page.setViewportSize({width:390,height:844});
    await fits();await snapshot('mobile');
    await btn('扩容到此主机').click();
    await fits();
    assert.equal(await dialog.getByLabel('目标总副本数').inputValue(),'3');
    await preview();await confirm('扩容');await click('重新检查');
    await dialog.getByText('已完成',{exact:true}).waitFor();
    assert.deepEqual(applied.at(-1),{intent:'host_scale',environment:'prod',node:'host-1',deployment:'dep-api',changes:{replicas:3}});
    await click('完成');
    await list.getByText('api',{exact:true}).waitFor();
    blocked=true;
    const n=applied.length;
    await btn('解除关联',details).first().click();await preview();
    await dialog.getByText(/请先迁移/).waitFor();
    assert.equal(applied.length,n);
    assert.equal(await btn('确认解除关联',dialog).count(),0);
    await close();blocked=false;
    await btn('进入维护').click();await preview();await confirm('进入维护');await click('完成');
    await details.getByText('维护中',{exact:true}).waitFor();
    assert.equal(await btn('调整副本数').count(),0);
    await btn('缩容').click();
    assert.equal(await dialog.getByLabel('目标总副本数').getAttribute('max'),'2');
    await close();
    await btn('结束维护').click();await preview();await confirm('结束维护');await click('完成');
    await btn('调整副本数').waitFor();
    await list.getByText('api',{exact:true}).click();
    await list.getByText('3 副本 · 远程 1 / 1 就绪').waitFor();
    await btn('管理运行',list).click();
    await el('#details').getByText(/远程副本缩至零/).waitFor();
    assert.ok(await el('#change').isDisabled());
    await el('#nodesTab').click();
    await el('#details').getByText('remote-123').waitFor();
    await el('#details').getByText('远程执行器 · 只读').waitFor();
    await el('#drawer .close').click();
    await page.goBack();
    await btn('调整副本数').click();
    const count=dialog.getByLabel('目标总副本数');
    assert.equal(await count.getAttribute('min'),'2');
    const checks=changes.length;
    await count.fill('3');await preview();
    await count.fill('1');await preview();
    assert.equal(changes.length,checks);
    await click('移除本机的全部副本');
    await preview();await confirm('缩容');await click('重新检查');await click('完成');
    await btn('扩容到此主机').waitFor();
    assert.equal(applied.at(-1).changes.replicas,2);
    assert.deepEqual(errors,[]);
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
