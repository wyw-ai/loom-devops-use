'use strict';
// The sidebar owns four collections. Only the content area follows a selected item.
const pages={project:'应用',environment:'环境',zone:'根域名管理',edge:'公网节点管理',search:'搜索结果'};
const appSections={info:'详情',release:'发布',locations:'环境'};
const envSections={apps:'应用',nodes:'运行副本',hosts:'主机',resources:'资源与依赖',network:'公网与线路',activity:'操作记录'};
let locationView={},returnView={},networkState=null;
const inEnvironment=()=>page==='environment'&&!!locationView.key;
const environments=()=>[...new Set([...catalog,...pools()].map(i=>i.environment).filter(Boolean))];
const visibleEnv=name=>catalog.find(i=>i.kind==='environment'&&i.environment===name)||{kind:'environment',environment:name};
const viewPath=(p,key='',section='')=>'#'+[p,key,section].filter(Boolean).map(encodeURIComponent).join('/');
const listName=p=>({project:'应用',environment:'环境',edge:'公网节点',zone:'根域名'})[p];
const appTitle=r=>r.display_name||nameOf(r);
const uniqueValues=(items,pick)=>[...new Set(items.map(pick).filter(Boolean))];
function resetInventory(initial){
  locationView={};returnView={};networkState=null;
  for(const id of ['sections','overview','back','managedRoutes','title','listTitle','crumbTitle'])$(id).replaceChildren();
  $('create').onclick=$('back').onclick=null;
  if(!initial&&location.hash)window.history.replaceState(null,'',location.pathname);
}
function restoreView(){
  if(!loginRef)return;
  let parts=[];
  try{parts=location.hash.slice(1).split('/').map(decodeURIComponent)}catch{}
  const [p,key,section]=parts;
  if(!Object.hasOwn(pages,p)||p==='search')return showPage('project');
  return showPage(p,key,section,true);
}
function pageButton(title,handler,icon='plus'){
  $('create').replaceChildren(svg(icon),node('span','',title));
  $('create').hidden=!handler;
  $('create').onclick=handler?safe(handler):null;
}
function heading(name,description,listTitle){
  $('title').textContent=name;
  $('subtitle').textContent=description||'';
  $('listTitle').textContent=listTitle;
}
function setSections(items){
  const el=$('sections');
  el.hidden=false;
  for(const [k,label] of Object.entries(items)){
    const t=button(label,()=>showPage(page,locationView.key,k),'');
    t.dataset.section=k;
    current(t,locationView.section===k);
    el.append(t);
  }
  el.querySelector('[aria-current]')?.scrollIntoView({block:'nearest',inline:'nearest'});
}
function viewCard(title,content,...controls){
  return node('section','surface',node('div','sectionHead',node('h2','grow',title),...controls),content);
}
function appendOverview(...children){
  $('overview').hidden=false;
  $('overview').append(...children);
}
function inventoryTable(headings,rows,emptyText,variant=''){
  const table=node('table','data-table '+variant,node('thead','',node('tr','',...headings.map(h=>node('th','',h)))));
  const body=node('tbody');
  for(const cells of rows){
    const tr=node('tr');
    for(const [i,c] of cells.entries()){
      const cell=node('td','',c??'—');
      cell.dataset.caption=headings[i];
      tr.append(cell);
    }
    const open=tr.querySelector('td:first-child button');
    if(open){
      tr.classList.add('clickable');
      tr.onclick=e=>{if(!e.target.closest('a,button,input,label,summary,select'))open.click()};
    }
    body.append(tr);
  }
  table.append(body);
  return rows.length?node('div','table-scroll',table):node('div','empty',emptyText||'暂无记录');
}
function itemName(title,sub,icon,fn,css=''){
  const b=button(node('span','grow',node('b','',title),sub?node('small','',sub):null),fn,'identity '+css);
  if(icon)b.prepend(icon);
  return b;
}
function stepsBar(...buttons){return node('div','line actions',...buttons)}
function setList(rows,headings,emptyText,variant){
  $('count').textContent=rows.length;
  $('list').replaceChildren(inventoryTable(headings,rows,emptyText,variant));
}
function healthOf(rows){
  if(!rows.length)return badge('未发布');
  if(rows.some(warn))return badge('需关注','warn');
  const total=rows.filter(d=>d.state==='running').length;
  if(total===rows.length)return badge('运行中','ok');
  if(!total)return badge(rows.every(d=>d.state==='stopped')?'已停止':'待核实');
  return badge(total+' / '+rows.length+' 运行中','warn');
}
function runCount(ds){
  let total=0,missing=0;
  for(const d of ds){
    if(Number.isInteger(d.running_replicas))total+=d.running_replicas;
    else missing++;
  }
  return !missing?String(total):total?'至少 '+total:'未报告';
}
function applicationList(){
  const apps=projectRows();
  heading('应用','管理来源、发布版本和各环境的运行情况。','应用列表');
  pageButton('添加应用',()=>addApplication());
  setList(apps.map(r=>{
    const ds=deploymentsOf(r.project),src=sourceFor(r.project),git=githubProject(r.project);
    const available=uniqueValues(ds,d=>d.environment);
    const versions=uniqueValues(ds,d=>d.version);
    const source=git?repoName(git.repository):src?.source||r.source;
    return [itemName(appTitle(r),r.description||source||(r.display_name?r.project:''),mark(r),()=>showPage('project',r.project),'app-name'),
      versions.length?versions.join('、'):'—',
      available.length?stepsBar(...available.map(n=>button(n,()=>showPage('project',r.project,'locations'),'ref'))):'未关联',
      runCount(ds),healthOf(ds),svg('right')];
  }),['应用名称 / 来源','运行版本','已关联环境','运行副本','状态',''],'还没有登记应用。点击「添加应用」从 GitHub 或模板开始。','directory');
}
function environmentList(){
  heading('环境','查看每个环境中的应用、主机、资源和公网线路。','环境列表');
  pageButton('新建环境',canConfigure()&&basePools().length?()=>environmentEditor():null);
  setList(environments().map(name=>{
    const r=visibleEnv(name),pool=poolFor(name),ds=businessDeployments().filter(d=>d.environment===name);
    const domains=new Set(ds.flatMap(d=>d.domains||[]));
    for(const entry of networkState?.routes||[])if(entry.environment===name&&entry.domain)domains.add(entry.domain);
    const lines=networkState?.lines.filter(l=>l.environment===name);
    return [itemName(name,pool?.purpose||r.purpose,svg('machines','directory-art'),()=>showPage('environment',name),'environment-name'),
      uniqueValues(ds,d=>d.project).length,runCount(ds),domains.size,lines?primaryLines(lines).length:'—',
      pool?badge(poolStatus(pool),poolStatus(pool)==='可部署'?'ok':'warn'):r.offline?badge('离线','warn'):ds.length?healthOf(ds):badge('未部署'),svg('right')];
  }),['环境名称 / 用途','应用','运行副本','域名','公网线路','状态',''],'没有可见的环境。','directory');
}
function appDeploymentTable(ds){
  return inventoryTable(['环境 / 部署','当前 Release','运行副本','入口','操作'],ds.map(d=>{
    const domains=[...new Set([...(d.domains||[]),...(networkState?.routes||[]).filter(r=>r.deployment===d.deployment).map(routeAddress)])];
    const name=d.environment===d.name?'':d.name;
    const urls=routesFor(d).map(r=>urlFor(d,r)).filter(Boolean);
    return [itemName(d.environment,name,svg('cluster','directory-art'),()=>openResource(d),'runtime-name'),node('span','version',d.version||'—'),
      stepsBar(pill(d),node('small','',runCount([d])+' 副本')),
      node('div','entry-links',...urls.map(u=>link(u,new URL(u).host)),
        ...domains.filter(host=>!urls.some(u=>new URL(u).host===host)).map(host=>node('small','',host)),
        button(domains.length||urls.length?'域名与路由':'添加入口',()=>openResource(d,'network'),'ref')),
      stepsBar(button('扩缩容',()=>runtimeAction('scale',d),'text'),button('管理运行',()=>openResource(d),'normal'))];
  }),'尚未发布到任何环境。');
}
function deploymentPick(app){
  const ds=deploymentsOf(app.project);
  if(!ds.length)return launchApp(app);
  const body=picker('发布新版','选择要更新的环境，或首次发布到其他环境。');
  for(const d of ds)body.append(itemName(d.environment+' / '+d.name,d.version,mark(d),()=>{$('picker').close();runtimeAction('update',d)},'resource'));
  body.append(button('发布到其他环境',()=>{$('picker').close();launchApp(app)},'text','plus'));
}
function launchApp(app){
  const project=githubProject(app.project);
  if(project)return githubEditor(project);
  return changeOptions('launch',{application:app.project});
}
function runtimeAction(intent,d){
  const project=githubProject(d.project);
  if(intent==='update'&&project)return githubEditor(project,d);
  return changeOptions(intent,{deployment:d.deployment});
}
function appEnvironments(app,ds){
  pageButton('关联环境',()=>launchApp(app));
  $('count').textContent=ds.length;
  $('list').append(appDeploymentTable(ds));
}
async function appOverview(app,ds,v){
  const github=githubProject(app.project),src=sourceFor(app.project);
  if(ds.length)pageButton('发布新版',()=>deploymentPick(app));
  else pageButton('首次发布',()=>launchApp(app));
  const body=node('div','inventory',node('p','hint','正在读取应用…'));
  appendOverview(viewCard('基本信息',body,can('save_project')?button('编辑基本信息',()=>networkEditor('app_edit',app),'text','filter'):null));
  $('count').textContent=ds.length;
  $('list').append(appDeploymentTable(ds));
  const metadata=await call('status',{target:{project:app.project}});
  if(v!==revision)return;
  body.replaceChildren(pairs({
    '应用标识':app.project,'名称':metadata.display_name||app.display_name||app.project,'描述':metadata.description||app.description||'未填写',
    '默认来源':github?.repository||metadata.source||src?.source,'构建方式':github&&buildKind(github.kind),
    '当前推荐':src?.current||github?.commit,'清单':metadata.manifest,'对外端点':metadata.endpoints?.join('、')
  }));
  const buttons=stepsBar(button('查看 Release',()=>showPage('project',app.project,'release'),'normal','box'));
  if(!github&&can('save_project'))buttons.append(button('更换来源',()=>changeOptions('switch_source',{application:app.project})));
  if(!ds.length&&can('remove_project'))buttons.append(button('移除应用',()=>{resource=app;target=targetOf(app);detail=metadata;editor('remove_project')},'text danger'));
  body.append(buttons);
}


