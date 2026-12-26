function githubAccessGuide() {
  const wizard = link('https://github.com/wyw-ai/loom-oi-apps/blob/main/apps/github-use/REGISTER.md',
    'github-use 的 GitHub App 安装向导');
  const ci = link('https://github.com/wyw-ai/loom-devops-use/blob/main/docs/update-sources.md#server-ci',
    '接入主干 CI 签收');
  return node('details', 'github-guide', node('summary', '', 'GitHub 授权怎么选？'),
    node('p', '', node('b', '', '个人访问　'), '公开源码可直接读取。私有仓库和工作流产物请连接自己的 GitHub 账号，无需自建 GitHub App。请勿向 Agent 提供令牌或设备码。'),
    node('p', '', node('b', '', '无人值守更新　'), '站点需要直接读取仓库时，请联系仓库或组织管理员，按',
      wizard, '创建并安装应用，只选所需仓库，再由站点管理员绑定。个人登录无法代替安装授权。'),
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
          text.textContent = '公开源码可直接读取。个人授权可在已绑定的 RA 完成。若要在此登录，请站点管理员为当前身份启用 github-use 设备授权。';
          return;
        }
        text.textContent = '公开源码免登录，私有仓库和工作流产物需个人授权';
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
