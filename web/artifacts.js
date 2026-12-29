'use strict';
// Inventory views are scoped by the manager. The release snapshot is always
// authoritative, even if the application's source or recommended version moves.
const artifacts=(()=>{
  const tabs={artifacts:'全部制品',releases:'版本',distribution:'分发管理',history:'分发记录',storage:'存储管理'};
  const labels={artifacts:'按应用、文件、平台或摘要查找构建结果。',releases:'核对每个版本的出处、制品和使用位置。',
    distribution:'管理文件公开下载和 Registry 推荐版本。更改分发状态不会更新设备。',history:'按渠道查看发布、撤回和签收结果。',
    storage:'统计当前账号可见的制品及已知大小，按存储位置汇总。'};
  const channels={deployment:'部署',registry:'Registry',download:'下载中心'};
  const kinds={image:'镜像',docker:'镜像',file:'文件',bundle:'Bundle',app:'OIApp',oiapp:'OIApp',archive:'压缩包',static:'静态文件',native:'本机服务'};
  const backend=name=>({site:'本站',manager:'管理器',local:'本地存储',registry:'OI Registry',docker:'Docker',executor:'执行节点'})[name]||name||'未记录';
  const inspect=args=>call('interaction.inspect',args);
  const platform=row=>[row.platform,row.arch].filter(Boolean).join(' / ')||'—';
  const identifier=row=>shortVersion(row.revision)||row.release_id;
  const delivery=row=>(row.delivery||[]).map(t=>channels[t]||t).join('、')||'—';
  const usage=row=>row.used_by?.join('、')||'暂无引用';
  const active=panel=>panel.isConnected&&$('picker').open;
  const safeValue=s=>s||'—';
  const error=e=>errorText[e.message]||e.message;
  const modeButton=(label,selected,onclick)=>{
    const b=button(label,onclick,'');
    b.setAttribute('aria-pressed',String(selected));
    return b;
  };
  function status(row){
    if(row.state==='retired'&&row.delivery.includes('registry'))return badge('已撤回');
    if(row.recommended&&row.state==='ready')return badge('当前推荐','ok');
    const state={ready:['可用','ok'],candidate:['候选','working'],retired:['已停用',''],unverified:['待核验','warn']}[row.state];
    return badge(...(state||['待核验','warn']));
  }
  function verification(file){
    return file.verified?badge('已核验','ok'):badge('待核验','warn');
  }
  function address(file){
    if(file.available===false)return badge('已停用');
    if(file.download_url)return builds.visibility(file);
    if(file.withdrawn)return badge('已撤回');
    if(!file.verified)return verification(file);
    if(file.target==='registry'||file.backend==='registry')return file.published?badge('已上架','ok'):badge('未上架');
    return verification(file);
  }
  function digest(file,full=false){
    return file.sha256?builds.digest(file,full):node('small','','未记录摘要');
  }
  function downloadTools(file,reload){
    if(!file.download_url||file.available===false)return null;
    return builds.fileTools({...file,url:file.download_url},file.release_id,{application:file.application,reload});
  }
  function fileDetails(file,reload,release){
    const panel=builds.modal(file.name,file.application+' · '+identifier(file));
    panel.append(stepsBar(address(file),node('span','spacer'),node('small','',backend(file.backend))),
      pairs({'制品编号':file.artifact_id,'类型':kinds[file.kind]||file.kind,'平台':platform(file),'大小':builds.size(file.size),
        'Release':file.release_id,'版本':file.revision,'源码提交':file.commit,'构建编号':file.build_ids?.length?file.build_ids:file.build_id,'构建节点':file.builder,
        '构建仓库':repositoryLink(file.builder_repository,file.commit),'构建记录':file.run_id,'操作号':file.operation_id,'Registry':file.registry,'使用位置':usage(file)}),
      node('h3','','SHA-256'),digest(file,true));
    if(!file.verified)panel.append(node('p','build-warning','历史构建证据不完整，无法核验这份制品。'));
    if(file.withdrawn)panel.append(node('p','hint',file.target==='registry'?'已撤回推荐，已安装的设备保持原版本。':'公开链接已撤销，已下载的文件不受影响。'));
    if(file.trigger_sha256)panel.append(pairs({'触发制品摘要':file.trigger_sha256}));
    const tools=downloadTools(file,reload);
    if(tools)panel.append(tools);
    if(file.release_id)panel.append(button('查看所属版本',()=>release?
      releaseDetails(release,reload):openRelease(file.application,file.release_id,reload),'text','box'));
  }
  function releaseDetails(row,reload){
    const panel=builds.modal('版本 · '+identifier(row),row.application);
    panel.append(stepsBar(status(row),node('span','grow'),node('small','',delivery(row))),
      pairs({'Release':row.release_id,'版本':row.revision,'创建时间':formatTime(row.created),
        '提交':row.commit!==row.origin?.commit?row.commit:null,'使用位置':usage(row),'Registry':row.registry}),
      node('h3','','版本出处'),row.repository?
        pairs({'仓库':repositoryLink(row.repository,row.commit)||row.repository,'发布者':row.publisher}):originView(row.origin));
    if(row.state==='unverified')panel.append(node('p','build-warning','该版本缺少完整的构建或签收证据，请先核实来源。'));
    if(row.dependencies?.length&&!row.origin?.dependencies){
      const entries=node('div','dist-members');
      for(const d of row.dependencies)entries.append(node('div','dist-member',node('span','',d.application),
        node('b','',d.revision),d.platform?node('small','',platform(d)):null,d.sha256?digest(d):null));
      panel.append(node('h3','','固定依赖 · '+row.dependencies.length),entries);
    }
    if(row.runtime_dependencies?.length){
      const bindings=node('div','dist-members');
      for(const d of row.runtime_dependencies)bindings.append(node('div','dist-member',
        node('span','',d.name),node('b','',d.ref),node('small','',[d.environment,d.deployment].filter(Boolean).join(' · '))));
      panel.append(node('h3','','当前运行依赖'),bindings);
    }
    panel.append(node('h3','','版本制品 · '+row.artifacts.length));
    if(!row.artifacts.length)panel.append(node('p','hint','没有可核对的制品记录。'));
    for(const file of row.artifacts){
      const tools=downloadTools(file,reload);
      const card=node('section','build-file',stepsBar(itemName(file.name,platform(file),null,
        ()=>fileDetails(file,reload,row)),address(file)),digest(file),tools);
      panel.append(card);
    }
    const actions=stepsBar();
    if(row.delivery.includes('deployment')&&row.state==='ready'&&can('deploy')&&can('get_operation')){
      actions.append(button('发布到环境',()=>{
        $('picker').close();
        return changeOptions('reuse',{application:row.application,release_id:row.release_id},{release:row.release_id});
      },'primary','right'));
    }
    if(row.delivery.includes('registry')&&distribution.applications().includes(row.application)){
      actions.append(button('管理 Registry 分发',()=>{
        $('picker').close();
        return showPage('project',row.application,'distribution');
      },'normal','box'));
    }
    if(actions.children.length)panel.append(actions);
  }
  async function openRelease(application,release_id,reload=refresh){
    const panel=builds.modal('版本与制品',application);
    panel.append(node('p','hint','正在核对版本记录…'));
    try{
      const data=await inspect({view:'releases',application,release_id,limit:1});
      if(!active(panel))return;
      const row=data.items.find(r=>r.release_id===release_id&&r.application===application);
      if(!row)throw Error('未找到对应版本，请刷新后核对。');
      releaseDetails(row,reload);
    }catch(e){if(active(panel)&&e!==stale)panel.replaceChildren(node('p','guidance danger',error(e)))}
  }
  function displayStorage(data){
    const {artifacts,bytes,backends}=data.storage;
    $('listTitle').textContent='存储位置';
    setList(backends.map(b=>[backend(b.backend),b.count,builds.size(b.bytes),b.unknown_size||0]),
      ['存储位置','制品数量','已知大小','大小未知的制品'],'暂无可见制品。','directory');
    $('subtitle').textContent='当前可见 '+artifacts+' 份可用制品，已知大小合计 '+builds.size(bytes)+'。同一存储位置按摘要去重。';
  }
  function display(data,view,reload){
    const rows=data.items;
    if(view==='releases'){
      setList(rows.map(r=>{
        const open=()=>releaseDetails(r,reload);
        const variants=uniqueValues(r.artifacts,platform).filter(s=>s!=='—');
        return [itemName(identifier(r),r.application,mark({project:r.application}),open),
          node('div','',r.artifacts.length+' 份制品',node('small','',variants.join('、'))),status(r),
          node('div','',delivery(r),node('small','',usage(r))),formatTime(r.created),button('查看版本',open,'text','right')];
      }),['版本 / 应用','制品 / 平台','版本状态','交付方式 / 使用位置','创建时间','操作'],'暂无匹配的版本。','build-table');
    }else if(view==='deliveries'){
      setList(rows.map(r=>{
        const open=()=>{
          const panel=builds.modal(r.name,r.application+' · 下载中心');
          panel.append(pairs({'操作号':r.operation_id,'Release':r.release_id,'操作':r.intent==='withdraw'?'撤销发布':'公开下载',
            '时间':formatTime(r.created),'状态':results[r.status]||r.status}),digest(r,true),
            button('查看所属版本',()=>openRelease(r.application,r.release_id,reload),'text','box'));
        };
        return [itemName(r.name,r.application,mark({project:r.application}),open),r.intent==='withdraw'?'撤销发布':'公开下载',
          formatTime(r.created),badge(results[r.status]||r.status,r.status==='succeeded'?'ok':'warn'),button('查看回执',open,'text','right')];
      }),['文件 / 应用','变更','提交时间','状态','操作'],'尚无下载中心分发记录。','build-table');
    }else{
      setList(rows.map(f=>{
        const open=()=>fileDetails(f,reload);
        return [itemName(f.name,[f.application,identifier(f)].filter(Boolean).join(' · '),mark({project:f.application}),open),
          node('div','',kinds[f.kind]||safeValue(f.kind),node('small','',platform(f))),digest(f),
          node('div','',builds.size(f.size),node('small','',backend(f.backend))),address(f),button('查看制品',open,'text','right')];
      }),['制品 / 应用版本','类型 / 平台','SHA-256','大小 / 存储','状态','操作'],'暂无匹配的制品。','build-table');
    }
    $('count').textContent=String(data.total);
  }
  function inventory(v,view,application,target){
    const storage=view==='storage';
    const input=node('input'),app=node('select'),search=node('label','entry',svg('search'),input);
    input.type='search';input.placeholder=view==='releases'?'搜索应用、版本或提交':'搜索文件、版本或摘要';
    input.setAttribute('aria-label',input.placeholder);
    app.setAttribute('aria-label','按应用筛选');
    const keys=new Set([...projectRows().map(p=>p.project),...distribution.applications()]);
    options(app,[['','全部应用'],...[...keys].sort().map(k=>[k,k])],'');
    const reset=button('清除筛选',()=>{app.value=input.value='';return change()},'text');
    const toolbar=node('div','artifact-tools',search,application?null:app,reset);
    if(!storage)appendOverview(toolbar);
    let generation=0,timer;
    const stack=[''];
    function change(delay=0){
      generation++;
      clearTimeout(timer);
      stack.length=1;
      reset.disabled=!input.value&&!app.value;
      $('count').textContent='';
      empty('正在读取…');
      if(delay)timer=setTimeout(load,delay);
      else return load();
    }
    async function load(){
      if(v!==revision)return;
      const cursor=stack.at(-1),id=++generation,scope=application||app.value,query=input.value.trim();
      const args={view:storage?'artifacts':view,limit:storage?1:20,...(cursor?{cursor}:{}),
        ...(scope?{application:scope}:{}),...(query?{query}:{}),...(target?{target}:{})};
      try{
        const data=await inspect(args);
        if(v!==revision||id!==generation)return;
        if(storage)return displayStorage(data);
        display(data,view,()=>change());
        const next=data.cursor;
        if(next||cursor){
          const prev=button('上一页',()=>{stack.pop();return load()},'text');
          const more=button('下一页',()=>{stack.push(next);return load()},'text');
          prev.disabled=!cursor;more.disabled=!next||stack.includes(next);
          $('list').append(node('div','line build-pager',prev,node('small','','第 '+stack.length+' 页'),more));
        }
      }catch(e){
        if(v===revision&&id===generation&&e!==stale){
          empty(error(e));
          $('count').textContent='';
        }
      }
    }
    input.oninput=()=>change(220);
    app.onchange=()=>change();
    return change();
  }
  function show(v,section,application,channel=locationView.section){
    if(!application){
      heading('制品仓库',labels[section],tabs[section]);
      setSections(tabs,true);
    }
    if(section==='distribution'||section==='history'){
      const records=section==='history';
      const registry=application?distribution.applications().includes(application):!!distribution.applications().length;
      const downloads=!application||projectRows().some(r=>r.project===application&&r.build_only);
      const files=!registry||channel==='download';
      if(registry&&downloads){
        const pick=mode=>{
          if(!application)return showPage('artifacts',section,mode);
          // The selected channel refines this application tab only.
          $('overview').replaceChildren();
          $('count').textContent='';
          return show(++revision,section,application,mode);
        };
        appendOverview(node('div','dist-tabs channel-tabs',
          modeButton('OI Registry',!files,()=>pick('registry')),modeButton('公开下载',files,()=>pick('download'))));
      }
      if(!files)return distribution.show(v,application,records);
      $('listTitle').textContent=records?'下载中心分发记录':'下载文件';
      return inventory(v,records?'deliveries':'artifacts',application,records?null:'download');
    }
    return inventory(v,section,application);
  }
  return {tabs,show,openRelease};
})();
