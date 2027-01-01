// Run through test_onboard_ui.py. Serve the real document and intercept every request.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { chromium } = require(process.env.LOOM_PLAYWRIGHT_MODULE || 'playwright');
const html = readFileSync(0, 'utf8');
const origin = 'http://127.0.0.1:8585';
const base = {
  environment: 'west', host: 'west', base: true, purpose: '测试', capacity: 8,
  used: 0, remaining: 8, revision: 0, paused: false, offline: false,
  domains: ['*.example.com'], dockerfile: true,
};
const repo = {
  repository: 'https://github.com/example/hello', project: 'hello',
  kind: 'static', commit: '0123456789'.repeat(4), port: 80,
};
const domain = 'hello.example.com';
const service = {environment: base.environment, deployment: 'dep-hello', name: 'git-hello'};
const job = {...service, project: repo.project, operation_id: 'op-hello', action: 'publish'};
const deployed = {
  ...service, kind: 'deployment', project: repo.project, state: 'running',
  domains: [domain], ingress_status: 'pending', ingress: [{domain, path: '/'}],
};

async function mockSite(page,scenario) {
  const calls = [], errors = [];
  const inputs = action => calls.filter(c => c.action === action).map(c => c.input);
  const environments = new Map([[base.environment, base]]);
  let published = false, registered = false, user;
  let settings={build_provider:'devops',branch:'HEAD'};
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', async route => {
    const request = route.request();
    if (request.url() === origin + '/' && request.method() === 'GET') {
      return route.fulfill({contentType: 'text/html; charset=utf-8', body: html});
    }
    if (request.url() !== origin + '/v1/call' || request.method() !== 'POST') {
      errors.push('unexpected request ' + request.url());
      return route.abort();
    }
    const {action, input} = request.postDataJSON();
    calls.push({action, input});
    const reply = (json, status = 200) => route.fulfill({json, status});
    if (action === 'browser_logout') user=undefined;
    if (action === 'browser_login') user=request.headers().authorization?.match(/^Bearer fixture-(manager|legacy|viewer)$/)?.[1];
    if (action.startsWith('browser_')) return reply(user
      ? {authenticated:true,ref:'tab-'+user,expires_at:Date.now()+600000}
      : {authenticated:false});
    if (!user) return reply({error: 'denied'}, 403);
    if (action === 'github.status') return reply({authenticated:false,methods:scenario==='github'?[]:['device']});
    if (action === 'github_app.check') return reply({repository:'example/hello',owner:'example',
      state:scenario==='register'?'unmatched':'public',can_manage:true});
    if (action === 'github.login') return reply({pending:true,user_code:'EXAMPLE-CODE',interval:5});
    if (action === 'github.poll') return reply({authenticated:true,login:'example-owner'});
    if (action === 'options') return reply({items:[],hint:'暂无可用的部署位置'});
    if (action === 'discover') {
      const items = Array.from(environments.keys(), environment => ({kind: 'environment', environment}));
      if (published || registered) items.push({kind: 'project', project: repo.project});
      if (published) items.push(deployed);
      const choices = {sources: [], slots: []};
      if (user === 'manager') choices.hosts = true;
      if (user !== 'legacy') choices.onboarding = {
        environments: [...environments.values()], projects: published || registered ? [{...repo,...settings,host:base.host}] : [],
        can_manage: user === 'manager',
      };
      return reply({items, choices});
    }
    if (action === 'interaction.options' && input.intent === 'github_register')
      return reply({items:[{ref:'register-github'}]});
    if (action === 'interaction.options' && input.intent === 'app_edit')
      return reply({items:[{ref:'edit-github',application:repo.project,repository:repo.repository,...settings}]});
    if (action === 'interaction.inspect' && input.view === 'hosts') return reply({items: []});
    if (action === 'interaction.inspect' && input.view === 'assembly')
      return reply({suites:[{environment:'west',title:'图像处理',ready:1,running:1,items:[
        {application:'store',state:'running'},{application:'images',state:'ready',assembly:[{share:'media.assets/originals'}]},
        {application:'transcoder',state:'waiting',requires:['images']}]}]});
    if (action === 'interaction.preview' && scenario==='multi'){
      const candidates=['upload','render'].map(application=>({application,manifest:'deploy/'+application+'/deployment.yaml',
        units:['api'],dependencies:['bucket'],services:[application],shares:['media.assets/originals'],missing:[],ports:[8111]}));
      if(!input.changes.application)return reply({state:'blocked',code:'application_selection_required',candidates});
      return reply({...repo,...input.changes,state:'ready',approval:'approved',plan_ref:'render-only',
        discovery:candidates.find(x=>x.application===input.changes.application)});
    }
    if (action === 'interaction.preview') return reply({...repo,...input.changes,plan_ref:'approved-register',
      ...(input.changes.build_provider==='github_actions'?
        {candidate_origin:{kind:'github',...input.changes,commit:repo.commit,private:true,run_id:'42'}}:{}),
      approval:'approved',state:'ready'});
    if (action === 'interaction.apply') {
      registered=true;
      const edit=inputs('interaction.preview').at(-1);
      if(edit.ref==='edit-github')settings=edit.changes;
      return reply({status:'succeeded',action:edit.ref==='edit-github'?'app_edit':'github_register',application:repo.project});
    }
    if (action === 'status') {
      if(input.target.project===repo.project)return reply(repo);
      return reply(input.target.deployment ? {...deployed, release_id:'release-demo', ingress_revision:1,
        ingress_status:'verified',routes:[{ingress_id:'entry',domain,path:'/',public_check:'passed',url:'https://'+domain+'/'}]}
        : environments.get(input.target.environment));
    }
    if (action === 'preview_github') {
      if (input.domain === 'taken.example.com') return reply({error: 'domain_conflict'}, 409);
      return reply({
        ...repo, ...service,...settings,...input, domain: input.domain, updating: published,
        dependency_choices:input.repository?[]:[{dependency:'cache',kind:'resource',options:['auto','reuse','new'],
          strategy:input.bindings?.cache?.strategy||'auto',ref:'pool-a',candidates:[{ref:'pool-a',mode:'shared',name:'现有缓存'}]}],
        entry_routes: input.domain?[{protocol:'https',port:443,domain:input.domain,path:'/',edges:['east'],policy:'round_robin'}]:[],
        plan_ref: 'plan-' + inputs(action).length, expires_in_seconds: 300, expires_at: Date.now() + 300000,
      });
    }
    if (action === 'publish_github') return reply({...job, plan_ref: input.plan_ref, status: 'queued'});
    if (action === 'get_operation') {
      published = true;
      environments.set(base.environment, {...base, used: 1, remaining: 7});
      return reply({...job, status: 'succeeded', ingress_status: 'pending', actual:'release-demo',
        ingress_revision:1, ingress:[{ingress_id:'entry',domain,path:'/',public_check:'pending'}]});
    }
    if (action === 'configure_environment') {
      const {environment, purpose, capacity, paused, expected_revision} = input;
      const updated = {...base, base: false, environment, purpose, capacity, paused, revision: expected_revision + 1};
      environments.set(environment, updated);
      return reply(updated);
    }
    errors.push('unexpected action ' + action);
    return route.abort();
  });
  return {inputs, errors};
}

