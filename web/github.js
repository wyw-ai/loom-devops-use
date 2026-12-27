// A redirect from GitHub does not carry a SameSite=Strict console session.
// Discard its query before browser_resume, then use the normal authenticated API.
let githubReturn=(()=>{
  if(location.pathname!=='/github/callback')return history.state?.githubBinding?{recheck:true}:null;
  const params=new URLSearchParams(location.search);
  // A reload may check the binding again, but must never replay a one-time code.
  history.replaceState({githubBinding:true},'','/');
  if(params.has('error'))return {cancelled:true};
  if(params.get('setup_action')==='request')return {pending:true};
  const input={};
  for(const key of ['state','code','setup_action','installation_id']){
    if(!params.has(key))continue;
    if(params.getAll(key).length!==1)return {invalid:true};
    input[key]=params.get(key);
  }
  if(!/^[a-zA-Z0-9_-]{43}$/.test(input.state)||(!input.code&&!input.installation_id))return {invalid:true};
  if(input.code!==undefined&&!/^[a-zA-Z0-9_-]{1,256}$/.test(input.code))return {invalid:true};
  if(input.setup_action!==undefined&&!['install','update'].includes(input.setup_action))return {invalid:true};
  if(input.installation_id!==undefined){
    if(!/^[1-9]\d*$/.test(input.installation_id)||!Number.isSafeInteger(Number(input.installation_id)))
      return {invalid:true};
    input.installation_id=Number(input.installation_id);
  }
  return {input};
})();

// Consume the callback promptly, before fetching the site's paginated catalog.
async function githubFinish(input){
  $('restoring').textContent='正在确认 GitHub 授权…';
  try{
    const result=await call('github_app.finish',input);
    if(!result.url)return {result};
    $('restoring').textContent='正在前往 GitHub 继续绑定…';
    githubRedirect(result);
    return {redirecting:true};
  }catch(error){
    if(error===stale)throw error;
    return {error};
  }
}

function githubRedirect(result){
  const url=new URL(result.url);
  if(url.origin!=='https://github.com'||url.username||url.password||url.hash)
    throw Error('github_configuration');
  if(result.manifest){
    if(!/^\/(?:organizations\/[A-Za-z0-9-]+\/)?settings\/apps\/new$/.test(url.pathname))
      throw Error('github_configuration');
    const form=node('form'),manifest=node('input');
    form.method='post';form.action=url.href;
    manifest.type='hidden';manifest.name='manifest';
    manifest.value=JSON.stringify(result.manifest);
    form.append(manifest);document.body.append(form);form.submit();form.remove();
  }else{
    if(!/^\/apps\/[A-Za-z0-9-]+\/installations\/new$/.test(url.pathname)&&url.pathname!=='/login/oauth/authorize')
      throw Error('github_configuration');
    location.assign(url.href);
  }
}

// Keep URL checks in sync with the importer. Never send or remember credentials,
// extra paths, or query parameters entered in place of a repository URL.
function githubRepositoryName(value){
  const match=/^https:\/\/github\.com\/([a-z0-9][a-z0-9-]{0,38})\/([a-z0-9._-]{1,104})\/?$/i.exec(value.trim());
  if(!match)return '';
  const [,owner,raw]=match,name=raw.replace(/\.git$/i,'');
  if(owner.endsWith('-')||owner.includes('--')||!name||name.length>100||['.','..'].includes(name)||/\.git$/i.test(name))return '';
  return owner+'/'+name;
}

function githubScopeLink(url){
  if(!/^https:\/\/github\.com\/(?:organizations\/[a-z0-9-]+\/)?settings\/installations\/[1-9]\d*$/i.test(url))return null;
  return link(url,'管理仓库范围');
}

