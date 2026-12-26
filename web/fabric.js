'use strict';
// Network objects are shared. All changes go through the same authorized offers,
// preview and operation receipts as an OI caller. Nothing here is inferred live.
const netActions={
  edge_add:'添加公网节点',edge_reset:'重置节点身份',edge_remove:'删除公网节点',line_unbind:'解除线路关联',
  zone_remove:'移除根域名',record_remove:'移除解析记录',zone_add:'添加根域名',record_set:'配置解析记录',
  line_bind:'关联回源线路',route_set:'配置访问入口',route_remove:'移除入口',app_edit:'编辑基本信息',
  github_register:'登记 GitHub 应用',replica:'操作运行副本',register:'登记应用'
};
const policyLabels={round_robin:'轮询',least_conn:'最少连接',weighted:'按副本权重'};
function statusBadge(status){
  const labels={awaiting_install:'等待安装',syncing:'同步中',pending_line:'等待回源',pending_backend:'等待后端',
    pending_dns:'等待 DNS',dns_error:'DNS 异常',not_observed:'暂无观测',online:'在线',ready:'已就绪',connected:'已连接',verified:'已核验',healthy:'健康',
    active:'已启用',registered:'已登记',invited:'待安装',unbound:'待绑定',pending:'待验证',unknown:'未报告',
    unavailable:'不可用',failed:'失败',offline:'离线',expired:'已过期',drained:'已摘流',waiting:'等待接入',
    bound:'已绑定',provisioning:'接入中',disabled:'停用',external:'外部维护',configured:'已配置',...states};
  const tone=['online','ready','connected','verified','healthy','running','active'].includes(status)?'ok':
    ['disabled','offline','expired','failed'].includes(status)?'bad':'warn';
  return badge(labels[status]||status||'未报告',tone);
}
const siteCall=(action,args)=>call('interaction.'+action,args);
const visibleRoutes=()=>[...networkState.routes,...(networkState.external_routes||[])];
const edgeFor=id=>networkState.edges.find(e=>e.edge===id);
const routeAddress=r=>r.domain?r.domain+(r.port&&![80,443].includes(+r.port)?':'+r.port:'')+(r.path||'/'):
  (edgeFor(r.edges?.[0]||r.edge)?.address||r.edge||r.edges?.[0]||'')+':'+r.port;