async function run(page, scenario) {
  page.setDefaultTimeout(5000);
  const {inputs, errors} = await mockSite(page,scenario);
  const el = id => page.locator('#' + id);
  const field = name => el('fields').locator('[name="' + name + '"]');
  async function login(actor) {
    await el('credential').fill('fixture-' + actor);
    await el('credential').press('Enter');
    await el('app').waitFor();
    assert.equal(await el('credential').inputValue(), '');
  }
  async function close(id) {
    await el(id).locator('.close').click();
    await el(id).waitFor({state: 'hidden'});
  }
  async function review() {
    await el('preview').click();
    await page.locator('#confirm:enabled').waitFor();
    return el('planView').innerText();
  }
  async function logout() {
    if (page.viewportSize().width === 390) await el('toggle').click();
    await el('logout').click();
    await el('credential').waitFor();
    for (const id of ['fields', 'planView', 'details', 'result', 'list']) {
      assert.equal(await el(id).textContent(), '', id);
    }
    assert.ok(await el('confirm').isDisabled());
    assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0);
  }

  await page.goto(origin);
  await login('manager');
  assert.equal(inputs('discover')[0].include_choices, true);
  if(scenario==='multi'){
    await el('create').click();
    await el('taskBody').getByText('组合部署',{exact:true}).click();
    await el('taskBody').getByText('等待 images').waitFor();
    assert.match(await el('taskBody').innerText(),/media.assets\/originals/);
    await close('picker');
    await el('create').click();
    await el('taskBody').getByText('GitHub 仓库',{exact:true}).click();
    await field('repository').fill(repo.repository);
    assert.ok(await field('port').isHidden());
    await el('preview').click();
    await el('planView').getByText('render',{exact:true}).click();
    await page.locator('#confirm:enabled').waitFor();
    assert.match(await el('planView').innerText(),/media.assets\/originals/);
    assert.equal(inputs('interaction.preview').at(-1).changes.application,'render');
    assert.equal(inputs('interaction.apply').length,0);
    assert.deepEqual(errors,[]);
    return;
  }
  if (scenario === 'register' || scenario === 'github') {
    await el('create').click();
    const remote=el('taskBody').getByRole('button',{name:/跨设备工作区发布/});
    assert.ok(await remote.isDisabled());
    assert.ok(await remote.getByText('Coming soon',{exact:true}).isVisible());
    assert.ok(await remote.evaluate(b=>b.scrollWidth<=b.clientWidth));
  }
  if (scenario === 'register') {
    await el('taskBody').getByText('GitHub 仓库',{exact:true}).click();
    await field('repository').fill(repo.repository);
    await el('githubSource').getByText(/未匹配到 example 的授权/).waitFor();
    assert.equal(await field('build_provider').inputValue(),'devops');
    assert.ok(await field('workflow').isHidden());
    const guide=el('fields').locator('.github-guide');
    await guide.locator('summary').click();
    assert.match(await guide.innerText(),/无需自建 GitHub App/);
    assert.match(await guide.innerText(),/仓库或组织管理员/);
    assert.match(await guide.innerText(),/请勿向 Agent 提供令牌或设备码/);
    await guide.locator('summary').click();
    await el('fields').getByText('连接 GitHub',{exact:true}).click();
    await el('fields').getByText(/在 GitHub 输入设备码 EXAMPLE-CODE/).waitFor();
    assert.equal(await el('fields').getByText('前往 GitHub 授权').getAttribute('href'),'https://github.com/login/device');
    await el('fields').getByText('个人 GitHub · example-owner',{exact:true}).waitFor({timeout:12000});
    assert.doesNotMatch(await el('fields').innerHTML(),/EXAMPLE-CODE/);
    assert.deepEqual(inputs('github.poll'),[{}]);
    assert.deepEqual(inputs('github.login'),[{method:'device'}]);
    await review();
    await el('confirm').click();
    await el('title').getByText(repo.project,{exact:true}).waitFor();
    assert.deepEqual(inputs('interaction.preview'),[{ref:'register-github',changes:{repository:repo.repository}}]);
    assert.deepEqual(inputs('interaction.apply'),[{plan_ref:'approved-register',confirm:true}]);
    assert.equal(inputs('publish_github').length,0);
    await el('create').click();
    assert.ok(!await field('repository').isEditable());
    assert.equal(await field('domain').inputValue(),'');
    await review();
    assert.deepEqual(inputs('preview_github'),[{project:repo.project,environment:base.environment}]);
    assert.match(await el('planView').innerText(),/不新增公网地址/);
    await el('planView').getByText('调整装配方式').click();
    assert.ok(await el('confirm').isHidden());
    await el('fields').locator('[data-dependency="cache"]').selectOption({index:1});
    await review();
    assert.deepEqual(inputs('preview_github').at(-1).bindings,{cache:{strategy:'reuse',mode:'shared',ref:'pool-a'}});
    assert.match(await el('planView').innerText(),/复用已有 · 现有缓存/);
    await close('editor');
    await el('back').click();
    await el('list').locator('.app-name').filter({hasText:repo.project}).click();
    await el('overview').getByText(repo.repository).waitFor();
    const edit=el('overview').getByText('编辑构建设置',{exact:true});
    await edit.click();
    await field('build_provider').selectOption('github_actions');
    await field('branch').fill('release/site');
    await field('workflow').fill('../invalid.yml');
    await el('preview').click();
    await el('message').filter({hasText:'工作流文件名'}).waitFor();
    assert.ok(await el('confirm').isDisabled());
    await field('workflow').fill('build.yml');
    await field('artifact').fill('web-dist');
    const plan=await review();
    assert.match(plan,/GitHub Actions/);
    for(const label of ['release/site','build.yml','web-dist','私有仓库','#42'])assert.ok(plan.includes(label));
    assert.deepEqual(inputs('interaction.preview').at(-1),{ref:'edit-github',changes:{
      build_provider:'github_actions',branch:'release/site',workflow:'build.yml',artifact:'web-dist'}});
    await el('confirm').click();
    await el('overview').getByText('web-dist',{exact:true}).waitFor();
    await edit.click();
    assert.equal(await field('build_provider').inputValue(),'github_actions');
    assert.equal(await field('workflow').inputValue(),'build.yml');
    await field('build_provider').selectOption('devops');
    await field('branch').fill('');
    assert.ok(await field('workflow').isHidden());
    await review();
    assert.deepEqual(inputs('interaction.preview').at(-1).changes,{build_provider:'devops',branch:'HEAD'});
    await close('editor');
    await logout();
  } else if (scenario === 'github') {
    await el('taskBody').getByText('从 GitHub 登记并发布').click();
    await field('repository').waitFor();
    await el('fields').getByText(/读取私有仓库.*设置 → GitHub App 绑定/).waitFor();
    assert.equal(await el('fields').getByText('连接 GitHub',{exact:true}).count(),0);
    await el('fields').locator('.github-guide summary').click();
    assert.ok(await el('editor').locator('.scroll').evaluate(e=>e.scrollWidth<=e.clientWidth));
    await el('fields').locator('.github-guide summary').click();
    assert.ok(await el('advanced').isHidden());
    await field('repository').fill('https://example.com/example/hello');
    await field('domain').fill(domain);
    await el('preview').click();
    await page.locator('#message[data-error]').waitFor();
    await field('repository').fill(repo.repository);
    await el('githubSource').getByText(/公开仓库/).waitFor();
    assert.deepEqual(inputs('github_app.check'),[{repository:repo.repository}]);
    await field('domain').fill('https://' + domain);
    await el('preview').click();
    await el('message').filter({hasText: '域名'}).waitFor();
    assert.deepEqual(inputs('preview_github'), []);
    await field('domain').fill('taken.example.com');
    await el('preview').click();
    await el('message').filter({hasText: '已被使用'}).waitFor();
    assert.ok(await el('confirm').isDisabled());

    await field('domain').fill('first.example.com');
    assert.match(await review(), /first\.example\.com/);
    await el('revise').click();
    await el('domainHint').getByText(domain, {exact: true}).click();
    await el('githubOptions').locator('summary').click();
    await field('project').fill(repo.project);
    await field('port').fill(String(repo.port));
    await field('build_provider').selectOption('github_actions');
    await field('workflow').fill('build.yml');
    await field('artifact').fill('site');
    assert.ok(await el('editor').locator('.scroll').evaluate(e=>e.scrollWidth<=e.clientWidth));
    assert.ok(await el('confirm').isDisabled());
    const plan = await review();
    assert.ok(plan.includes(domain) && plan.includes(repo.commit.slice(0, 7)), plan);
    assert.match(plan,/HTTPS · 443/);assert.match(plan,/轮询/);
    assert.doesNotMatch(await el('editor').innerText(), /fixture-manager/);
    assert.equal(await el('planView').locator('a[href*="' + domain + '"]').count(), 0);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    assert.ok(await el('editor').locator('.scroll').evaluate(e => e.scrollWidth <= e.clientWidth));
    const draft = {repository: repo.repository, environment: base.environment};
    assert.deepEqual(inputs('preview_github'), [
      {...draft, domain: 'taken.example.com'}, {...draft, domain: 'first.example.com'},
      {...draft, domain, project: repo.project, port: repo.port,build_provider:'github_actions',
        workflow:'build.yml',artifact:'site'},
    ]);
    assert.deepEqual(inputs('publish_github'), []);
    await el('confirm').click();
    await el('record').getByText('排队中').waitFor();
    assert.deepEqual(inputs('publish_github'), [{plan_ref: 'plan-3'}]);
    await el('progress').click();
    await el('record').getByText(/公网地址仍在验证/).waitFor();
    assert.deepEqual(inputs('get_operation')[0], {operation_id: job.operation_id});
    assert.equal(await el('record').locator('a').count(), 0);
    await el('record').locator('a[href="https://' + domain + '/"]').waitFor();
    assert.equal(inputs('publish_github').length, 1);
    await el('record').getByText('查看运行情况').click();
    await el('change').click();
    assert.equal(await field('repository').inputValue(), repo.repository);
    assert.ok(!await field('repository').isEditable());
    assert.equal(await field('environment').inputValue(), base.environment);
    assert.equal(await field('domain').inputValue(), domain);
    // Change the address while the first preview is in flight. Its late reply
    // must neither arm confirmation nor block the next preview.
    await page.route(origin + '/v1/call', async route => {
      await field('domain').fill('changed.example.com');
      await route.fallback();
    }, {times: 1});
    const stale = page.waitForResponse(r => r.request().postDataJSON()?.action === 'preview_github');
    await el('preview').click();
    await (await stale).finished();
    assert.ok(await el('confirm').isDisabled());
    assert.match(await review(), /changed\.example\.com/);
    assert.deepEqual(inputs('publish_github'), [{plan_ref: 'plan-3'}]);
    await close('editor');
    await close('drawer');
    await logout();
    await login('legacy');
    assert.equal(await el('create').innerText(),'添加应用');
    await el('toggle').click();
    await el('menu').locator('[data-page=environment]').click();
    assert.ok(await el('create').isHidden());
    await el('list').locator('.environment-name').click();
    await el('create').click();
    await el('fields').getByText('暂无可用的部署位置').waitFor();
    assert.ok(await el('preview').isDisabled());
    assert.deepEqual(inputs('options'), [{environment:'west',intent:'launch',limit:30}]);
  } else {
    const openEnvironments = async () => {
      await el('menu').locator('[data-page="environment"]').click();
    };
    const openRow = async name => {
      await el('list').locator('.environment-name').getByText(name,{exact:true}).click();
      await el('sections').getByText('资源与依赖').click();
    };
    await openEnvironments();
    await openRow(base.environment);
    await el('create').click();
    for (const key of ['environment', 'base', 'capacity']) assert.ok(!await field(key).isEditable(), key);
    await close('editor');
    await el('back').click();

    await el('create').click();
    await el('picker').getByRole('button',{name:'按 GitHub 部署配额创建'}).click();
    const purpose = '展示 <em>QA</em> & 测试';
    const child = {environment: 'staging', base: base.environment, purpose, capacity: 3, paused: false};
    await field('environment').fill(child.environment);
    await field('base').selectOption(child.base);
    await field('purpose').fill(purpose);
    await field('capacity').fill(String(base.capacity + 1));
    await el('preview').click();
    await page.locator('#message[data-error]').waitFor();
    assert.ok(await el('confirm').isDisabled());
    await field('capacity').fill(String(child.capacity));
    assert.ok((await review()).includes(purpose));
    assert.equal(await el('planView').locator('em').count(), 0);
    assert.deepEqual(inputs('configure_environment'), []);
    await el('confirm').click();
    await el('title').getByText(child.environment,{exact:true}).waitFor();
    await el('create').click();
    const create = {...child, expected_revision: 0};
    assert.deepEqual(inputs('configure_environment'), [create]);
    assert.equal(await field('purpose').inputValue(), purpose);
    assert.ok(!await field('base').isEditable());
    await field('capacity').fill('4');
    await field('paused').check();
    await review();
    assert.deepEqual(inputs('configure_environment'), [create]);
    await el('confirm').click();
    await el('editor').waitFor({state: 'hidden'});
    assert.deepEqual(inputs('configure_environment'), [create, {
      ...child, capacity: 4, paused: true, expected_revision: 1,
    }]);
    if (await el('drawer').isVisible()) await close('drawer');
    await logout();
    await login('viewer');
    await openEnvironments();
    assert.ok(await el('create').isHidden());
    await openRow(child.environment);
    await el('list').getByText(purpose, {exact: true}).waitFor();
    await el('list').getByText('已暂停', {exact: true}).waitFor();
    assert.ok(await el('create').isHidden());
    assert.equal(await el('list').locator('em').count(), 0);
    await el('list').getByText('从 GitHub 登记并发布').click();
    assert.equal(await field('environment').inputValue(), child.environment);
    assert.ok(await el('preview').isDisabled());
    await field('environment').selectOption(base.environment);
    assert.ok(await el('preview').isEnabled());
  }
  assert.deepEqual(errors, []);
}

