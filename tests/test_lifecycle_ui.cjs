'use strict';
// No live registries, machines or applications. Every network request is checked here.
const {chromium}=require(process.env.LOOM_PLAYWRIGHT_MODULE||'playwright');
const assert=require('node:assert/strict');
const html=require('node:fs').readFileSync(0,'utf8');
const root='http://127.0.0.1:8008/';
const commit='d'.repeat(40),created=1765506500000,sha256='b'.repeat(64);
const names=['desktop','service','filesystem','workspace'];
const projects=names.slice(0,2).map(project=>({kind:'project',project,build_only:project==='desktop'}));
const registry='internal',publisher='official';
const products=[
  ['desktop','download','site','file','application-setup-v1.exe'],
  ['service','deployment','docker','image','server'],
  ['filesystem','registry','registry','oiapp','filesystem-v1.zip'],
  ['workspace','registry','registry','bundle','workspace-v1.zip']
].map(([application,target,backend,kind,name])=>{
  const info={application,revision:application+'-v1',release_id:'id-'+application,commit};
  const output={...info,target,backend,kind,name,platform:'linux',arch:'amd64',size:kind==='image'?null:128,
    artifact_id:'out-'+application,verified:true,published:false,build_id:'build-'+application,sha256,used_by:[]};
  const row={...info,created,delivery:[target],state:'ready',artifacts:[output],used_by:[],dependencies:[]};
  if(target==='registry'){
    Object.assign(row,{registry,publisher,package_kind:kind==='bundle'?'bundle':'app',repository:'https://github.com/example/oi',recommended:true});
    Object.assign(output,{published:true,registry,trigger_sha256:sha256,run_id:6892,builder:'github'});
  }else if(target==='download')output.download_url='/artifacts/'+info.release_id+'/'+name;
  else output.used_by=row.used_by=['staging/server','prod/server (回滚)'];
  return row;
});
const [desktop,service,fs,bundle]=products,installer=desktop.artifacts[0];
service.runtime_dependencies=[{name:'data',ref:'shared-pg',environment:'staging',deployment:'staging/server'}];
fs.used_by=fs.artifacts[0].used_by=['workspace@workspace-v1'];
bundle.dependencies.push({application:fs.application,revision:fs.revision,platform:'linux',arch:'amd64',sha256});
const storage={artifacts:4,bytes:384,unknown_size:1,backends:[
  {backend:'site',count:1,bytes:128,unknown_size:0},{backend:'docker',count:1,bytes:0,unknown_size:1},
  {backend:'registry',count:2,bytes:256,unknown_size:0}]};