const githubApproval='正在等待组织批准。通过后请在对应的组织下关联已有授权。';
function githubBindingProblem(callback){
  if(callback?.cancelled)return '已取消 GitHub 授权。';
  if(callback?.invalid)return '授权回调不完整。请重新发起绑定。';
  if(callback?.pending)return githubApproval;
  if(!callback?.error)return '';
  const code=callback.error.message;
  return ({
    denied:'当前账号没有 GitHub App 管理权限。请联系站点管理员。',
    github_configuration:'GitHub App 配置不完整。请联系站点管理员检查绑定服务和回调地址。',
    github_https_required:'请通过本站的 HTTPS 地址打开管理台，再到「设置」绑定 GitHub App。',
    github_origin_mismatch:'本站已在其他地址注册 GitHub App。请从首次注册时使用的管理台地址打开「设置」。',
    github_login_expired:'授权已过期。请重新检查后再次前往 GitHub。',
    github_authorization_pending:githubApproval,
    github_access_denied:'未能确认安装权限。请用获准访问该安装和仓库的 GitHub 账号重新授权。',
    github_unavailable:'暂时无法连接 GitHub。请稍后重试。'
  })[code]||errorText[code]||'未能确认绑定状态，请稍后重试。';
}

// Only the validated repository URL and form type survive a trip to GitHub.
// Never serialize the editor, session reference, plan, or callback parameters.
const githubDraftSlot='loom.github-intake';
function clearGithubDraft(){
  try{sessionStorage.removeItem(githubDraftSlot)}catch{}
}
function saveGithubDraft(){
  const repository=namedFields().repository.value.trim();
  if(!githubRepositoryName(repository))return;
  sessionStorage.setItem(githubDraftSlot,JSON.stringify({
    repository,publish:$('action').value==='publish_github',expires:Date.now()+20*60*1000
  }));
}
function takeGithubDraft(){
  try{
    const saved=sessionStorage.getItem(githubDraftSlot);
    if(!saved)return;
    clearGithubDraft();
    const draft=JSON.parse(saved);
    if(draft.expires>Date.now()&&githubRepositoryName(draft.repository))return draft;
  }catch{} // Unavailable storage or invalid data must not interrupt the callback.
}

async function githubResume(callback){
  const draft=takeGithubDraft();
  if(!draft||draft.publish&&!choices.onboarding)return githubAppDialog({callback});
  history.replaceState(null,'');
  // Request fresh options and leave preview and publishing to the operator.
  if(draft.publish)githubEditor();
  else{
    const opening=networkEditor('github_register'),version=formVersion;
    await opening;
    if(version!==formVersion)return;
  }
  const {repository}=namedFields();
  if(!$('editor').open||!repository||repository.readOnly)return;
  repository.value=draft.repository;
  repository.dispatchEvent(new Event('input',{bubbles:true}));
  const issue=githubBindingProblem(callback);
  const note=node('p','gh-return',issue||'已恢复仓库地址，请核对其他设置后再预览。');
  note.setAttribute('role',issue?'alert':'status');
  repository.parentNode.before(note);
}