const zoneMatches=(r,k)=>r.domain===k||r.domain?.endsWith('.'+k);
const onEdge=(r,id)=>r.edges?.includes(id)||r.edge===id;
const canNet=intent=>networkState?.intents.includes(intent);
async function readNetwork(v){
  const state=await siteCall('inspect',{view:'network'});
  if(v!==revision)throw stale;
  networkState={edges:[],zones:[],routes:[],lines:[],intents:[],...state};
  return networkState;
}
function edgeLinks(ids=[]){
  return ids.length?stepsBar(...ids.map(id=>button(id,()=>showPage('edge',id),'ref'))):'未关联';
}
function envLink(key){
  return button(key,()=>showPage('environment',key,'network'),'ref');
}
function networkRoutes(rows){
  return inventoryTable(['地址 / 协议','目标应用','公网节点','后端策略','状态','操作'],rows.map(r=>{
    const d=catalog.find(d=>d.kind==='deployment'&&d.deployment===r.deployment);
    const title=routeAddress(r),subtitle=r.external?'站点维护 · 只读':r.protocol.toUpperCase()+' · '+r.port;
    return [d?itemName(title,subtitle,null,()=>openResource(d,'network')):title,
      node('div','',r.application||'—',node('small','',r.environment||'')),
      edgeLinks(r.edges),policyLabels[r.policy]||r.policy||(r.external?'由站点管理':'—'),statusBadge(r.status),
      r.external?d?button('管理运行',()=>openResource(d),'text'):node('small','','只读'):
        button('日志与连接',()=>traffic(r),'text')];
  }),'暂无关联路由。');
}
function lineTable(lines){
  return inventoryTable(['公网节点','回源环境','传输方式','承载路由','状态','操作'],lines.map(l=>{
    const count=visibleRoutes().filter(r=>onEdge(r,l.edge)&&r.environment===l.environment).length;
    return [edgeLinks([l.edge]),envLink(l.environment),l.transport?.toUpperCase(),count,statusBadge(l.status),
      !edgeFor(l.edge)?.external&&canNet('line_unbind')?(count?node('small','','先解绑路由'):
        button('解除关联',()=>networkEditor('line_unbind',l),'text danger')):null];
  }),'尚未关联回源线路。');
}
function environmentNetwork(key){
  const lines=networkState.lines.filter(l=>l.environment===key),routes=visibleRoutes().filter(r=>r.environment===key);
  appendOverview(viewCard('FRP 与回源线路',lineTable(lines)),viewCard('应用入口',networkRoutes(routes)));
  $('listTitle').textContent='运行目标与访问路径';
}
function showZones(key){
  const {zones}=networkState,routes=visibleRoutes();
  const dns=z=>z.external?'站点维护 · 只读':z.provider==='managed'?'托管 DNS':'外部 DNS';
  if(!key){
    heading('根域名管理','将根记录、泛解析或精确名称关联到公网节点。','已登记的根域名');
    pageButton('添加根域名',canNet('zone_add')?()=>networkEditor('zone_add'):null);
    setList(zones.map(z=>[itemName(z.zone,dns(z),svg('globe','directory-art'),()=>showPage('zone',z.zone)),
      z.external?'站点维护':(z.records||[]).length,
      edgeLinks(uniqueValues((z.external?routes.filter(r=>zoneMatches(r,z.zone)):z.records||[]).flatMap(r=>r.edges||[]),e=>e)),routes.filter(r=>zoneMatches(r,z.zone)).length,svg('right')]),
      ['根域名 / 解析方式','解析记录','关联节点','业务路由',''],'没有登记根域名。','directory');
    appendOverview(node('div','guidance','无需域名时，在应用的环境中选择「域名与路由 → 裸 IP」。',button('查看公网监听',()=>showPage('edge'),'text','right')));
    return;
  }
  const z=zones.find(z=>z.zone===key);
  if(!z)return showPage('zone');
  heading(key,dns(z)+' · 每个名称下的所有路径共享同一组公网节点。','关联业务路由');
  pageButton('配置解析记录',!z.external&&canNet('record_set')?()=>networkEditor('record_set',z):null);
  const records=z.records||[];
  appendOverview(viewCard('解析记录',inventoryTable(['主机名','公网节点','目标地址','解析状态','操作'],records.map(r=>{
    const fqdn=r.name==='@'||!r.name?key:r.name===key||r.name.endsWith('.'+key)?r.name:r.name+'.'+key;
    const tools=stepsBar();
    if(!z.external&&canNet('record_set'))tools.append(button('调整解析',()=>networkEditor('record_set',{...z,record:r}),'text'));
    if(!z.external&&z.provider==='external'&&canNet('record_remove'))
      tools.append(button('移除',()=>networkEditor('record_remove',{zone:key,name:r.name}),'text danger'));
    return [fqdn,edgeLinks(r.edges),(r.edges||[]).map(id=>edgeFor(id)?.address).filter(Boolean).join('、')||'—',
      statusBadge(r.status),tools];
   }),z.external?'解析记录由站点维护。':'还没有记录。'),!z.external&&!records.length&&canNet('zone_remove')?
    button('移除根域名',()=>networkEditor('zone_remove',z),'text danger'):null));
  const rs=routes.filter(r=>zoneMatches(r,z.zone));$('count').textContent=rs.length;
  $('list').append(networkRoutes(rs));
}
function showEdges(key,v){
  const {edges,lines}=networkState,routes=visibleRoutes();
  if(!key){
    heading('公网节点管理','管理节点、监听、FRP 和回源线路。','已登记的公网节点');
    pageButton('添加公网节点',canNet('edge_add')?()=>networkEditor('edge_add'):null);
    setList(edges.map(e=>[itemName(e.edge,e.address,svg('machines','directory-art'),()=>showPage('edge',e.edge)),
      e.control_port||'—',lines.filter(l=>l.edge===e.edge).length,routes.filter(r=>onEdge(r,e.edge)).length,
      formatTime(e.last_seen),statusBadge(e.status),svg('right')]),
      ['节点 / 地址','控制端口','回源线路','业务入口','最近心跳','状态',''],'尚未接入公网节点。','directory');
    return;
  }
  const e=edgeFor(key);
  if(!e)return showPage('edge');
  heading(key,e.address+' · '+(e.external?'站点维护 · 只读':e.identity?'节点已绑定':'等待本机安装后回调'),'已使用监听与路由');
  pageButton('关联环境',!e.external&&canNet('line_bind')?()=>networkEditor('line_bind',e):null);
  const tools=[];
  if(!e.identity&&!e.external&&networkState.can_issue_installer)tools.push(button('获取新安装命令',()=>showInstaller(e.edge),'normal','terminal'));
  const more=node('details','secondary');
  if(!e.external&&e.identity&&networkState.can_issue_installer&&canNet('edge_reset'))
    more.append(node('summary','','更多操作'),node('p','guidance','重置身份会中断本节点的现有流量，重新安装并回调成功后才能恢复。'),
      button('重置节点身份',()=>networkEditor('edge_reset',e),'text danger'));
  if(!e.external&&!e.identity&&canNet('edge_remove')){
    const used=lines.some(l=>l.edge===key)||routes.some(r=>onEdge(r,key))||
      networkState.zones.some(z=>z.records.some(r=>r.edges.includes(key)));
    more.append(node('summary','','更多操作'),used?node('p','guidance','删除前请先解除线路、路由和解析记录的关联。'):
      button('删除公网节点',()=>networkEditor('edge_remove',e),'text danger'));
  }
  appendOverview(viewCard('接入状态',node('div','inventory',pairs({'公网地址':e.address,'FRPS 控制端口':e.control_port,
    '绑定身份':e.external?'由站点维护':e.identity?e.identity.slice(0,12)+'…':'尚未绑定','最近心跳':formatTime(e.last_seen)}),tools.length?stepsBar(...tools):null,more.childElementCount?more:null),statusBadge(e.status)),
    viewCard('环境与 FRP 线路',lineTable(lines.filter(l=>l.edge===key))));
  const rs=routes.filter(r=>onEdge(r,key));$('count').textContent=rs.length;
  $('list').append(networkRoutes(rs));
  if(!e.identity&&!e.external){
    const refreshEdge=safe(async()=>{
      if(v!==revision)return;
      await readNetwork(v);
      const current=edgeFor(key);
      if(!current||current.identity)return showPage('edge',key,'',true);
      setTimeout(refreshEdge,5000);
    });
    setTimeout(refreshEdge,5000);
  }
}
function safeUrl(value){
  if(!value)return '';
  let url;
  try{url=new URL(value,location.origin)}catch{return ''}
  if(url.username||url.password)return '';
  if(url.protocol==='https:'||url.origin===location.origin)return url.href;
  return '';
}
let installerUrl;
function clearInstaller(){
  if(installerUrl)URL.revokeObjectURL(installerUrl);
  installerUrl=null;
}
async function showInstaller(edge){
  const body=picker('接入 '+edge,'只在目标公网主机执行。凭据短时有效，请勿分享此安装命令。');
  const panel=node('div','inventory',node('p','hint','正在获取一次性接入指引…'));
  body.append(panel);
  try{
    const data=await call('edge_installer',{edge});
    if(!panel.isConnected||!$('picker').open)return;
    clearInstaller();
    let download;
    if(data.install_script){
      installerUrl=URL.createObjectURL(new Blob([data.install_script],{type:'text/x-python'}));
      download=link(installerUrl,'下载安装脚本');
      download.download='devops-edge-install.py';
    }
    panel.replaceChildren(node('h3','','一键安装'),node('pre','command',data.command),stepsBar(button('复制命令',()=>navigator.clipboard.writeText(data.command),'normal','copy'),
      download),node('p','guidance','命令到期时间 '+formatTime(data.expires_at)+'。执行后自动回调，线路状态会显示在节点详情。'));
  }catch(e){
    if(e!==stale)panel.replaceChildren(node('p','guidance',errorText[e.message]||e.message));
  }
}
document.getElementById('picker').addEventListener('close',()=>{
  if(!$('picker').open&&!$('editor').dataset.discovery){
    clearInstaller();$('taskBody').replaceChildren();
  }
});