async function run(page){
  const errors=[],writes=[],searches=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.setDefaultTimeout(5500);
  await page.route('**/*',route=>{
    const r=route.request(),reply=json=>route.fulfill({json});
    if(r.url()===root)return route.fulfill({body:html,contentType:'text/html; charset=utf-8'});
    if(r.url()!==root+'v1/call'){errors.push(r.url());return route.abort()}
    const {action,input}=r.postDataJSON();
    if(action==='browser_resume')return reply({authenticated:true,ref:'test',expires_at:Date.now()+360000});
    if(action==='discover')return reply({items:projects,choices:{intents:['start','stop','restart','scale'],distribution:{applications:names.slice(2)}}});
    if(action==='interaction.history'&&input.view==='distribution')return reply({items:[]});
    if(action==='interaction.inspect'){
      if(input.view==='builds')return reply({nodes:[],targets:[],can_build:true,
        builds:[{...bundle,operation_id:'build-workspace',target:'registry',status:'succeeded'}]});
      if(input.view==='deliveries')return reply({items:[{...installer,intent:'withdraw',operation_id:'download-stop',
        created,status:'succeeded'}],total:1});
      if(input.view==='distribution')return reply({registries:[{registry}],items:[],can_publish:true});
      if(!['artifacts','releases'].includes(input.view))errors.push(input);
      const rows=products.filter(p=>(!input.application||p.application===input.application)&&
        (!input.target||p.delivery.includes(input.target))&&(!input.release_id||p.release_id===input.release_id));
      const all=input.view==='artifacts'?rows.flatMap(p=>p.artifacts):rows;
      const filtered=all.filter(p=>!input.query||JSON.stringify(p).includes(input.query));
      if(input.query)searches.push(input.query);
      const split=input.view==='artifacts'&&filtered.length>2;
      return reply({items:split?(input.cursor?filtered.slice(2):filtered.slice(0,2)):filtered,total:filtered.length,
        can_share:true,cursor:split&&!input.cursor?'p2':undefined,storage});
    }
    if(action==='options'){
      assert.deepEqual(input,{application:service.application,release_id:service.release_id,intent:'reuse',limit:30});
      const option={application:service.application,release_id:service.release_id,revision:service.revision,
        intent:'reuse',environment:'preview',ref:'reuse-exact',title:'复用当前制品'};
      return reply({items:[{...option,release_id:'id-different',ref:'reuse-other'},option]});
    }
    if(action==='interaction.options'){
      assert.deepEqual(input,{intent:'distribute',target:'download',application:desktop.application,release_id:desktop.release_id,limit:50});
      return reply({items:[{...installer,intent:'distribute',ref:'publish-setup'}]});
    }
    if(action==='interaction.preview'){
      assert.deepEqual(input,{ref:'publish-setup'});
      return reply({...installer,state:'ready',approval:'approved',intent:'distribute',plan_ref:'publish-file'});
    }
    if(action==='interaction.apply'){
      assert.deepEqual(input,{plan_ref:'publish-file',confirm:true});
      writes.push(input);
      Object.assign(installer,{published:true,public_url:'/downloads/token/id-desktop/application-setup-v1.exe'});
      return reply({operation_id:'file-1'});
    }
    if(action==='interaction.get_operation'){
      assert.deepEqual(input,{operation_id:'file-1'});
      return reply({operation_id:'file-1',application:desktop.application,status:'succeeded'});
    }
    errors.push(action);return route.abort();
  });
  const $=id=>page.locator('#'+id);
  const click=label=>page.getByRole('button',{name:label,exact:true}).click();
  const close=async()=>{await page.keyboard.press('Escape');await $('picker').waitFor({state:'hidden'})};
  const fits=async()=>assert.deepEqual(await page.evaluate(()=>[document.documentElement,
    ...document.querySelectorAll('.table-scroll,dialog[open] .scroll,.artifact-tools,.build-body')].filter(e=>e.scrollWidth>e.clientWidth)
    .map(e=>[e.className,e.scrollWidth,e.clientWidth])),[]);
  await page.goto(root);
  await $('menu').locator('[data-page=builds]').click();
  await click('日志与制品');
  assert.equal(await $('taskBody').getByText('发布到下载中心').count(),0);
  await click('查看版本与制品');
  await $('taskBody').getByText('固定依赖 · 1').waitFor();
  await $('taskBody').getByText(fs.revision,{exact:true}).waitFor();
  assert.equal(await $('taskBody').locator('a').getAttribute('href'),bundle.repository+'/commit/'+commit);
  await close();
  await $('menu').locator('[data-page=artifacts]').click();
  await $('list').getByText(installer.name).waitFor();
  assert.equal(await $('count').textContent(),'4');
  await fits();
  await click('下一页');
  await $('list').getByText('filesystem-v1.zip').click();
  await $('taskBody').getByText(fs.used_by[0],{exact:true}).waitFor();
  await click('查看所属版本');
  await $('taskBody').getByText('当前推荐',{exact:true}).waitFor();
  await close();
  await click('上一页');
  await $('overview').locator('input').fill('application-setup');
  await $('list').getByText(installer.name).waitFor();
  await $('list').getByText('server',{exact:true}).waitFor({state:'hidden'});
  assert.deepEqual(searches,['application-setup']);
  await click('清除筛选');
  await page.getByLabel('按应用筛选').selectOption(service.application);
  await click('查看制品');
  await $('taskBody').getByText(/prod\/server/).waitFor();
  await click('查看所属版本');
  await $('taskBody').getByText('当前运行依赖').waitFor();
  await $('taskBody').getByText('shared-pg').waitFor();
  await $('taskBody').getByText('发布到环境').waitFor();
  assert.equal(await $('taskBody').getByText('发布到下载中心').count(),0);
  await click('发布到环境');
  await $('fields').getByText('复用当前制品').waitFor();
  assert.deepEqual(await $('fields').locator('[name=candidate]').evaluateAll(rows=>rows.map(r=>r.value)),['reuse-exact']);
  await page.keyboard.press('Escape');
  await $('editor').waitFor({state:'hidden'});
  await page.setViewportSize({width:360,height:780});
  await click('版本');
  await $('list').getByText(bundle.revision,{exact:true}).click();
  await $('taskBody').getByText('固定依赖 · 1').waitFor();await fits();
  await $('taskBody').getByText(bundle.artifacts[0].name).click();
  await $('taskBody').getByText('build-workspace',{exact:true}).waitFor();await fits();
  await close();
  await click('存储管理');await $('list').getByText('Docker',{exact:true}).waitFor();
  assert.match(await $('subtitle').textContent(),/384 B/);await fits();
  await click('分发管理');await click('公开下载');
  await $('list').getByText(installer.name).waitFor();await fits();
  assert.equal(await $('list').locator('tbody tr').count(),1);
  await click('查看制品');
  assert.equal(await $('taskBody').getByText('发布到下载中心').count(),0);
  await close();
  installer.withdrawn=true;installer.can_share=false;
  await $('reload').click();await $('list').getByText('已撤销').waitFor();
  await click('查看制品');await $('taskBody').getByText(/公开链接已撤销/).waitFor();
  assert.equal(await $('taskBody').getByText('发布到下载中心').count(),0);
  await close();
  installer.verified=false;installer.withdrawn=false;installer.can_share=true;
  await $('reload').click();await $('list').getByText('待核验').waitFor();
  await click('查看制品');await $('taskBody').getByText(/历史构建证据不完整/).waitFor();
  assert.equal(await $('taskBody').getByText('发布到下载中心').count(),0);
  await close();
  installer.verified=true;
  await $('reload').click();await $('list').getByText('未公开').waitFor();
  await click('查看制品');await click('发布到下载中心');
  await $('taskBody').getByText('任何获得公开链接',{exact:false}).waitFor();await fits();
  assert.equal(writes.length,0);
  await click('确认公开');await $('taskBody').getByText('前往下载中心').waitFor();await close();
  await $('list').getByText('已公开',{exact:true}).waitFor();
  await click('分发记录');await click('公开下载');await click('查看回执');
  await $('taskBody').getByText('download-stop',{exact:true}).waitFor();
  await close();
  assert.equal(writes.length,1);
  assert.deepEqual(errors,[]);
}
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try{await run(await browser.newPage({viewport:{width:1360,height:920}}))}
  finally{await browser.close()}
})().catch(e=>{console.error(e.stack);process.exitCode=1});
