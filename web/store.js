'use strict';
// The same catalog, node choices and immutable plans serve the console and OI.
// A subscription makes entries discoverable. It never grants deployment rights.
const appCenter=(()=>{
  const request=(name,input)=>call('interaction.'+name,input);
  const kinds={app:'应用',toolkit:'工具包',suite:'套件'};
  const tabs={all:'推荐',...kinds,installed:'已安装'};
  const sourceActions={store_add:'添加',store_sync:'同步',store_enable:'启用',store_disable:'停用',store_remove:'移除'};
  const actionNames={reuse:'复用',install:'安装',update:'更新',blocked:'受阻',repair:'修复',verify:'核验',skipped:'跳过',waiting:'等待依赖'};
  const active=panel=>panel.isConnected&&$('picker').open;
  const pending=status=>['queued','pending','running'].includes(status);
  const details=(title,...parts)=>node('details','dist-proof',node('summary','',title),...parts);
  const problem=text=>node('p','guidance danger',text);
  const githubScope='请核对仓库地址，再到「设置 → GitHub App 绑定」检查读取权限。私有软件源和其中的私有应用仓库都需要在授权范围内。';
  const explain=code=>({
    github_app_required:githubScope,github_app_scope:githubScope,
    stale_option:'候选已变化，请重新选择。',stale_plan:'预览已过期，请重新核对。',not_accepted:'尚未找到操作回执，请稍后重查。',
    catalog_already_subscribed:'这个软件源已添加，请直接同步。',unknown_catalog:'软件源已变更，请刷新重新核对。',
    catalog_disabled:'软件源已停用，请刷新应用商店。',store_result_unconfirmed:'安装结果尚未核实，请查询原操作。',
    select_existing_service:'发现多个可复用的服务，请选择目标。',application_selection_required:'仓库包含多个应用，请在软件源中明确指定部署清单。',
    store_adapter_offline:'无法连接节点，请检查节点状态和安装适配器。',store_target_busy:'此环境已有安装任务，请查看安装记录。',
    store_platform_mismatch:'节点的实际平台与条目要求不匹配。',store_capability_denied:'此节点未授权安装该能力。',
    store_node_required:'请先为此环境接入可用的节点。',store_adapter_required:'此节点缺少安装适配器。',
    store_binding_required:'请先为此软件源条目绑定已核准的应用来源。',deployment_review_required:'请先核对已有部署的实际状态。',
    source_or_slot_required:'请先接入应用来源并分配部署位置。',select_source_or_slot:'有多个来源或位置，请先指定一个。',
    dependency_blocked:'请先处理受阻的依赖。',invalid_catalog:'软件源无效，请检查仓库根目录的 catalog.json。',denied:'当前账号没有相应权限。'
  }[code]||errorText[code]||code||'暂时无法核实，请刷新重试。');
  const platformName=value=>({windows:'Windows',linux:'Linux',darwin:'macOS'})[value]||value;
  const platforms=item=>(item.platforms||[]).map(platformName).join(' / ');
  const labelOf=n=>[n.name||n.node,platformName(n.platform)].filter(Boolean).join(' · ');
  function select(label,values,current,css=''){
    const el=node('select',css);
    el.setAttribute('aria-label',label);
    options(el,values,current);
    return el;
  }
  function environmentSelect(label,data,current){
    const envs=data.environments||[],recommended=data.recommended_environment;
    const options=envs.map(env=>[env,env===recommended&&envs.length>1?env+' · 推荐':env]);
    const el=select(label,options,envs.includes(current)?current:recommended);
    if(!envs.length){el.append(new Option('没有可用环境',''));el.disabled=true}
    return el;
  }
  function modal(title,scope='应用商店'){
    const body=picker(title,''),panel=node('div','dist-body store-panel');
    $('taskScope').textContent=scope;
    body.replaceChildren(panel);
    return panel;
  }
  function icon(item){
    const glyph=Object.hasOwn(paths,item.icon)?item.icon:{app:'box',toolkit:'hammer',suite:'stack'}[item.kind];
    const hue=Array.from(item.key).reduce((seed,c)=>seed+c.codePointAt(0),0)%5;
    return node('span','mark color'+hue,svg(glyph));
  }

  // Keep search and source selection only during the current login.
  let query='',source='',targetEnv='';
  function reset(){query=source=targetEnv=''}
  async function read(alive){
    const items=[],seen=new Set();
    let data,cursor;
    do{
      const result=await request('inspect',{view:'store',limit:50,...(cursor?{cursor}:{})});
      if(!alive())throw stale;
      if(!Array.isArray(result.items))throw Error(result.code||'未能读取应用商店。');
      data=data||result;
      items.push(...result.items);
      cursor=result.cursor;
      if(cursor&&seen.has(cursor))throw Error('软件源已变化，请刷新列表。');
      seen.add(cursor);
    }while(cursor);
    // Different publishers may use the same source name or item name.
    // Keep the original keys for every request, including after filtering.
    const sources=data.sources.map(s=>({...s,label:data.sources.some(t=>t.id!==s.id&&t.name===s.name)?
      s.name+' ('+s.id+')':s.name}));
    return {...data,sources,items};
  }
  function card(entry,open,featured=false){
    const {item,origin,state,installed}=entry;
    const title=button(node('span','grow',node('b','',item.name),
      node('small','',origin.label+' · '+(entry.duplicate?item.key:item.category||kinds[item.kind]))),open,'store-title');
    title.prepend(icon(item));title.append(svg('right'));
    const root=node('article','service-card store-card',title,node('p','',state?.launchNote||item.description));
    root.dataset.item=item.key;
    if(featured){
      const art=item.kind==='suite'?'cluster':item.icon==='terminal'?'repository':'machines';
      root.classList.add('store-featured');
      title.firstElementChild.replaceWith(svg(art,'directory-art'));
    }
    if(installed.length){
      const different=installed.some(d=>d.version!==item.version);
      const incomplete=installed.some(d=>d.status==='partial');
      const row=stepsBar(badge(incomplete?'部分安装':different?'版本有变化':'已安装',different||incomplete?'warn':'ok'),
        node('span','spacer'),button(incomplete?'继续安装':'检查更新与修复',open,'text'));
      root.append(row);
    }
    if(state){
      root.dataset.service=state.key;
      if(state.connected||state.launches.length||!(item.source?.repository||item.source?.image))
        serviceControls(root,state);
    }
    if(!installed.length&&(!state||!state.installed.length&&!state.launches.length)){
      const count=item.members?.length;
      root.append(node('div','service-option',node('small','',count?count+' 个成员':platforms(item)||kinds[item.kind]),
        button(state?.links.length?'核对复用':'查看详情',open,'text','arrow')));
    }
    return root;
  }
  async function show(v,key){
    heading('应用商店','选择应用、工具包或套件，安装前先检查目标环境。','');
    pageButton('软件源管理',settings,'settings');
    const root=node('section','store',node('p','empty','正在读取软件源…'));
    appendOverview(root);
    let data;
    try{data=await read(()=>v===revision)}
    catch(e){
      if(e!==stale&&v===revision)root.replaceChildren(problem(explain(e.message)),button('重新加载',refresh,'text','refresh'));
      return;
    }
    const available=data.environments||[],origins=new Map(data.sources.map(s=>[s.id,s]));
    if(!origins.get(source)?.enabled)source='';
    let kind=Object.hasOwn(tabs,key)?key:'all',scope='';
    const target=environmentSelect('选择运行环境',data,available.includes(locationView.section)?locationView.section:targetEnv);
    const search=node('input');
    search.type='search';search.placeholder='搜索应用、工具或用途';search.autocomplete='off';search.value=query;
    search.setAttribute('aria-label','搜索商店');
    const menu=node('nav','store-tabs'),sources=node('div','store-sources');
    menu.setAttribute('aria-label','商店分类');
    const actions=node('div','store-tools',node('div','service-search',svg('search'),search),
      node('label','store-pick',svg('server'),target));
    for(const [id,text] of Object.entries(tabs)){
      const b=button(text,()=>{
        if(kind!==id){kind=id;scope='';replacePath();render()}
      },'');
      b.dataset.kind=id;
      menu.append(b);
    }
    const filters=node('div','store-filters'),count=node('small','grow');
    count.setAttribute('role','status');
    const groups=node('div','store-groups');
    const enabled=data.sources.filter(s=>s.enabled);
    for(const s of [{id:'',label:'全部软件源'},...enabled]){
      const pick=button(s.label,()=>{source=s.id;render()},'store-source');
      if(s.id)pick.prepend(svg(s.official?'shield':'repository',s.official?'ico':'directory-art'));
      pick.dataset.source=s.id;
      if(s.private&&!s.local_delivery)pick.append(badge('私有'));
      if(s.error)pick.append(badge('同步失败','warn'));
      pick.title=s.url||s.label;
      sources.append(pick);
    }
    const appScope=select('筛选应用',[['','全部应用'],['connected','已接入'],['ready','可拉起']]);
    appScope.onchange=()=>{scope=appScope.value;render()};
    filters.append(count,appScope,button('安装记录',()=>records(target.value),'text','clock'));
    root.replaceChildren(node('div','store-bar',menu,actions),sources,filters,groups);
    function replacePath(){
      locationView.key=kind;locationView.section=target.value;
      window.history.replaceState(null,'',viewPath('store',kind,target.value));
    }
    let entries=[];
    function rebuild(){
      targetEnv=templateEnv=target.value;
      entries=[];
      const names=new Map();
      for(const item of data.items){
        const origin=origins.get(item.source_id);
        if(!origin?.enabled)continue;
        const state=item.kind==='app'&&origin.official&&Object.hasOwn(services,item.id)?serviceState(item.id):null;
        // A free slot doesn't imply that creating a second instance is appropriate.
        // Require a store preview when the site already links this service.
        if(state?.links.length&&!state.installed.length)
          Object.assign(state,{launches:[],available:[],launchNote:null,ready:false});
        const installed=(item.installed||[]).filter(row=>row.environment===targetEnv);
        const terms=[item.key,item.name,item.category,item.description,origin.name,platforms(item),...(item.requires||[]),
          ...(item.members||[]),state?.launchNote,...(state?.sources||[]).map(s=>s.project),
          ...(state?.installed||[]).map(nameOf),...(state?.links||[]).map(l=>l.name)];
        const entry={item,origin,state,installed,terms:terms.join(' ').toLowerCase()};
        const other=names.get(item.name);
        if(other)entry.duplicate=other.duplicate=true;
        names.set(item.name,entry);
        entries.push(entry);
      }
      render();
      const links=entries.flatMap(e=>e.state?.links||[]);
      const currentEntries=entries;
      if(links.length)call('official_status',{environment:targetEnv}).then(r=>r.states).catch(()=>({})).then(observed=>{
        if(v!==revision||entries!==currentEntries)return;
        for(const link of links){
          link.status=observed?.[link.id]||'unknown';
          link.indicator?.replaceChildren(pill({state:link.status}));
        }
      });
    }
    function render(){
      groups.replaceChildren();
      for(const b of menu.children)current(b,b.dataset.kind===kind);
      for(const b of sources.children)b.setAttribute('aria-pressed',String(source===b.dataset.source));
      appScope.value=scope;appScope.hidden=kind!=='app';
      const matches=entries.filter(({item,state,origin,terms,installed})=>
        (!source||source===origin.id)&&terms.includes(query.trim().toLowerCase())&&(!scope||state?.[scope])&&
        (kind==='all'||kind===item.kind||kind==='installed'&&(installed.length||state?.installed.length)));
      count.textContent=[matches.length+' 项',targetEnv,data.environment_hints?.[targetEnv]].filter(Boolean).join(' · ');
      if(!matches.length){
        const clear=()=>{source=query=scope=search.value='';kind='all';replacePath();render()};
        const filtered=entries.length>0;
        const message=filtered?'没有符合条件的条目':enabled.length?'当前软件源暂无条目':'暂无已启用的软件源';
        groups.append(node('div','empty surface',svg('store'),message,
          filtered?button('查看全部',clear,'text'):button(data.can_manage?'软件源管理':'查看软件源',settings,'text')));
      }
      const grouped=kind==='all'&&!query.trim();
      if(grouped&&data.standard_oi?.environment===targetEnv){
        const guide=standardGuide(data,matches);
        if(guide)groups.append(guide);
      }
      const lists=grouped?[['快速开始',matches.filter(e=>e.item.kind!=='app')],['应用',matches.filter(e=>e.item.kind==='app')]]:[['',matches]];
      for(const [title,list] of lists){
        if(!list.length)continue;
        const grid=node('div','service-grid');
        if(title)groups.append(node('h2','',title));
        for(const entry of list){
          const open=()=>detail(data,entry,target.value);
          grid.append(card(entry,open,grouped&&entry.item.kind!=='app'));
        }
        groups.append(grid);
      }
    }
    target.onchange=()=>{scope=query=search.value='';replacePath();rebuild()};
    search.oninput=()=>{query=search.value;render()};
    rebuild();
  }

  function installContext(data,entry,env,device=''){
    const {item,origin}=entry;
    return {title:item.name,scope:[env,device,origin.label,entry.duplicate&&item.key].filter(Boolean).join(' / '),
      args:{intent:'install',item:item.key,environment:env,...(device?{node:device}:{})},
      origin,version:item.version,partial:item.kind==='suite',back:()=>detail(data,entry,env,device)};
  }
  function standardGuide(data,entries){
    const seed=data.standard_oi,components=seed.components||[];
    if(!entries.some(e=>e.origin.official))return;
    const find=key=>entries.find(e=>e.origin.official&&e.item.key===key);
    const agent=find(seed.agent_item),suite=find(seed.suite_item);
    const groups={running:'运行记录',linked:'已关联',review:'待核对',unknown:'暂无记录'};
    const counts=new Map();
    for(const c of components)counts.set(c.name,(counts.get(c.name)||0)+1);
    const notes=[];
    for(const [state,title] of Object.entries(groups)){
      const names=components.filter(c=>c.state===state).map(c=>
        counts.get(c.name)>1?c.name+' ('+c.item+')':c.name);
      if(names.length)notes.push(title+' · '+names.join('、'));
    }
    const text=node('div','grow',node('h2','','标准 OI · '+seed.environment),
      ...notes.map(n=>node('small','',n)),
      node('p','','预览会核对已有服务。缺少依赖时，唯一获准的提供方会一并列入计划。需要选择或无法交付时会提示。'));
    if(seed.included?.length){
      text.append(node('details','store-included',
        node('summary','','内置能力 · '+seed.included.map(c=>c.name).join('、')),
        node('dl','',...seed.included.flatMap(c=>[node('dt','',c.name),node('dd','',c.description)])),
        node('small','','以上是标准发行说明。实际可用范围以当前授权和调用结果为准。')));
    }
    const actions=node('div','actions');
    const hasAgent=components.some(c=>c.item===seed.agent_item&&c.state!=='unknown');
    function offer(entry,label,primary){
      if(!entry)return;
      const ctx=installContext(data,entry,seed.environment);
      const busy=entry.installed.some(row=>pending(row.status));
      actions.append(button(busy?entry.item.name+' 进度':label,
        busy?ctx.back:()=>preview({...ctx,label:'安装'}),primary?'primary':'normal',busy?'clock':'arrow'));
    }
    offer(agent,hasAgent?'核对 RA 复用':'预览安装 RA',!hasAgent);
    offer(suite,'预览全家桶',!agent||hasAgent);
    return node('section','surface store-bootstrap',text,actions.childElementCount?actions:null);
  }

  function detail(data,entry,environment,selected=''){
    const {item,origin}=entry;
    const panel=modal(item.name,[origin.label,kinds[item.kind],entry.duplicate&&item.key].filter(Boolean).join(' · '));
    const source=item.source;
    const byId=new Map(data.items.filter(i=>i.source_id===item.source_id).map(i=>[i.id,i]));
    const visited=new Set(),tools=[];
    function visit(row){
      if(!row||visited.has(row.id))return;
      visited.add(row.id);
      if(row.kind==='toolkit')tools.push(row);
      for(const id of row.members||[])visit(byId.get(id));
    }
    visit(item);
    const machine=tools.length>0;
    const members=(item.members||[]).map(id=>byId.get(id)?.name||id);
    const envSelect=environmentSelect('安装环境',data,environment);
    const envHint=node('small','store-env-hint');
    envHint.setAttribute('role','status');
    const nodeSelect=select('目标节点',[]);
    const target=node('div','store-targets',node('label','','安装环境',envSelect),
      machine?node('label','','目标节点',nodeSelect):null);
    const receipts=node('div','store-log'),footer=node('div','dist-bottom');
    panel.append(stepsBar(icon(item),node('p','grow',item.description)),target,envHint,
      pairs({'运行平台':platforms(item),'包含成员':members.join('、'),'所需能力':(item.requires||[]).join('、')}),
      ...(item.requirements?[node('p','dist-notice',item.requirements)]:[]),
      details('来源与版本',pairs({'软件源':repositoryLink(origin.url,origin.commit)||origin.name,
        '软件源提交':origin.local_delivery?'本机交付快照':origin.commit||'随管理台发布','条目':item.key,'条目版本':item.version,
        '应用仓库':repositoryLink(source?.repository),'部署清单':source?.manifest,'镜像':source?.image})),receipts,footer);
    function selectNode(){
      envHint.textContent=data.environment_hints?.[envSelect.value]||'';
      if(machine){
        const valid=(data.nodes||[]).filter(n=>n.environment===envSelect.value&&tools.every(t=>t.platforms.includes(n.platform)));
        options(nodeSelect,valid.map(n=>[n.node,labelOf(n)]),selected);
        if(!valid.length)nodeSelect.append(new Option('无匹配节点',''));
        nodeSelect.disabled=!valid.length;
      }
      update();
    }
    function update(){
      receipts.replaceChildren();footer.replaceChildren();
      if(!envSelect.value||machine&&!nodeSelect.value){
        footer.append(node('p','grow',!envSelect.value?'暂无可用环境，请在「环境」中核对运行节点和接入状态。':'此环境没有匹配的节点，请检查平台及节点授权。'));
        return;
      }
      const env=envSelect.value,device=nodeSelect.value;
      const matching=(item.installed||[]).filter(x=>x.environment===env&&(!device||x.node===device));
      const ctx=installContext(data,entry,env,device);
      let busy=false;
      for(const row of matching){
        busy||=pending(row.status);
        receipts.append(stepsBar(badge(row.status==='partial'?'部分安装':results[row.status]||row.status||'已安装',row.status==='succeeded'?'ok':''),
          node('small','grow','条目版本 '+row.version),row.operation_id?button('查看进度',()=>
            operation(ctx,{operation_id:row.operation_id}),'text','clock'):null));
      }
      if(busy)footer.append(node('p','grow','有任务正在执行，请跟进原操作。'));
      else if(matching.some(r=>r.status==='succeeded'))footer.append(
        button('预览修复',()=>preview({...ctx,label:'修复',changes:{mode:'repair'}}),'normal','hammer'),
        button('预览升级',()=>preview({...ctx,label:'升级',changes:{mode:'update'}}),'primary','arrow'));
      else footer.append(button('预览安装',()=>preview({...ctx,label:'安装'}),'primary','arrow'));
    }
    envSelect.onchange=selectNode;nodeSelect.onchange=update;
    selectNode();
  }

  function stepHint(row){
    // API hints can include instructions for the agent's next tool call.
    if(['github_app_required','github_app_scope'].includes(row.code))return explain(row.code);
    const hint=row.hint;
    if(hint&&hint!==row.code&&!/\b(?:changes|operation_id|plan_ref|allow_partial|inspect\(|preview\(|options\()/.test(hint))
      return hint;
    return row.code&&explain(row.code);
  }
  const stepAction=s=>s.action||s.state;
  const needsChoice=s=>s.candidates?.length&&stepAction(s)==='blocked';
  const stepLabel=s=>needsChoice(s)&&!s.selected?'待选择':actionNames[stepAction(s)]||stepAction(s);
  function stepList(rows=[],change,sharedHint){
    const list=node('ol','store-steps');
    for(const s of rows){
      const action=stepAction(s),status=s.status||s.state;
      const text=stepLabel(s);
      const state=status!==action&&(results[status]||actionNames[status]||status);
      const warn=[action,status].some(value=>['blocked','failed','skipped'].includes(value));
      const hint=stepHint(s),name=s.name||s.id;
      const target=[s.application,s.slot].filter(Boolean).join(' / ');
      const source=s.image||s.repository;
      const info=node('div','grow',node('b','',name),
        hint&&hint!==sharedHint?node('small','',hint):null,
        target&&!hint?node('small','',target):null,
        source?node('small','',s.image?'镜像 ':'仓库 ',source):null,
        s.revision?node('small','','版本 '+shortVersion(s.revision)):null,
        s.missing?.length?node('small','','待补充 '+s.missing.join('、')):null);
      const row=node('li','',info,badge([...new Set([text,state].filter(Boolean))].join(' · ')||'待确认',
        warn?'warn':status==='succeeded'||action==='reuse'?'ok':''));
      if(change&&s.candidates?.length){
        const choices=s.candidates.map(c=>[c.ref,c.name]);
        const empty=action==='reuse'&&!s.deployment?'核对全部关联服务':'请选择';
        const pick=select('选择 '+name+' 的目标',[['',empty],...choices],s.selected);
        pick.onchange=()=>change(s.id,pick.value);
        row.append(pick);
      }
      list.append(row);
    }
    return list;
  }
  function stepSummary(steps){
    const counts=new Map();
    for(const s of steps){
      const name=stepLabel(s)||'待确认';
      counts.set(name,(counts.get(name)||0)+1);
    }
    return Array.from(counts,([name,n])=>name+' '+n+' 项').join(' · ');
  }
  // The plan and operation are server-owned. Never turn a failed response
  // into a second apply, even if the first request timed out.
  async function preview(ctx,partial=false,selections={}){
    const panel=modal('预览'+ctx.label+' · '+ctx.title,ctx.scope);
    panel.append(node('p','hint','正在核对来源、权限和影响范围…'));
    const back=button('返回修改',ctx.back,'normal');
    try{
      const opts=await request('options',ctx.args);
      if(!active(panel))return;
      if(opts.items?.length!==1||!opts.items[0].ref)
        throw Error(opts.code||'未找到唯一的安装目标，请重新选择环境和条目。');
      const choice=opts.items[0];
      if(Object.entries(ctx.args).some(([key,value])=>choice[key]!==value)||
        (ctx.version&&choice.version!==ctx.version))throw Error('stale_option');
      const changes={...ctx.changes,...(partial?{allow_partial:true}:{}),
        ...(Object.keys(selections).length?{selections}:{})};
      const p=await request('preview',{ref:choice.ref,...(Object.keys(changes).length?{changes}:{})});
      if(!active(panel))return;
      if(ctx.origin&&p.source&&['id','commit','fingerprint'].some(k=>p.source[k]!==ctx.origin[k]))
        throw Error('软件源已变化，请刷新商店后重新预览。');
      if(ctx.origin&&['environment','item','node'].some(k=>ctx.args[k]&&p[k]&&p[k]!==ctx.args[k]))
        throw Error('stale_option');
      const steps=p.steps||[],picked=new Map();
      for(const s of steps)if(s.selected)picked.set(s.id,s.selected);
      const unresolved=steps.some(s=>needsChoice(s)&&!s.selected);
      const noChange=p.state==='no_change';
      const blocked=steps.filter(s=>stepAction(s)==='blocked');
      const ready=!blocked.length&&p.state==='ready'&&p.approval==='approved'&&p.plan_ref;
      const skipped=steps.some(s=>stepAction(s)==='skipped');
      const footer=node('div','dist-bottom',back);
      const summary=stepsBar(node('strong','grow',steps.length?stepSummary(steps):ctx.scope),
        badge(ready?'可执行':noChange?'无需变更':unresolved?'请选择目标':'暂不能执行',ready||noChange?'ok':'warn'));
      panel.replaceChildren(summary);
      if(p.source)panel.append(steps.length?details('软件源与版本',sourceInfo(p.source)):sourceInfo(p.source));
      if(ctx.source&&ready)panel.append(node('p','dist-notice',ctx.args.intent==='store_remove'?'移除后无法继续从这个软件源获取新版本。已安装内容保持不变。':
        '仅更新软件源目录，不会安装或升级任何应用。'));
      const hint=!steps.length&&stepHint(p);
      const shared=blocked.length>1&&blocked.every(s=>stepHint(s)===stepHint(blocked[0]))?stepHint(blocked[0]):null;
      if(shared)panel.append(node('p','',shared));
      else if(hint)panel.append(node('p','',hint));
      if(skipped)panel.append(node('p','guidance','本次只执行可安装的部分。跳过的组件不会安装，整套环境仍有缺项。'));
      const recheck=button('重新预览',()=>preview(ctx,partial,Object.fromEntries(picked)),'primary','refresh');
      recheck.disabled=unresolved;
      function changeTarget(id,value){
        if(value)picked.set(id,value);else picked.delete(id);
        summary.replaceChildren(node('strong','grow','目标已变更'),badge('请重新预览','warn'));
        recheck.disabled=steps.some(s=>needsChoice(s)&&!picked.has(s.id));
        footer.replaceChildren(back,recheck);
      }
      if(steps.length)panel.append(stepList(steps,changeTarget,shared));
      if(ready&&(!skipped||partial)){
        const confirm=button(skipped?'确认部分安装':ctx.source&&p.source?.local_recipes?.length&&['store_add','store_sync'].includes(ctx.args.intent)?'确认并信任本机配方':'确认'+ctx.label,async()=>{
          if(!active(panel)||!confirm.isConnected||confirm.disabled)return;
          back.disabled=confirm.disabled=true;
          const ref={plan_ref:p.plan_ref};
          panel.replaceChildren(node('p','hint','正在提交已预览的计划…'));
          try{
            const op=await request('apply',{...ref,confirm:true});
            if(active(panel))return operation(ctx,op.operation_id?{operation_id:op.operation_id}:ref,op);
          }catch(e){
            if(e!==stale&&active(panel))panel.replaceChildren(problem(explain(e.message)),
              node('p','','请先查询原计划，避免重复提交。'),button('查询原计划',()=>operation(ctx,ref),'normal','refresh'));
          }
        },'primary','check');
        footer.append(confirm);
      }else if(unresolved)footer.append(recheck);
      else if(!partial&&ctx.partial&&(p.state==='blocked'||skipped)&&steps.some(s=>['install','update','repair'].includes(stepAction(s)))){
        footer.append(button('仅预览可安装项',()=>preview(ctx,true,Object.fromEntries(picked)),'normal'));
      }else if(!noChange&&!hint&&!steps.length)panel.append(problem('计划未获准执行，请核对目标和权限。'));
      panel.append(footer);
    }catch(e){
      if(e!==stale&&active(panel))panel.replaceChildren(problem(explain(e.message)),back);
    }
  }
  async function operation(ctx,ref,receipt){
    const panel=modal(ctx.title+' · 操作进度',ctx.scope);
    panel.setAttribute('aria-live','polite');
    panel.append(node('p','hint','正在核对原操作…'));
    async function poll(op){
      if(!active(panel))return;
      try{
        if(!op?.status||pending(op.status))op=await request('get_operation',ref);
        if(!active(panel))return;
        if(ref.operation_id&&op.operation_id!==ref.operation_id)throw Error('操作号不符，请核对原记录。');
        if(op.operation_id)ref={operation_id:op.operation_id};
        const running=pending(op.status),done=op.status==='succeeded';
        const footer=node('div','dist-bottom');
        panel.replaceChildren(stepsBar(badge(done&&op.partial?'部分安装':results[op.status]||op.status||'待核实',done&&!op.partial?'ok':running?'':'warn'),
          node('p','grow',running?'关闭后任务将继续执行。':stepHint(op)||'')));
        if(op.operation_id)panel.append(node('div','idLine',node('small','','操作号'),node('code','grow',op.operation_id),copy(op.operation_id)));
        if(op.steps?.length)panel.append(stepList(op.steps));
        if(running){setTimeout(()=>poll(),1800);return}
        // Closing the dialog via Escape or the title bar must also show the new state.
        const reloading=done&&ctx.label&&page==='store'?safe(refresh)():null;
        if(!done)footer.append(button('查询原操作',()=>poll(),'normal','refresh'));
        footer.append(button(ctx.source?'返回软件源':'返回并刷新',async()=>{
          if(ctx.source)return settings();
          $('picker').close();await (reloading||refresh());
        },'primary','refresh'));
        panel.append(footer);
      }catch(e){
        if(e!==stale&&active(panel))panel.replaceChildren(problem(explain(e.message)),
          button('查询原操作',()=>poll(),'normal','refresh'));
      }
    }
    return poll(receipt);
  }

  async function records(environment){
    const panel=modal('安装记录',environment||'全部环境');
    const more=button('加载更多',()=>load(),'text','down');
    const list=node('div','store-log');
    let cursor;
    async function load(){
      more.disabled=true;
      try{
        const data=await request('history',{view:'store',limit:30,...(environment?{environment}:{}),...(cursor?{cursor}:{})});
        if(!active(panel))return;
        for(const op of data.items){
          const title=op.item||op.source?.name||op.operation_id;
          const scope=[op.environment,op.node,formatTime(op.created_at)].filter(Boolean).join(' · ');
          const state=op.partial?'部分安装':results[op.status]||op.status;
          const show=()=>operation({title,scope,source:op.intent!=='install'},{operation_id:op.operation_id});
          const entry=itemName(title,scope,svg('clock'),show,'resource');
          entry.append(badge(state,op.status==='succeeded'&&!op.partial?'ok':''),svg('right'));
          list.append(entry);
        }
        if(!list.childElementCount)list.append(node('p','hint','尚无安装记录。'));
        cursor=data.cursor;
        more.hidden=!cursor;
      }catch(e){
        if(e!==stale&&active(panel))list.append(problem(explain(e.message)));
      }finally{more.disabled=false}
    }
    panel.append(list,more);
    return load();
  }

  function sourceInfo(s){
    const time=typeof s.synced_at==='number'&&s.synced_at<1e12?s.synced_at*1000:s.synced_at;
    const status=s.removed?'将移除':!s.enabled?'已停用':s.error?'同步失败':'已启用';
    return node('section','dist-unit store-origin',
      stepsBar(s.official?svg('shield'):svg('branch'),node('b','grow',s.label||s.name),
        s.private?badge('私有'):null,badge(status,s.enabled&&!s.error?'ok':'')),
      node('div','dist-source',s.local_delivery?'由标准安装提供，只读':repositoryLink(s.url,s.commit)||s.url,
        s.commit?node('code','',shortVersion(s.commit)):null),
      node('small','',[s.count+' 项',s.local_delivery?'按交付版本固定':s.revision?shortVersion(s.revision):'默认分支',s.bundled?'随管理台提供':time?'同步于 '+formatTime(time):''].filter(Boolean).join(' · ')),
      s.local_recipes?.length?node('div','guidance',
        node('strong','','本机按需构建 · '+s.local_recipes.length+' 项'),
        node('p','','仅信任你认可的源码。确认订阅后，安装时会在本机构建并运行所列版本。'),
        ...s.local_recipes.map(r=>node('div','dist-source',node('b','',r.id+' '),
          repositoryLink(r.repository,r.commit),node('code','',shortVersion(r.commit)),
          r.runtime?node('small','','运行工具 ',repositoryLink(r.runtime)):null))):null,
      s.error?problem(explain(s.error)):null);
  }
  function change(intent,s,changes,back=settings){
    const name=sourceActions[intent];
    return preview({title:s?.label||'软件源',scope:s?.url||changes.url,source:true,label:name,
      args:{intent,...(s?{source_id:s.id}:{})},changes,back});
  }
  function editor(s,draft){
    const panel=modal(s?'修改跟踪版本':'添加软件源','设置 / 软件源管理');
    const url=node('input'),rev=node('input');
    url.placeholder='https://github.com/owner/repo';url.type='url';url.autocomplete='off';
    url.value=draft?.url||s?.url||'';url.required=true;url.disabled=!!s;
    rev.placeholder='留空跟随默认分支';rev.value=draft?.revision??s?.revision??'';
    rev.autocomplete='off';rev.spellcheck=false;
    const error=problem('');error.hidden=true;
    const submit=button('预览'+(s?'同步':'添加'),()=>{
      const address=url.value.trim();
      if(!/^https:\/\/github\.com\/[a-z0-9._-]+\/[a-z0-9._-]+\/?$/i.test(address)){
        error.textContent='请填写 GitHub 仓库根地址，去掉分支路径、参数或凭据。';
        error.hidden=false;url.focus();return;
      }
      const changes={revision:rev.value.trim(),...(!s?{url:address}:{})};
      return change(s?'store_sync':'store_add',s,changes,()=>editor(s,changes));
    },'primary','arrow');
    panel.append(node('label','','GitHub 仓库地址',url),node('p','','仓库根目录需要包含 catalog.json。私有仓库会自动匹配已有授权。若无法读取，请到「设置 → GitHub App 绑定」核对仓库范围。'),
      node('label','','分支或完整提交号（可选）',rev),node('p','','填写 40 位提交号可固定版本。有本机构建配方时，预览将列出需信任的源码。订阅不会启动应用。'),error,
      node('div','dist-bottom',button('返回',settings),submit));
    (s?rev:url).focus();
  }
  async function settings(){
    const panel=modal('软件源管理','设置');
    panel.before(builds.settingsTabs('store'));
    panel.append(node('p','hint','正在读取软件源…'));
    try{
      const data=await read(()=>active(panel));
      panel.replaceChildren(stepsBar(node('strong','grow','已订阅 '+data.sources.length+' 个软件源'),
        data.can_manage?button('添加软件源',()=>editor(),'primary','plus'):null),
        node('p','',data.can_manage?'可订阅多个 GitHub 软件源。各源的套件独立，订阅和同步不会自动安装或升级应用。':'当前账号仅可查看已获授权的软件源。'));
      for(const s of data.sources){
        const row=sourceInfo(s),toggle=s.enabled?'store_disable':'store_enable';
        if(data.can_manage&&!s.local_delivery)row.append(stepsBar(button('同步',()=>change('store_sync',s),'text','refresh'),
          button('跟踪版本',()=>editor(s),'text'),button(sourceActions[toggle],()=>change(toggle,s),'text'),
          button('移除',()=>change('store_remove',s),'text danger')));
        panel.append(row);
      }
    }catch(e){
      if(e!==stale&&active(panel))panel.replaceChildren(problem(explain(e.message)),button('重新加载',settings,'text','refresh'));
    }
  }
  return {show,settings,reset};
})();
