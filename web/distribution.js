'use strict';
// Registry inventory and operations share the agent's scoped interaction API.
// Package coordinates are never inferred from a deployment or a device.
const distribution=(()=>{
  const applications=()=>choices.distribution?.applications||[];
  function standalone(apps){
    const known=new Set(apps.map(a=>a.project));
    return [...new Set(applications())].filter(k=>!known.has(k));
  }
  const request=(action,input)=>call('interaction.'+action,input);
  const kindLabel=k=>k==='bundle'?'Bundle':'OIApp';
  const platform=r=>[r.platform,r.arch].filter(Boolean).join(' / ');
  const icon=r=>svg(r.kind==='bundle'?'cluster':'repository','directory-art');
  const summary=children=>node('details','dist-proof',...children);
  const scopeOf=r=>({registry:r.registry,application:r.application,package_kind:r.kind});
  const explain=code=>({denied:'当前账号没有执行此项操作的权限。',stale_plan:'计划已变化，请重新预览。',
    plan_expired:'计划已过期，请重新预览。',publication_failed:'整批分发未完成，请核对各制品的回执。',
    immutable_conflict:'这个版本已有不同内容。请用新版本号重新构建。',invalid_candidate:'候选制品校验失败，请核对来源和构建产物。',unpublished_dependency:'请先发布 Bundle 引用的子包。',
    unmanaged_dependency:'关联 Bundle 未纳入管理，请核对仓库配置。',
    distribution_unavailable:'Registry 暂时不可用，请稍后刷新。',receipt_mismatch:'回执与已确认的制品不符，请核对原操作。',
    not_accepted:'未查到这次计划的受理记录。请先检查分发记录。',stale_option:'候选已变化，请刷新后预览。'}[code])||errorText[code]||code;
  const versions=(items,pick)=>uniqueValues(items,pick).join('、');
  function source(row){
    const name=row.repository&&repoName(row.repository);
    const repo=repositoryLink(row.repository,row.commit);
    return node('div','dist-source',repo||name||'未记录来源',row.commit?node('code','',shortVersion(row.commit)):null);
  }
  function packageProof(row){
    const proof=summary([node('summary','','版本出处与摘要'),source(row),
      pairs({'提交':row.commit,'SHA-256':row.sha256,'发布者':row.publisher})]);
    if(row.sha256)proof.append(copy(row.sha256));
    return proof;
  }
  function packageRow(item,previous){
    const title=stepsBar(node('b','',item.application),badge(kindLabel(item.kind)),node('small','',platform(item)));
    const line=node('div','dist-version',previous||'首次发布',svg('right'),node('strong','',item.version||'未发布'));
    if(previous===undefined)line.replaceChildren(item.version||'未发布');
    if(item.status)line.append(statusBadge(item.status));
    const box=node('section','dist-unit',title,line);
    if(item.dependents?.length)box.append(node('p','','关联 Bundle · '+item.dependents.join('、')));
    if(item.packages?.length){
      const list=node('div','dist-members');
      for(const pkg of item.packages){
        list.append(node('div','dist-member',node('span','',pkg.name||pkg.application),pkg.version,
          pkg.sha256?node('code','',shortVersion(pkg.sha256)):null));
      }
      box.append(summary([node('summary','','固定子包 · '+item.packages.length),list]));
    }
    if(item.repository||item.sha256||item.commit)box.append(packageProof(item));
    if(item.candidate){
      const c=item.candidate;
      box.append(node('div','dist-candidate',stepsBar(badge('候选版本','ok'),node('b','',c.version)),packageProof(c)));
    }
    if(item.missing_platforms?.length)box.append(node('p','guidance','等待 '+item.missing_platforms.join('、')+' 制品，到齐后可预览'));
    if(item.code)box.append(node('p','guidance danger',explain(item.code)));
    return box;
  }
  function modal(title,registry){
    const body=picker(title,'');
    $('taskScope').textContent=registry;
    const panel=node('div','dist-body');
    panel.setAttribute('aria-live','polite');
    body.replaceChildren(panel);
    return panel;
  }
  const open=panel=>panel.isConnected&&$('picker').open;
  function displayError(panel,e){
    if(e!==stale&&open(panel))panel.replaceChildren(node('p','guidance danger',explain(e.message)));
  }
  function statusBadge(state){
    const waiting=['queued','running','pending','acknowledged'].includes(state);
    return badge(({pending:'待发布',acknowledged:'仓库已签收',succeeded:'已发布',partial:'部分完成'})[state]||results[state]||state||'待核实',
      state==='succeeded'?'ok':waiting?'':'warn');
  }
  function operation(target,ref){
    const panel=modal('分发进度',target.registry);
    panel.append(node('p','','正在查询原操作…'));
    let last='';
    const load=async()=>{
      if(!open(panel))return;
      try{
        const op=await request('get_operation',ref);
        if(!open(panel))return;
        if(!op.operation_id||ref.operation_id&&op.operation_id!==ref.operation_id)throw Error('无法核实原操作，请在分发记录中查看。');
        ref={operation_id:op.operation_id};
        const running=['queued','running','pending'].includes(op.status);
        const fingerprint=JSON.stringify([op.status,op.items,op.code,op.hint]);
        if(fingerprint!==last){
          last=fingerprint;
          const message=running?'正在发布。关闭窗口后，可在分发记录中继续查看。':
            op.status==='succeeded'?((op.intent==='withdraw'||target.intent==='withdraw')?'已撤回当前推荐。':'已发布到 Registry。')+'现有设备保持原版本。':explain(op.code)||op.hint||'未确认发布结果，请核对仓库回执。';
          panel.replaceChildren(stepsBar(node('h3','grow',op.application||target.application),statusBadge(op.status)),
            node('p','',message),node('div','idLine',node('small','','操作号'),node('code','grow',op.operation_id),copy(op.operation_id)));
          for(const item of op.items||[])panel.append(packageRow(item,item.previous));
        }
        if(running)setTimeout(load,2000);
        else{
          panel.querySelector('.dist-bottom')?.remove();
          const again=button('返回并刷新',()=>{$('picker').close();return refresh()},'normal','refresh');
          panel.append(node('div','dist-bottom',op.status==='unknown'?button('查询原操作',load,'normal','refresh'):null,again));
        }
      }catch(e){
        last='';
        displayError(panel,e);
        if(open(panel))panel.append(button('查询原操作',load,'normal','refresh'));
      }
    };
    return load();
  }
  async function start(group,withdraw=false){
    const intent=withdraw?'withdraw':'distribute';
    const first=group[0],scope=scopeOf(first);
    const release=withdraw?first.release_id:group.find(a=>a.candidate)?.candidate.release_id;
    scope.release_id=release;
    const panel=modal(withdraw?'预览撤回':'预览分发',first.registry);
    const inspect=async offer=>{
      panel.replaceChildren(node('p','hint','正在核对候选版本和关联 Bundle…'));
      try{
        const plan=await request('preview',{ref:offer.ref});
        if(!open(panel))return;
        if(plan.state!=='ready'||!plan.plan_ref||plan.approval!=='approved')
          throw Error(plan.hint||explain(plan.code)||'此计划尚未获准发布。');
        // Compare the exact artifacts that were selected. Never silently accept
        // another build if the registry changed between inspection and preview.
        const selected=(plan.items||[]).filter(r=>r.application===first.application&&r.kind===first.kind);
        if(plan.registry!==scope.registry||plan.application!==scope.application||!selected.length||
            plan.intent!==intent||plan.release_id!==release||plan.target!=='registry'||!selected.every(r=>group.some(a=>a.platform===r.platform&&a.arch===r.arch&&
              a.publisher===r.publisher&&(a.version||'')===(r.previous||'')&&
              (withdraw?a.can_withdraw&&a.release_id===release&&r.version===offer.previous_version&&!!r.sha256:
                a.candidate?.release_id===release&&a.candidate.version===r.version&&a.candidate.sha256===r.sha256))))
          throw Error('候选版本或目标已变化，请刷新页面后重新预览。');
        const bundles=uniqueValues(plan.items,i=>i.kind==='bundle'?i.application:null);
        const note=withdraw?'撤回当前推荐，恢复上个已核验版本。':bundles.length&&first.kind==='app'?'将一并发布关联 Bundle '+bundles.join('、')+'。':'';
        const confirm=button(withdraw?'确认撤回':'确认分发',async()=>{
          confirm.disabled=true;
          const ref={plan_ref:plan.plan_ref};
          panel.replaceChildren(node('p','hint','正在提交分发计划…'));
          try{
            const accepted=await request('apply',{...ref,confirm:true});
            if(!open(panel))return;
            return operation({...first,intent},accepted.operation_id?{operation_id:accepted.operation_id}:ref);
          }catch(e){
            if(!open(panel)||e===stale)return;
            panel.replaceChildren(node('p','guidance danger',explain(e.message)),
              node('p','','请先核对这次计划的受理情况，避免重复提交。'),
              button('查询原计划',()=>operation({...first,intent},ref),'normal','refresh'));
          }
        },'primary','box');
        panel.replaceChildren(stepsBar(node('h3','grow',first.application),badge(plan.items.length+' 个制品')),source(plan),
          node('p','dist-notice',note+'仅更新 '+plan.registry+'，不会安装或升级设备上的软件。'));
        for(const item of plan.items)panel.append(packageRow(item,item.previous||''));
        panel.append(node('div','dist-bottom',button('取消',()=>$('picker').close(),'normal'),confirm));
      }catch(e){displayError(panel,e)}
    };
    panel.append(node('p','hint','正在查询分发权限…'));
    try{
      if(!release)throw Error('缺少版本编号，请刷新页面后核对候选。');
      const offers=await request('options',{intent,target:'registry',...scope});
      if(!open(panel))return;
      const matches=offers.items.filter(o=>o.registry===scope.registry&&o.application===scope.application&&
        o.intent===intent&&o.kind===first.kind&&o.release_id===release&&o.target==='registry');
      if(!matches.length)throw Error(offers.hint||'没有可用的分发候选，请刷新页面或联系仓库管理员。');
      if(matches.length===1)return inspect(matches[0]);
      panel.replaceChildren(node('h3','','选择分发版本'));
      for(const o of matches)panel.append(itemName(o.title||o.application,
        [o.version,o.platforms?.join('、')].filter(Boolean).join(' · '),icon(first),()=>inspect(o),'resource'));
    }catch(e){displayError(panel,e)}
  }
  function row(group,canPublish){
    const missing=[...new Set(group.flatMap(r=>r.missing_platforms||[]))];
    const first=group[0],available=group.some(r=>r.candidate?.version&&!r.missing_platforms?.length);
    const action=()=>button('预览分发',()=>start(group),'normal','box');
    const reversible=canPublish&&first.release_id&&group.every(a=>a.can_withdraw&&a.release_id===first.release_id);
    function details(){
      const panel=modal(first.application,first.registry+' · '+kindLabel(first.kind));
      for(const r of group)panel.append(packageRow(r));
      if(reversible||available&&canPublish)panel.append(node('div','dist-bottom',
        reversible?button('撤回推荐',()=>start(group,true),'text danger'):null,available&&canPublish?action():null));
    }
    const title=itemName(first.application,kindLabel(first.kind)+' · '+first.publisher,icon(first),details);
    const platforms=uniqueValues(group,platform).join('、');
    const versionsNow=versions(group,r=>r.version);
    const next=versions(group,r=>r.candidate?.version);
    const target=[...new Set(group.flatMap(r=>r.dependents||[]))];
    const candidate=next?node('div','',badge(next,missing.length?'':'ok'),missing.length?
      node('small','','等待 '+missing.join('、')+' 制品'):target.length?node('small','','关联 '+target.join('、')):null):'—';
    return [title,platforms,versionsNow||'尚未发布',candidate,
      stepsBar(available&&canPublish?action():button('查看详情',details,'text','right'))];
  }
  function history(rows){
    setList(rows.map(op=>[itemName(op.application,op.operation_id,svg('cluster','directory-art'),
      ()=>operation(op,{operation_id:op.operation_id})),op.version||'—',op.intent==='withdraw'?'撤回推荐':'上架',formatTime(op.created),statusBadge(op.status),
      button('查看回执',()=>operation(op,{operation_id:op.operation_id}),'text','right')]),
      ['软件包 / 操作号','版本','变更','提交时间','状态','操作'],'尚无分发记录。','directory');
  }
  async function readAll(action,args,v){
    const result=await request(action,{view:'distribution',...args,limit:50});
    const seen=new Set();
    while(result.cursor){
      if(v!==revision)throw stale;
      if(seen.has(result.cursor))throw Error('目录已变化，请重新加载。');
      seen.add(result.cursor);
      const more=await request(action,{view:'distribution',...args,limit:50,cursor:result.cursor});
      result.items.push(...more.items);
      result.cursor=more.cursor;
    }
    return result;
  }
  async function show(v,application,records=false){
    const filter=application?{application}:{};
    empty('正在读取 Registry…');
    try{
      const data=await readAll('inspect',filter,v);
      if(v!==revision)return;
      if(!data.registries.length)return empty('暂无可见的 Registry。请联系站点管理员接入 Registry 并授权。');
      const select=node('select');
      select.setAttribute('aria-label','选择 Registry');
      options(select,data.registries.map(r=>[r.registry,r.title||r.registry]),data.items[0]?.registry||data.registries[0].registry);
      const counts=node('span','grow');
      const toggle=node('div','dist-tabs');
      const bar=node('div','dist-tools',node('label','dist-select',svg('box'),select),counts,toggle);
      appendOverview(bar);
      let filterMode=records?'history':'all',generation=0;
      const render=async()=>{
        const id=++generation,registry=select.value;
        const items=data.items.filter(i=>i.registry===registry);
        const groups=new Map();
        for(const r of items){
          const key=JSON.stringify([r.publisher,r.kind,r.application]);
          if(!groups.has(key))groups.set(key,[]);
          groups.get(key).push(r);
        }
        const packages=[...groups.values()];
        const candidates=packages.filter(g=>g.some(i=>i.candidate?.version));
        counts.textContent=packages.length+' 个软件包 · '+candidates.length+' 个候选更新';
        for(const b of toggle.children)b.setAttribute('aria-pressed',String(b.dataset.mode===filterMode));
        if(filterMode==='history'){
          $('listTitle').textContent='分发记录';
          $('count').textContent='';
          empty('正在读取分发记录…');
          try{
            const records=await readAll('history',{registry,...filter},v);
            if(v===revision&&id===generation)history(records.items.sort((a,b)=>b.created-a.created));
          }catch(e){if(v===revision&&id===generation&&e!==stale)empty(explain(e.message))}
          return;
        }
        $('listTitle').textContent=filterMode==='all'?'软件包':'候选更新';
        const active=filterMode==='all'?packages:candidates;
        const permitted=data.can_publish===true&&data.registries.find(r=>r.registry===registry)?.can_publish!==false;
        setList(active.map(group=>row(group,permitted)),['软件包 / 发布者','平台','已发布版本','候选版本','操作'],
          filterMode==='all'?'此仓库暂无可见的软件包。':'暂时没有候选更新。','directory dist-table');
      };
      if(records)toggle.remove();
      const modes=[['all','全部'],['update','有更新']];
      if(application)modes.push(['history','分发记录']);
      for(const [mode,title] of modes){
        const b=button(title,()=>{filterMode=mode;return render()},'');
        b.dataset.mode=mode;toggle.append(b);
      }
      select.onchange=safe(render);
      return render();
    }catch(e){if(v===revision&&e!==stale)empty(explain(e.message))}
  }
  return {show,applications,standalone};
})();
