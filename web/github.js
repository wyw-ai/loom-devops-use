// A redirect from GitHub does not carry a SameSite=Strict console session.
// Discard its query before browser_resume, then use the normal authenticated API.
let githubReturn=(()=>{
  if(location.pathname!=='/github/callback')return null;
  const params=new URLSearchParams(location.search);
  history.replaceState(null,'','/');
  if(params.has('error'))return {cancelled:true};
  if(params.get('setup_action')==='request')return {pending:true};
  const input={};
  for(const key of ['state','code','setup_action','installation_id']){
    if(!params.has(key))continue;
    if(params.getAll(key).length!==1)return {invalid:true};
    input[key]=params.get(key);
  }
  if(!/^[a-zA-Z0-9_-]{43}$/.test(input.state)||(!input.code&&!input.installation_id))return {invalid:true};
  if(input.installation_id!==undefined){
    if(!/^[1-9]\d*$/.test(input.installation_id)||!Number.isSafeInteger(Number(input.installation_id)))
      return {invalid:true};
    input.installation_id=Number(input.installation_id);
  }
  return input;
})();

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

function githubRepositoryChooser(input,account){
  // A prefilled URL here can only come from the authenticated directory.
  let selected=input.value;
  function selectedSource(){
    const fromApp=selected&&selected===input.value.trim();
    hint.hidden=!fromApp;
    account.hidden=!!fromApp;
  }
  function pick(url){
    selected=input.value=url;
    input.dispatchEvent(new Event('input',{bubbles:true}));
    input.focus();
  }
  const hint=node('div','gh-source',svg('shield'),'已从 GitHub App 选择');
  const choose=button('选择已授权仓库',()=>githubAppDialog({pick}),'text','branch');
  choose.setAttribute('aria-haspopup','dialog');
  // Keep the button outside the label so activating it never toggles the field.
  const row=node('div','github-repository');
  input.parentNode.before(row);
  row.append(input.parentNode,choose);
  row.after(hint);
  input.addEventListener('input',selectedSource);
  selectedSource();
}

function githubRepositories(repos,onChoose){
  const query=node('input'),matches=node('div','gh-repos'),count=node('small');
  query.type='search';query.placeholder='搜索仓库名称';query.autocomplete='off';
  query.setAttribute('aria-label',query.placeholder);
  count.setAttribute('aria-live','polite');
  function filter(){
    const term=query.value.trim().toLowerCase();
    const found=repos.filter(r=>r.full_name.toLowerCase().includes(term));
    count.textContent=term?'匹配 '+found.length+' 个仓库':'可读取 '+repos.length+' 个仓库';
    matches.replaceChildren();
    if(!found.length)matches.append(node('p','',term?'没有匹配的仓库':'暂无可读仓库。请在 GitHub 核对安装范围。'));
    let cursor=0;
    function more(){
      for(const repo of found.slice(cursor,cursor+30)){
        const name=node('span','grow',node('b','',repo.full_name),node('small','','默认分支 · '+repo.default_branch));
        const entry=button('',()=>onChoose('https://github.com/'+repo.full_name),'gh-repo');
        entry.replaceChildren(svg('folder'),name,svg('right'));
        matches.append(entry);
        cursor++;
      }
      if(cursor<found.length)matches.append(button('加载更多',e=>{e.currentTarget.remove();more()},'text more','down'));
    }
    more();
    matches.scrollTop=0;
  }
  query.oninput=filter;
  filter();
  return node('div','gh-directory',node('div','bar',node('h3','','选择仓库'),count),query,matches);
}