function githubRepositoryAccess(input,account){
  const hint=node('div','gh-source');
  hint.id='githubSource';
  hint.setAttribute('role','status');
  input.setAttribute('aria-describedby',hint.id);
  input.autocomplete='off';input.autocapitalize='none';input.spellcheck=false;
  input.parentNode.after(hint);
  let timer,version=0;
  const active=()=>input.isConnected&&$('editor').open;
  function show(tone,message,...actions){
    const icon=tone==='ok'?'shield':tone==='gh-wait'?'refresh':'branch';
    hint.className='gh-source '+tone;
    hint.replaceChildren(node('div','gh-note',svg(icon),message));
    const tools=actions.filter(Boolean);
    if(tools.length)hint.append(node('div','gh-tools',...tools));
    account.hidden=tone==='ok';
  }
  function manage(owner,id){
    githubAppDialog({owner,id,onClose:check});
  }
  function report(result,name){
    const owner=name.split('/')[0];
    const {state,private:isPrivate,commit,can_manage,id,settings_url}=result;
    if(result.repository?.toLowerCase()!==name.toLowerCase())throw Error('github_unavailable');
    if(state==='public'||state==='authorized'){
      const proof=/^[0-9a-f]{40}$/i.test(commit)?' · 默认分支 '+commit.slice(0,8):'';
      const visibility=isPrivate?'私有仓库':isPrivate===false?'公开仓库':'仓库';
      const label=state==='public'?'公开仓库 · 可直接读取':
        visibility+' · 已匹配 '+owner+' 的 GitHub App 授权';
      return show('ok',label+proof);
    }
    const message={
      unmatched:'未匹配到 '+owner+' 的授权。请核对地址。若是私有仓库，请绑定所属的个人账号或组织。',
      scope:'已绑定 '+owner+'，但无法读取此仓库。请核对地址、GitHub 安装范围和组织审批状态。'+
        (result.scope==='legacy'?'原授权需重新授权后才会跟随 GitHub 的安装范围。':''),
      disconnected:owner+' 的授权未连接。请继续安装或关联已有授权。',
      pending:githubApproval
    }[state];
    if(!message)throw Error('github_unavailable');
    const scope=can_manage!==false&&state==='scope'&&githubScopeLink(settings_url);
    if(scope)scope.onclick=()=>window.addEventListener('focus',()=>{
      if(scope.isConnected&&active())check();
    },{once:true});
    const action=state==='unmatched'?'去绑定 GitHub App':state==='disconnected'?'重新连接':'检查授权';
    const manageButton=can_manage!==false&&button(action,()=>manage(owner,id),'text');
    if(manageButton)manageButton.setAttribute('aria-haspopup','dialog');
    show('warn',message+(can_manage===false?' 请联系站点管理员。':''),scope,manageButton,retry());
  }
  const retry=()=>button('重新检查',check,'text','refresh');
  async function check(){
    clearTimeout(timer);
    timer=null;
    const current=++version,repository=input.value.trim(),name=githubRepositoryName(repository);
    if(!active()||!repository)return;
    if(!name)return show('warn',errorText.invalid_github_url);
    const fresh=()=>active()&&current===version&&input.value.trim()===repository;
    show('gh-wait','正在检查仓库读取权限…');
    try{
      const result=await call('github_app.check',{repository});
      if(fresh())report(result,name);
    }catch(e){
      if(!fresh()||e===stale)return;
      const state={github_app_required:'unmatched',github_app_scope:'scope',
        github_app_disconnected:'disconnected',github_authorization_pending:'pending'}[e.message];
      if(state)return report({state,repository:name},name);
      const message={github_unavailable:'GitHub 暂时不可用，请稍后重试。',
        github_timeout:'检查仓库超时，请稍后重试。',denied:'当前账号无权检查站点授权，请联系站点管理员。'}[e.message];
      show('warn',message||errorText[e.message]||'暂时无法检查仓库，请稍后重试。',retry());
    }
  }
  input.addEventListener('input',()=>{
    version++;
    clearTimeout(timer);
    hint.replaceChildren();
    account.hidden=false;
    timer=input.value.trim()?setTimeout(check,420):null;
  });
  input.addEventListener('blur',()=>{if(timer)check()});
  if(input.value)check();
}

