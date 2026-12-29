'use strict';
// A single machine can have both site-owned workloads and a managed executor.
// Only the latter participates in fleet changes, even when grouped in one row.
const hostCenter=(()=>{
  const sources={script:'安装命令',ois:'通过已有连接接管',offline:'离线接入'};
  const capabilities={docker:'Docker 运行',python:'Python 运行',build:'构建',edge:'网关',workspace:'工作区'};
  const intents={host_join:'添加主机',host_environment:'新建环境',host_link:'关联环境',host_unlink:'解除关联',
    host_maintenance:'进入维护',host_resume:'结束维护',host_remove:'移除主机',host_scale:'调整副本数'};
  const progress={waiting:'等待接入',running:'执行中',succeeded:'已完成',failed:'失败',expired:'已过期',cancelled:'已取消'};
  const pending=job=>['waiting','running'].includes(job.status);
  const waiting=job=>job.status==='waiting'&&job.intent==='host_scale';
  const jobBadge=job=>badge(waiting(job)?'等待执行':progress[job.status]||job.status||'待核实',
    pending(job)?'working':job.status==='succeeded'?'ok':'warn');
  const jobHint=job=>waiting(job)?'正在等待执行器领取任务。':
    job.status==='waiting'?'在目标主机上执行安装命令，接入后这里会自动更新。':job.hint||job.code&&explain(job.code)||'';
  const verifyConnection='请在目标主机上设置 LOOM_OIC_CONFIG 指向现有 OIC 配置，再执行安装命令核验身份。';
  const problem=text=>node('p','guidance danger',text);
  const explain=code=>errorText[code]||code||'未能核对当前状态，请刷新重试。';
  const active=el=>el.isConnected&&$('picker').open;
  const name=h=>h.name||h.host;
  const label=h=>h.name&&h.name!==h.host?h.name+' · '+h.host:h.host;
  const grouped=h=>!!h.registrations?.length;
  const managed=h=>!h.discovered&&!grouped(h)&&h.managed!==false;
  const managedEnvs=h=>managed(h)?h.managed_environments||h.environments:[];
  const placements=h=>h.instances.filter(i=>!i.runtime);
  const sourceText=h=>h.discovered?'已发现':grouped(h)?h.registrations.length+' 条接管记录':h.source==='local_executor'?'内置执行器':!managed(h)?'自动识别':
    (sources[h.source]||h.source||'未报告')+(h.runtime?' · 含已有部署':'');
  const executors=h=>h.discovered?'未接管':h.executors?.length?h.executors.join('、'):h.executor||'尚未报到';
  const roleNames={...capabilities,native:'本机运行',deploy:'部署'};
  const roles=items=>items?.map(k=>roleNames[k]||k).join('、')||'尚未报告能力';
  const storage=value=>!Number.isFinite(value)?'—':value<1024?value+' MB':Number((value/1024).toFixed(1))+' GB';
  const capacity=(r={})=>[r.cpu&&r.cpu+' 核',r.memory_mb&&storage(r.memory_mb)+' 内存',
    r.disk_free_mb!=null&&storage(r.disk_free_mb)+' 磁盘可用'].filter(Boolean).join(' · ')||'资源未报告';
  const heartbeat=(online,title='')=>badge(title+(online?'在线':'离线'),online?'ok':'warn');
  const state=h=>stepsBar(h.status==='unknown'?badge('待核实'):heartbeat(h.online,h.runtime_online==null?'':'接管执行器'),
    h.runtime_online==null?null:heartbeat(h.runtime_online,'站点执行器'),h.in_use?badge('在用'):null,
    h.maintenance?badge('维护中','warn'):h.status&&!['unknown','online','offline'].includes(h.status)?statusBadge(h.status):null);
  const attached=(data,env)=>data.items.filter(h=>h.environments.includes(env));
  const toHost=(id,registration='')=>showPage('host',id,registration);
  const toEnvironment=env=>showPage('environment',env,'hosts');
  async function read(options={}){
    const data=await siteCall('inspect',{view:'hosts',...options});
    if(!Array.isArray(data.items))throw Error(data.hint||data.code);
    return {environments:[],jobs:[],deployments:[],...data};
  }
  const snapshot=()=>read({include_devices:false});
  async function counts(){
    try{
      const result=new Map();
      for(const h of (await snapshot()).items)for(const e of h.environments)result.set(e,(result.get(e)||0)+1);
      return result;
    }catch(e){
      if(e!==stale)notice('暂时无法统计关联主机。'+explain(e.message),true);
      return null;
    }
  }
  function hostTable(items,env,enabled){
    const rows=items.map(h=>{
      const instances=h.instances.filter(i=>!env||i.environment===env);
      const count=new Set(instances.map(i=>i.deployment)).size;
      return [
        itemName(name(h),[h.platform,sourceText(h)].filter(Boolean).join(' · '),
          svg('machines','directory-art'),()=>toHost(h.host),'host-name'),
        state(h),node('div','',executors(h),managed(h)||h.capabilities?.length?node('small','',roles(h.capabilities)):null,
          managed(h)||Object.keys(h.resources||{}).length?node('small','',capacity(h.resources)):null),
        ...(env?[]:[h.environments.length?stepsBar(...h.environments.map(e=>button(e,()=>toEnvironment(e),'ref'))):'未关联']),
        h.in_use&&!h.instances.length?'—':count+' / '+instances.length,svg('right')
      ];
    });
    const empty=env?'还没有关联主机。':'暂无已确认的主机。';
    return inventoryTable(['主机 / 来源','状态','执行器 / 能力',...(env?[]:['关联环境']),'部署 / 实例',''],rows,
      !enabled?empty:empty+(env?'可选择已有主机，或接入一台新机器。':'可选择「添加主机」接入新机器。'),'directory');
  }
  function hostList(data){
    // The manager resolves identities. A candidate may be another connection
    // to a known machine and must never inflate the host or online counts.
    const verified=[],candidates=[];
    for(const h of data.items)(h.discovered&&!h.confirmed?candidates:verified).push(h);
    const unknown=verified.filter(h=>h.status==='unknown').length;
    heading('主机',verified.filter(h=>h.online||h.runtime_online).length+' 台在线 · '+verified.filter(h=>h.maintenance).length+
      ' 台维护中'+(unknown?' · '+unknown+' 台状态待核实':'')+(data.summary?' · 已关联 '+data.summary.deployments+' 个部署':''),'主机列表');
    $('count').textContent=verified.length;
    const list=$('list');
    list.replaceChildren(hostTable(verified,null,data.enabled));
    if(data.unresolved?.length)list.append(node('details','host-unresolved',
      node('summary','','有 '+data.unresolved.length+' 个部署的位置待核实'),
      inventoryTable(['应用 / 部署','环境','原因'],data.unresolved.map(d=>[
        node('div','',node('b','',d.application),node('small','',d.deployment)),d.environment,d.reason]))));
    if(candidates.length)list.append(node('details','host-pending',
      node('summary','',candidates.length+' 条记录归属待核实，暂不计入主机总数'),
      inventoryTable(['待核实记录','状态',''],candidates.map(h=>[
        itemName(name(h),h.platform,svg('machines','directory-art'),()=>toHost(h.host),'host-candidate'),state(h),svg('right')]))));
    if(data.devices_hint)list.append(node('p','host-notice',data.devices_hint));
  }
  async function show(v,key){
    heading(key?'主机详情':'主机','正在读取主机与接入任务…','主机列表');
    let data;
    try{data=await (key?read({query:key}):snapshot())}catch(e){
      if(v!==revision||e===stale)return;
      heading(key?'主机详情':'主机','暂时无法读取主机信息','主机列表');
      return empty(explain(e.message));
    }
    if(v!==revision)return;
    if(key){
      const group=data.items.find(item=>item.host===key||item.registrations?.some(r=>r.host===key));
      const h=locationView.section?group?.registrations?.find(r=>r.host===locationView.section):group;
      if(!h){heading('未找到主机','主机可能已移除，或不在当前可见范围。','主机详情');return empty(data.devices_hint||'请返回主机列表重新选择。')}
      if(locationView.section){
        $('back').replaceChildren(svg('arrow'),'返回主机详情');
        $('back').onclick=safe(()=>toHost(group.host));
      }
      if(h!==group){
        const connections=group.connections?.filter(c=>c.registration===h.host);
        return detail(data,{...h,connections});
      }
      return detail(data,h);
    }
    const {jobs}=data;
    pageButton('添加主机',data.enabled?()=>join(data):null);
    if(!data.enabled)appendOverview(node('p','guidance',data.hint||'本站尚未启用主机接入。'));
    const current=jobs.filter(pending);
    if(jobs.length)appendOverview(node('div','surface host-activity',
      svg('clock'),node('b','','主机任务'),node('small','grow',current.length?current.length+' 项进行中':'暂无进行中的任务'),
      button('查看任务',()=>history(jobs),'text','right')));
    // Show local hosts before waiting for the remote discovery service.
    hostList(data);
    const loading=node('p','host-notice','正在发现主机…');
    loading.setAttribute('role','status');
    $('list').append(loading);
    try{
      const full=await read();
      if(v===revision)hostList(full);
    }catch(e){
      if(e!==stale&&v===revision)loading.textContent='暂时无法发现更多主机。'+explain(e.message);
    }
  }
  async function environment(v,key){
    let data;
    try{data=await snapshot()}catch(e){
      if(e!==stale&&v===revision)appendOverview(problem('无法读取关联主机。'+explain(e.message)));
      return;
    }
    if(v!==revision)return;
    const members=attached(data,key),available=data.items.flatMap(h=>h.registrations||[h])
      .filter(h=>managed(h)&&!managedEnvs(h).includes(key));
    appendOverview(viewCard('关联主机 · '+members.length,hostTable(members,key,data.enabled),
      available.length?button('关联已有主机',()=>linkHost(available,key),'normal','link'):null,
      data.enabled?button('添加主机',()=>join(data,key),'primary','plus'):null));
  }
  function connectionCard(data,h){
    const connections=h.connections||[];
    const showLinks=data.enabled||connections.some(c=>c.linked);
    const headers=['连接名称 / 标识','通道','状态'];
    if(showLinks)headers.push('接管');
    const rows=connections.map(c=>{
      const row=[node('div','',node('b','',name(c)),c.name&&c.name!==c.host?node('small','',c.host):null),
        c.channel||'—',c.status==='unknown'?badge('待核实'):heartbeat(c.online)];
      if(!showLinks)return row;
      const registration=h.registrations?.find(r=>r.host===c.registration);
      const action=c.linked?badge('已接管','ok'):button('接管主机',()=>join(data,'',h,c),'normal','link');
      if(!c.linked)action.disabled=!data.enabled||!c.online||!c.can_adopt;
      const hint=action.disabled?c.hint||(!c.online?'请等待连接上线。':data.hint||'暂不可接管。'):'';
      return [...row,node('div','',action,registration?node('small','',button(label(registration),()=>toHost(h.host,registration.host),'ref')):
          hint?node('small','',hint):null)];
    });
    const content=rows.length?inventoryTable(headers,rows):
      node('p','host-notice',data.devices_hint||'这台主机暂未关联 OIC 连接。');
    const card=viewCard('OIC 连接',content,
      rows.length?node('small','',connections.filter(c=>c.online).length+' / '+rows.length+' 在线'):null);
    if(rows.length&&data.devices_hint)card.append(node('p','host-notice',data.devices_hint));
    card.classList.add('host-connections');
    return card;
  }
  function detail(data,h){
    const instances=h.instances,remote=placements(h),linked=managedEnvs(h);
    const others=managed(h)?data.environments.filter(e=>!linked.includes(e)):[];
    const deployments=data.deployments.filter(d=>linked.includes(d.environment)&&
      (!d.shrink_only_host||d.shrink_only_host===h.host)&&
      (!shrinkOnly(h,d)||remote.some(i=>i.deployment===d.deployment)));
    heading(name(h),[h.platform,h.discovered&&!h.confirmed?'归属待核实':sourceText(h),Object.keys(h.resources||{}).length?capacity(h.resources):''].filter(Boolean).join(' · '),'运行实例');
    $('crumbTitle').textContent=name(h);
    if(others.length)pageButton('关联环境',()=>linkEnvironment(h,others),'link');
    const box=node('div','inventory host-profile',state(h),pairs({
      [locationView.section?'接管记录标识':h.discovered&&!h.confirmed?'记录标识':'主机标识']:h.host,
      '执行器':executors(h),'最近心跳':h.discovered?null:formatTime(h.last_seen),'可用能力':managed(h)||h.capabilities?.length?roles(h.capabilities):null
    }));
    if(h.hint)box.append(node('p','guidance',h.hint));
    if(h.discovered){
      if(!h.hint)box.append(node('p','guidance',h.confirmed?'接管并关联环境后，才可在这台主机上调度部署。':
        '尚未确认对应的主机，请先核对下方连接。这条记录不计入主机总数。'));
      $('records').hidden=true;
      appendOverview(viewCard('主机信息',box),connectionCard(data,h));
      return;
    }
    if(grouped(h)){
      box.append(node('p','guidance','同一台机器有多条接管记录。请进入对应记录管理执行器、关联环境或调整副本。'),
        inventoryTable(['接管记录 / 标识','状态','执行器','关联环境',''],h.registrations.map(r=>[
          itemName(name(r),r.host,null,()=>toHost(h.host,r.host),'host-registration'),state(r),executors(r),
          r.environments.join('、')||'未关联',svg('right')])));
    }else if(!managed(h)){
      if(!h.hint)box.append(node('p','guidance','根据执行器和已有部署自动识别。管理已有实例请进入对应应用。'));
    }else{
      if(h.runtime)box.append(node('p','guidance','仅管理已接管的执行器。自动识别的部署仍由对应应用管理。'));
      if(h.in_use&&!remote.length)box.append(node('p','guidance','此主机仍承载实例，当前身份无法查看部署详情。'));
      if(h.maintenance)box.append(node('p','guidance','维护中暂停新调度，已有实例继续运行。'));
      else if(!h.online)box.append(node('p','guidance','接管执行器离线，请先检查心跳。恢复在线后可继续扩容。'));
      else if(!deployments.length)box.append(node('p','guidance',linked.length?
        '关联环境中暂无可跨主机扩容的部署。请核对应用版本、健康状态和跨主机运行配置。':'请先关联环境，再选择要扩容的应用。'));
      const tools=stepsBar(
        button(h.maintenance?'结束维护':'进入维护',()=>change(h,h.maintenance?'host_resume':'host_maintenance')),
        button('移除主机',()=>change(h,'host_remove'),'text danger'));
      if(h.online&&deployments.length)tools.prepend(button(deployments.every(d=>shrinkOnly(h,d))?'缩容':remote.length?'调整副本数':'扩容到此主机',
        ()=>scale(h,deployments),'primary',remote.length?'filter':'plus'));
      box.append(tools);
    }
    const links=inventoryTable(['环境','本机实例','关联方式'],h.environments.map(e=>[
      itemName(e,'',svg('server'),()=>toEnvironment(e)),instances.filter(i=>i.environment===e).length,
      linked.includes(e)?button('解除关联',()=>change(h,'host_unlink',e),'text'):
        h.registrations?.some(r=>r.environments.includes(e))?'接管记录':'自动识别']),'尚未关联环境。');
    appendOverview(viewCard(locationView.section?'接管记录':'主机信息',box));
    if(!locationView.section||h.connections?.length)appendOverview(connectionCard(data,h));
    appendOverview(viewCard('关联环境',links));
    setList(instances.map(i=>[projectRows().some(r=>r.project===i.application)?
      itemName(i.application,i.deployment,mark({project:i.application}),()=>showPage('project',i.application,'locations')):
      node('span','',node('b','',i.application),node('small','',i.deployment)),button(i.environment,()=>toEnvironment(i.environment),'ref'),
      node('div','',i.replica,node('small','',i.runtime?'已有部署':'远程副本')),
      statusBadge(i.runtime||h.online?i.status:'unavailable')]),
      ['应用 / 部署','环境','实例 / 来源','状态'],h.in_use?'暂无可见的实例。':'这台主机还没有运行实例。');
  }

  function modal(title,scope='主机管理'){
    const body=picker(title,''),panel=node('div','dist-body host-panel');
    $('taskScope').textContent=scope;
    body.replaceChildren(panel);
    return panel;
  }
  function select(values,current){
    const control=node('select');
    options(control,values,current);
    return control;
  }
  function form(panel,prepare){
    const fields=node('fieldset','host-fields',...panel.childNodes),errors=node('div');
    errors.setAttribute('role','alert');
    const next=button('预览影响',async()=>{
      errors.replaceChildren();
      const input=prepare();
      if(!input)return;
      next.disabled=fields.disabled=true;
      try{
        const {target,changes={},summary,note,verb}=input;
        const opts=await siteCall('options',target);
        if(!active(panel))return;
        const ref=opts.items?.[0]?.ref;
        if(!ref||opts.items.length!==1)throw Error(opts.hint||opts.code||'无法确定唯一目标，请检查选择。');
        const pre=await siteCall('preview',{ref,changes});
        if(!active(panel))return;
        if(pre.state!=='ready'||!pre.plan_ref)throw Error(pre.hint||pre.code||'预览未通过，请核对目标。');
        review(panel,target,pre,summary,note,verb);
      }catch(e){
        if(e!==stale&&active(panel))errors.replaceChildren(problem(explain(e.message)));
      }finally{next.disabled=fields.disabled=false}
    },'primary','arrow');
    panel.replaceChildren(fields,errors,node('div','dist-bottom',next));
  }
  function review(panel,target,pre,summary,note,verb=intents[target.intent]){
    const previous=[...panel.childNodes],title=$('taskTitle').textContent;
    const back=button('返回修改',()=>{
      $('taskTitle').textContent=title;
      panel.replaceChildren(...previous);
    });
    const confirm=button('确认'+verb,async()=>{
      back.disabled=confirm.disabled=true;
      try{
        const result=await siteCall('apply',{plan_ref:pre.plan_ref,confirm:true});
        if(!active(panel))return;
        if(!result.operation_id&&result.status!=='succeeded')throw Error(result.hint||result.code);
        return receipt(target,result,target.intent==='host_join'?invite(result,pre.impact?.source):null);
      }catch(e){
        if(!active(panel)||e===stale)return;
        // A lost response can follow a committed change. Never retry apply here.
        const lookup=button('查询原计划',async()=>{
          lookup.disabled=true;
          try{
            const result=await siteCall('get_operation',{plan_ref:pre.plan_ref});
            if(active(panel)&&result.operation_id)return receipt(target,result);
            throw Error(result.status==='unsubmitted'?'尚未查到提交记录，请稍后重查。':result.hint||result.code);
          }catch(err){
            if(err!==stale&&active(panel))message.textContent=explain(err.message);
          }finally{lookup.disabled=false}
        });
        const message=problem(explain(e.message)+' 请先查询原计划，避免重复提交。');
        panel.replaceChildren(message,node('div','dist-bottom',lookup));
      }
    },'primary');
    $('taskTitle').textContent='确认'+verb;
    panel.replaceChildren(pairs(summary),node('p','',note));
    if(pre.approved===false){
      confirm.disabled=true;
      panel.append(problem('当前身份可以预览。执行这项变更还需站点授权。'));
    }
    panel.append(node('div','dist-bottom',back,confirm));
    $('taskBody').scrollTop=0;
  }

  function createEnvironment(){
    const p=modal('新建环境','环境管理'),field=node('input');
    field.placeholder='例如 staging';field.required=true;
    p.append(node('p','','先创建空环境。之后可在「主机」页关联一台或多台主机。'),node('label','','环境名称',field));
    if(canConfigure()&&basePools().length)p.append(button('按 GitHub 部署配额创建',()=>{
      $('picker').close();environmentEditor();
    },'text','branch'));
    form(p,()=>{
      const environment=field.value.trim();
      if(!environment){field.value='';field.reportValidity();return}
      return {target:{intent:'host_environment',environment},summary:{'环境':environment},note:'仅创建环境，不会分配主机或启动应用。'};
    });
  }
  function join(data,environment='',host=null,connection=null){
    const p=modal(connection?'接管主机':'添加主机',environment||'主机管理');
    const modes=select([['script',sources.script],['offline',sources.offline]],'script'),field=node('input'),hint=node('p');
    field.placeholder='默认 Server';field.autocomplete='off';field.maxLength=80;
    if(connection){
      if(host.confirmed!==false)field.value=(host.name||'').slice(0,field.maxLength);
      p.append(pairs({'OIC 连接':label(connection),'通道':connection.channel}),node('p','',verifyConnection));
    }else{
      modes.onchange=()=>{
        hint.textContent=modes.value==='offline'?'下载安装脚本，传到目标主机后执行。执行时仍需能连接本站。':
          '在新主机上执行一次安装命令，主机会主动连接本站。已有连接可从主机详情接管。';
      };
      modes.onchange();
      p.append(node('label','','接入方式',modes),hint);
    }
    const envs=select([['','暂不关联'],...data.environments.map(e=>[e,e])],environment);
    const group=node('fieldset','host-roles',node('legend','','用途'));
    for(const [key,title] of Object.entries(capabilities)){
      const box=node('input');box.type='checkbox';box.checked=key==='docker';box.value=key;
      group.append(node('label','',box,title));
    }
    const issue=node('small','danger');
    p.append(
      node('div','host-pair',node('label','','主机名称',field),node('label','','关联环境',envs)),
      group,node('small','','接入时会检查所选能力，按需装配已获准的工具包。'),issue);
    form(p,()=>{
      const source=connection?'ois':modes.value,selected=Array.from(group.querySelectorAll('input:checked'),b=>b.value);
      issue.textContent='';
      if(!selected.length){issue.textContent='请至少选择一种用途。';return}
      const changes={source,capabilities:selected};
      if(field.value.trim())changes.name=field.value.trim();
      if(connection)changes.oi_host=connection.host;
      return {target:{intent:'host_join',...(envs.value?{environment:envs.value}:{})},changes,verb:connection?'接管主机':undefined,
        summary:{'接入方式':sources[source],'主机':changes.name||'Server','OIC 连接':changes.oi_host,'通道':connection?.channel,
          '关联环境':envs.value||'暂不关联','用途':roles(selected)},
        note:(connection?verifyConnection:'接入后先核验主机与能力。')+'扩容需要另外确认应用和目标副本数。'};
    });
  }
  function linkHost(hosts,environment){
    const p=modal('关联已有主机',environment),field=select(hosts.map(h=>[h.host,label(h)]));
    p.append(node('label','','主机',field));
    form(p,()=>action(hosts.find(h=>h.host===field.value),'host_link',environment));
  }
  function linkEnvironment(h,others){
    const p=modal('关联环境',name(h)),field=select(others.map(e=>[e,e]));
    p.append(node('label','','环境',field));
    form(p,()=>action(h,'host_link',field.value));
  }
  function action(h,intent,environment){
    return {target:{intent,node:h.host,...(environment?{environment}:{})},
      summary:{'主机':label(h),'操作':intents[intent],'环境':environment||managedEnvs(h),'远程副本':placements(h).length},
      note:({host_link:'只增加此环境的主机选择，不移动已有实例。',host_unlink:'仅解除此环境的关联，保留其他环境和 OIC 连接。',
        host_maintenance:'暂停这台主机在所有关联环境的新调度，现有实例继续运行。',host_resume:'恢复所有关联环境的新调度。',
        host_remove:'移除这台主机的 DevOps 纳管关系，保留 OIC 连接。'})[intent]};
  }
  function change(h,intent,environment){
    const p=modal(intents[intent],name(h)),spec=action(h,intent,environment);
    p.append(pairs(spec.summary),node('p','',spec.note));
    form(p,()=>spec);
  }
  function shrinkOnly(h,d){
    return h.maintenance||d.shrink_only_host===h.host||d.runtime==='docker'&&!h.capabilities.includes('docker');
  }
  function scale(h,items){
    const p=modal('调整副本数',name(h));
    const field=select(items.map(d=>[d.deployment,[d.environment,d.application,d.deployment].join(' / ')]));
    const count=node('input'),hint=node('small');
    count.type='number';count.required=true;
    const selected=()=>items.find(d=>d.deployment===field.value);
    const onHost=()=>placements(h).filter(i=>i.deployment===field.value).length;
    const reset=button('移除本机的全部副本',()=>{
      count.value=count.min;
      count.setCustomValidity('');
    },'text');
    count.oninput=()=>count.setCustomValidity('');
    field.onchange=()=>{
      const d=selected(),total=d.replicas,local=onHost(),shrink=shrinkOnly(h,d);
      count.min=String(total-local);
      count.max=shrink?String(d.shrink_only_host?total-local:total-1):'';
      count.value=shrink?count.max:String(total+1);
      count.setCustomValidity('');
      reset.hidden=!local;
      hint.textContent='当前共 '+total+' 个副本，其中 '+local+' 个在本机。'+
        (d.shrink_only_host?'检查发现异常，请先收回本机该部署的远程副本。':
          shrink?'当前主机仅允许缩容。':local?'仅调整本机承载的副本，最少保留 '+count.min+' 个。':
          '新增副本将在 '+name(h)+' 上启动。');
    };
    field.onchange();
    p.append(node('label','','应用与部署',field),hint,node('label','','目标总副本数',count),reset);
    form(p,()=>{
      const d=selected();
      count.setCustomValidity(count.valueAsNumber===d.replicas?'请填写不同于当前总数的目标副本数。':'');
      if(!count.reportValidity())return;
      const delta=count.valueAsNumber-d.replicas;
      return {verb:delta<0?'缩容':'扩容',target:{intent:'host_scale',environment:d.environment,node:h.host,deployment:d.deployment},
        changes:{replicas:count.valueAsNumber},summary:{'应用':d.application,'部署':d.deployment,'环境':d.environment,
          '目标主机':label(h),'本机副本':onHost()+' → '+(onHost()+delta),'总副本数':d.replicas+' → '+count.value},
        note:delta<0?'仅移除本机该部署的 '+(-delta)+' 个远程副本，不改变原部署和其他主机。':
          '使用当前版本扩容，等待执行器回报并核验健康状态。'};
    });
  }

  function history(jobs){
    const p=modal('主机任务');
    for(const j of jobs){
      const row=itemName([intents[j.intent]||'主机任务',j.name||j.host].filter(Boolean).join(' · '),
        [j.environment,jobHint(j)].filter(Boolean).join(' · '),null,()=>receipt(j,j),'host-job');
      row.append(jobBadge(j));
      p.append(row);
    }
  }
  function invite(result,source){
    if(!result.command&&!result.download_url)return;
    const box=node('div','host-invite',node('b','','在目标主机上执行'),node('small','','仅本次显示，请勿转发。关闭前请复制命令或下载脚本。'));
    if(source==='ois')box.append(node('small','',verifyConnection));
    if(result.command&&!(source==='offline'&&result.download_url)){
      const command=node('code','',result.command);
      const copyButton=button('复制命令',async()=>{
        try{
          await navigator.clipboard.writeText(result.command);
          copyButton.replaceChildren(svg('check'),'已复制');
        }catch{
          const selection=window.getSelection(),range=document.createRange();
          range.selectNodeContents(command);selection.removeAllRanges();selection.addRange(range);
          copyButton.textContent='已选中，请手动复制';
        }
      },'normal','copy');
      box.append(command,copyButton);
    }
    if(/^https?:\/\//i.test(result.download_url||'')){
      const download=link(result.download_url,'下载安装脚本');
      download.download='host-join.py';
      box.append(download);
      if(source==='offline')box.append(node('small','','请将脚本移到目标主机，使用 Python 3 执行。'));
    }
    return box;
  }
  // Only a freshly accepted operation may deliver the short-lived invitation.
  // On status refresh, keep it only while waiting. Never load it from history.
  function receipt(target,result,secret=null){
    const p=modal(intents[target.intent]||'主机任务','操作回执');
    const panel=node('div','host-progress'),problemArea=node('div'),footer=node('div','dist-bottom');
    panel.setAttribute('role','status');
    const id=result.operation_id;
    p.append(panel);
    if(secret)p.append(secret);
    p.append(problemArea,footer);
    let timer;
    const timeout=secret&&result.expires_at?setTimeout(()=>secret.remove(),Math.max(0,result.expires_at-Date.now())):null;
    const refreshStatus=button('重新检查',check,'normal','refresh');
    const close=button('完成',()=>$('picker').close(),'primary');
    const openedAt=revision;
    $('picker').addEventListener('close',()=>{
      clearTimeout(timer);clearTimeout(timeout);
      p.remove();
      if(loginRef&&openedAt===revision)safe(refresh)();
    },{once:true});
    async function check(){
      if(!active(p))return;
      clearTimeout(timer);refreshStatus.disabled=true;
      try{
        const update=await siteCall('get_operation',{operation_id:id});
        if(!active(p))return;
        if(!update.status||update.operation_id!==id)throw Error(update.hint||update.code);
        problemArea.replaceChildren();
        render(update);
      }catch(e){
        if(e!==stale&&active(p))problemArea.replaceChildren(problem(explain(e.message)));
      }finally{refreshStatus.disabled=false}
    }
    function render(job){
      const expire=job.expires_at||result.expires_at;
      if(job.status!=='waiting'||expire&&Date.now()>=expire)secret?.remove();
      panel.replaceChildren(stepsBar(jobBadge(job),node('b','',job.name||job.host||target.environment||intents[target.intent]||'主机任务')),
        node('p','',jobHint(job)),
        pairs({'关联环境':job.environment,'主机':job.host,'有效期至':pending(job)&&expire?formatTime(expire):null,'操作号':id}));
      if(pending(job)&&id){
        footer.replaceChildren(refreshStatus,close);
        close.textContent='稍后查看';
        timer=setTimeout(check,3000);
      }else{
        footer.replaceChildren(close);
        close.textContent='完成';
        if(job.status==='succeeded'&&job.host&&target.intent!=='host_remove'){
          footer.append(button('查看主机',()=>{$('picker').close();return toHost(job.host)},'primary','right'));
        }else if(job.status==='succeeded'&&target.intent==='host_environment'){
          footer.append(button('关联主机',async()=>{
            const index=await discover();
            if(!active(p))return;
            install(index);$('picker').close();return toEnvironment(target.environment);
          },'primary','link'));
        }
      }
    }
    render(result);
  }
  return {show,environment,counts,createEnvironment};
})();