// Settings and the intake picker share the same fresh, site-scoped directory.
function githubAppDialog({callback,pick}={}){
  const dialog=$('picker'),body=picker('GitHub App 绑定',''),root=node('div','gh-settings');
  $('taskScope').textContent=pick?'选择来源':'设置';
  body.replaceChildren(root);
  const active=()=>dialog.open&&root.isConnected;
  function choose(url){
    dialog.close();
    if(!pick)return networkEditor('github_register',{repository:url});
    if($('editor').open)pick(url);
  }
  const reload=()=>request('status');
  function failure(message,retry=true){
    const detail=node('p','',message);
    detail.setAttribute('role','alert');
    root.replaceChildren(detail);
    if(retry)root.append(button('重新检查',reload,'normal','refresh'));
  }
  async function request(action,args={}){
    const pending=node('p','gh-wait',svg('refresh'),({
      start:'正在前往 GitHub…',finish:'正在确认 GitHub 授权…',disconnect:'正在解除绑定…'
    })[action]||'正在检查 GitHub App…');
    pending.setAttribute('role','status');
    root.replaceChildren(pending);
    try{
      const result=await call('github_app.'+action,args);
      if(!active())return;
      if(result.url)return githubRedirect(result);
      render(result);
    }catch(e){
      if(!active()||e===stale)return;
      const reason={
        denied:'当前账号没有 GitHub App 管理权限。请联系站点管理员。',
        github_configuration:'GitHub App 配置不完整。请联系站点管理员检查绑定服务和回调地址。',
        github_login_expired:'授权已过期。请重新检查后再次前往 GitHub。',
        github_authorization_pending:'正在等待组织批准。通过后请重新检查，并关联已有授权。',
        github_access_denied:'未能确认安装权限。请用获准访问该安装的 GitHub 账号重新授权。',
        github_unavailable:'暂时无法连接 GitHub。请稍后重试。'
      }[e.message];
      failure(reason||errorText[e.message]||'未能确认绑定状态，请稍后重试。',e.message!=='denied');
    }
  }
  function render(data){
    const {configured,connected,registration_required,can_manage,slug,owner,repositories=[]}=data;
    const status=connected?badge('已绑定','ok'):badge(configured?'未绑定':'未启用');
    const title=connected?owner:(slug||'站点授权');
    const info=node('div','grow',node('h3','',title),node('small','',connected?slug:location.host));
    root.replaceChildren(node('div','gh-account',node('span','mark',svg('branch')),info,status));
    if(!configured){
      root.append(node('p','','请联系站点管理员启用 GitHub App 绑定服务。公开仓库仍可直接通过地址接入。'),
        button('重新检查',reload,'normal','refresh'));
      return;
    }
    if(!can_manage&&!connected){
      root.append(node('p','','请联系站点管理员绑定 GitHub App。绑定后可在这里选择仓库。'),
        button('重新检查',reload,'normal','refresh'));
      return;
    }
    const existing=button(connected?'重新授权':'关联已有授权',()=>request('start',{existing:true}),'text');
    if(connected){
      const refresh=button('刷新仓库',reload,'text','refresh');
      const remove=button('解除绑定',()=>{
        if(confirm('解除本站与 '+owner+' 的绑定？后续将无法通过此授权读取仓库。已有部署继续运行，GitHub 上的安装会保留。'))
          return request('disconnect');
      },'text danger');
      const actions=node('div','gh-tools',refresh);
      if(can_manage)actions.append(existing,node('div','spacer'),remove);
      root.append(actions,githubRepositories(repositories,choose));
      return;
    }
    root.append(node('p','',registration_required?
      '为仓库所属账号创建专用的 GitHub App。要读取组织仓库，请填写组织名，再到 GitHub 确认并选择仓库。':
      '在 GitHub 选择允许本站读取的仓库。退出个人账号后，DevOps 仍可访问。'));
    const form=node('form','gh-bind');
    const organization=node('input');
    if(registration_required){
      organization.placeholder='留空则创建到个人账号';
      organization.autocomplete='off';organization.spellcheck=false;
      organization.maxLength=39;organization.pattern='[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*';
      form.append(node('label','','GitHub 组织名（可选）',organization));
    }
    const start=node('button','primary',registration_required?'创建并绑定 GitHub App':'前往 GitHub 绑定',svg('external'));
    form.append(node('div','gh-tools',start,registration_required?null:existing));
    form.onsubmit=safe(()=>request('start',organization.value.trim()?{organization:organization.value.trim()}:{}));
    root.append(form);
  }
  if(callback?.cancelled)failure('已取消 GitHub 授权。');
  else if(callback?.pending)failure('正在等待组织批准。通过后请重新检查，并关联已有授权。');
  else if(callback?.invalid)failure('授权回调不完整。请重新发起绑定。');
  else if(callback)request('finish',callback);
  else reload();
}

function githubAccessGuide() {
  const wizard = link('https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/github-use/REGISTER.md',
    'github-use 的 GitHub App 安装向导');
  const ci = link('https://github.com/wyw-ai/loom-devops-use/blob/main/docs/update-sources.md#server-ci',
    '接入主干 CI 签收');
  return node('details', 'github-guide', node('summary', '', 'GitHub 授权怎么选？'),
    node('p', '', node('b', '', '个人访问　'), '公开源码可直接读取。要临时读取其他私有仓库，可登录自己的 GitHub 账号，无需自建 GitHub App。请勿向 Agent 提供令牌或设备码。'),
    node('p', '', node('b', '', '站点访问　'), '在「设置 → GitHub App 绑定」授权，仓库或组织管理员批准后可直接选择仓库。自行配置服务请参阅',
      wizard, '。'),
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
          text.textContent = '需要个人授权时可在 RA 登录，或请站点管理员为当前身份启用个人登录。';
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