function releaseDetails(release){
  const body=picker('Release · '+release.revision,'该制品的来源由构建时固定。');
  body.append(node('div','inventory',pairs({'制品编号':release.release_id,'来源':release.source,'版本':release.revision,
    '源码摘要':release.digest,'清单':release.manifest,'创建时间':formatTime(release.created)}),node('details','raw',node('summary','','查看完整制品信息'),raw(release))));
}
function releases(app,ds,v){
  pageButton('发布新版',()=>deploymentPick(app));
  const box=node('div','',node('p','empty','正在读取版本…'));
  const buttons=[button('仅构建',()=>changeOptions('build',{application:app.project}),'normal','box')];
  appendOverview(viewCard('版本库',box,...buttons),viewCard('各环境发布状态',
    inventoryTable(['环境 / 部署','当前版本','操作'],ds.map(d=>[itemName(d.environment,d.name,mark(d),()=>openResource(d)),d.version,
      stepsBar(button('发布新版',()=>runtimeAction('update',d),'text'),
        button('重启',()=>runtimeAction('restart',d),'text'),button('回滚版本',()=>runtimeAction('rollback',d),'normal'))]),'尚未发布')));
  if(!can('history')){
    box.replaceChildren(node('div','empty','需要历史记录权限才能查看版本库。'));empty('需要历史记录权限。');return;
  }
  async function load(cursor){
    const r=await call('history',{target:{project:app.project},kind:'release',limit:20,...(cursor?{cursor}:{})});
    if(v!==revision)return;
    if(!cursor)box.replaceChildren();
    box.querySelector('.more')?.remove();
    const rows=r.items.map(item=>{
      const used=ds.filter(d=>d.release_id===item.release_id).map(d=>d.environment+' / '+nameOf(d));
      return [itemName(item.revision,item.release_id?.slice(-12),mark(app),()=>releaseDetails(item)),
        item.source,formatTime(item.created),used.join('、')||'未使用',
        button('发布到环境',()=>changeOptions('reuse',{application:app.project},{release:item.release_id}),'text')];
    });
    box.append(inventoryTable(['Release','来源','构建时间','正在使用','操作'],rows,'还没有可用的版本。'));
    if(r.cursor)box.append(button('更多版本',()=>load(r.cursor),'text more'));
  }
  return Promise.all([load(),activity(v)]);
}
function showApp(v,key,section){
  const app=projectRows().find(r=>r.project===key);
  if(!app)return showPage('project');
  const ds=deploymentsOf(key);
  heading(appTitle(app),[app.description,uniqueValues(ds,d=>d.environment).length+' 个环境',ds.length+' 份部署'].filter(Boolean).join(' · '),
    ({info:'运行概况',release:'发布记录',locations:'关联环境'})[section]);
  setSections(appSections);
  if(section==='info')return appOverview(app,ds,v);
  if(section==='release')return releases(app,ds,v);
  return appEnvironments(app,ds);
}
function environmentApps(ds){
  const rows=uniqueValues(ds,d=>d.project).map(key=>{
    const all=ds.filter(d=>d.project===key);
    const app=projectRows().find(a=>a.project===key);
    const label=app?appTitle(app):key;
    const first=all[0];
    const open=()=>app?showPage('project',key):openResource(first);
    return [itemName(label,all.length>1?all.length+' 份部署':null,mark(app||first),open),
      node('div','',...all.map(d=>button(nameOf(d),()=>openResource(d),'ref run'))),
      uniqueValues(all,d=>d.version).join('、')||'—',runCount(all),healthOf(all),
      uniqueValues(all,d=>d.domains?.[0]).join('、')||'—',button('管理运行',()=>{
        if(all.length===1)return openResource(first);
        const body=picker(label,'选择要管理的部署。');
        for(const d of all)body.append(catalogRow(d));
      },'text')];
  });
  setList(rows,['应用','部署名','当前版本','副本','状态','域名','操作'],'这个环境尚未关联应用。','directory');
}
async function showEnv(v,key,section){
  if(!environments().includes(key))return showPage('environment');
  const row=visibleEnv(key),ds=usable(),pool=poolFor(key);
  heading(key,[row.purpose||pool?.purpose,uniqueValues(ds,d=>d.project).length+' 个应用',ds.length+' 份部署'].filter(Boolean).join(' · '),envSections[section]);
  setSections(envSections);
  const settings=canConfigure()&&pool;
  if(section==='apps'){
    pageButton('关联应用',()=>newService());
    return environmentApps(ds);
  }
  if(section==='network'){
    pageButton('关联公网节点',networkState?.intents.includes('line_bind')?()=>networkEditor('line_bind',{environment:key}):null);
    if(networkState)environmentNetwork(key);
    resources=scopedDeployments();
    renderList();
    return;
  }
  if(section==='activity')return can('history')?activity(v):empty('需要历史记录权限。');
  if(['nodes','hosts'].includes(section))return envNodes(ds,v,section==='hosts');
  pageButton('编辑环境',settings?()=>environmentEditor(pool):null,'filter');
  const d=await call('status',{target:targetOf(row)});
  if(v!==revision)return;
  const content=node('div','inventory');
  environmentInfo(d,content);
  $('list').append(content);
  if(d.network)content.append(valueBox('已授权网络',pairs({'域名区域':d.network.zones,'公网节点':d.network.edges,
    '穿透线路':d.network.tunnels,'服务端点':d.network.endpoints,'转发目标':d.network.services})));
}
async function showPage(next,key='',section='',fromBrowser=false){
  if(!fromBrowser)nav(false);
  if(next==='search'&&page!=='search')returnView=locationView;
  if(next==='project'&&key&&!Object.hasOwn(appSections,section))section='info';
  if(next==='environment'&&key&&!Object.hasOwn(envSections,section))section='apps';
  page=next;
  locationView={page,key,section};env=page==='environment'?key:'';
  const v=++revision;
  const isSearch=next==='search';
  const path=viewPath(next,key,section);
  if(!isSearch&&path!==location.hash&&!(next==='project'&&!key&&!location.hash))
    window.history[fromBrowser?'replaceState':'pushState'](null,'',path);
  if(!isSearch)$('search').reset();
  for(const id of ['overview','attention','sections','topology','next','filterLabel','create','back'])$(id).hidden=true;
  for(const id of ['overview','attention','sections','list','count'])$(id).replaceChildren();
  for(const b of $('menu').querySelectorAll('[data-page]'))current(b,b.dataset.page===page);
  $('appCount').textContent=projectRows().length;
  $('envCount').textContent=environments().length;
  $('envName').textContent=key&&!isSearch?pages[page]:'管理台';
  $('crumbTitle').textContent=isSearch?pages.search:key||pages[page];
  $('filter').value='';
  if(key||isSearch){
    $('back').hidden=false;
    $('back').replaceChildren(svg('arrow'),isSearch?'返回列表':'返回'+listName(page)+'列表');
    $('back').onclick=safe(()=>isSearch?returnFromSearch():showPage(next));
  }
  window.scrollTo(0,0);
  if(isSearch){
    heading('搜索结果','搜索范围包含所有获准访问的环境。','匹配项');
    const found=await discover({query:key});
    if(v!==revision)return;
    resources=found.items;renderList();return;
  }
  if(next==='project'&&!key)return applicationList();
  if((choices.network||['zone','edge'].includes(next))&&(!networkState||['zone','edge'].includes(next)||section==='network')){
    $('list').append(node('p','empty','正在读取站点…'));
    try{await readNetwork(v)}
    catch(e){
      if(v!==revision||e===stale)return;
      networkState=null;
      if(next!=='environment'&&next!=='project'){
        heading(pages[next],'','站点网络');empty(errorText[e.message]||e.message);return;
      }
      notice(errorText[e.message]||e.message,true);
    }
    if(v!==revision)return;
    $('list').replaceChildren();
  }
  if(next==='project')return showApp(v,key,section);
  if(next==='environment')return key?showEnv(v,key,section):environmentList();
  return next==='zone'?showZones(key):showEdges(key,v);
}
function returnFromSearch(){return showPage(returnView.page||'project',returnView.key,returnView.section)}
function initInventory(){
  for(const b of $('menu').querySelectorAll('[data-page]'))b.onclick=safe(()=>showPage(b.dataset.page));
  window.addEventListener('popstate',safe(()=>{
    for(const d of document.querySelectorAll('dialog[open]'))d.close();
    return restoreView();
  }));
  $('search').onsubmit=safe(()=>{
    const text=$('search').elements[0].value.trim();
    if(text)return showPage('search',text);
    if(page==='search')return returnFromSearch();
  });
  $('search').elements[0].oninput=safe(e=>{if(!e.target.value&&page==='search')return returnFromSearch()});
  document.addEventListener('keydown',e=>{
    if(!loginRef||document.querySelector('dialog[open]')||e.isComposing)return;
    if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){
      e.preventDefault();nav(false);$('search').elements[0].focus();$('search').elements[0].select();
    }
    if(e.key==='Escape'){nav(false);if(page==='search')safe(returnFromSearch)()}
  });
}