async function report(title,hint,load){
  const body=picker(title,hint);
  const box=node('div','inventory',node('p','hint','正在读取…'));body.append(box);
  try{
    const rows=await load();
    if(box.isConnected)box.replaceChildren(...rows);
  }catch(e){if(e!==stale)box.replaceChildren(node('p','guidance',errorText[e.message]||e.message))}
}
function traffic(r){
  return report('日志与连接',routeAddress(r)+' · '+r.protocol.toUpperCase()+' · '+r.environment,async()=>{
    const data=await siteCall('diagnose',{view:'traffic',route:r.route});
    const at=stamp=>stamp?new Date(stamp).toLocaleString('zh-CN',{hour12:false}):'—';
    return [stepsBar(statusBadge(data.status),badge(policyLabels[r.policy]||r.policy)),
      valueBox('当前连接',inventoryTable(['公网节点 / 上报时间','连接中','请求总数','错误数','状态'],
        data.connections.map(x=>[node('div','',x.edge,node('small','',at(x.at))),x.active,x.requests,x.errors,statusBadge(x.status)]),
        '尚未收到这条路由的连接数据。')),
      valueBox('路由日志',inventoryTable(['时间 / 公网节点','后端','耗时','结果'],
        data.logs.map(x=>[node('div','',at(x.at),node('small','',x.edge)),x.backend||'—',
          x.ms==null?'—':x.ms+' ms',badge(({ok:'成功',error:'失败',unknown:'未报告'})[x.status]||x.status,
            x.status==='ok'||x.status<400?'ok':'bad')]),'暂无请求记录。')),
      button('刷新',()=>traffic(r),'normal','refresh')];
  });
}
function memberTools(d,m){
  const id={deployment:d.deployment,replica:m.replica};
  const log=()=>report('副本日志',d.environment+' / '+d.project+' / '+m.replica,async()=>{
    const data=await siteCall('diagnose',{view:'replica_logs',...id});
    return [node('pre','log-lines',data.logs?.join('\n')||'暂无日志'),button('刷新',log,'normal','refresh')];
  });
  const terminal=()=>report('远程终端',d.environment+' / '+d.project+' / '+m.replica,async()=>{
    const data=await call('replica_terminal',id);
    const url=safeUrl(data.url);
    if(!url)throw Error('终端地址无效。');
    return [node('p','guidance','站点将记录本次终端请求。请在授权的终端服务中完成身份验证。'),link(url,'在新标签页中打开终端')];
  });
  const labels={logs:'日志',drain:'摘流',resume:'恢复',restart:'重启',terminal:'终端'};
  const actions=(m.actions||[]).filter(k=>Object.hasOwn(labels,k));
  if(!actions.length)return node('small','','当前无可用操作');
  return stepsBar(...actions.map(k=>button(labels[k],k==='logs'?log:k==='terminal'?terminal:
    ()=>networkEditor('replica',{...id,intent:k}),k==='terminal'?'normal':'text')));
}
function replicaTable(rows){
  return inventoryTable(['运行副本 / 单元','主机','状态','操作'],rows.map(({d,m})=>[
    node('div','',node('b','',m.replica),node('small','',[d.project,d.name,m.unit].filter(Boolean).join(' / '))),
    m.host,statusBadge(m.status),memberTools(d,m)]),'当前没有可见的运行副本。','members');
}
const replicaInventory=d=>siteCall('inspect',{view:'replicas',deployment:d.deployment});
async function envNodes(ds,v,byHost){
  const rows=[],hosts=new Map(),missing=[],queue=[...ds];
  $('list').append(node('p','empty','正在核对运行单元…'));
  const worker=async()=>{
    while(v===revision&&queue.length){
      const d=queue.shift();
      try{
        const data=await replicaInventory(d);
        for(const m of data.items){
          rows.push({d,m});
          if(!hosts.has(m.host))hosts.set(m.host,[]);
          hosts.get(m.host).push({d,m});
        }
      }catch(e){if(e!==stale)missing.push(d.name)}
    }
  };
  await Promise.all([worker(),worker()]);
  if(v!==revision)return;
  if(missing.length)appendOverview(node('p','guidance','以下部署未能读取，数量仅包含本次可见项。'+missing.join('、')));
  rows.sort((a,b)=>(a.d.name+a.m.replica).localeCompare(b.d.name+b.m.replica));
  $('count').textContent=byHost?hosts.size:rows.length;
  $('list').replaceChildren(byHost?inventoryTable(['主机','承载应用','运行单元','副本数'],
    [...hosts].map(([key,list])=>[itemName(key,'查看运行副本',svg('machines','directory-art'),()=>{
      const body=picker(key,'仅展示当前环境中已登记的运行副本。宿主机访问由站点单独授权。');
      body.append(replicaTable(list));
    }),uniqueValues(list,r=>r.d.project).join('、'),uniqueValues(list,r=>r.m.unit).join('、'),list.length]),'暂未观测到承载本环境部署的主机。'):
      replicaTable(rows));
}
async function deploymentNodes(d,v){
  const items=await replicaInventory(d);
  if(panel!==v)return;
  $('details').replaceChildren(stepsBar(badge(items.items.length+' 个副本'),badge(uniqueValues(items.items,m=>m.host).length+' 台主机'),
    button('扩缩容',()=>runtimeAction('scale',d),'normal')),replicaTable(items.items.map(m=>({d,m}))),
    node('p','guidance','操作取决于运行时支持和站点授权。仅在提供受控终端时显示登录入口。'));
}
async function deploymentNetwork(d,v){
  $('ingressForm').hidden=$('addRoute').hidden=true;
  const currentRevision=revision;
  const data=await readNetwork(currentRevision);
  if(v!==panel)return;
  const routes=data.routes.filter(r=>r.deployment===d.deployment),container=$('managedRoutes');
  if(!canNet('route_set')&&!routes.length&&data.zones.some(z=>z.external)){
    $('addRoute').hidden=false;
    if(!routesFor(d).length)beginRoute();
    return;
  }
  $('networkIntro').textContent=[d.environment,d.project,d.name].filter(Boolean).join(' / ');
  if(canNet('route_set'))container.append(button('添加入口',()=>networkEditor('route_set',{deployment:d.deployment}),'primary','plus'));
  for(const r of routes){
    const row=node('article','route',stepsBar(node('b','grow',routeAddress(r)),statusBadge(r.status)));
    const lines=data.lines.filter(l=>l.environment===d.environment&&onEdge(r,l.edge));
    const path=node('div','route-flow');
    const segment=(icon,title,value)=>node('div','',svg(icon,'directory-art'),node('strong','',title),node('small','',value));
    path.append(segment('globe',r.domain?'域名入口':'IP 入口',r.protocol.toUpperCase()+' / '+r.port),
      svg('arrow'),segment('machines','公网节点',r.edges.join('、')),svg('arrow'),
      segment('tunnel','回源线路',uniqueValues(lines,l=>l.transport?.toUpperCase()).join('、')||'未观测'),svg('arrow'),
      segment('cluster',r.endpoint,policyLabels[r.policy]||r.policy));
    row.append(path);
    for(const line of lines)row.append(stepsBar(node('small','',line.edge+' → '+line.environment),statusBadge(line.status)));
    if(r.weights)row.append(pairs({'副本权重':Object.entries(r.weights).map(([m,w])=>m+' × '+w)}));
    const tools=stepsBar(button('日志与连接',()=>traffic(r),'text','pulse'));
    if(canNet('route_set'))tools.append(button('编辑',()=>networkEditor('route_set',r),'text'));
    if(canNet('route_remove'))tools.append(button('解绑',()=>networkEditor('route_remove',r),'text danger'));
    row.append(tools);container.append(row);
  }
  if(!routes.length&&!routesFor(d).length)container.append(node('p','guidance','当前未配置访问入口。'));
  // Existing site-managed provider routes remain distinct from node listeners.
  if(routesFor(d).length){
    $('addRoute').hidden=false;
    container.append(node('h3','','站点网关'));
  }
}

