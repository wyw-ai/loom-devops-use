'use strict';
// Offline console fixture. No site credentials, network access or running builder.
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(0,'utf8');
const root='http://127.0.0.1:8086/';
const application='desktop',platform='windows/amd64',commit='d'.repeat(40),revision='v3.1.0',release_id='rel-desktop';
const app={kind:'project',project:application,build_only:true};
const node={id:'win-1',host:'station',platform,recipes:['desktop-win'],tools:['rust','node'],enabled:true,busy:0,capacity:1};
const nodes=[node,{...node,id:'win-2',host:'compiling',busy:1},{...node,id:'win-3',host:'paused',enabled:false}];
const payload=Buffer.from('test artifact');
const sha256=require('node:crypto').createHash('sha256').update(payload).digest('hex');
const name='Desktop-Setup-Windows-x64-v3.1.0.exe',url='/artifacts/'+release_id+'/'+name;
const file={name,sha256,can_share:true,size:payload.length,published:false,url};
const win={application,target:'win',platform,commit,revision,recipe:'desktop-win',requires:node.tools,
  outputs:[name],distribution:'download',nodes:['win-1','win-2']};
const linux={...win,target:'linux',platform:'linux/amd64',nodes:[],outputs:['desktop.AppImage'],recipe:'desktop-linux'};
const target={application,platform,commit,revision,release_id,created:Date.now()};
const build={...target,actor:'builder-a',operation_id:'build-1',node:node.id,target:'win',status:'succeeded',logs:'\x1b[32msigned <setup> & verified\x1b[0m',artifacts:[file]};
const other={...target,application:'tools',platform:'linux/amd64',name:'tools.zip',published:true,sha256,size:payload.length,
  public_url:'/downloads/other/tools.zip'};
