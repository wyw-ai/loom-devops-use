'use strict';
// The manager owns node selection, immutable build inputs and the publication
// decision. A successful build alone never creates a public link.
const builds=(()=>{
  const request=(action,input)=>call('interaction.'+action,input);
  const active=el=>el.isConnected&&$('picker').open;
  const running=op=>['queued','running','pending'].includes(op.status);
  const explain=code=>({
    denied:'当前账号没有查看或执行此操作的权限。',not_accepted:'尚未查到受理记录，请核对构建历史。',
    stale_option:'构建目标或制品已变化，请刷新后重新选择。',stale_plan:'计划已变化，请重新预览。',
    build_node_unavailable:'构建节点暂不可用，请核对平台、配方和空闲容量。',artifact_unavailable:'制品暂不可用，请刷新后重试。',
    build_oi_unavailable:'无法读取构建节点目录，请检查 OIS 连接与授权。',build_timeout:'构建超时，请核对原节点的构建进度。',
    build_node_changed:'构建节点信息已变化，请刷新并重新预览。',build_failed:'构建失败，请查看日志核对原因。',
    invalid_build_receipt:'构建回执与已确认的目标不符，请核对节点与输出文件。',
    artifact_corrupt:'制品内容与登记摘要不一致，请联系管理员核对构建记录。'
  })[code]||errorText[code]||code;
  const problem=text=>node('p','guidance danger',text);
  const asList=values=>Array.isArray(values)?values.join('、'):values;
  const version=r=>[shortVersion(r.revision),r.commit&&r.commit!==r.revision?shortVersion(r.commit):''].filter(Boolean).join(' · ');
  function size(bytes){
    if(!Number.isFinite(bytes))return '—';
    const i=bytes>0?Math.min(4,Math.floor(Math.log2(bytes)/10)):0;
    return Number((bytes/(1024**i)).toFixed(1))+' '+['B','KiB','MiB','GiB','TiB'][i];
  }
  function modal(title,scope){
    const body=picker(title,''),panel=node('div','build-body');
    $('taskScope').textContent=scope;
    body.replaceChildren(panel);
    return panel;
  }
  async function all(action,args,field,alive){
    const rows=[],seen=new Set();
    let cursor;
    do{
      const result=await request(action,{...args,limit:50,...(cursor?{cursor}:{})});
      if(!alive())throw stale;
      rows.push(...result[field]);
      cursor=result.cursor;
      if(seen.has(cursor))throw Error('列表已变化，请刷新后重试。');
      seen.add(cursor);
    }while(cursor);
    return rows;
  }
  function settingsTabs(section){
    const tabs=node('nav','tabs');
    tabs.setAttribute('aria-label','站点设置');
    for(const [key,label,open] of [['github','GitHub App 绑定',()=>githubAppDialog()],['store','软件源管理',()=>appCenter.settings()]]){
      const tab=button(label,()=>section!==key&&open(),'');
      current(tab,key===section);
      tabs.append(tab);
    }
    return tabs;
  }
  const free=n=>n.enabled&&n.capacity>n.busy;
  const nodeName=n=>n.host&&n.host!==n.id?n.host+' · '+n.id:n.id;
  function builder(item,context){
    if(!item.node)return;
    const host=item.host||context.hosts.get(item.node);
    const label=node('span','',host||item.node);
    label.title=item.node;
    return label;
  }
  const nodeState=n=>n.code?'不可用':!n.enabled?'已停用':!free(n)?'繁忙':n.busy?'有空位':'空闲';
  const tabs={records:'构建记录',nodes:'构建节点',recipes:'构建配方'};
  const forProject=key=>showPage('project',key,'build');
  const projectNames=()=>[...new Set([...projectRows().map(p=>p.project),...distribution.applications()])].sort();
  function chooseApplication(){
    const panel=modal('选择要构建的应用','构建中心');
    const input=node('input'),list=node('div','builder-list');
    input.type='search';input.placeholder='搜索应用';input.setAttribute('aria-label','搜索要构建的应用');
    panel.append(node('label','entry',svg('search'),input),list);
    const names=projectNames();
    function render(){
      const q=input.value.trim().toLowerCase();
      list.replaceChildren(...names.filter(n=>n.toLowerCase().includes(q)).map(n=>itemName(n,null,mark({project:n}),
        ()=>{$('picker').close();return forProject(n)},'resource')));
      if(!list.children.length)list.append(node('p','hint',names.length?'没有匹配的应用。':'请先在应用页登记来源。'));
    }
    input.oninput=render;render();input.focus();
  }
  async function center(v,section){
    heading('构建中心',({records:'跟踪构建进度，查看日志和生成的制品。',nodes:'本机执行器负责部署构建。文件构建由 OIS 发现的节点按平台、配方和空闲容量匹配。',
      recipes:'应用清单中声明的文件构建目标、所需工具及预期制品。'})[section],tabs[section]);
    setSections(tabs,true);
    if(section==='records')return show(null,v);
    empty(section==='nodes'?'正在发现构建节点…':'正在读取构建配方…');
    try{
      const {nodes,targets,can_build,hint}=await request('inspect',{view:'builds',limit:1});
      if(v!==revision)return;
      if(section==='recipes'){
        setList(targets.map(t=>{
          const matching=nodes.filter(n=>t.nodes.includes(n.id));
          return [itemName(t.recipe,t.application+' · '+t.target,mark({project:t.application}),()=>forProject(t.application)),
            t.platform,asList(t.requires)||'—',asList(t.outputs),matching.filter(free).length+' / '+matching.length+' 可用',
            button('查看构建',()=>forProject(t.application),'text','right')];
        }),['配方 / 应用','目标平台','所需工具','输出文件','匹配节点','操作'],hint||'暂无文件构建配方。','build-table');
        return;
      }
      const list=node('div','builder-list node-grid');
      $('count').textContent=nodes.filter(free).length+' / '+nodes.length+' 可用';
      if(!nodes.length)return empty(hint||(!can_build?'当前账号未获准查看构建节点。':
        '没有发现可见节点。请核对 build-use 的运行状态与站点授权。'));
      for(const n of nodes){
        const occupancy=n.busy+' / '+n.capacity+' 已占用';
        const local=n.kind==='executor'&&n.target==='deployment';
        list.append(node('section','builder',
          stepsBar(svg('machines','directory-art'),node('div','grow',node('b','',local?'本机执行器 · '+n.environment:n.host||n.id),
            node('small','',[n.host&&n.id!==n.host?n.id:'',n.platform].filter(Boolean).join(' · '))),
            badge(nodeState(n),free(n)?'ok':n.enabled?'warn':'')),
          n.code?problem(local?'本机执行器心跳已中断，请检查 DevOps 运行状态。':explain(n.code)):
            pairs({'并行任务':occupancy,'构建配方':local?'本机应用构建与部署':asList(n.recipes)||'未报告','可用工具':asList(n.tools)||'未报告'})));
      }
      $('list').replaceChildren(list);
    }catch(e){if(e!==stale&&v===revision)empty(explain(e.message))}
  }
  function fileLink(path,privateFile=false){
    if(!path)return;
    try{
      const url=new URL(path,location.origin);
      if(!['https:','http:'].includes(url.protocol)||url.username||url.password)return;
      if(privateFile&&(url.origin!==location.origin||!url.pathname.startsWith('/artifacts/')))return;
      return url.href;
    }catch{}
  }
  function downloadLink(file){
    const shared=file.published&&fileLink(file.public_url);
    const internal=loginRef&&fileLink(file.url,true);
    if(!internal&&!shared)return node('small','','链接不可用');
    const action=node(shared?'a':'button','normal build-download',svg('download'),'下载');
    if(shared){
      // Link copying and modified clicks always use the public URL. A normal
      // console click uses the authenticated file route, even after publication.
      action.href=shared;
      if(!internal&&new URL(shared).origin!==location.origin)return action;
    }else action.type='button';
    const error=problem('下载失败，请检查文件状态与访问权限后重试。');
    action.onclick=async event=>{
      if(shared&&(event.ctrlKey||event.metaKey||event.shiftKey||event.altKey))return;
      event.preventDefault();
      if(action.hasAttribute('aria-busy'))return;
      error.remove();
      const id=epoch;
      action.setAttribute('aria-busy','true');
      action.replaceChildren(svg('refresh'),'下载中…');
      try{
        // Same-origin POST carries the Origin header required by browser sessions.
        const auth=internal?{method:'POST',headers:{'X-Loom-Console':loginRef},credentials:'same-origin'}:{credentials:'omit'};
        const response=await fetch(internal||shared,{...auth,redirect:'error'});
        if(id!==epoch)return;
        if(internal&&response.status===401)return expireLogin();
        const digest=response.headers.get('X-Artifact-SHA256');
        if(response.status!==200||digest&&digest!==file.sha256)throw Error();
        const blob=await response.blob();
        if(id!==epoch)return;
        if(Number.isFinite(file.size)&&blob.size!==file.size)throw Error();
        const a=node('a');
        a.href=URL.createObjectURL(blob);a.download=file.name;
        a.click();setTimeout(()=>URL.revokeObjectURL(a.href),60000);
      }catch{
        if(action.isConnected&&id===epoch)action.after(error);
      }finally{
        action.removeAttribute('aria-busy');
        action.replaceChildren(svg('download'),'下载');
      }
    };
    return action;
  }
  function digest(file,full=false){
    const box=node('div','build-digest',node('code','',full?file.sha256:shortVersion(file.sha256)));
    const b=copy(file.sha256);
    b.title='复制 SHA-256';b.setAttribute('aria-label',b.title);
    box.append(b);
    return box;
  }
  function publicLink(file){
    const url=file.published&&fileLink(file.public_url);
    if(!url)return;
    const link=copy(url);
    link.title='复制公开链接';link.setAttribute('aria-label',link.title);
    link.className='text';
    const group=stepsBar(node('small','','公开链接'),link);
    group.title=url;
    return group;
  }
  async function downloads(v){
    heading('下载中心','查找已公开的制品。下载后可用 SHA-256 核对文件完整性。','已发布制品');
    empty('正在读取制品…');
    try{
      const files=(await all('inspect',{view:'downloads'},'downloads',()=>v===revision))
        .filter(f=>f.published===true).sort((a,b)=>b.created-a.created);
      if(!files.length){
        $('count').textContent='0';
        return empty('还没有已公开的制品。可在「应用 → 构建」查看构建结果并发布到下载中心。');
      }
      const search=node('input');
      search.type='search';search.placeholder='搜索文件名、版本或摘要';search.setAttribute('aria-label','搜索制品');
      function filter(label,key,placeholder){
        const select=node('select');
        select.setAttribute('aria-label',label);
        options(select,[['',placeholder],...uniqueValues(files,f=>f[key]).sort().map(n=>[n,n])],'');
        select.onchange=render;
        return select;
      }
      const app=filter('按应用筛选','application','全部应用'),platform=filter('按平台筛选','platform','全部平台');
      const clear=button('清除筛选',()=>{app.value=platform.value=search.value='';render()},'text');
      appendOverview(node('div','download-filters',node('label','entry',svg('search'),search),app,platform,clear));
      function details(file){
        const panel=modal(file.name,file.application+' · '+file.platform);
        panel.append(pairs({'版本':file.revision,'提交':file.commit,'Release':file.release_id,'文件大小':size(file.size),
          '构建时间':formatTime(file.created)}),node('h3','','SHA-256'),digest(file,true),
          stepsBar(publicLink(file),node('span','spacer'),downloadLink(file)));
      }
      function render(){
        const q=search.value.trim().toLowerCase();
        clear.disabled=!q&&!app.value&&!platform.value;
        const selected=files.filter(f=>(!app.value||app.value===f.application)&&(!platform.value||platform.value===f.platform)&&
          [f.application,f.platform,f.name,f.revision,f.commit,f.sha256].join(' ').toLowerCase().includes(q));
        setList(selected.map(f=>[
          itemName(f.name,[f.application,version(f)].filter(Boolean).join(' · '),node('span','mark',svg('box')),()=>details(f)),
          f.platform,size(f.size),digest(f),formatTime(f.created),downloadLink(f)]),
          ['文件 / 应用','平台','大小','SHA-256','构建时间','操作'],'没有匹配的制品，请更改搜索条件或清除筛选。','build-table');
      }
      search.oninput=render;render();
    }catch(e){if(e!==stale&&v===revision)empty(explain(e.message))}
  }
  function state(op){
    return badge(op.status==='unverified'?'待核验':results[op.status]||op.status||'待核实',op.status==='succeeded'?'ok':op.status==='failed'?'bad':running(op)?'working':'warn');
  }
  function receipt(panel,op){
    panel.replaceChildren(stepsBar(node('h3','grow',op.target||op.name||op.application),state(op)),
      node('div','build-digest',node('small','','操作号'),node('code','grow',op.operation_id),copy(op.operation_id)));
    if(op.code)panel.append(problem(explain(op.code)));
  }
  function visibility(file){
    if(file.available===false)return badge('已停用');
    if(file.withdrawn)return badge('已撤销');
    if(file.verified===false||!file.sha256)return badge('待核验','warn');
    return file.published?badge('已公开','ok'):badge('未公开');
  }
  function fileTools(file,release_id,context){
    // Build history can be visible without permission to publish this file.
    // Recheck the exact Release, filename and digest on options and preview.
    const published=file.published===true;
    const tools=stepsBar(downloadLink(file),publicLink(file));
    if(file.can_share===true&&release_id&&/^[0-9a-f]{64}$/.test(file.sha256)&&
       file.available!==false&&(published||file.verified!==false)){
      const intent=published?'withdraw':'distribute';
      tools.append(node('span','spacer'),button(published?'撤销发布':'发布到下载中心',()=>review(context,intent,
        {release_id,name:file.name,sha256:file.sha256}),published?'text danger':'normal'));
    }
    return tools;
  }
  function artifact(file,op,context){
    return node('section','build-file',
      stepsBar(node('b','grow',file.name),visibility(file)),
      node('small','',size(file.size)+' · SHA-256'),file.sha256?digest(file,true):node('small','','未记录摘要'),
      fileTools(file,op.status==='succeeded'?op.release_id:null,context));
  }
  function details(panel,op,context){
    $('taskTitle').textContent='构建详情';
    const previous=panel.querySelector('.build-log');
    const followTail=!previous||previous.scrollHeight-previous.scrollTop-previous.clientHeight<24;
    const offset=previous?.scrollTop;
    receipt(panel,op);
    panel.append(pairs({'发起身份':op.actor,'构建节点':builder(op,context),'目标平台':op.platform,'版本':op.revision,'提交':op.commit,'Release':op.release_id,
      '构建时间':formatTime(op.created)}));
    if(op.artifacts?.length){
      panel.append(node('h3','','构建制品 · '+op.artifacts.length));
      for(const file of op.artifacts){
        if(op.target==='registry')panel.append(node('section','build-file',
          stepsBar(node('b','grow',file.name),node('small','',file.platform)),file.sha256?digest(file,true):null));
        else panel.append(artifact(file,op,{...context,application:op.application}));
      }
    }
    if(op.digests&&Object.keys(op.digests).length)panel.append(node('h3','','服务制品'),pairs(op.digests));
    if(op.release_id)panel.append(button('查看版本与制品',()=>artifacts.openRelease(op.application,op.release_id),'text','box'));
    // Build tools emit ANSI terminal controls. Keep the log plain text when
    // displayed or copied, and follow the tail unless the user scrolled up.
    const logs=op.logs?.replace(/\x1b\[[0-?]*[ -/]*[@-~]/g,'');
    const output=logs?node('pre','log-lines build-log',logs):node('p','hint',
      op.target==='registry'?'已签收 Registry 软件包，构建证据可在「版本与制品」查看。':op.logs==null?'当前账号没有查看构建日志的权限。':running(op)?'正在等待构建日志…':'暂无构建日志。');
    panel.append(stepsBar(svg('terminal'),node('h3','grow','构建日志'),logs?copy(logs):null),
      output);
    if(logs)output.scrollTop=followTail?output.scrollHeight:offset;
    if(running(op))panel.append(node('p','hint','正在自动刷新。关闭后可从构建历史继续查看。'));
  }
  // Once submitted, use only the original plan or operation for recovery.
  // Re-reading the scoped inventory is required for logs and current sharing state.
  async function follow(panel,ref,context,intent){
    if(!active(panel))return;
    panel.replaceChildren(node('p','hint','正在查询原操作…'));
    try{
      const op=await request('get_operation',ref);
      if(!active(panel))return context.reload();
      if(op.status==='not_accepted')throw Error('not_accepted');
      if(!op.operation_id||ref.operation_id&&ref.operation_id!==op.operation_id||
         op.application&&op.application!==context.application)throw Error('无法核对原操作，请刷新构建历史。');
      ref={operation_id:op.operation_id};
      receipt(panel,op);
      const row=await context.reload(op.operation_id);
      if(!active(panel))return;
      if(intent==='build'&&row){
        details(panel,row,context);
        if(running(row))context.watch(panel,row);
        return;
      }
      if(running(op)){
        panel.append(node('p','hint','正在执行，稍后自动刷新…'));
        return setTimeout(()=>follow(panel,ref,context,intent),2500);
      }
      if(op.status==='succeeded'){
        const hint={build:'构建已完成，请刷新构建历史查看制品。',distribute:'制品已公开，可在下载中心查看。',
          withdraw:'已从下载中心撤下，原公开链接已失效。'};
        panel.append(node('p','build-note',hint[intent]));
        if(intent==='distribute')panel.append(button('前往下载中心',()=>{$('picker').close();return showPage('downloads')},'primary','download'));
      }else if(!op.code)panel.append(problem(op.hint||'执行结果尚未确认，请核对原操作。'));
      if(op.status==='unknown')panel.append(button('查询原操作',()=>follow(panel,ref,context,intent),'normal','refresh'));
    }catch(e){
      if(e!==stale&&active(panel))panel.replaceChildren(problem(explain(e.message)),
        button('查询原操作',()=>follow(panel,ref,context,intent),'normal','refresh'));
    }
  }
  async function review(context,intent,expected,nodeId){
    const {application}=context,building=intent==='build',sharing=intent==='distribute';
    const panel=modal(building?'预览构建':sharing?'发布到下载中心':'撤销发布',application);
    panel.append(node('p','hint','正在核对来源和操作权限…'));
    try{
      const offers=await all('options',{intent,target:'download',application,...(building?{}:{release_id:expected.release_id})},'items',()=>active(panel));
      const matches=item=>item.intent===intent&&item.application===application&&Object.entries(expected).every(([k,v])=>item[k]===v);
      const selected=offers.filter(matches);
      if(selected.length!==1||!selected[0].ref)throw Error('未找到匹配的可执行方案。请刷新后检查来源、目标和权限。');
      const plan=await request('preview',{ref:selected[0].ref,...(nodeId?{changes:{node:nodeId}}:{})});
      if(!active(panel))return;
      if(plan.state!=='ready'||!plan.plan_ref)
        throw Error(plan.hint||explain(plan.code)||'此计划尚未获准执行。');
      if(!matches(plan)||building&&(!plan.node||nodeId&&plan.node!==nodeId||
         !selected[0].nodes.includes(plan.node)||asList(selected[0].outputs)!==asList(plan.outputs)))
        throw Error('构建目标、节点或制品已变化。请刷新后重新预览。');
      if(plan.approval!=='approved'){
        panel.replaceChildren(problem(plan.hint||'此计划需要站点负责人批准。'),
          pairs({'计划号':plan.plan_ref,'指纹':plan.fingerprint,'构建目标':plan.target,'构建节点':builder(plan,context),'提交':plan.commit}));
        return;
      }
      const submit=button(building?'确认构建':sharing?'确认公开':'确认撤销',async()=>{
        const ref={plan_ref:plan.plan_ref};
        submit.disabled=true;
        panel.replaceChildren(node('p','hint','正在提交计划…'));
        try{
          const accepted=await request('apply',{...ref,confirm:true});
          if(!active(panel))return context.reload();
          return follow(panel,accepted.operation_id?{operation_id:accepted.operation_id}:ref,context,intent);
        }catch(e){
          if(e===stale||!active(panel))return;
          panel.replaceChildren(problem(explain(e.message)),node('p','','请先核对原计划的受理情况，避免重复提交。'),
            button('查询原计划',()=>follow(panel,ref,context,intent),'normal','refresh'));
        }
      },'primary');
      panel.replaceChildren(node('p','build-note',building?'本次只构建文件。完成后可单独选择要公开的制品。':
        sharing?'发布后，任何获得公开链接的人都可以下载此文件，无需登录。':'此文件将从下载中心撤下，原公开链接随即失效。已下载的副本不受影响。'),
        pairs(building?{'构建目标':plan.target,'平台':plan.platform,'构建节点':builder(plan,context),'配方':selected[0].recipe,
          '版本':plan.revision,'提交':plan.commit,'预期制品':asList(plan.outputs)}:
          {'文件':plan.name,'Release':plan.release_id,'SHA-256':plan.sha256}),
        stepsBar(node('span','spacer'),button('取消',()=>$('picker').close()),submit));
    }catch(e){if(e!==stale&&active(panel))panel.replaceChildren(problem(explain(e.message)))}
  }
  function composer(app,data,context,root){
    const {application}=context;
    const targets=data.targets.filter(t=>t.application===application),nodes=data.nodes;
    const tools=stepsBar(button('查看构建节点',()=>showPage('builds','nodes'),'text','server'));
    if(!app.build_only&&data.can_build&&can('build'))
      tools.append(button('仅构建 Release',()=>changeOptions('build',{application}),'normal','box'));
    if(distribution.applications().includes(application)){
      if(data.can_build_registry)tools.append(button('构建 Registry 候选',()=>distribution.build({application}),'normal','hammer'));
      tools.append(button('查看分发',()=>showPage('project',application,'distribution'),'text','box'));
    }
    const form=node('div','build-form');
    const currentTarget=root.querySelector('[name=buildTarget]')?.value;
    const currentNode=root.querySelector('[name=buildNode]')?.value;
    root.replaceChildren(viewCard(targets.length?'发起构建':'构建方式',form,tools));
    if(!targets.length){
      form.append(node('p','',app.build_only&&distribution.applications().includes(application)?'从源码构建或签收 CI 制品后，在「分发管理」预览版本及关联 Bundle。只有确认分发后才会上架。':app.build_only?'没有可见的构建目标。请核对应用清单、固定版本与授权。':
        '此应用未提供可下载文件的构建目标。可选择「仅构建 Release」生成服务版本，再到「版本与制品」查看。'));
      return;
    }
    const target=node('select'),select=node('select');
    target.name='buildTarget';select.name='buildNode';
    options(target,targets.map(t=>[t.target,t.target+' · '+t.platform]),currentTarget);
    const summary=node('div','build-recipe'),status=node('p','grow');
    status.setAttribute('aria-live','polite');
    const selected=()=>targets.find(t=>t.target===target.value);
    const start=button('预览构建',()=>{
      const {target,platform,commit,revision}=selected();
      return review(context,'build',{target,platform,commit,revision},select.value);
    },'primary','hammer');
    function update(){
      const t=selected();
      const available=nodes.filter(n=>t.nodes.includes(n.id)&&free(n));
      const invalid=select.value&&!available.some(n=>n.id===select.value);
      start.disabled=!available.length||!!invalid||!data.can_build;
      status.textContent=data.hint||(!data.can_build?'当前账号仅可查看构建记录。':invalid?'所选节点已不可用，请重新选择。':
        !available.length?'暂无匹配的空闲节点。请检查平台、工具和配方，或稍后刷新。':
          select.value?'使用指定节点，预览时将再次核对。':'已匹配 '+available.length+' 个可用节点，预览时自动选择。');
      status.classList.toggle('build-warning',start.disabled);
    }
    function choose(previous=''){
      const t=selected(),matched=nodes.filter(n=>t.nodes.includes(n.id));
      const choices=[['','自动匹配'],...matched.map(n=>[n.id,nodeName(n)+' · '+nodeState(n)])];
      // Preserve an explicit choice if the directory changes. Do not silently
      // fall back to another machine when the chosen one disappears.
      if(previous&&!matched.some(n=>n.id===previous))choices.push([previous,previous+' · 已不可用']);
      options(select,choices,previous);
      for(const option of select.options)if(option.value)option.disabled=!matched.some(n=>n.id===option.value&&free(n));
      summary.replaceChildren(...[['构建配方',t.recipe],['所需工具',asList(t.requires)||'无额外要求'],['预期制品',asList(t.outputs)],
        ['源码版本',version(t)]].map(([k,v])=>node('div','',node('small','',k),node('b','',v||'—'))));
      summary.lastChild.title=[t.revision,t.commit].filter(Boolean).join(' · ');
      update();
    }
    select.onchange=update;
    target.onchange=()=>choose();
    form.append(node('div','build-inputs',node('label','','构建目标',target),node('label','','构建节点',select)),
      summary,stepsBar(status,start));
    choose(currentTarget===target.value?currentNode:'');
  }
  function historyTable(rows,context){
    const open=op=>{
      const panel=modal('构建详情',op.application);
      details(panel,op,context);
      if(running(op))context.watch(panel,op);
    };
    setList(rows.map(op=>{
      const total=op.artifacts?.length||0;
      const published=op.artifacts?.filter(f=>f.published).length;
      const withdrawn=op.artifacts?.filter(f=>f.withdrawn).length;
      const summary=[published&&published+' 个已公开',withdrawn&&withdrawn+' 个已撤销'].filter(Boolean).join(' · ');
      const target=op.target==='registry'?(op.package_kind==='bundle'?'Bundle':'OIApp'):op.target||'服务构建';
      const duration=op.finished&&op.finished>=op.created?node('small','',((op.finished-op.created)/1000).toFixed(1)+' 秒'):null;
      return [itemName(context.global?op.application:target,[context.global?target:'',version(op)||op.operation_id].filter(Boolean).join(' · '),node('span','mark',svg(op.target?'hammer':'box')),()=>open(op)),
        node('div','',builder(op,context)||uniqueValues(op.artifacts||[],a=>a.builder).join('、')||'—',
          node('small','',op.platform||uniqueValues(op.artifacts||[],a=>a.platform).join('、'))),
        node('div','',formatTime(op.created),duration),state(op),
        total?node('div','',total+' 份制品',op.target==='registry'?null:node('small','',summary||'未公开')):op.release_id?shortVersion(op.release_id):'—',
        button(total?'日志与制品':'查看日志',()=>open(op),'text','right')];
    }),[context.global?'应用 / 目标 / 版本':'目标 / 版本','节点 / 平台','构建时间','状态','制品','操作'],'还没有构建记录。构建开始后可在这里查看进度和日志。','build-table');
  }
  function show(app,v){
    let application=app?.project;
    const root=node('div');
    if(!app){
      const filter=node('select');
      filter.setAttribute('aria-label','按应用筛选');
      options(filter,[['','全部应用'],...projectNames().map(name=>[name,name])],'');
      filter.onchange=safe(()=>{
        application=filter.value||undefined;
        pageStack.length=1;
        viewer=null;
        previousRows=undefined;
        $('count').textContent='';
        empty('正在读取构建记录…');
        return reload();
      });
      root.append(node('div','dist-tools',node('label','dist-select',svg('box'),filter)));
    }
    appendOverview(root);
    empty('正在读取构建目标和历史…');
    const pageStack=[''];
    let timer,viewer,serial=0,previousForm,previousRows;
    const context={application,global:!app,reload,watch:(panel,op)=>{viewer={panel,op}}};
    async function reload(find){
      if(v!==revision)return;
      clearTimeout(timer);
      const id=++serial;
      if(find)pageStack.length=1;
      const cursor=pageStack.at(-1);
      try{
        const data=await request('inspect',{view:'builds',application,limit:20,...(cursor?{cursor}:{})});
        if(v!==revision||id!==serial)return;
        context.hosts=new Map(data.nodes.map(n=>[n.id,n.host]));
        const fingerprint=JSON.stringify([data.targets,data.nodes,data.can_build,data.hint]);
        if(!app)pageButton('发起构建',data.can_build?chooseApplication:null,'hammer');
        if(app&&previousForm!==fingerprint){
          composer(app,data,context,root);
          previousForm=fingerprint;
        }
        const rows=data.builds.filter(op=>!application||op.application===application).sort((a,b)=>b.created-a.created);
        const table=JSON.stringify([cursor,data.cursor,rows,[...context.hosts]]);
        if(previousRows!==table){
          previousRows=table;
          historyTable(rows,context);
          if(cursor||data.cursor){
            const prev=button('上一页',()=>{pageStack.pop();return reload()},'text');
            const next=button('下一页',()=>{pageStack.push(data.cursor);return reload()},'text');
            prev.disabled=!cursor;next.disabled=!data.cursor;
            $('list').append(node('div','line build-pager',prev,node('small','','第 '+pageStack.length+' 页'),next));
          }
        }
        if(viewer&&active(viewer.panel)){
          const op=rows.find(r=>r.operation_id===viewer.op.operation_id);
          if(op&&JSON.stringify(viewer.op)!==JSON.stringify(op)){
            details(viewer.panel,op,context);
            viewer.op=op;
          }
        }else viewer=null;
        if(rows.some(running))timer=setTimeout(()=>reload(),3000);
        return rows.find(r=>r.operation_id===find);
      }catch(e){
        if(e===stale||v!==revision||id!==serial)return;
        const hint=explain(e.message);
        previousRows=undefined;
        $('count').textContent='';
        empty(hint);
        if(viewer&&active(viewer.panel))viewer.panel.append(problem('刷新失败，请关闭后重试。'));
        if(find)throw e;
      }
    }
    return reload();
  }
  return {show,downloads,settingsTabs,tabs,center,fileTools,visibility,digest,size,modal};
})();
