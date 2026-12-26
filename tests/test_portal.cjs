// Run through test_portal.py. The site, browser profile and grants are disposable.
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { chromium } = require(process.env.LOOM_PLAYWRIGHT_MODULE || 'playwright');
const { origin, credentials, deployment } = JSON.parse(readFileSync(0, 'utf8'));
assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);

async function run(page) {
  const el = id => page.locator('#' + id);
  const message = el('message');
  const password = page.getByLabel('管理凭据');
  const search = page.getByLabel('搜索');
  const errors = [];
  const mutations = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => {
    if (request.method() !== 'POST') return;
    const data = request.postDataJSON();
    if (data.action === 'apply') mutations.push(data.input);
  });
  async function action(key, perform, status = 200) {
    const pending = page.waitForResponse(r => r.url() === origin + '/v1/call' &&
      r.request().postDataJSON().action === key);
    await perform();
    const reply = await pending;
    assert.equal(reply.status(), status, key);
    return reply.json();
  }
  async function shown(key, value, selector = '#result') {
    await page.waitForFunction(([key, value, selector]) => {
      try {
        return JSON.parse(document.querySelector(selector).textContent)[key] === value;
      } catch {
        return false;
      }
    }, [key, value, selector]);
  }
  async function closeDialog(id) {
    const dialog = el(id);
    if (await dialog.isVisible()) {
      await dialog.locator('.close').click();
      await dialog.waitFor({state: 'hidden'});
    }
  }
  async function navigation() {
    if (page.viewportSize().width === 390) await el('toggle').click();
  }
  async function resourceList(kind) {
    await navigation();
    await el('menu').locator(kind === 'project' ? '[data-page="project"]' : '[data-page="environment"]').click();
    if(kind==='deployment')await el('list').locator('.environment-name').filter({hasText:'team'}).click();
    await el('search').locator('input').waitFor();
  }
  async function select(name) {
    const row = el('list').getByRole('button').filter({hasText: name});
    await action('status', () => row.click());
    await el('drawer').waitFor();
  }
  async function editPublish() {
    await el('change').click();
    await el('editor').waitFor();
    assert.equal(await el('action').inputValue(), 'apply');
    assert.ok(!await el('args').isVisible());
    await el('fields').locator('[name=candidate]:checked').waitFor();
    assert.ok(!(await el('fields').innerText()).includes(deployment));
    const versions=el('fields').locator('select[name="revision"]');
    assert.equal(await versions.inputValue(),'two');
    assert.ok(await el('confirm').isHidden());
  }
  async function connect(actor) {
    await password.fill(credentials[actor] || 'invalid-fixture');
    const data = await action(actor?'discover':'browser_login', () => password.press('Enter'), actor ? 200 : 403);
    assert.equal(await password.inputValue(), '');
    if (!actor) {
      await page.locator('#message[data-error]').waitFor();
      assert.equal(await el('list').locator('button').count(), 0);
      assert.ok(await el('preview').isDisabled());
      return;
    }
    assert.deepEqual(data.items.map(x => x.kind), ['project', 'environment', 'deployment']);
    assert.equal(data.items[1].environment, 'team');
    await el('list').locator('.app-name').waitFor();
    assert.equal(await el('list').locator('.app-name').count(), 1);
    assert.equal(await el('list').locator('.runtime-name').count(), 0);
    await el('list').locator('.app-name').click();
    await el('list').getByText('primary').waitFor();
    assert.doesNotMatch(await el('list').innerText(), /other/);
    if (actor === 'operator') {
      await el('sections').locator('[data-section=locations]').click();
      await el('create').click();
      await el('fields').locator('.guidance').waitFor();
      assert.ok(await el('preview').isDisabled());
      await el('fields').getByText('更新部署').click();
      await el('taskBody').getByText('primary').click();
      await el('fields').locator('[name=revision]').waitFor();
      assert.equal(await el('fields').locator('[name=revision]').inputValue(),'two');
      await closeDialog('editor');
      if(await el('drawer').isVisible())await closeDialog('drawer');
      await el('guide').click();
      await el('taskBody').getByText(/应用/).first().waitFor();
      await closeDialog('picker');
    }
    await resourceList('project');
    await el('list').locator('.app-name').filter({hasText:'demo'}).waitFor();
    assert.doesNotMatch(await el('list').innerText(), /other/);
    await resourceList('environment');
    await el('list').getByText('team',{exact:true}).waitFor();
    assert.doesNotMatch(await el('list').innerText(), /other/);
    await resourceList('deployment');
    await select('primary');
    await shown('version', 'one');
    await editPublish();
  }
  async function preview() {
    const p = await action('preview', () => el('preview').click());
    await shown('state', p.state, '#planView pre');
    if (p.plan_ref) await shown('plan_ref', p.plan_ref, '#planView pre');
    return p;
  }
  async function logout() {
    await closeDialog('editor');
    await closeDialog('drawer');
    await navigation();
    await el('logout').click();
    await password.waitFor();
    assert.equal(await password.inputValue(), '');
    assert.equal(await search.inputValue(), '');
    assert.equal(await el('list').locator('button').count(), 0);
    assert.equal(await el('result').textContent(), '');
    assert.equal(await el('planView').textContent(), '');
    for (const key of ['preview', 'status', 'history', 'confirm', 'next', 'progress']) {
      assert.ok(await el(key).isDisabled(), key);
    }
    assert.ok(!(await el('args').inputValue()).includes(deployment));
    const storage = await page.context().storageState();
    assert.equal(storage.cookies.length, 0);
    assert.equal(storage.origins.length, 0);
    assert.equal(await page.evaluate(() => sessionStorage.length), 0);
    assert.equal(page.url(), origin + '/');
  }

  await page.goto(origin);
  if(process.argv[2]==='resources'){
    await password.fill(credentials.operator);
    await action('discover',()=>password.press('Enter'));
    await el('list').locator('.app-name').filter({hasText:'reports'}).click();
    await el('create').click();
    await el('fields').locator('[name=candidate]:checked').waitFor();
    const plan=await preview();
    assert.equal(plan.state,'ready');
    assert.equal(plan.assembly[0].action,'allocate');
    assert.equal(plan.assembly[0].provider,deployment);
    await el('planView').getByText('自动分配').waitFor();
    assert.match(await el('planView').innerText(),/primary/);
    assert.equal(mutations.length,0);
    const queued=await action('apply',()=>el('confirm').click());
    await el('record').getByText('已完成',{exact:true}).waitFor({timeout:30000});
    assert.deepEqual(mutations,[{plan_ref:plan.plan_ref,confirm:true}]);
    await el('record').getByText('查看运行情况').click();
    await el('details').getByText('已绑定资源').waitFor();
    assert.equal(await el('summary').innerText(),'reports-web');
    assert.doesNotMatch(await el('result').textContent(),/portal-adapter-private|credential_file/);
    await closeDialog('drawer');
    await resourceList('environment');
    await el('list').locator('.environment-name').filter({hasText:'team'}).click();
    await el('sections').locator('[data-section=resources]').click();
    const provider=el('list').locator('.provider');
    await provider.getByText('reports / reports-web').waitFor();
    assert.match(await provider.innerText(),/已用 1 \/ 2/);
    assert.match(await provider.innerText(),/使用中/);
    await provider.getByText('demo / primary').click();
    await el('details').getByText('使用此部署的应用').waitFor();
    await el('details').getByText('reports / reports-web').click();
    await el('details').getByText('已绑定资源').waitFor();
    assert.equal(await el('summary').innerText(),'reports-web');
    await logout();
    assert.deepEqual(errors,[]);
    process.stdout.write(queued.operation_id);
    return;
  }
  await connect(null);
  await connect('readonly');
  const denied = await preview();
  assert.equal(denied.code, 'read_only');
  assert.ok(!denied.plan_ref && await el('confirm').isDisabled());
  await closeDialog('editor');
  await closeDialog('drawer');
  await search.fill('test query');
  await logout();

  await connect('reviewer');
  const pending = await preview();
  assert.equal(pending.approval, 'pending');
  assert.ok(await el('confirm').isDisabled());
  // Checking the local acknowledgment cannot substitute for approval by the site.
  await el('ack').check();
  const refusal = await action('apply', () => el('confirm').click(), 409);
  assert.equal(refusal.error, 'approval_required');
  await message.filter({hasText: '尚未收到站点批准'}).waitFor();
  assert.ok(await el('confirm').isDisabled());
  assert.equal(JSON.parse(await page.locator('#planView pre').textContent()).plan_ref, pending.plan_ref);
  assert.deepEqual(mutations.pop(), {plan_ref: pending.plan_ref, confirm: true});
  assert.equal(mutations.length, 0);
  await logout();

  await page.setViewportSize({width: 390, height: 844});
  await connect('operator');
  const initial = await preview();
  assert.equal(initial.approval, 'approved');
  assert.equal(initial.target.deployment, deployment);
  assert.deepEqual(initial.sequence, ['server']);
  assert.ok(await el('confirm').isEnabled());
  assert.match(await el('planView').innerText(),/one → two/);
  await el('revise').click();
  await el('fields').locator('select[name="revision"]').selectOption('three');
  assert.ok(await el('confirm').isDisabled());
  await el('fields').locator('select[name="revision"]').selectOption('two');
  await preview();
  await closeDialog('editor');
  await closeDialog('drawer');
  await resourceList('environment');
  await el('list').locator('.environment-name').filter({hasText:'team'}).click();
  await action('status',()=>el('sections').locator('[data-section=resources]').click());
  assert.ok(await el('confirm').isDisabled());
  assert.equal(await el('title').innerText(),'team');
  assert.ok(await el('drawer').isHidden());
  await resourceList('deployment');
  await select('primary');
  await shown('version', 'one');
  await editPublish();
  const approved = await preview();
  assert.notEqual(approved.plan_ref, initial.plan_ref);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  assert.equal(mutations.length, 0);
  const queued = await action('apply', () => el('confirm').click());
  await el('editor').waitFor({state: 'hidden'});
  await shown('status', 'queued');
  assert.ok(await el('confirm').isDisabled());
  assert.equal(queued.plan_ref, approved.plan_ref);
  assert.equal(queued.status, 'queued');
  assert.deepEqual(mutations, [{plan_ref: approved.plan_ref, confirm: true}]);
  let job = queued;
  for (let i = 0; i < 40 && ['queued', 'running'].includes(job.status); i++) {
    job = await action('get_operation', () => el('progress').click());
    assert.equal(job.operation_id, queued.operation_id);
    await shown('status', job.status);
  }
  assert.equal(job.status, 'succeeded');
  assert.ok(job.steps.length);
  await action('status', () => el('status').click());
  await shown('version', 'two');
  await el('details').getByRole('button',{name:'回滚版本'}).click();
  await el('fields').locator('[name=candidate]:checked').waitFor();
  assert.match(await el('fields').innerText(),/one/);
  const rollback=await preview();
  assert.equal(rollback.state,'ready');
  await closeDialog('editor');
  const history = await action('history', () => el('history').click());
  assert.equal(history.items[0].operation_id, job.operation_id);
  await action('get_operation', () => el('record').getByRole('button').first().click());
  await shown('operation_id', job.operation_id);
  await logout();
  assert.deepEqual(errors, []);
  process.stdout.write(job.operation_id);
}

(async () => {
  const browser = await chromium.launch({
    headless: true,
    executablePath: process.env.LOOM_BROWSER_EXECUTABLE || undefined,
    args: ['--disable-background-networking']
  });
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 800}});
    page.setDefaultTimeout(8000);
    await run(page);
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error.stack);
  process.exitCode = 1;
});
