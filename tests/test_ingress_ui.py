"""Check the network panel against an isolated API fixture in a disposable browser."""

import os
from pathlib import Path
import shutil
import subprocess
import unittest

from web.page import render


class IngressUI(unittest.TestCase):
    def test_intents_and_logout(self):
        self.run_browser(BROWSER_TEST)

    def test_gateway_ownership(self):
        self.run_browser(Path(__file__).with_name("test_gateway_ui.cjs").read_text(encoding="utf8"))

    def run_browser(self, script):
        node = shutil.which("node")
        module = os.getenv("LOOM_PLAYWRIGHT_MODULE", "playwright")
        if (
            not node
            or subprocess.run(
                [node, "-e", "require.resolve(process.argv[1])", module],
                check=False,
                stderr=subprocess.DEVNULL,
            ).returncode
        ):
            self.skipTest("requires installed Playwright or LOOM_PLAYWRIGHT_MODULE")
        env = dict(os.environ)
        env.pop("LOOM_DEVOPS_DATABASE_URL", None)
        result = subprocess.run(
            [node, "-e", script],
            check=False,
            input=render(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
            env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


BROWSER_TEST = r"""
const assert = require('node:assert/strict');
const html = require('node:fs').readFileSync(0, 'utf8');
const { chromium } = require(process.env.LOOM_PLAYWRIGHT_MODULE || 'playwright');
const env = {kind:'environment',environment:'test'};
const dep = {kind:'deployment',deployment:'dep-x',domains:['old.example.com'],
  name:'music-prod',project:'music',environment:'test',state:'running',health:'healthy'};
const old = {domain:'old.example.com',endpoint:'web',path:'/music',ingress_id:'ing-x',
  edges:['bj'],strategy:'single',backends:[{group:'default',weight:100}],access:'authenticated'};
const network = {zones:['example.com'],edges:['bj'],tunnels:['west'],endpoints:['web']};
const requests = [], errors = [];
const siteLine = {edge:'bj',environment:'test',transport:'wireguard',tunnel:'west',external:true,
  status:'external',standby:{tunnel:'original',transport:'frp_tcp'}};
const routed = {...dep,ingress_status:'verified',replicas:2,ingress:[old],
  routes:[{...old,public_check:'passed',url:'https://old.example.com/music',
    members:['one','two'],tunnels:['west'],lines:[siteLine]}],
  public_checks:[{domain:old.domain,business:'passed',requests:[
    {ingress_id:old.ingress_id,path:'/music/webui/',status:200}]}]};
let passed = false;
async function check(page) {
  page.setDefaultTimeout(4000);
  page.on('pageerror', e => errors.push(String(e)));
  await page.route('**/*', async route => {
    const request = route.request();
    if (request.url() === 'http://127.0.0.1:8585/') {
      return route.fulfill({contentType:'text/html; charset=utf-8',body:html});
    }
    if (request.url() !== 'http://127.0.0.1:8585/v1/call') return route.abort();
    const {action,input} = request.postDataJSON();
    if (action === 'browser_resume' || action === 'browser_logout') return route.fulfill({json:{authenticated:false}});
    if (action === 'browser_login') return route.fulfill({json:{authenticated:true,ref:'fixture',expires_at:Date.now()+600000}});
    requests.push({action,input});
    if (action === 'discover') return route.fulfill({json:{items:input.query?[dep]:[env,dep,{kind:'project',project:'music'}],
      choices:{network:true,sources:[{source:'repo',project:'music',registered:true,revisions:['r1','r2'],current:'r2'}],
      slots:[{environment:'test',project:'music',name:'music-next'}]}}});
    if (action === 'interaction.inspect' && input.view === 'replicas'){
      const manager={ready:true,artifact:'af'.repeat(32)};
      return route.fulfill({json:{items:[],cluster:['a','b','c'].map((node,i)=>({node,manager,
        epoch:i===1?7:undefined,executor:i===2?{ready:false}:manager}))}});
    }
    if (action === 'interaction.inspect' && input.view === 'network') return route.fulfill({json:{
      zones:[{zone:'example.com',external:true,records:[]}],edges:[{edge:'bj',external:true,status:'external'}],
      routes:[],lines:[siteLine],intents:[],
      external_routes:[{route:'ing-x',application:'music',domain:old.domain,environment:'test',deployment:dep.deployment,
        path:old.path,edges:['bj'],status:passed?'verified':'pending',external:true}],
    }});
    if (action === 'status') return route.fulfill({json:input.target.project?{project:'music'}:input.target.environment?{...env,network}:passed?routed:
      {...dep,ingress_revision:3,ingress_status:'pending',ingress:[old],
       public_checks:[{domain:old.domain,business:'pending',code:'dns_not_ready'}]}});
    if (action === 'options') {
      const here={application:'music',environment:'test',source:'repo',revision:'r2',revisions:['r1','r2']};
      const current={...here,name:'music-prod',deployment:dep.deployment};
      const items={
        launch:[{...here,ref:'test-placement',intent:'launch',name:'music-next',title:'发布到 music-next'}],
        scale:[{...current,ref:'scale-prod',intent:'scale',title:'调整副本数',max_replicas:5,runtime:'oic',
          rolling:{max_unavailable:0,max_surge:1,min_ready_seconds:1,drain_timeout:30}}],
        stop:[{...current,ref:'stop-prod',intent:'stop',title:'停止部署'}],
        update:[{...current,ref:'update-prod',intent:'update',title:'发布到 music-prod'}],
      }[input.intent]||[];
      return route.fulfill({json:{items}});
    }
    if (action === 'preview') return route.fulfill({json:{state:'ready',plan_ref:'plan-y',approval:'approved'}});
    if (action === 'preflight') return route.fulfill({json:{state:'ready',plan_ref:'plan-x',approval:'approved'}});
    if (action === 'set_ingress') return route.fulfill({json:{operation_id:'op-1',status:'queued'}});
    errors.push('unexpected call: '+action);
    return route.abort();
  });
  const $ = id => page.locator('#'+id);
  const button = name => $('routes').getByRole('button',{name});
  const draft = async () => {
    await $('editor').waitFor();
    assert.equal(await $('action').inputValue(),'set_ingress');
    return JSON.parse(await $('args').inputValue());
  };
  const close = async id => {
    await $(id).locator('.close').click();
    await $(id).waitFor({state:'hidden'});
  };
  const go = async kind => {
    await $('toggle').click();
    await $('menu').locator('[data-page="environment"]').click();
    await $('list').locator('.environment-name').click();
    await $('sections').locator('[data-section="'+(kind==='network'?'network':'resources')+'"]').click();
  };
  const preview = async (which='preflight') => {
    await $('preview').click();
    await page.waitForSelector('#confirm:enabled');
    assert.equal(requests.at(-1).action,which);
    return requests.at(-1).input;
  };
  await page.goto('http://127.0.0.1:8585/');
  await page.getByLabel('管理凭据').fill('fixture');
  await page.getByLabel('管理凭据').press('Enter');
  await $('list').locator('.app-name').click();
  await $('sections').locator('[data-section=locations]').click();
  await $('list').getByText('music-prod').waitFor();
  assert.ok(!await $('topology').isVisible());
  await $('create').click();
  await $('fields').getByText('发布到 music-next').waitFor();
  await $('publishDomain').fill('new.example.com');
  assert.deepEqual(await preview('preview'),{ref:'test-placement',domain:'new.example.com'});
  await close('editor');
  await $('list').getByText('域名与路由').click();
  await $('addRoute').click();
  await $('routeDomain').waitFor();
  assert.ok(await $('change').isHidden());
  await close('drawer');
  for (const [kind,entry] of [['zone','example.com'],['edge','bj']]){
    await $('toggle').click();
    await $('menu').locator('[data-page="'+kind+'"]').click();
    await $('list').getByText(entry,{exact:true}).click();
    await $('list').getByText('站点维护 · 只读',{exact:true}).waitFor();
    assert.ok(await $('create').isHidden());
    assert.equal(await $('list').getByText('日志与连接').count(),0);
    await $('list').getByText('管理运行',{exact:true}).click();
    await $('summary').getByText(dep.name).waitFor();
    await close('drawer');
  }
  await go('network');
  await $('overview').getByText('站点维护 · 只读',{exact:true}).waitFor();
  await $('graph').locator('.station').first().waitFor();
  assert.equal(await $('graph').locator('a').count(),0);
  passed=true;
  await $('reload').click();
  await $('graph').locator('.online').waitFor();
  assert.equal(await $('graph').locator('a').getAttribute('href'),'https://old.example.com/music/webui/');
  assert.equal(await $('graph').locator('.member').count(),2);
  await $('graph').locator('.wires path').first().waitFor({state:'attached'});
  await $('enlarge').click();
  await $('expanded').locator('.member').last().waitFor();
  await page.keyboard.press('Escape');
  await $('theme').click();
  assert.ok(await page.locator('html.dark').count());
  await go('network');
  await $('list').locator('.tunnels').filter({hasText:'west'}).waitFor();
  await $('list').locator('.tunnels').filter({hasText:'WireGuard 主用 · FRP · TCP 备用'}).waitFor();
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await $('list').locator('.service-name').click();
  await $('routes').locator('.route').waitFor();
  await $('nodesTab').click();
  await $('details').getByText('发布负责人 b · 任期 7').waitFor();
  await $('details').getByText('等待心跳').waitFor();
  assert.equal(await $('details').locator('tbody tr').count(),3);
  await $('status').click();
  await $('details').getByText('启停与副本').click();
  await $('fields').getByText('调整副本数').click();
  const replicas=$('fields').locator('input[name=replicas]');
  await replicas.fill('3');
  await $('fields').getByText('滚动更新策略').click();
  const surge=$('fields').locator('[name=roll_max_surge]');
  await surge.fill('0');
  assert.equal(await $('fields').locator('[name=roll_max_unavailable]').evaluate(e=>e.checkValidity()),false);
  await surge.fill('1');
  await $('fields').locator('[name=roll_min_ready_seconds]').fill('5');
  assert.deepEqual(await preview('preview'),{ref:'scale-prod',replicas:3,
    rolling:{max_unavailable:0,max_surge:1,min_ready_seconds:5,drain_timeout:30}});
  await $('revise').click();
  await replicas.fill('4');
  assert.ok(await $('confirm').isDisabled());
  await close('editor');
  await close('drawer');
  passed=false;
  await go('environment');
  const envRow = $('list').locator('.inventory');
  for (const key of Object.values(network)) await envRow.getByText(key[0]).first().waitFor();
  const previous = await envRow.elementHandle();
  const search = page.waitForResponse(response => {
    if (response.url() !== 'http://127.0.0.1:8585/v1/call') return false;
    const request = response.request().postDataJSON();
    return request.action==='discover' && request.input.query===old.domain;
  });
  await page.getByLabel('搜索').fill(old.domain);
  await page.getByLabel('搜索').press('Enter');
  await search;
  await page.waitForFunction(row=>!row.isConnected,previous);
  assert.equal(requests.filter(r=>r.action==='discover').at(-1).input.query,old.domain);
  await $('list').getByText(old.domain).click();
  await $('networkTab').click();
  await button('解绑').waitFor();
  assert.match(await $('networkIntro').innerText(),/等待公网验证/);
  assert.match(await $('routes').innerText(),/解析尚未就绪/);
  assert.equal(await $('routes').locator('a').count(),0);
  assert.match(await $('routes').innerText(),/old\.example\.com\/music/);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await $('status').click();
  await $('change').click();
  await $('editor').waitFor();
  assert.equal(await $('action').inputValue(),'apply');
  assert.ok(await $('advanced').isHidden());
  await $('fields').locator('[name=revision]').selectOption('r1');
  assert.equal(await $('publishDomain').inputValue(),'');
  assert.deepEqual(await preview('preview'),{ref:'update-prod',revision:'r1'});
  await close('editor');
  await $('networkTab').click();
  await button('添加别名').click();
  assert.ok(await $('confirm').isDisabled());
  await $('routeDomain').fill('alias.example.com');
  await $('prepareRoute').click();
  const alias = {domain:'alias.example.com',path:'/music',endpoint:'web',
                 backends:old.backends,access:'authenticated'};
  const base = {deployment:dep.deployment,expected_revision:3};
  const remove = [{ingress_id:'ing-x',fallback:'deny'}];
  assert.deepEqual(await draft(),{...base,add:[alias]});
  assert.ok(!await $('args').isVisible());
  assert.match(await $('fields').innerText(),/alias.example.com/);
  await close('editor');
  await button('更换域名').click();
  await $('routeDomain').fill('alias.example.com');
  await $('prepareRoute').click();
  assert.deepEqual(await draft(),{...base,add:[alias],remove});
  await close('editor');
  await button('解绑').click();
  assert.deepEqual(await draft(),{...base,remove});
  await close('editor');
  await $('addRoute').click();
  await $('routeDomain').fill('other.example.com');
  await $('prepareRoute').click();
  assert.deepEqual(await preview(),{action:'set_ingress',input:{
    ...base,add:[{domain:'other.example.com',path:'/'}]}});
  assert.equal(requests.filter(r=>r.action==='set_ingress').length,0);
  await $('confirm').click();
  await $('editor').waitFor({state:'hidden'});
  await $('result').filter({hasText:'op-1'}).waitFor({state:'attached'});
  assert.equal(JSON.parse(await $('result').textContent()).operation_id,'op-1');
  assert.deepEqual(requests.filter(r=>r.action==='set_ingress'),
    [{action:'set_ingress',input:{plan_ref:'plan-x',confirm:true}}]);
  await $('networkTab').click();
  await button('添加别名').click();
  await $('routeDomain').fill('private.example.com');
  await close('drawer');
  await $('toggle').click();
  await $('logout').click();
  await page.getByLabel('管理凭据').waitFor();
  assert.ok(await $('ingressForm').isHidden());
  for (const id of ['routeDomain','routeEndpoint','publishDomain']) assert.equal(await $(id).inputValue(),'');
  for(const id of ['routes','graph','editTitle','summary','kind','list','expanded'])
    assert.equal(await $(id).textContent(),'');
  assert.equal((await $('args').inputValue()).includes(dep.deployment),false);
  assert.ok(await $('confirm').isDisabled());
  assert.deepEqual(errors,[]);
}
(async () => {
  const browser = await chromium.launch({headless:true,executablePath:process.env.LOOM_BROWSER_EXECUTABLE});
  try {await check(await browser.newPage({viewport:{width:390,height:844}}))}
  finally {await browser.close()}
})().catch(e => { console.error(e); process.exitCode=1; });
"""