let networkDraft;
function clearNetworkDraft(){networkDraft=null}
function fabricFields(intent,s,offer){
  const fields=$('fields'),refs={},fixed={},watched=[];
  fields.replaceChildren();
  // All identifiers are either selected from the current inventory or supplied
  // by the offer. Display strings are never parsed back into identifiers.
  function field(key,label,value='',opts={}){
    const tag=opts.rows?'textarea':opts.list?'select':'input',el=node(tag);
    const line=node('label','',label,el);
    if(opts.list){
      for(const item of opts.list){
        const [val,text]=Array.isArray(item)?item:[item,item];
        el.append(new Option(text,val));
      }
    }else if(opts.rows)el.rows=opts.rows;
    else{
      el.type=opts.type||'text';el.placeholder=opts.hint||'';
      if(opts.type==='number'){el.min=1;el.max=opts.max||65535}
    }
    if(!opts.list||opts.list.some(x=>String(Array.isArray(x)?x[0]:x)===String(value)))el.value=value??'';
    el.name=key;el.required=!opts.optional;
    refs[key]=el;
    if(opts.when)watched.push(()=>{el.disabled=line.hidden=!opts.when()});
    fields.append(line);
    return el;
  }
  const edgeChoices=()=>networkState.edges.filter(e=>!e.external).map(e=>[e.edge,e.edge+' · '+e.address]);
  const edgeSelect=(id,when)=>field('edge','公网节点',id,{list:edgeChoices(),when});
  const toggle=(name,title,value,group)=>{
    const el=node('input');
    el.type='checkbox';el.checked=value;el.name=name;
    (group||fields).append(node('label','toggle-line',el,title));
    return el;
  };
  let readExtra=()=>{};
  if(intent==='app_edit'){
    field('display_name','应用名称',s.display_name||s.project);
    field('description','描述',s.description,{rows:4,optional:true});
  }else if(intent==='github_register'){
    field('repository','GitHub 仓库地址','',{type:'url',hint:'https://github.com/owner/repo'});
    field('application','应用标识（可选）','',{hint:'默认取自仓库名',optional:true});
    field('port','容器服务端口（可选）','',{type:'number',optional:true});
  }else if(intent==='edge_add'){
    field('edge','节点标识','',{hint:'如 east'});
    field('address','公网 IPv4 地址','',{hint:'203.0.113.10'});
    field('control_port','FRPS 控制端口（可选）','',{type:'number',optional:true});
    field('environment','同时关联环境（可选）','',{list:[['','稍后添加回源线路'],...environments()],optional:true});
  }else if(intent==='zone_add'||intent==='record_set'){
    const edit=intent==='record_set';
    if(edit){
      fixed.zone=s.zone;
      field('name','主机记录 · '+s.zone,s.record?.name||'@',{hint:'@、* 或 api'});
    }else{
      field('zone','根域名','',{hint:'example.com'});
      field('provider','解析方式','external',{list:[['external','外部 DNS · 手动维护记录'],['managed','由已授权的 DNS 服务托管']]});
    }
    const choices=node('div','edge-choices',node('strong','',edit?'关联公网节点':'同时关联公网节点（可选）'));
    fields.append(choices);
    const boxes=edgeChoices().map(([id,title])=>[id,toggle('edges',title,s.record?.edges.includes(id),choices)]);
    if(!boxes.length)choices.append(node('small','','请先在「公网节点管理」中添加节点。'));
    const wildcard=!edit&&toggle('wildcard','同时设置一级泛解析（*.根域名）');
    if(wildcard)watched.push(()=>{wildcard.disabled=!boxes.some(([,el])=>el.checked)});
    readExtra=c=>{
      const ids=boxes.filter(([,el])=>el.checked).map(([id])=>id);
      if(ids.length)c.edges=ids;
      else if(edit)throw Error('选择至少一个公网节点。');
      if(wildcard)c.wildcard=!wildcard.disabled&&wildcard.checked;
    };
  }else if(intent==='line_bind'){
    if(s.edge)fixed.edge=s.edge;else edgeSelect();
    if(s.environment)fixed.environment=s.environment;
    else field('environment','回源环境','',{list:environments()});
  }else if(intent==='route_set'){
    if(s.route)fixed.route=s.route;
    const zones=networkState.zones.filter(z=>!z.external).map(z=>z.zone).sort((a,b)=>b.length-a.length);
    const z=zones.find(k=>zoneMatches(s,k));
    const mode=field('_mode','接入方式',z||!s.route&&zones.length?'domain':'ip',{list:[['domain','根域名 + 主机名'],['ip','裸 IP']]});
    const named=()=>mode.value==='domain';
    const zone=field('_zone','根域名',z,{list:zones,when:named});
    const host=field('_host','主机名',z&&s.domain!==z?s.domain.slice(0,-z.length-1):'@',{hint:'@、* 或 api',when:named});
    edgeSelect(s.edges?.[0],()=>!named());
    const proto=field('protocol','协议',s.protocol||'http',{list:['http','https','websocket','tcp','udp'].map(k=>[k,k.toUpperCase()])});
    const port=field('port','对外端口',s.port||80,{list:offer.ports.map(String)});
    proto.onchange=()=>{
      const p=proto.value==='https'?'443':'80';
      if(['80','443'].includes(port.value)&&offer.ports.map(String).includes(p))port.value=p;
    };
    field('cert','证书标识',s.cert,{when:()=>proto.value==='https'});
    field('path','匹配路径',s.path||'/',{when:()=>!['tcp','udp'].includes(proto.value)});
    field('endpoint','服务端点',s.endpoint,{list:offer.endpoints});
    const policy=field('policy','负载均衡',s.policy||'round_robin',{list:Object.entries(policyLabels)});
    const weights=node('div','edge-choices',node('strong','','副本权重（1–100）'));
    const members=offer.members.map(id=>{
      const el=node('input');el.type='number';el.min=1;el.max=100;el.value=s.weights?.[id]||1;
      weights.append(node('label','',id,el));
      return [id,el];
    });
    fields.append(weights);
    watched.push(()=>{weights.hidden=policy.value!=='weighted'});
    readExtra=c=>{
      c.port=Number(port.value);
      if(named())c.domain=(host.value.trim()==='@'?'':host.value.trim()+'.')+zone.value;
      if(!weights.hidden){
        if(!members.length)throw Error('当前没有可供分配权重的副本。');
        c.weights=Object.fromEntries(members.map(([id,el])=>[id,Number(el.value)]));
      }
    };
  }else if(['edge_reset','edge_remove','line_unbind','record_remove','zone_remove'].includes(intent)){
    const remove={
      edge_reset:[{edge:s.edge},'原节点将立即失去身份，中心回源线路会撤回。保留路由与解析配置。已有流量会中断，需重新安装并绑定才能恢复。'],
      edge_remove:[{edge:s.edge},'删除此节点登记。主机上的文件和软件需另行清理。'],
      line_unbind:[{edge:s.edge,environment:s.environment},'此环境将无法通过该节点回源。请确认没有路由正在使用该线路。'],
      record_remove:[{zone:s.zone,name:s.name},'从管理台移除关联。请在外部 DNS 服务商处同步更新解析。'],
      zone_remove:[{zone:s.zone},'移除此空区域的登记。域名所有权和外部 DNS 配置不变。']
    }[intent];
    Object.assign(fixed,remove[0]);
    fields.append(node('p','guidance danger',remove[1]));
  }else if(intent==='route_remove'){
    fixed.route=s.route;
    fields.append(node('p','guidance','将从此部署移除 '+routeAddress(s)+'。应用、解析记录和线路保留。'));
  }else if(intent==='replica'){
    fixed.replica=s.replica;fixed.intent=s.intent;
    fields.append(node('p','guidance','将'+({restart:'重启',resume:'恢复接流',drain:'摘流'})[s.intent]+'副本 '+s.replica+'。'));
  }
  const update=()=>watched.forEach(f=>f());
  update();
  fields.oninput=()=>{invalidate();update();$('preview').disabled=false};
  fields.onchange=update;
  return ()=>{
    const c={...fixed};
    for(const [key,el] of Object.entries(refs)){
      if(el.disabled)continue;
      if(!el.reportValidity())return;
      const val=el.value.trim();
      if(key.startsWith('_')||!val&&el!==refs.description)continue;
      c[key]=el.type==='number'?Number(val):val;
    }
    readExtra(c);
    return c;
  };
}


