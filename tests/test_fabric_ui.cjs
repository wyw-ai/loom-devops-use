// Invoked by test_fabric_ui.py. Real site, no interception and no persistent browser state.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const lab=JSON.parse(fs.readFileSync(0,'utf8'));
async function traffic(){
  const request=()=>new Promise((accept,reject)=>{
    const req=require('node:http').get({hostname:'127.0.0.1',port:lab.business,path:'/health',
      headers:{Host:'app.loom.test:'+lab.business,Connection:'close'},timeout:2500},res=>{
      let body='';res.on('data',c=>body+=c);
      res.on('end',()=>{try{accept(JSON.parse(body))}catch{reject(new Error('not ready'))}});
    });
    req.on('timeout',()=>req.destroy());req.on('error',reject);
  });
  const seen=new Set();
  for(let i=0;i<40;i++){
    const response=await request().catch(()=>null);
    if(response?.version==='v1')seen.add(response.pid);
    if(seen.size===2)return;
    await delay(400);
  }
  assert.equal(seen.size,2,'did not reach both restored replicas');
}
const delay=ms=>new Promise(r=>setTimeout(r,ms));
async function run(page){
  const errors=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(7000);
  const el=id=>page.locator('#'+id);
  const nav=key=>el('menu').locator('[data-page='+key+']').click();
  const tab=key=>el('sections').locator('[data-section='+key+']').click();
  const field=name=>el('fields').locator('[name='+name+']');
  const transport=key=>el('fields').locator('[name=transport][value='+key+']');
  const close=id=>el(id).locator('.close').click();
  const review=async()=>{
    await el('preview').click();
    await page.locator('#confirm:enabled').waitFor();
    await el('confirm').click();
    await el('editor').waitFor({state:'hidden'});
  };
  const published=async()=>{
    await review();
    await el('record').getByText(/^(已完成|执行失败|失败)$/).first().waitFor({timeout:28000});
    assert.ok(await el('record').getByText('已完成',{exact:true}).isVisible());
    await close('drawer');
    await el('reload').click();
  };
  const noOverflow=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  try{
    await page.goto(lab.origin);
    await el('credential').fill(lab.operator);
    await el('credential').press('Enter');
    await nav('edge');
    await el('create').click();
    await field('edge').fill('east');
    await field('address').fill('127.0.0.1');
    assert.ok(await field('control_port').isHidden());
    assert.ok(await transport('wireguard').isHidden());
    await field('environment').selectOption('test');
    assert.ok(await transport('wireguard').isChecked());
    assert.ok(await transport('direct').isDisabled());
    assert.match(await el('fields').innerText(),/UDP 端口/);
    await page.setViewportSize({width:390,height:844});
    await noOverflow();
    assert.ok(await el('editor').locator('.scroll').evaluate(e=>e.scrollWidth<=e.clientWidth));
    // The loopback fixture has FRP installed, with no network-admin privileges.
    await transport('frp_tcp').check();
    assert.match(await el('fields').innerText(),/TCP 端口/);
    await field('control_port').fill(String(lab.control));
    await field('environment').selectOption('');
    await el('preview').click();
    await page.locator('#confirm:enabled').waitFor();
    assert.doesNotMatch(await el('planView').innerText(),/FRP · TCP|WireGuard|隧道端口/);
    await el('revise').click();
    await field('environment').selectOption('test');
    assert.ok(await transport('frp_tcp').isChecked());
    await page.setViewportSize({width:1360,height:900});
    await review();
    await el('taskBody').locator('.command').waitFor();
    assert.ok((await el('taskBody').locator('.line-setup').innerText()).includes('TCP '+lab.control));
    const [file]=await Promise.all([page.waitForEvent('download'),el('taskBody').getByText('下载安装脚本').click()]);
    assert.equal(file.suggestedFilename(),'devops-edge-install.py');
    const payload=fs.readFileSync(await file.path(),'utf8');
    assert.ok(payload.includes(lab.origin+'/edge/runtime.py'));
    await file.delete();
    await close('picker');
    await el('taskBody').locator('.command').waitFor({state:'detached'});
    fs.writeFileSync('ready','');
    for(let i=0;i<150&&!fs.existsSync('connected');i++)await delay(300);
    assert.ok(fs.existsSync('connected'));
    await el('reload').click();
    await el('overview').getByText('已就绪').first().waitFor();
    await el('overview').getByText('FRP · TCP',{exact:true}).waitFor();
    await nav('zone');
    await el('create').click();
    await field('zone').fill('loom.test');
    await field('edges').check();
    await field('wildcard').check();
    await review();
    await el('overview').getByText('*.loom.test',{exact:true}).waitFor();
    await el('create').click();
    await field('name').fill('app');
    await field('edges').check();
    await review();
    await el('overview').getByText('app.loom.test',{exact:true}).waitFor();
    await nav('project');
    await el('create').click();
    await el('taskBody').getByText('站点已授权来源').click();
    await field('candidate').first().check();
    await review();
    await el('title').getByText('firefly',{exact:true}).waitFor();
    await el('overview').getByText('编辑基本信息').click();
    await field('display_name').fill('Firefly');
    await field('description').fill('测试应用');
    await review();
    await el('title').getByText('Firefly',{exact:true}).waitFor();
    await el('overview').getByText('测试应用').waitFor();
    assert.doesNotMatch(await el('sidebar').innerText(),/firefly/);
    await noOverflow();
    await el('create').click();
    await field('candidate').first().check();
    await field('revision').selectOption('v1');
    await published();
    await tab('locations');
    await el('list').getByText('添加入口').click();
    await el('managedRoutes').getByText('添加入口').click();
    await field('_mode').selectOption('ip');
    assert.ok(await field('_host').isHidden());
    assert.equal(await field('edge').inputValue(),'east');
    await field('policy').selectOption('weighted');
    await el('fields').locator('.edge-choices input').first().fill('5');
    await el('preview').click();
    await page.locator('#confirm:enabled').waitFor();
    assert.match(await el('planView').innerText(),/worker-1 × 5/);
    await el('revise').click();
    await field('policy').selectOption('round_robin');
    await field('_mode').selectOption('domain');
    await field('_host').fill('app');
    assert.equal(await field('_zone').inputValue(),'loom.test');
    assert.equal(await field('port').inputValue(),String(lab.business));
    await review();
    await el('managedRoutes').getByText(/app\.loom\.test/).first().waitFor();
    for(let i=0;i<12;i++){
      if(await el('managedRoutes').getByText('已就绪',{exact:true}).count()>=2)break;
      await delay(700);
      await el('networkRefresh').click();
      await el('managedRoutes').getByText(/app\.loom\.test/).first().waitFor();
    }
    await el('managedRoutes').getByText('已就绪',{exact:true}).nth(1).waitFor();
    await el('nodesTab').click();
    await el('details').locator('.members tbody tr').first().waitFor();
    await close('drawer');
    await tab('release');
    await el('overview').getByText('发布到环境').first().waitFor();
    await el('overview').getByText('发布新版',{exact:true}).click();
    await field('revision').selectOption('v2');
    await published();
    await el('overview').getByText('v2',{exact:true}).first().waitFor();
    await tab('locations');
    for(const count of [3,2]){
      await el('list').getByText('扩缩容').click();
      await field('replicas').fill(String(count));
      await published();
      await el('list').getByText(count+' 副本').waitFor();
    }
    await tab('release');
    await el('overview').getByText('回滚版本').click();
    await field('candidate').first().check();
    await published();
    await tab('locations');
    await el('list').getByText('v1',{exact:true}).waitFor();
    await el('list').getByText('域名与路由').click();
    await traffic();
    await el('managedRoutes').getByText('日志与连接').click();
    const log=el('taskBody').locator('.info').filter({hasText:'路由日志'});
    for(let i=0;i<12;i++){
      await el('taskBody').getByText('当前连接').waitFor();
      if(await log.locator('tbody tr').count()>=2)break;
      await delay(600);
      await el('taskBody').getByText('刷新').click();
    }
    await log.locator('tbody tr').nth(1).waitFor();
    assert.match(await log.innerText(),/200|成功/);
    await close('picker');
    await close('drawer');
    await el('back').click();
    await el('list').locator('.app-name').waitFor();
    await nav('environment');
    await el('list').locator('.environment-name').click();
    await tab('network');
    await el('overview').getByText('FRP · TCP',{exact:true}).waitFor();
    await el('list').getByText('FRP · TCP',{exact:true}).waitFor();
    await el('list').getByText('已就绪',{exact:true}).waitFor();
    await el('overview').getByText('调整线路').click();
    await transport('frp_tcp').waitFor();
    assert.ok(await transport('frp_tcp').isChecked());
    assert.equal(await field('control_port').inputValue(),String(lab.control));
    await transport('frp_websocket').check();
    await el('fields').getByText(/已有连接可能中断/).waitFor();
    await el('preview').click();
    await page.locator('#confirm:enabled').waitFor();
    assert.match(await el('planView').innerText(),/FRP · TCP → FRP · WebSocket/);
    assert.match(await el('planView').innerText(),/app\.loom\.test/);
    await el('confirm').click();
    await el('editor').waitFor({state:'hidden'});
    await el('overview').getByText('FRP · WebSocket',{exact:true}).waitFor();
    await traffic();
    await el('reload').click();
    await el('overview').getByText('FRP · WebSocket',{exact:true}).waitFor();
    await tab('nodes');
    await el('list').locator('.members tbody tr').nth(1).waitFor();
    await el('list').getByText('摘流').first().click();
    await review();
    await el('list').getByText('已摘流').waitFor();
    await el('list').getByText('恢复',{exact:true}).click();
    await review();
    await el('list').getByText('摘流',{exact:true}).nth(1).waitFor();
    await page.setViewportSize({width:390,height:844});
    await noOverflow();
    await page.setViewportSize({width:1360,height:900});
    await traffic();
    await nav('project');
    await el('list').locator('.app-name').click();
    await el('list').getByText('域名与路由').click();
    await el('managedRoutes').getByText('解绑',{exact:true}).click();
    await review();
    await el('managedRoutes').getByText('当前未配置访问入口。').waitFor();
    await close('drawer');
    await nav('zone');
    await el('list').getByText('loom.test',{exact:true}).click();
    for(const host of ['app.loom.test','*.loom.test','loom.test']){
      const record=el('overview').locator('tr').filter({has:page.getByText(host,{exact:true})});
      await record.getByText('移除',{exact:true}).click();
      await review();
      await record.waitFor({state:'detached'});
    }
    await el('overview').getByText('移除根域名').click();
    await review();
    await el('list').getByText('没有登记根域名。').waitFor();
    await nav('edge');
    await el('list').getByText('east',{exact:true}).click();
    await el('overview').getByText('解除关联').click();
    await review();
    await el('overview').getByText('尚未关联回源线路。').waitFor();
    await el('overview').getByText('更多操作').click();
    await el('overview').getByText('重置节点身份',{exact:true}).click();
    await el('purpose').filter({hasText:'影响'}).waitFor();
    await el('preview').click();
    await el('planView').getByText(/现有流量将中断/).waitFor();
    await el('confirm').click();
    await el('taskBody').locator('.command').waitFor();
    await close('picker');
    await el('overview').getByText('更多操作').click();
    await el('overview').getByText('删除公网节点',{exact:true}).click();
    await review();
    await el('list').getByText('尚未接入公网节点。').waitFor();
    assert.deepEqual(errors,[]);
  }catch(e){
    // Never copy the install command, credentials, downloaded script or other page contents.
    console.error('At',new URL(page.url()).hash,'errors',errors);
    for(const id of ['title','message','changeTitle','purpose','record']){
      const t=await el(id).textContent().catch(()=>null);
      if(t)console.error(id,t.substring(0,180));
    }
    throw e;
  }
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE||undefined});
  try{await run(await browser.newPage({viewport:{width:1360,height:900}}))}
  finally{await browser.close()}
})().catch(e=>{console.error(e.message.split('Call log:')[0],e.stack.split('\n').filter(s=>s.includes('test_fabric_ui.cjs:')));process.exitCode=1});