async function run(page){
  let mode='stale',submitted=false,unfinished=false,current;
  const errors=[],previews=[],writes=[],checks=[],privateReads=[],publicReads=[];
  page.setDefaultTimeout(6800);
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const r=route.request(),reply=json=>route.fulfill({json});
    if(r.url()===root)return route.fulfill({body:html,contentType:'text/html; charset=utf-8'});
    if(r.url()===root+url.slice(1)){
      privateReads.push([r.method(),r.headers()['x-loom-console'],r.headers().origin]);
      return route.fulfill({body:payload,contentType:'application/octet-stream'});
    }
    if(r.url()===root+other.public_url.slice(1)){
      publicReads.push(r.url());
      if(r.method()!=='GET'||r.headers()['x-loom-console'])errors.push('public download request');
      if(mode==='missing')return route.fulfill({status:204});
      return route.fulfill({body:payload,contentType:'application/octet-stream',headers:{'X-Artifact-SHA256':sha256,
        'Content-Disposition':'attachment; filename="'+other.name+'"'}});
    }
    if(r.url()!==root+'v1/call'){errors.push('unexpected URL');return route.abort()}
    const {action,input}=r.postDataJSON();
    if(action==='browser_resume')return reply({authenticated:true,ref:'demo',expires_at:Date.now()+360000});
    if(action==='discover')return reply({items:[app,{kind:'project',project:'backend'}],choices:{distribution:{applications:['backend']}}});
    if(action==='status')return reply({project:input.target.project});
    if(action==='github_app.status')return reply({configured:true,can_manage:false});
    if(action==='interaction.inspect'){
      if(input.view==='downloads')return mode==='empty'?reply({downloads:[]}):input.cursor?
        reply({downloads:[other]}):reply({downloads:[{...target,...file}],cursor:'d2'});
      if(input.view!=='builds')errors.push(input.view);
      if(input.application==='backend')return reply({nodes,targets:[],can_build:true,builds:[{...build,application:'backend',
        target:undefined,artifacts:[],digests:{web:'sha256:abc'}}]});
      const active={...build,status:'running',logs:'compiling',artifacts:[]};
      const record=unfinished?active:{...build,artifacts:[{...file,can_share:mode!=='readonly'}]};
      if(submitted)unfinished=false;
      const old={...build,status:'failed',operation_id:'build-0',code:'build_node_unavailable',artifacts:[]};
      return reply({nodes,targets:[win,linux],can_share:true,can_build:mode!=='readonly',
        builds:input.cursor?[old]:submitted?[record]:[],cursor:submitted&&!input.cursor?'b2':undefined});
    }
    if(action==='interaction.options'){
      if(input.application!==application)errors.push(input.application);
      if(input.target!=='download'||!['build','distribute','withdraw'].includes(input.intent))errors.push('intent/target');
      if(input.intent!=='build' && input.release_id!==release_id)errors.push('missing release');
      current=input.intent;
      return reply({items:[{intent:current,ref:current,...(current==='build'?win:{...target,...file})}]});
    }
    if(action==='interaction.preview'){
      previews.push(input);
      return reply({intent:current,state:'ready',approval:'approved',plan_ref:'plan-'+current,
        ...(current==='build'?{...win,node:mode==='stale'?'wrong':'win-1'}:{...target,...file})});
    }
    if(action==='interaction.apply'){
      writes.push(input);
      if(current==='build'){submitted=unfinished=true;return route.abort()}
      file.published=current==='distribute';
      file.withdrawn=current==='withdraw';
      file.public_url=file.published?'/downloads/share-1/'+release_id+'/'+name:undefined;
      return reply({operation_id:current,status:'succeeded'});
    }
    if(action==='interaction.get_operation'){
      checks.push(input);
      return current==='build'?reply({application,operation_id:'build-1',status:'running'}):
        reply({application,operation_id:current,status:'succeeded',name});
    }
    errors.push(action);return route.abort();
  });
  const $=id=>page.locator('#'+id);
  const label=name=>page.getByRole('button',{name,exact:true});
  const click=name=>label(name).click();
  const close=async()=>{await page.keyboard.press('Escape');await $('picker').waitFor({state:'hidden'})};
  const fits=async()=>assert.deepEqual(await page.evaluate(()=>[document.documentElement,
    ...document.querySelectorAll('.table-scroll,dialog[open] .scroll,.build-form,.download-filters')].filter(e=>e.scrollWidth>e.clientWidth)
    .map(e=>[e.className,e.scrollWidth,e.clientWidth])),[]);
  const download=async(el,filename=name)=>{
    const [d]=await Promise.all([page.waitForEvent('download'),el.click()]);
    assert.equal(d.suggestedFilename(),filename);
    assert.deepEqual(require('node:fs').readFileSync(await d.path()),payload);
  };
  await page.goto(root);
  await $('list').getByText(application,{exact:true}).click();
  await $('list').getByText(/还没有构建记录/).waitFor();
  assert.equal(new URL(page.url()).hash,'#project/desktop/build');
  assert.doesNotMatch(await $('sections').innerText(),/发布|环境/);
  await click('详情');
  await $('list').getByText(/查看构建/).waitFor();
  assert.doesNotMatch(await $('overview').innerText(),/首次发布/);
  await click('查看构建');
  await page.getByLabel('构建目标').selectOption('linux');
  assert.ok(await label('预览构建').isDisabled());
  await page.getByLabel('构建目标').selectOption('win');
  assert.ok(await $('overview').locator('option[value=win-2]').evaluate(option=>option.disabled));
  assert.equal(await $('overview').locator('option[value=win-3]').count(),0);
  await fits();
  await click('预览构建');
  await $('taskBody').getByText(/已变化/).waitFor();
  assert.equal(await label('确认构建').count(),0);
  await close();
  mode='live';
  await page.getByRole('combobox',{name:'构建节点'}).selectOption('win-1');
  await click('预览构建');
  await $('taskBody').getByText(commit,{exact:true}).waitFor();
  assert.deepEqual(previews,[{ref:'build'},{ref:'build',changes:{node:'win-1'}}]);
  assert.equal(writes.length,0);
  await click('确认构建');
  await click('查询原计划');
  await $('taskBody').getByText('compiling',{exact:true}).waitFor();
  await $('taskBody').getByText('signed <setup> & verified',{exact:true}).waitFor();
  await $('taskBody').getByText('builder-a',{exact:true}).waitFor();
  assert.equal(await $('list').getByText('station',{exact:true}).getAttribute('title'),node.id);
  assert.deepEqual(checks,[{plan_ref:'plan-build'}]);
  assert.deepEqual(writes,[{plan_ref:'plan-build',confirm:true}]);
  await download(label('下载'));
  assert.deepEqual(privateReads,[['POST','demo',root.slice(0,-1)]]);
  await page.setViewportSize({width:360,height:780});
  await fits();
  await click('发布到下载中心');
  await $('taskBody').getByText(/无需登录/).waitFor();
  await $('taskBody').getByText(sha256,{exact:true}).waitFor();
  await fits();
  await click('确认公开');
  await click('前往下载中心');
  await $('list').getByText(name).waitFor();
  assert.equal(await $('list').locator('tbody tr').count(),2);
  await fits();
  const row=$('list').locator('tbody tr').filter({hasText:name});
  const publicURL=new URL(file.public_url,root).href;
  assert.equal(await row.locator('a.build-download').getAttribute('href'),publicURL);
  await download(row.locator('a.build-download'));
  // Without an authenticated file URL, a public GET is still available.
  const fallback=$('list').locator('tbody tr').filter({hasText:other.name});
  mode='missing';
  await fallback.locator('a.build-download').click();
  await fallback.getByText(/下载失败/).waitFor();
  mode='live';
  await download(fallback.locator('a.build-download'),other.name);
  assert.deepEqual(publicReads,Array(2).fill(new URL(other.public_url,root).href));
  await page.getByLabel('按应用筛选').selectOption(application);
  await page.getByLabel('按平台筛选').selectOption('linux/amd64');
  await $('list').getByText(/没有匹配/).waitFor();
  await click('清除筛选');
  await page.getByLabel('搜索制品').fill('setup');
  await $('list').getByText(name).click();
  await $('taskBody').getByText(sha256,{exact:true}).waitFor();
  await fits();
  assert.equal(await $('taskBody').getByLabel('复制公开链接').locator('..').getAttribute('title'),publicURL);
  await download($('taskBody').getByRole('link',{name:'下载'}));
  await close();
  await page.goBack();
  await click('日志与制品');
  await download($('taskBody').getByRole('link',{name:'下载'}));
  assert.deepEqual(privateReads,Array(4).fill(['POST','demo',root.slice(0,-1)]));
  await click('撤销发布');
  await click('确认撤销');
  await $('taskBody').getByText(/已失效/).waitFor();
  assert.equal(writes.length,3);
  await close();
  await click('下一页');
  await $('list').getByText('失败',{exact:true}).waitFor();
  await click('查看日志');
  await $('taskBody').getByText(/构建节点暂不可用/).waitFor();await close();
  mode='readonly';
  await $('reload').click();
  await click('日志与制品');
  await $('taskBody').getByText('已撤销',{exact:true}).waitFor();
  assert.equal(await label('发布到下载中心').count(),0);
  await close();
  assert.ok(await label('预览构建').isDisabled());
  await click('切换导航');
  await click('设置');
  assert.equal(await label('构建与制品').count(),0);
  await close();
  await click('切换导航');
  await click('构建中心');
  await $('list').getByText('station',{exact:true}).waitFor();
  nodes.push({id:'executor-local',host:'runtime-local',kind:'executor',target:'deployment',environment:'prod',
    platform:'linux/amd64',enabled:true,capacity:1,busy:0,recipes:['native'],tools:['python']});
  await click('构建节点');
  await $('list').getByText('本机执行器 · prod',{exact:true}).waitFor();
  await $('list').getByText('本机应用构建与部署',{exact:true}).waitFor();
  assert.equal(await $('list').getByText('空闲',{exact:true}).count(),2);
  await $('list').getByText('繁忙',{exact:true}).waitFor();
  await $('list').getByText('已停用',{exact:true}).waitFor();
  await fits();await click('构建配方');
  await $('list').getByText('desktop-win',{exact:true}).waitFor();
  await fits();await click('构建记录');
  await click('切换导航');
  await $('menu').locator('[data-page=project]').click();
  await $('list').getByText('backend',{exact:true}).click();
  await click('构建');
  await label('仅构建 Release').waitFor();
  await label('查看分发').waitFor();
  await click('查看日志');
  await $('taskBody').getByText('sha256:abc',{exact:true}).waitFor();await close();
  mode='empty';
  await click('切换导航');
  await click('下载中心');
  await $('list').getByText(/还没有已公开/).waitFor();
  assert.deepEqual(errors,[]);
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{await run(await browser.newPage({viewport:{width:1360,height:910}}))}
  finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
