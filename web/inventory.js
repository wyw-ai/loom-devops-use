'use strict';
// Only the content area follows a selected item.
const pages={store:'应用商店',project:'应用',environment:'环境',host:'主机',distribution:'分发仓库',downloads:'下载中心',zone:'根域名管理',edge:'网关管理',search:'搜索结果'};
const appSections={info:'详情',build:'构建',release:'发布',locations:'环境'};
const envSections={apps:'应用',nodes:'运行副本',hosts:'主机',resources:'资源与依赖',network:'公网与线路',activity:'操作记录'};
let locationView={},returnView={},networkState=null;
const inEnvironment=()=>page==='environment'&&!!locationView.key;
const environments=()=>[...new Set([...catalog,...pools()].map(i=>i.environment).filter(Boolean))];
const visibleEnv=name=>catalog.find(i=>i.kind==='environment'&&i.environment===name)||{kind:'environment',environment:name};
const viewPath=(p,key='',section='')=>'#'+[p,key,section].filter(Boolean).map(encodeURIComponent).join('/');
const listName=p=>({project:'应用',environment:'环境',host:'主机',edge:'网关',zone:'根域名'})[p];
const appTitle=r=>r.display_name||nameOf(r);
const uniqueValues=(items,pick)=>[...new Set(items.map(pick).filter(Boolean))];
function resetInventory(initial){
  appCenter.reset();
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
  if(rows.some(d=>d.consistency?.state==='drift'))return badge('实测有差异','warn');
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
// A deployment may have several unrelated units. Count replicas only when
// the manager has reported a replica count for this deployment.
const unitCount=d=>d.unit_count??d.consistency?.unit_count??d.services?.length;
const reviewRequired=(c,needsSource=true)=>!!c&&(c.state!=='verified'||
  !!c.blockers?.some(code=>needsSource||!code.startsWith('source_')));
const deploymentLocked=(d,needsSource=true)=>d.remote_replicas>0||reviewRequired(d.consistency,needsSource);
const reviewLabels={verified:'实测一致',drift:'实测有差异',partial:'部分已核对',unknown:'待核对'};
const sourceBindingLabels={bound:'已绑定',matched:'有匹配来源',ambiguous:'多个候选',unbound:'未绑定',
  conflict:'来源冲突',unverified:'待核验'};
const reviewIssues={
  observation_missing:'尚未采集运行信息',observation_stale:'运行信息已过期',release_changed:'登记版本已变化',
  unit_drift:'运行单元与登记不一致',unit_unknown:'部分单元无法核对',unit_unavailable:'存在未就绪单元',
  rollback_unverified:'回退包未核实',source_unbound:'未绑定更新来源',source_manual:'仅有手工快照',
  source_conflict:'来源冲突',provider_unavailable:'无法读取运行端',unsupported_provider:'暂不支持此运行方式',
  not_installed:'未安装',not_ready:'未就绪',ambiguous_instance:'无法确定目标实例',identity_changed:'实例身份已变',
  image_changed:'镜像已变',network_changed:'网络配置已变',mounts_changed:'挂载已变',
  configuration_changed:'配置已变',configuration_unverified:'服务配置未核实',package_changed:'安装包已变',revision_changed:'修订已变',
  missing_receipt:'缺少安装回执',source_changed:'来源已变',topology_changed:'部署结构已变'
};
function reviewBadge(c){
  const label=reviewLabels[c.state]||reviewLabels.unknown;
  return badge(label,c.state==='verified'?'ok':'warn');
}
function reviewPanel(c){
  const root=node('section','deployment-review');
  const at=c.observed_at;
  const header=stepsBar(node('b','','接管核对'),reviewBadge(c),
    at?node('small','','采集于 '+formatTime(at<1e12?at*1000:at)):null);
  root.append(header);
  const binding=c.source_binding;
  if(binding)root.append(node('p','','更新来源 · '+(sourceBindingLabels[binding.state]||'待核验'),
    binding.source?node('code','',binding.source):null));
  if(reviewRequired(c)){
    const reasons=[...new Set((c.blockers||[]).map(k=>reviewIssues[k]||'其他条件待核实'))];
    root.append(node('p','review-blocked','暂缓升级'+(reasons.length?' · '+reasons.join('、'):'')));
    const next=new Set([c.hint,binding?.state!=='bound'&&binding?.hint].filter(Boolean));
    if(!next.size)next.add('请让管理员在部署宿主上核对现场与回退包，并在应用详情确认更新来源。');
    for(const hint of next)root.append(node('p','',hint));
  }
  if(!c.units?.length)return root;
  const units=node('details','review-units',node('summary','','对比 '+c.units.length+' 个单元的登记与实测结果'));
  units.open=c.state==='drift';
  const states={match:'一致',drift:'有差异',absent:'未找到',unknown:'待核对'};
  const healthy=u=>u.state==='match'&&u.ready===true&&u.rollback_verified===true;
  for(const u of [...c.units].sort((a,b)=>Number(healthy(a))-Number(healthy(b)))){
    const reason=u.reason&&u.reason!=='verified'&&reviewIssues[u.reason];
    const values=node('div','review-digests');
    for(const [key,label] of [['expected','登记'],['digest','实测']]){
      const el=node('code','',shortVersion(u[key])||'—');
      if(u[key])el.title=u[key];
      values.append(node('span','',label,el));
    }
    const state=reason||states[u.state]||states.unknown;
    units.append(node('div','review-unit',
      stepsBar(node('b','',u.name),badge(state,u.state==='match'&&!reason?'ok':'warn')),
      values,node('small','',[u.ready===true?'已就绪':u.ready===false?'未就绪':'就绪状态未知',
        u.rollback_verified?'回退包已核验':'回退包未核验'].join(' · '))));
  }
  root.append(units);
  return root;
}
function applicationList(){
  const apps=projectRows();
  const packages=distribution.standalone(apps);
  const hasRuntime=apps.some(r=>!r.build_only);
  heading('应用','管理来源、构建、版本、运行和分发情况。','应用列表');
  pageButton('添加应用',()=>addApplication());
  const rows=apps.map(r=>{
    const ds=deploymentsOf(r.project),src=sourceFor(r.project),git=githubProject(r.project);
    const available=uniqueValues(ds,d=>d.environment);
    const versions=uniqueValues(ds,d=>d.version);
    const source=r.update_source?.label||src?.update_source?.label||(git?repoName(git.repository):src?.source||r.source);
    const identity=itemName(appTitle(r),r.description||source||(r.display_name?r.project:''),mark(r),()=>showPage('project',r.project),'app-name');
    if(r.build_only){
      const delivery=badge(distribution.applications().includes(r.project)?'构建与分发':'仅构建');
      return hasRuntime?[identity,'—','—','—',delivery,svg('right')]:[identity,delivery,svg('right')];
    }
    return [identity,
      versions.length?versions.join('、'):'—',
      available.length?stepsBar(...available.map(n=>button(n,()=>showPage('project',r.project,'locations'),'ref'))):'未关联',
      runCount(ds),healthOf(ds),svg('right')];
  });
  for(const key of packages){
    const identity=itemName(key,'分发仓库',mark({project:key}),()=>showPage('project',key,'distribution'),'app-name');
    rows.push(hasRuntime?[identity,'—','—','—',badge('仅分发'),svg('right')]:[identity,badge('仅分发'),svg('right')]);
  }
  setList(rows,hasRuntime||!rows.length?['应用名称 / 来源','登记版本','已关联环境','运行副本','状态','']:['应用名称 / 来源','交付方式',''],
    '还没有登记应用。点击「添加应用」从 GitHub 或模板开始。','directory');
}
async function environmentList(v){
  heading('环境','查看每个环境中的应用、主机、资源和公网线路。','环境列表');
  pageButton('新建环境',choices.hosts?hostCenter.createEnvironment:
    canConfigure()&&basePools().length?()=>environmentEditor():null);
  const hosts=choices.hosts?await hostCenter.counts():null;
  if(v!==revision)return;
  setList(environments().map(name=>{
    const r=visibleEnv(name),pool=poolFor(name),ds=businessDeployments().filter(d=>d.environment===name);
    const domains=new Set(ds.flatMap(d=>d.domains||[]));
    for(const entry of networkState?.routes||[])if(entry.environment===name&&entry.domain)domains.add(entry.domain);
    const lines=networkState?.lines.filter(l=>l.environment===name);
    return [itemName(name,pool?.purpose||r.purpose,svg('machines','directory-art'),()=>showPage('environment',name),'environment-name'),
      ...(hosts?[button(String(hosts.get(name)||0),()=>showPage('environment',name,'hosts'),'ref')]:[]),
      uniqueValues(ds,d=>d.project).length,runCount(ds),domains.size,lines?primaryLines(lines).length:'—',
      pool?badge(poolStatus(pool),poolStatus(pool)==='可部署'?'ok':'warn'):r.offline?badge('离线','warn'):ds.length?healthOf(ds):badge('未部署'),svg('right')];
  }),['环境名称 / 用途',...(hosts?['主机']:[]),'应用','运行副本','域名','公网线路','状态',''],'没有可见的环境。','directory');
}
function appDeploymentTable(ds){
  const showUnits=ds.some(d=>d.consistency||unitCount(d)>1);
  return inventoryTable(['环境 / 部署','登记 Release',...(showUnits?['单元数']:[]),'运行副本','入口','操作'],ds.map(d=>{
    const domains=[...new Set([...(d.domains||[]),...(networkState?.routes||[]).filter(r=>r.deployment===d.deployment).map(routeAddress)])];
    const name=d.environment===d.name?'':d.name;
    const urls=routesFor(d).map(r=>urlFor(d,r)).filter(Boolean);
    const replicas=Number.isInteger(d.running_replicas)?
      (unitCount(d)>1?'每单元 ':'')+d.running_replicas+' 副本':'未报告';
    const remote=d.remote_replicas?' · 远程 '+d.running_remote_replicas+' / '+d.remote_replicas+' 就绪':'';
    return [itemName(d.environment,name,svg('cluster','directory-art'),()=>openResource(d),'runtime-name'),runningVersion(d),
      ...(showUnits?[unitCount(d)??'—']:[]),
      node('div','',pill(d),node('small','',replicas+remote)),
      node('div','entry-links',...urls.map(u=>link(u,new URL(u).host)),
        ...domains.filter(host=>!urls.some(u=>new URL(u).host===host)).map(host=>node('small','',host)),
        button(domains.length||urls.length?'域名与路由':'添加入口',()=>openResource(d,'network'),'ref')),
      stepsBar(d.max_replicas&&!deploymentLocked(d,false)?button('扩缩容',()=>runtimeAction('scale',d),'text'):null,button('管理运行',()=>openResource(d),'normal'))];
  }),'尚未发布到任何环境。');
}
function deploymentPick(app){
  const ds=deploymentsOf(app.project);
  if(!ds.length)return launchApp(app);
  const body=picker('发布新版','选择要更新的环境，或首次发布到其他环境。');
  for(const d of ds)body.append(itemName(d.environment+' / '+d.name,
    deploymentLocked(d)?'暂缓升级 · 查看升级条件':d.version,mark(d),()=>{$('picker').close();runtimeAction('update',d)},'resource'));
  body.append(button('发布到其他环境',()=>{$('picker').close();launchApp(app)},'text','plus'));
}
function releaseButton(app,ds){
  if(ds.length===1&&deploymentLocked(ds[0]))
    return pageButton('查看升级条件',()=>openResource(ds[0]),'shield');
  pageButton('发布新版',()=>deploymentPick(app));
}
function launchApp(app){
  const project=githubProject(app.project);
  if(project)return githubEditor(project);
  return changeOptions('launch',{application:app.project});
}
function runtimeAction(intent,d){
  if(intent==='update'&&deploymentLocked(d))return openResource(d);
  const project=githubProject(d.project);
  if(intent==='update'&&project)return githubEditor(project,d);
  return changeOptions(intent,{deployment:d.deployment});
}
function appEnvironments(app,ds){
  pageButton('关联环境',()=>launchApp(app));
  $('count').textContent=ds.length;
  $('list').append(appDeploymentTable(ds));
}
// A source describes the next build. An origin belongs to one exact Release.
// Never infer the latter from today's default source or a short version label.
const sourceTypes={github_release:'GitHub Release',git:'Git 仓库',github:'GitHub 仓库',
  workspace:'工作区',registry:'应用仓库',image:'容器镜像',manual:'手动登记',unbound:'未绑定更新源'};
const updateLabels={available:'有可发布版本',current:'与推荐版本一致',blocked:'升级条件未满足',unbound:'未绑定更新源',
  manual:'需手动更新',unavailable:'无法确认上游版本',diverged:'版本存在分歧'};
const shortVersion=v=>/^[0-9a-f]{40}-[0-9a-f]{24}$/i.test(v)?v.slice(0,10)+' · '+v.slice(41,49):
  /^(?:sha256:)?[0-9a-f]{32,}$/i.test(v)?v.replace(/^sha256:/,'').slice(0,12):v;
function repositoryLink(repo,commit,full=false){
  if(!repo)return null;
  try{
    const u=new URL(repo);
    if(u.protocol!=='https:'||u.username||u.password||u.search||u.hash)return null;
    const github=u.hostname==='github.com';
    const base=u.href.replace(/\/$/,'').replace(/\.git$/,'');
    const exact=github&&/^[a-f0-9]{7,64}$/i.test(commit||'');
    return link(exact?base+'/commit/'+commit:base,full?base:github?repoName(base):u.host+u.pathname);
  }catch{return null}
}
function originView(o,compact=false){
  if(!o)return node('small','provenance-unknown','未记录版本出处');
  const repo=repositoryLink(o.repository,o.commit);
  const name=o.label===o.repository?sourceTypes[o.kind]:o.label||sourceTypes[o.kind]||o.kind;
  const head=node('div','origin-identity',repo||name||'未记录版本出处');
  const version=o.commit||o.sha256||o.tree;
  const datum=[o.build_provider&&buildProvider(o.build_provider),o.ref,version&&shortVersion(version)].filter(Boolean).join(' · ');
  if(compact)return node('div','origin-compact',head,datum?node('small','',datum):null,
    o.verified===false?node('small','provenance-unknown','尚未核验'):null);
  const body=node('div','origin-record',stepsBar(head,o.verified===true?badge('出处已核验','ok'):badge('尚未核验','warn')));
  const run=o.run_id&&String(o.run_id);
  const url=repo&&new URL(repo.href);
  const build=run&&url?.hostname==='github.com'&&/^\d+$/.test(run)?
    link(o.repository.replace(/\/$/,'')+'/actions/runs/'+run,'#'+run):run;
  body.append(pairs({'来源':repo&&name,'引用':o.ref,'提交':o.commit,'源码树':o.tree,
    '读取授权':o.authorization==='github_app'?'GitHub App':undefined,
    '构建方式':o.build_provider&&buildProvider(o.build_provider),'工作流':o.workflow,'制品':o.artifact,
    '平台':o.platform,'SHA-256':o.sha256,'位置':o.location,'构建记录':build}));
  if(o.dependencies&&Object.keys(o.dependencies).length)
    body.append(node('details','extra',node('summary','','构建依赖'),pairs(o.dependencies)));
  return body;
}
function runningVersion(d){
  const title=d.version||'—';
  const version=node('span','version',title);
  if(can('history')&&d.release_id){
    const open=button(title,async()=>{
      const v=revision;
      open.disabled=true;
      try{
        const record=await call('history',{target:{project:d.project},kind:'release',ref:d.release_id});
        if(v!==revision||!open.isConnected)return;
        if(record.release_id!==d.release_id)throw Error('无法核对该版本的构建记录，请刷新后重试。');
        releaseDetails(record);
      }finally{open.disabled=false}
    },'ref');
    open.title='查看 Release 出处';
    version.replaceChildren(open);
  }
  return node('div','release-version',version,originView(d.origin,true),
    d.consistency?button(reviewBadge(d.consistency),()=>openResource(d),'review-link'):null);
}
function updateAdvice(source){
  if(source?.hint)return source.hint;
  if(source?.mode==='unbound'||source?.kind==='unbound')
    return '请让站点管理员登记并授权更新源。有管理权限时，可通过「更换来源」选择。';
  if(source?.mode==='manual')return '这里只能看到已登记的版本。绑定持续更新来源后，才能检查上游。';
  return '检查时才会查询上游。核对版本后，再决定是否发布。';
}
// A source change applies to the whole application. Never preselect a source
// when deployments disagree or some lack evidence, even for the same name.
function bindingSuggestion(ds){
  const key=ds[0]?.consistency?.source_binding?.source;
  if(!key||!ds.every(({consistency:c})=>c?.state==='verified'&&
    c.source_binding?.state==='matched'&&c.source_binding.source===key&&
    c.blockers?.every(code=>code==='source_unbound')))return;
  return choices.sources?.find(s=>s.source===key&&s.project===ds[0].project&&!s.registered);
}
function sourceCard(ds,source,canSwitch){
  const panel=node('div','update-source');
  const lead=node('div','source-lead');
  const service=source.delivery==='github_use';
  const appBound=source.authorization==='github_app';
  const type=service?'无人值守 · GitHub App':appBound?'GitHub App':
    source.delivery==='ci_receipt'?'CI 签收':sourceTypes[source.kind]||source.kind;
  const repo=repositoryLink(source.repository,null,true);
  const name=source.label===source.repository||source.label===source.location?type:source.label||type;
  lead.append(svg(source.kind==='image'?'box':'branch','ico directory-art'),
    node('div','grow',stepsBar(node('b','',name),name!==type&&type?badge(type):null,source.mode==='auto'&&can('check_updates')?badge('可检查上游','ok'):null),
      stepsBar(repo,source.ref?node('code','',source.ref):null,
        source.build_provider?badge(buildProvider(source.build_provider)):null,
        source.workflow?node('span','',source.workflow):null,
        source.artifact?node('span','',source.artifact):null,source.location?node('span','',source.location):null)));
  if(source.revision)lead.append(node('div','source-revision',node('small','','站点已登记'),node('b','',shortVersion(source.revision))));
  const note=node('div','source-instructions',node('p','source-guidance',updateAdvice(source)));
  panel.append(lead,note);
  const suggestion=canSwitch&&bindingSuggestion(ds);
  if(suggestion){
    const source=suggestion.update_source;
    const name=source?.repository||source?.label||suggestion.source;
    panel.append(node('div','binding-suggestion',node('div','grow',node('b','','匹配来源 · '+name),
      node('small','','仅更改此应用的后续构建来源，已部署的版本保持不变。')),
      button('预览绑定',()=>changeOptions('switch_source',{application:suggestion.project},{source:suggestion.source}),'normal','branch')));
  }
  if(service||appBound||source.kind==='github'&&(!ds.length||!can('check_updates')))panel.append(githubAccessGuide());
  if(!ds.length||!can('check_updates'))return panel;
  if(!service&&!appBound&&source.kind==='github')panel.append(githubAccount());
  const chosen=node('select');
  chosen.setAttribute('aria-label','选择检查更新的部署');
  const names=ds.map(d=>[d.deployment,[d.environment,d.name].filter(Boolean).join(' / ')]);
  options(chosen,ds.length>1?optionList(names,'选择环境和部署'):names,ds.length>1?'':ds[0].deployment);
  const view=node('div','update-result');
  view.setAttribute('aria-live','polite');
  const check=button('检查更新',async()=>{
    const dep=ds.find(d=>d.deployment===chosen.value);
    if(!dep)return;
    chosen.disabled=check.disabled=true;
    check.setAttribute('aria-busy','true');
    view.replaceChildren(node('p','hint','正在查询更新源，可能需要十几秒…'));
    try{
      const data=await call('check_updates',{deployment:dep.deployment});
      if(!panel.isConnected)return;
      const recorded=lead.querySelector('.source-revision b');
      if(recorded&&data.update_source?.revision&&['available','current'].includes(data.update_state))
        recorded.textContent=shortVersion(data.update_source.revision);
      view.replaceChildren(updateComparison(data,dep));
    }catch(e){
      if(e!==stale&&panel.isConnected)view.replaceChildren(node('p','danger',errorText[e.message]||'检查失败，请核对更新源与访问权限后重试。'));
    }finally{
      chosen.disabled=check.disabled=false;check.removeAttribute('aria-busy');
    }
  },'normal','refresh');
  chosen.onchange=()=>{check.disabled=!chosen.value;view.replaceChildren()};
  check.disabled=!chosen.value;
  note.append(node('div','update-controls',ds.length>1?chosen:node('span','',names[0][1]),check));
  panel.append(view);
  return panel;
}
function updateComparison(data,d){
  const state=data.update_state||'unavailable';
  const pending=data.code==='github_build_pending';
  const review=data.consistency||d.consistency;
  const blocked=d.remote_replicas>0||reviewRequired(review);
  const title=pending?'后台构建中':blocked&&state==='available'?'有候选版本':blocked&&state==='current'?
    '登记版本与推荐版本一致':updateLabels[state]||updateLabels.unavailable;
  const summary=node('div','comparison');
  const header=stepsBar(badge(title,state==='current'&&!blocked?'ok':state==='available'?'':'warn'));
  summary.append(header);
  const version=(label,revision,origin)=>node('div','compared-version',node('small','',label),
    node('b','',shortVersion(revision)||'未确认'),originView(origin,true));
  const label=['available','current'].includes(state)?'上游推荐':state==='diverged'?'其他来源候选':'站点已登记';
  summary.append(node('div','comparison-values',version(review?'登记 Release':'当前 Release',data.current,data.origin),svg('right'),
    version(label,data.candidate,data.candidate_origin)));
  if(review)summary.append(reviewPanel(review));
  const repo=data.repository_check;
  if(repo){
    const text=repo.state==='readable'?
      'GitHub App 可读 · 已登记 '+repo.recorded_commit.slice(0,8)+' · 默认分支 '+repo.head.slice(0,8)+
      (repo.different?'。提交不同，尚未核实可发布的制品。':'。提交一致，仍需核验运行制品。'):
      repo.state==='unmatched'?'未匹配到仓库授权，请在设置中检查 GitHub App 绑定。':'暂时无法核对仓库和历史提交。';
    summary.append(node('p','source-guidance',text));
  }
  const current=data.current_release_id;
  const outdated=current&&d.release_id&&current!==d.release_id;
  if(outdated)summary.append(node('p','danger','部署已变化。请刷新页面后再发布。'));
  const serviceError=data.code?.startsWith('github_service_')&&errorText[data.code];
  if(pending)summary.append(node('p','source-guidance',errorText[data.code]));
  else if(serviceError)summary.append(node('p','source-guidance',serviceError+' 已登记版本仅供参考。'));
  else if(data.hint&&data.hint!==review?.hint&&!['available','current'].includes(state))summary.append(node('p','source-guidance',data.hint));
  else if(['unbound','manual'].includes(state))summary.append(node('p','source-guidance',updateAdvice(data.update_source||{mode:state})));
  const transition=(a,b)=>a&&a!==b?[a,b].join(' → '):b;
  const digest=v=>v?.replace(/^sha256:/,'').slice(0,12);
  const info=pairs({'来源':transition(data.current_source,data.source),
    '清单路径':transition(data.current_manifest,data.candidate_manifest),
    '源码摘要':transition(digest(data.current_digest),digest(data.candidate_digest))});
  if(info.childElementCount){
    const details=node('details','extra',node('summary','','对比构建信息'),info);
    details.open=data.current_source!==data.source||data.current===data.candidate&&data.current_digest!==data.candidate_digest;
    summary.append(details);
  }
  if(state==='available'&&data.candidate&&!outdated&&!blocked&&can('preflight')&&can('publish')){
    const env=[d.environment,d.name].filter(Boolean).join(' / ');
    header.append(button('预览发布'+(env?'到 '+env:''),()=>changeOptions('update',{deployment:d.deployment},
      {revision:data.candidate,current,source:data.source}),'primary','branch'));
  }
  return summary;
}
async function appOverview(app,ds,v){
  const github=githubProject(app.project),src=sourceFor(app.project);
  const body=node('div','inventory',node('p','hint','正在读取应用…'));
  appendOverview(viewCard('基本信息',body,can('save_project')?button('编辑基本信息',()=>networkEditor('app_edit',app),'text','filter'):null));
  if(app.build_only)$('listTitle').textContent='更新来源';
  else{
    if(ds.length)releaseButton(app,ds);
    else pageButton('首次发布',()=>launchApp(app));
    $('count').textContent=ds.length;
    $('list').append(appDeploymentTable(ds));
  }
  const metadata=await call('status',{target:{project:app.project}});
  if(v!==revision)return;
  const source=metadata.update_source||app.update_source||src?.update_source||
    (github?{...github,kind:'github',ref:branchName(github.branch),revision:github.revision||github.commit}:
      {kind:'unbound',mode:'unbound',label:'未绑定更新源'});
  const managedGithub=github||source.kind==='github'&&source.build_provider;
  const canSwitch=!managedGithub&&can('save_project');
  const actions=stepsBar(app.build_only?button('查看构建',()=>showPage('project',app.project,'build'),'text','hammer'):
    button('查看 Release',()=>showPage('project',app.project,'release'),'text','box'));
  if(managedGithub&&can('save_project'))actions.append(button('编辑构建设置',
    ()=>networkEditor('app_edit',{project:app.project,buildSettings:true}),'text','filter'));
  if(canSwitch)actions.append(button('更换来源',()=>changeOptions('switch_source',{application:app.project}),'text','branch'));
  if(app.build_only)$('list').append(sourceCard(ds,source,canSwitch),actions);
  else appendOverview(viewCard('更新来源',sourceCard(ds,source,canSwitch),actions));
  const cell=(label,value)=>node('div','',node('small','',label),node('div','',value));
  body.replaceChildren(node('div','app-identity',cell('应用标识',app.project),cell('名称',metadata.display_name||app.display_name||app.project),
    cell('描述',metadata.description||app.description||'未填写'),metadata.endpoints?.length?cell('对外端点',metadata.endpoints.join('、')):null));
  if(github||metadata.manifest||metadata.source)
    body.append(node('details','extra',node('summary','','构建设置'),pairs({'站点来源标识':metadata.source,
      '应用类型':github&&buildKind(github.kind),'清单':metadata.manifest})));
  if(!ds.length&&can('remove_project'))body.append(stepsBar(button('移除应用',()=>{resource=app;target=targetOf(app);detail=metadata;editor('remove_project')},'text danger')));
}
function releaseDetails(release){
  const body=picker('Release · '+release.revision,'按构建时的记录显示。切换应用的更新源不会修改已有版本的出处。');
  body.append(node('div','inventory',originView(release.origin),pairs({'制品编号':release.release_id,'构建来源标识':release.source,'版本':release.revision,
    '源码摘要':release.digest,'清单':release.manifest,'创建时间':formatTime(release.created)}),
    node('details','raw',node('summary','','查看完整制品信息'),raw(release))));
}
function releases(app,ds,v){
  releaseButton(app,ds);
  const box=node('div','',node('p','empty','正在读取版本…'));
  const buttons=[button('仅构建',()=>changeOptions('build',{application:app.project}),'normal','box')];
  appendOverview(viewCard('版本库',box,...buttons),viewCard('各环境发布状态',
    inventoryTable(['环境 / 部署','登记版本','操作'],ds.map(d=>[itemName(d.environment,d.name,mark(d),()=>openResource(d)),runningVersion(d),
      stepsBar(button(deploymentLocked(d)?'查看升级条件':'发布新版',()=>runtimeAction('update',d),'text'),
        ...(deploymentLocked(d,false)?[]:[button('重启',()=>runtimeAction('restart',d),'text'),
          button('回滚版本',()=>runtimeAction('rollback',d),'normal')]))]),'尚未发布')));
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
        originView(item.origin,true),formatTime(item.created),used.join('、')||'未使用',
        item.package?button('查看构建',()=>showPage('project',app.project,'build'),'text'):
          button('发布到环境',()=>changeOptions('reuse',{application:app.project},{release:item.release_id}),'text')];
    });
    box.append(inventoryTable(['Release','来源','构建时间','关联部署','操作'],rows,'还没有可用的版本。'));
    if(r.cursor)box.append(button('更多版本',()=>load(r.cursor),'text more'));
  }
  return Promise.all([load(),activity(v)]);
}
function showApp(v,key,section){
  const app=projectRows().find(r=>r.project===key);
  const distributable=distribution.applications().includes(key);
  const sections=app?.build_only?{info:'详情',build:'构建'}:appSections;
  if(distributable&&(!app||section==='distribution')){
    heading(app?appTitle(app):key,'查看各平台的软件包和分发记录。','软件包');
    if(app)setSections({...sections,distribution:'分发'});
    return distribution.show(v,key);
  }
  if(!app)return showPage('project');
  const ds=deploymentsOf(key);
  heading(appTitle(app),app.build_only?app.description:[app.description,uniqueValues(ds,d=>d.environment).length+' 个环境',ds.length+' 份部署'].filter(Boolean).join(' · '),
    ({info:'运行概况',build:'构建历史',release:'发布记录',locations:'关联环境'})[section]);
  setSections(distributable?{...sections,distribution:'分发'}:sections);
  if(section==='info')return appOverview(app,ds,v);
  if(section==='build')return builds.show(app,v);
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
  setList(rows,['应用','部署名','登记版本','副本','状态','域名','操作'],'这个环境尚未关联应用。','directory');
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
  if(['nodes','hosts'].includes(section)){
    if(section==='hosts'){
      pageButton('添加工具包',()=>showPage('store','toolkit',key),'store');
      if(choices.hosts)await hostCenter.environment(v,key);
      if(v!==revision)return;
      if(!ds.length&&choices.hosts){$('records').hidden=true;return}
      $('listTitle').textContent='运行副本所在主机';
    }
    return envNodes(ds,v,section==='hosts');
  }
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
  if(!fromBrowser&&next==='store'&&key)appCenter.reset();
  if(next==='search'&&page!=='search')returnView=locationView;
  if(next==='project'&&key){
    const buildOnly=projectRows().find(r=>r.project===key)?.build_only;
    if(section==='distribution'&&!distribution.applications().includes(key))section='';
    if(section!=='distribution'&&buildOnly&&section!=='info')section='build';
    if(section!=='distribution'&&!Object.hasOwn(appSections,section))section='info';
  }
  if(next==='environment'&&key&&!Object.hasOwn(envSections,section))section='apps';
  if(next==='edge'&&key&&!Object.hasOwn(gatewaySections,section))section='overview';
  page=next;
  locationView={page,key,section};env=page==='environment'?key:'';
  const v=++revision;
  const isSearch=next==='search';
  $('records').hidden=next==='store';
  $('linkGateway').hidden=true;
  const path=viewPath(next,key,section);
  if(!isSearch&&path!==location.hash&&!(next==='project'&&!key&&!location.hash))
    window.history[fromBrowser?'replaceState':'pushState'](null,'',path);
  if(!isSearch)$('search').reset();
  for(const id of ['overview','attention','sections','topology','next','filterLabel','create','back'])$(id).hidden=true;
  for(const id of ['overview','attention','sections','list','count'])$(id).replaceChildren();
  for(const b of $('menu').querySelectorAll('[data-page]'))current(b,b.dataset.page===page);
  $('appCount').textContent=projectRows().length+distribution.standalone(projectRows()).length;
  $('envCount').textContent=environments().length;
  $('envName').textContent=key&&!isSearch&&next!=='store'?pages[page]:'管理台';
  $('crumbTitle').textContent=isSearch||next==='store'?pages[page]:key||pages[page];
  $('filter').value='';
  if(next!=='store'&&(key||isSearch)){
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
  if(next==='store')return appCenter.show(v,key);
  if(next==='host')return hostCenter.show(v,key);
  if(next==='project'&&!key)return applicationList();
  if(next==='downloads')return builds.downloads(v);
  if(next==='distribution'){
    heading(pages.distribution,'对比 OIApp 和 Bundle 的版本，发布到指定 Registry。已安装的设备不会自动升级。','软件包');
    return distribution.show(v);
  }
  if(next==='project'&&(['distribution','build'].includes(section)||!projectRows().some(r=>r.project===key)))return showApp(v,key,section);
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
  if(next==='environment')return key?showEnv(v,key,section):environmentList(v);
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