function githubAppDialog({callback,owner,id,onClose}={}){
  const dialog=$('picker'),body=picker('GitHub App 绑定',''),root=node('div','gh-settings');
  dialog.addEventListener('close',()=>{
    if(history.state?.githubBinding)history.replaceState(null,'');
    onClose?.();
  },{once:true});
  $('taskScope').textContent='设置';
  body.replaceChildren(root);
  if(!onClose)body.prepend(builds.settingsTabs('github'));
  const active=()=>dialog.open&&root.isConnected;
  const reload=()=>request('status');
  function failure(message){
    const detail=node('p','',message);
    detail.setAttribute('role','alert');
    root.replaceChildren(detail,button('重新检查',reload,'normal','refresh'));
  }
  async function request(action,args={}){
    const pending=node('p','gh-wait',svg('refresh'),({
      start:'正在前往 GitHub…',disconnect:'正在解除绑定…'
    })[action]||'正在检查 GitHub App…');
    pending.setAttribute('role','status');
    root.replaceChildren(pending);
    try{
      const result=await call('github_app.'+action,args);
      if(!active())return;
      if(result.url){
        if(onClose){
          try{saveGithubDraft()}
          catch{
            if(!confirm('浏览器无法暂存仓库地址，返回后需重新填写。继续前往 GitHub？'))return reload();
          }
        }
        return githubRedirect(result);
      }
      render(result);
    }catch(error){
      if(!active()||error===stale)return;
      clearGithubDraft();
      failure(githubBindingProblem({error}));
    }
  }
  function card(auth,admin){
    const {id,owner,kind,slug,connected,scope,settings_url}=auth;
    const type={organization:'组织',personal:'个人账号'}[kind]||'GitHub 账号';
    const name=owner||slug||type;
    const info=node('div','grow',node('h3','',name),
      node('small','',[type,owner&&slug].filter(Boolean).join(' · ')));
    const title=node('div','gh-account',node('span','mark',svg(kind==='organization'?'flow':'branch')),info,
      connected?badge('已绑定','ok'):badge('未绑定','warn'));
    const row=node('section','gh-card',title);
    row.setAttribute('aria-label',name);
    if(scope==='legacy')row.append(node('p','','沿用原有仓库范围。重新授权后将跟随 GitHub 上的安装范围。'));
    if(!admin)return row;
    const tools=node('div','gh-tools');
    if(connected){
      const scopeLink=githubScopeLink(settings_url);
      if(scopeLink)tools.append(scopeLink);
    }else tools.append(button('继续安装',()=>request('start',{id}),'text','external'));
    tools.append(button(connected?'重新授权':'关联已有授权',()=>request('start',{id,existing:true}),'text'));
    if(connected)tools.append(node('div','spacer'),button('解除绑定',()=>{
      if(confirm('解除本站与 '+name+' 的绑定？后续将无法通过此授权读取仓库。其他授权、已有部署和 GitHub 上的安装会保留。'))
        return request('disconnect',{id});
    },'text danger'));
    row.append(tools);
    return row;
  }
  function addAuthorization(prefill){
    const org=node('input');
    org.placeholder='例如 acme';org.value=prefill||'';
    org.autocomplete='off';org.autocapitalize='none';org.spellcheck=false;
    org.maxLength=39;org.required=true;org.pattern='[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*';
    const submit=node('button','primary','添加组织授权',svg('external'));
    const form=node('form','gh-bind',node('label','','GitHub 组织名',org),submit);
    form.onsubmit=safe(()=>request('start',{organization:org.value.trim()}));
    const personal=button('添加个人授权',()=>request('start'),'normal','plus');
    const steps=node('details','gh-steps',node('summary','','如何在 GitHub 完成授权？'),
      node('ol','',node('li','','在仓库所属的个人账号或组织下创建 GitHub App。组织仓库请由组织所有者操作。'),
        node('li','','建议在 GitHub 选择「Only select repositories」，勾选所需仓库，再点「Install」。'),
        node('li','','点击「Authorize」确认身份。需要审批时，请等待组织批准后再关联已有授权。')));
    return node('div','gh-add',node('div','bar',node('h3','','添加授权'),personal),
      form,node('p','','组织授权会直接在该组织下创建 GitHub App，请由组织所有者操作。'),steps);
  }
  function render(data){
    const {configured,can_manage,external,authorizations=[]}=data;
    if(!configured){
      root.replaceChildren(badge('无权限'),
        node('p','','当前账号无权查看本站的 GitHub App 绑定。请联系站点管理员核对权限。公开仓库仍可直接填写地址。'),
        button('重新检查',reload,'normal','refresh'));
      return;
    }
    const intro=node('p','','创建或重新授权后，本站对安装范围内的仓库内容和元数据有只读权限。之后在 GitHub 增减仓库，本站权限会随之变化。');
    root.replaceChildren(intro);
    if(external)root.append(node('p','','本站使用外部 GitHub 授权服务。请联系站点管理员添加其他账号或组织。'));
    if(onClose)root.append(node('p','','离开本站前只暂存仓库地址。授权返回后请重新填写其他设置。'));
    const records=authorizations.filter(a=>!a.registration_required);
    const matched=records.find(a=>a.id===id||owner&&a.owner?.toLowerCase()===owner.toLowerCase());
    const add=can_manage&&(!external||authorizations.some(a=>a.registration_required))&&addAuthorization(matched?'':owner);
    if(!matched&&owner&&add)root.append(add);
    const header=node('div','bar',node('h3','','站点授权'),button('重新检查',reload,'text','refresh'));
    root.append(header);
    if(!records.length)root.append(node('p','','未绑定。公开仓库可直接粘贴地址。'));
    if(matched)root.append(card(matched,can_manage));
    for(const auth of records)if(auth!==matched)root.append(card(auth,can_manage));
    if(!can_manage)root.append(node('p','','请联系站点管理员绑定 GitHub App 或调整授权。'));
    else if(add&&!add.isConnected)root.append(add);
    if(onClose)root.append(button('返回表单',()=>dialog.close(),'normal'));
  }
  const issue=githubBindingProblem(callback);
  if(issue)failure(issue);
  else if(callback?.result)render(callback.result);
  else reload();
}