async function networkEditor(intent,scope={}){
  invalidate();
  const id=formVersion;
  if($('picker').open)$('picker').close();
  $('action').value='interaction.apply';
  $('changeTitle').textContent=netActions[intent];
  $('changeScope').textContent=[scope.project,scope.zone,scope.edge,scope.environment,scope.deployment].filter(Boolean).join(' / ')||'本站';
  $('purpose').textContent='正在获取当前可用选项…';
  $('advanced').hidden=$('publishField').hidden=$('preview').disabled=true;
  $('fields').hidden=false;$('fields').oninput=null;$('fields').replaceChildren();
  if(!$('editor').open)$('editor').showModal();
  $('editor').querySelector('.scroll').scrollTop=0;
  const params={intent};
  if(intent==='app_edit')params.application=scope.project;
  if(scope.deployment)params.deployment=scope.deployment;
  try{
    const response=await siteCall('options',params);
    if(id!==formVersion)return;
    const offer=response.items.find(x=>(!params.deployment||x.deployment===params.deployment)&&
      (!params.application||x.application===params.application));
    if(!offer)throw Error(response.hint||'当前没有可用选项。请检查权限和站点配置。');
    if(intent==='route_set'){
      offer.members=offer.members||[];
      if(id!==formVersion)return;
    }
    $('purpose').textContent=({
      edge_reset:'重置节点身份将影响所有经此节点访问的应用，请先确认业务已切换。',
      edge_remove:'删除需要节点无绑定身份且不存在使用中的记录、线路和路由。',
      line_unbind:'解除关联只影响指定的回源线路。',record_remove:'仅适用于没有路由引用的外部解析。',
      zone_remove:'只有没有解析记录的区域可以移除。',edge_add:'登记后会显示一次性安装命令，需在这台公网主机运行。',
      zone_add:'选择外部 DNS 时，请同时在域名服务商处设置解析。精确记录优先于泛解析。',
      record_set:'@ 表示根域名，* 表示一级泛解析。更改会影响该名称下的所有路径。',
      line_bind:'使用此公网节点上的 FRP，将业务流量送往指定环境。',
      route_set:'选择对外监听地址和端口，再指定流量送达的端点与副本分配方式。',
      route_remove:'请核对即将解绑的访问地址。',
      github_register:'从获准的仓库登记应用。稍后在应用详情中选择发布环境。',
      app_edit:'调整显示名称和描述，应用标识、当前运行版本和访问入口保持不变。',
      replica:'操作仅针对所选副本。'
    })[intent];
    const collect=fabricFields(intent,scope,offer);
    networkDraft={intent,scope,offer,collect};
    $('preview').disabled=false;
  }catch(e){
    if(e!==stale&&id===formVersion)$('purpose').textContent=errorText[e.message]||e.message;
  }
}
async function previewNetwork(id){
  if(!networkDraft)return;
  const {intent,scope,offer,collect}=networkDraft;
  const changes=collect();
  if(!changes)return;
  $('preview').disabled=true;
  try{
    const pre=await siteCall('preview',{ref:offer.ref,changes});
    if(id!==formVersion)return;
    showPlan(pre,'interaction.apply',{application:offer.application,environment:offer.environment,deployment:offer.deployment});
    const titles={edge:'公网节点',address:'地址',control_port:'FRPS 控制端口',environment:'环境',zone:'根域名',
      provider:'解析方式',edges:'关联节点',wildcard:'一级泛解析',name:'主机记录',route:'路由',domain:'域名',
      protocol:'协议',port:'端口',endpoint:'端点',path:'匹配路径',cert:'证书',policy:'负载均衡',
      weights:'权重',display_name:'应用名称',description:'描述',repository:'仓库',application:'应用',intent:'操作',replica:'副本'};
    const details={};
    for(const [k,v] of Object.entries(changes)){
      details[titles[k]||k]=k==='weights'?Object.entries(v).map(([id,w])=>id+' × '+w):
        k==='policy'?policyLabels[v]:k==='wildcard'?v?'开启':'关闭':v;
    }
    if(intent==='github_register'){
      details['提交']=pre.commit;details['构建方式']=buildKind(pre.kind);details['端口']=pre.port;
    }
    if(pre.affected_routes?.length)details['受影响路由']=pre.affected_routes;
    $('planView').querySelector('.plan').append(pairs(details));
    if(intent==='edge_reset')$('planView').querySelector('.plan').prepend(
      node('p','guidance danger','现有流量将中断。确认重置后请在目标主机重新安装并核对回源状态。'));
    if(plan)Object.assign(plan,{fabric:true,intent,changes,scope});
  }finally{if(id===formVersion)$('preview').disabled=false}
}
async function finishNetwork(accepted,p){
  const {intent,changes,scope={}}=p;
  const id=formVersion;
  let o=accepted;
  for(let i=0;i<12&&['queued','running'].includes(o.status);i++){
    await new Promise(r=>setTimeout(r,600));
    if(id!==formVersion)return;
    o=await call(p.fabric?'interaction.get_operation':'get_operation',{operation_id:o.operation_id});
    if(id!==formVersion)return;
  }
  if(o.status!=='succeeded')return operationView(o);
  $('editor').close();
  const view=locationView;
  if($('drawer').open&&(intent==='replica'||intent.startsWith('route_'))){
    cache.clear();dirty=true;
    await select(intent==='replica'?'nodesTab':'networkTab');
  }else{
    const v=revision;
    const index=await discover();
    if(v!==revision)return;
    install(index);
    if(['register','app_edit','github_register'].includes(intent))
      await showPage('project',o.project||changes.application||scope.project);
    else if(intent==='edge_remove')await showPage('edge');
    else if(intent==='zone_remove')await showPage('zone');
    else if(intent==='edge_add'||intent==='edge_reset'){
      await showPage('edge',changes.edge);
      if(networkState?.can_issue_installer&&locationView.key===changes.edge&&locationView.page==='edge')await showInstaller(changes.edge);
      return;
    }else if(intent==='zone_add')await showPage('zone',changes.zone);
    else await showPage(view.page,view.key,view.section,true);
  }
  notice(o.revision?'配置已保存。等待生效后，刷新查看状态。':netActions[intent]+'已完成。');
}

function planRoutes(pre,body){
  if(!pre.entry_routes?.length)return;
  body.append(valueBox('本次公网入口',inventoryTable(['域名 / 路径','协议 / 端口','公网节点','策略'],
    pre.entry_routes.map(r=>[(r.domain||'')+(r.path||'/'),r.protocol.toUpperCase()+' · '+r.port,r.edges.join('、'),policyLabels[r.policy]||r.policy]))));
}