// A component and a replica don't add independent deployments to the list.
// Re-read offers on every open; a reference belongs to one object and snapshot.
async function offers(page) {
  page.setDefaultTimeout(5000);
  const errors=[],previews=[],applied=[],options=[];
  const prod={kind:'environment',environment:'prod'};
  const test={kind:'environment',environment:'test'};
  const app={kind:'project',project:'atlas'};
  const primary={...prod,kind:'deployment',project:'atlas',name:'web-main',deployment:'d1',
    state:'running',services:['gateway','backend'],version:'r6',replicas:2};
  const grey={...primary,name:'web-canary',deployment:'d2',version:'r5',replicas:1};
  const staging={...primary,environment:'test',deployment:'d3',name:'qa'};
  const database={...prod,kind:'deployment',project:'postgres',name:'pg-main',deployment:'d4',
    state:'running',version:'17.3',replicas:1,consumers:['d1']};
  const provider={kind:'provider',provider:'d4',provider_name:'pg-main',ref:'pg',name:'PostgreSQL',
    capabilities:['postgresql'],capacity:4,used:1,health:'healthy',consumers:['d1'],
    allocations:[{allocation:'atlas-db',consumer:'d1',dependency:'db',state:'active'}]};
  prod.resources=[provider,{kind:'resource',ref:'workspace',name:'Workspace',capabilities:['files'],health:'healthy',consumers:['d2']}];
  const dbBinding={mode:'shared',ref:'pg',provider:'d4',allocation:'atlas-db'};
  primary.bindings={db:dbBinding};
  const domain='atlas.example.com';
  primary.domains=[domain];
  primary.ingress_status='verified';
  primary.ingress=[{domain,ingress_id:'website',path:'/'}];
  primary.routes=[{...primary.ingress[0],url:'https://'+domain+'/',public_check:'passed'}];
  staging.domains=['qa.example.com'];
  staging.ingress_status='pending';
  const items=[prod,test,app,{kind:'project',project:'postgres'},primary,grey,staging,database];
  const source={project:'atlas',registered:true,source:'east-feed',current:'r8',revisions:['r6','r7','r8']};
  const offer={application:'atlas',environment:'prod',intent:'launch',revision:'r8',revisions:source.revisions,source:source.source};
  page.on('pageerror',e=>errors.push(e.message));
  await page.route('**/*',async route=>{
    const req=route.request(),reply=json=>route.fulfill({json});
    if(req.url()===origin+'/')return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    if(req.url()!==origin+'/v1/call')return route.abort();
    const {action,input}=req.postDataJSON();
    if(action==='browser_resume')return reply({authenticated:true,ref:'fixture',expires_at:Date.now()+600000});
    if(action==='discover')return reply({items,choices:{sources:[source]}});
    if(action==='status'){
      const [k,v]=Object.entries(input.target)[0];
      return reply(items.find(d=>d.kind===k&&d[k]===v));
    }
    if(action==='check_updates'&&input.deployment==='d2')return reply({change:true,current:'r5',candidate:'r5',
      current_source:'east-feed',source:'mirror-feed',current_digest:'d1',candidate_digest:'d2'});
    if(action==='options'){
      const {intent}=input;
      options.push(input);
      if(intent==='launch'&&(input.environment==='prod'||input.application==='atlas')){
        const row=(name,ref)=>({...offer,name,ref,title:'新建部署 · '+name});
        return reply({items:[row('preview','p1'),row('beta','p2')]});
      }
      if(intent==='switch_source'&&input.application==='atlas')return reply({items:[{intent,
        application:'atlas',ref:'s1',source:'mirror-feed',previous_source:'east-feed',manifest:'deploy/web.json',title:'切换至 mirror-feed'}]});
      if(intent==='reuse'&&input.deployment==='d2')return reply({items:[{
        intent,application:'atlas',environment:'prod',name:'web-canary',deployment:'d2',revision:'r6',
        ref:'b1',release_id:'release-8d4c3a',title:'复用成品',used_by:[{name:'web-main',environment:'prod'}]}]});
    }
    if(action==='preview'){
      previews.push(input);
      if(input.ref==='p1'&&!input.bindings)return reply({state:'blocked',code:'binding_required',
        dependency:'db',candidates:[{mode:'external',ref:'primary'},{mode:'shared',ref:'secondary'}]});
      if(input.ref==='p2'&&input.revision==='r6')return reply({state:'blocked',code:'stale_option'});
      if(input.ref==='p2'&&input.revision==='r7')return reply({state:'blocked',code:'missing_resource',
        dependency:'index',missing:['full-text'],supply_options:[{application:'search',environment:'prod',
          name:'search-a',ref:'supply',capabilities:['full-text'],source:'index-feed',revision:'v2'}]});
      if(input.ref==='p2')return reply({application:'atlas',state:'ready',approval:'approved',plan_ref:'plan-beta',
        assembly:[{...dbBinding,allocation:'atlas-beta-db',dependency:'db',action:'allocate',provider_name:'pg-main'}]});
      return reply({application:'atlas',state:'ready',approval:'approved',plan_ref:'plan-'+input.ref});
    }
    if(action==='apply'){
      applied.push(input);
      return reply({application:'atlas',deployment:'d2',action:'deploy',operation_id:'op1',status:'succeeded'});
    }
    errors.push('unexpected action '+action);return route.abort();
  });
  const el=id=>page.locator('#'+id);
  const click=async name=>page.getByRole('button',{name,exact:true}).click();
  const close=async id=>{await el(id).locator('.close').click();await el(id).waitFor({state:'hidden'})};
  const preview=async expected=>{
    await el('preview').click();await page.locator('#confirm:enabled').waitFor();
    assert.deepEqual(previews.at(-1),expected);
  };
  await page.goto(origin);
  await el('list').locator('.app-name').filter({hasText:'atlas'}).waitFor();
  assert.equal(await el('appCount').innerText(),'2');
  assert.equal(await el('envCount').innerText(),'2');
  assert.deepEqual(await el('menu').locator('[data-page]').evaluateAll(rows=>rows.map(r=>r.dataset.page)),['store','project','environment','host','builds','artifacts','downloads','zone','edge']);
  assert.equal(await el('envSelect').count(),0);
  assert.doesNotMatch(await el('menu').innerText(),/atlas/);
  await el('list').locator('.app-name').filter({hasText:'atlas'}).click();
  const group=el('list');
  assert.ok(await el('back').isVisible());
  assert.equal(await group.locator('.app-name').count(),0);
  assert.equal(await group.locator('.runtime-name').count(),3);
  assert.deepEqual(await group.locator('.version').allTextContents(),['r6','r5','r6']);
  assert.equal(await group.locator('a').count(),1);
  assert.equal(await group.locator('a').getAttribute('href'),'https://atlas.example.com/');
  await page.setViewportSize({width:390,height:844});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.ok(await group.locator('.version').first().isVisible());
  await page.setViewportSize({width:1280,height:800});
  await el('list').getByText('qa',{exact:true}).click();
  await el('details').getByText(/部署在 test/).waitFor();
  const qa=JSON.parse(await el('result').textContent());
  await close('drawer');
  const environment=async name=>{
    await el('menu').locator('[data-page=environment]').click();
    assert.equal(await el('list').locator('.environment-name').count(),2);
    await el('list').locator('.environment-name').filter({hasText:name}).click();
  };
  await environment('prod');
  assert.equal(await el('listTitle').innerText(),'应用');
  assert.equal(await el('list').locator('button.run').count(),3);
  assert.equal(await el('list').getByText('qa').count(),0);
  await el('sections').getByText('资源与依赖').click();
  const pg=el('list').locator('.provider').filter({hasText:'PostgreSQL'});
  await pg.getByText('已用 1 / 4',{exact:false}).waitFor();
  assert.equal(await pg.locator('.allocation').count(),1);
  assert.match(await pg.innerText(),/atlas-db/);
  await pg.getByText('atlas / web-main').click();
  await el('details').getByText('已绑定资源').waitFor();
  assert.match(await el('details').innerText(),/atlas-db/);
  await el('details').getByText('postgres / pg-main').click();
  await el('details').getByText('使用此部署的应用').waitFor();
  assert.equal(await el('summary').innerText(),'pg-main');
  await close('drawer');
  await environment('test');
  await el('sections').getByText('资源与依赖').click();
  await el('list').getByText('当前环境没有可见的资源。').waitFor();
  assert.equal(await el('list').locator('.provider').count(),0);
  await el('sections').getByText('应用',{exact:true}).click();
  await el('list').getByText('qa',{exact:true}).click();
  await el('details').getByText(/部署在 test/).waitFor();
  assert.deepEqual(JSON.parse(await el('result').textContent()),qa);
  await close('drawer');
  await environment('prod');
  await el('create').click();
  await el('fields').getByText('新建部署 · beta').waitFor();
  assert.ok(await el('preview').isDisabled());
  await el('fields').getByText('新建部署 · beta').click();
  await preview({ref:'p2'});
  assert.match(await el('planView').innerText(),/自动分配/);
  assert.match(await el('planView').innerText(),/pg-main/);
  assert.match(await el('planView').innerText(),/atlas-beta-db/);
  await el('revise').click();
  await el('fields').locator('[name=revision]').selectOption('r7');
  await el('preview').click();
  await el('planView').getByText('search / prod / search-a').waitFor();
  assert.match(await el('planView').innerText(),/index-feed · v2 · full-text/);
  assert.ok(await el('confirm').isDisabled());
  assert.equal(applied.length,0);
  await el('fields').locator('[name=revision]').selectOption('r6');
  await el('preview').click();
  await el('planView').getByText('重新选择',{exact:true}).click();
  assert.deepEqual(previews.at(-1),{ref:'p2',revision:'r6'});
  await el('fields').getByText('新建部署 · preview').click();
  assert.ok(await el('confirm').isDisabled());
  await el('preview').click();
  const db=el('fields').locator('[data-dependency="db"]');
  await db.waitFor();assert.equal(await db.inputValue(),'');
  await db.selectOption({index:2});
  await preview({ref:'p1',bindings:{db:{mode:'shared',ref:'secondary'}}});
  assert.match(await el('planView').innerText(),/db → secondary/);
  await close('editor');
  await environment('test');
  await el('menu').locator('[data-page=project]').click();
  await el('list').locator('.app-name').filter({hasText:'atlas'}).click();
  await el('list').getByText('qa',{exact:true}).waitFor();
  await el('sections').locator('[data-section=locations]').click();
  await el('create').click();
  await el('fields').getByText('新建部署 · beta').waitFor();
  assert.deepEqual(options.at(-1),{application:'atlas',intent:'launch',limit:30});
  await close('editor');
  await el('sections').locator('[data-section=info]').click();
  await click('更换来源');
  await preview({ref:'s1'});
  assert.match(await el('planView').innerText(),/east-feed → mirror-feed/);
  assert.match(await el('planView').innerText(),/deploy\/web.json/);
  await close('editor');
  await el('list').getByText('web-canary').click();
  await el('updates').click();
  await el('details').getByText('east-feed → mirror-feed').waitFor();
  assert.match(await el('details').innerText(),/d1 → d2/);
  await el('status').click();
  await el('details').getByText('复用已有版本').click();
  await el('fields').getByText('使用中 · prod / web-main').waitFor();
  await preview({ref:'b1'});
  assert.match(await el('planView').innerText(),/release-8d4c3a/);
  assert.equal(applied.length,0);
  await el('confirm').click();
  await el('record').getByText('已完成').waitFor();
  assert.deepEqual(applied,[{plan_ref:'plan-b1',confirm:true}]);
  assert.deepEqual(errors,[]);
}

(async () => {
  const scenario = process.argv[2];
  const viewport = scenario === 'github' ? {width: 390, height: 844} : {width: 1280, height: 800};
  const browser = await chromium.launch({headless: true, executablePath: process.env.LOOM_BROWSER_EXECUTABLE});
  try {
    const page=await browser.newPage({viewport});
    if(scenario==='offers')await offers(page);
    else await run(page,scenario);
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error.stack);
  process.exitCode = 1;
});