function githubAccessGuide() {
  const wizard = link('https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/github-use/REGISTER.md',
    'github-use 的 GitHub App 安装向导');
  const ci = link('https://github.com/wyw-ai/loom-devops-use/blob/main/docs/update-sources.md#server-ci',
    '接入主干 CI 签收');
  return node('details', 'github-guide', node('summary', '', 'GitHub 授权怎么选？'),
    node('p', '', node('b', '', '站点访问　'), '可在「设置 → GitHub App 绑定」添加个人或组织授权，由仓库或组织管理员在 GitHub 维护仓库范围。粘贴地址后自动匹配授权。独立配置服务请参阅',
      wizard, '。'),
    node('p', '', node('b', '', '个人访问　'), '公开源码可直接读取。要临时读取其他私有仓库，可登录自己的 GitHub 账号，无需自建 GitHub App。请勿向 Agent 提供令牌或设备码。'),
    node('p', '', node('b', '', '沿用 CI　'), '没有 GitHub App 时，支持 CI 交付的服务也可请管理员', ci,
      '。站点只检查已签收的构建，发布仍需确认。'));
}

// Optional account controls. Only an authenticated browser can start the device flow.
window.githubLogin = async function githubLogin(root) {
  const epochAtOpen = epoch;
  let timer, deviceCode;
  function active() { return epochAtOpen === epoch && root.isConnected && root.closest('dialog')?.open !== false; }
  async function show(action = 'status', input = {}) {
    clearTimeout(timer);
    try {
      const res = await call('github.' + action, input);
      if (!active()) return;
      const text = document.createElement('span');
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'secondary';
      root.replaceChildren(text);
      if (res.mode === 'installation') {
        text.textContent = 'GitHub App 安装授权由站点管理员维护。个人访问请联系管理员配置独立账号。';
        return;
      }
      if (res.authenticated) {
        deviceCode = '';
        text.textContent = '个人 GitHub · ' + (res.login || '已连接');
        button.textContent = '断开连接';
        button.onclick = () => {
          if (confirm('断开这个 GitHub 账号？后续需要个人授权的私有仓库将无法刷新。')) show('logout');
        };
      } else if (res.user_code || res.pending) {
        if (res.user_code) deviceCode = res.user_code;
        if (deviceCode) {
          const link = document.createElement('a');
          link.href = 'https://github.com/login/device';
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = '前往 GitHub 授权';
          text.textContent = '在 GitHub 输入设备码 ' + deviceCode + '  ';
          text.append(link);
        } else {
          text.textContent = '等待 GitHub 确认个人授权…';
        }
        timer = setTimeout(() => { if (active()) show('poll'); }, Math.max(5, res.interval || 5) * 1000);
        return;
      } else {
        deviceCode = '';
        if (!res.methods?.includes('device')) {
          text.className = 'gh-optional';
          text.textContent = '读取私有仓库，可在「设置 → GitHub App 绑定」授权，或在 RA 登录个人 GitHub 账号。';
          return;
        }
        text.textContent = '可选 · 使用个人账号读取其他仓库';
        button.textContent = '连接 GitHub';
        button.onclick = () => { button.disabled = true; show('login', {method:'device'}); };
      }
      root.append(button);
    } catch (error) {
      if (!active()) return;
      deviceCode = '';
      root.textContent = errorText[error.message] || '个人 GitHub 连接暂不可用，仍可添加公开仓库。';
      const retry = document.createElement('button');
      retry.type = 'button'; retry.textContent = '重新检查'; retry.onclick = () => show();
      root.append(retry);
    }
  }
  await show();
};
