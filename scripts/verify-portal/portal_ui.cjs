// Real form and buttons, real TLS and SQLite-backed v1 responses; no route hooks, traces or HAR.
const assert = require('node:assert/strict');
const {readFileSync, writeFileSync} = require('node:fs');
const engines = require('playwright');
const {origin, sibling, engine, phase, profile, credential, screens, pins, oldCache, drafts, latch, seed, playwright_version,v2,batch,daily,accounts:accountsBatch,searchBatch,efficiency,bundled_chromium, cardFixture, planFixture, planningBatch, foreignFixture,completionFixture } = JSON.parse(readFileSync(0,'utf8'));
for (const u of [origin,sibling]) assert.match(u,/^https:\/\/127\.0\.0\.1:[1-9]\d{3,4}$/);
assert.notEqual(origin,sibling);
assert(['1.55.1','1.65.1'].includes(playwright_version));
assert.equal(require('playwright/package.json').version,playwright_version);
const api = '/api/ledger/', start = origin + '/finance/?source=pwa';
const conflictCode = 'IDEMPOTENCY_CONFLICT';
const OLD = '合成｜前版離線草稿', ONLINE = '合成｜線上記帳', CLASH = '合成｜衝突草稿', NEXT = '合成｜後續草稿';
const originals = ['finova-v1-api','finova-v1-app'];
const unrelated = ['fixture-unrelated','finova-ios-shell-unrelated'];
let ctx, step = 'launch';

async function main() {
  ctx = await engines[engine].launchPersistentContext(profile, {
    ignoreHTTPSErrors:false, locale:'zh-TW', viewport:{width:390,height:844}, hasTouch:engine==='webkit',colorScheme:'dark',
    ...(engine === 'chromium' ? {executablePath:bundled_chromium?'/ms-playwright/chromium-1193/chrome-linux/chrome':'/fixture/chromium/chrome',args:['--no-proxy-server','--disable-background-networking','--disable-dev-shm-usage']} : {}),
  });
  const page = ctx.pages()[0] ?? await ctx.newPage();
  page.setDefaultTimeout(7500);
  const facts = {browser:ctx.browser().version(), native_online:await page.evaluate(() => navigator.onLine)};
  if (!facts.native_online) await ctx.addInitScript(() => {
    // The network-none namespace has no active external interface. Only override
    // the online presentation hint, not Fetch, TLS, the SW or the real offline mode.
    window.__finovaFixtureOnline = true;
    Object.defineProperty(Navigator.prototype,'onLine',{configurable:true,get:() => window.__finovaFixtureOnline});
  });
  const failures = [], requests = [];
  let negativeCors = false;
  page.on('pageerror', e => {
    // WebKit also signals the explicit sibling CORS denial as a page error.
    // Accept that exact negative fixture event only; the edge separately demands
    // a 403 preflight and zero cross-origin POSTs.
    // Playwright can parse the scheme in WebKit's console error as Error.name.
    // Match the exact remaining authority/path and denial, not its scheme.
    const corsSuffix = new URL(origin).host+api+'transactions due to access control checks.';
    if (engine==='webkit' && negativeCors && step==='same-host sibling exact port and no bearer' &&
        String(e.message).endsWith(corsSuffix)) {
      facts.fixture_negative_cors_pageerror = true; return;
    }
    const where = /assets\/index-[A-Za-z0-9_-]+\.js:\d+:\d+/.exec(e.stack ?? '')?.[0];
    const kind = ['TypeError','ReferenceError','Error','SyntaxError'].includes(e.name) ? e.name : 'other';
    const reason = String(e.message ?? '').replace(/[A-Za-z0-9_-]{30,}/g,'redacted').replace(/[^A-Za-z0-9_. :/-]/g,' ').slice(0,120);
    failures.push(`pageerror ${kind} ${step}${where ? ' '+where : ''} ${reason}`);
  });
  ctx.on('request', req => {
    const u = new URL(req.url());
    if (['http:','https:'].includes(u.protocol) && ![origin,sibling].includes(u.origin)) failures.push('external-http');
    // A CORS-blocked attempt from the sibling can emit Playwright's provisional
    // POST event even when only its OPTIONS reaches the edge. All wire methods
    // (including that OPTIONS) are independently checked by the fixture edge.
    if (u.origin === origin && u.pathname.startsWith(api) && req.frame().url().startsWith(origin+'/')) requests.push(req);
  });
  const button = name => page.getByRole('button',{name,exact:true});
  const head = name => page.getByRole('heading',{name,exact:true}).first();
  const region = name => page.getByRole('region',{name:v2 && name==='支出詳情' ? '記錄詳情' : v2 && name==='歷史現金支出' ? '歷史收支' : name,exact:true});
  const bottom = page.getByRole('navigation',{name:'底部導覽'});
  const rail = page.getByRole('navigation',{name:'主導覽'});
  const row = title => region('已入帳').locator('[data-confirmed-id]').filter({has:page.getByText(title,{exact:true})});
  const form = page.locator('#ios-login');
  const response = (method,path) => {if(searchBatch&&method==='GET'&&path==='history')path='portal/search';const pending=page.waitForResponse(r => r.request().method()===method && new URL(r.url()).origin===origin && new URL(r.url()).pathname===api+path);pending.catch(()=>{});return pending;};
  const txResponse = () => response('POST','transactions');
  const txPosts = () => requests.filter(r => r.method()==='POST' && new URL(r.url()).pathname===api+'transactions');
  const show = async label => { await button(label).waitFor(); };
  const setOffline = async offline => {
    await ctx.setOffline(offline);
    if (!facts.native_online) await page.evaluate(value => {
      window.__finovaFixtureOnline = !value;
      window.dispatchEvent(new Event(value ? 'offline' : 'online'));
    },offline);
    await page.waitForFunction(v => navigator.onLine===!v,offline);
  };
  const envelope = async (r,status) => {
    assert.equal(r.status(),status);
    const h = await r.allHeaders();
    assert.equal(h['cache-control'],'private, no-store');
    assert.equal(h['referrer-policy'],'no-referrer');
    assert(h['content-type'].startsWith('application/json') && h['content-security-policy'].includes("connect-src 'self'"));
    assert(!Object.keys(h).some(k => k.startsWith('access-control-') || ['location','set-cookie'].includes(k)));
    const j = await r.json();
    assert.equal(j.version,1);
    assert(status === 200 ? ('data' in j && !('error' in j)) : ('error' in j && !('data' in j)));
    return j;
  };
  const getQueue = () => page.evaluate(() => new Promise((resolve,reject) => {
    const r = indexedDB.open('finova-ios-pwa',1);
    r.onupgradeneeded = () => r.transaction.abort();
    r.onerror = reject;
    r.onsuccess = () => {
      const db = r.result;
      if (db.objectStoreNames.length !== 1 || db.objectStoreNames[0] !== 'queue') { db.close(); reject(new Error('unexpected store')); return; }
      const read = db.transaction('queue','readonly').objectStore('queue').getAll();
      read.onerror = reject;
      read.onsuccess = () => { db.close(); resolve(read.result); };
    };
  }));
  const locked = async () => {
    await form.waitFor();
    assert.equal(await page.locator('#ios-confirmed,#ios-pending,#entry-page,.acc-row,.ios-detail,[data-a=ios-add]').count(),0);
    assert.equal(await page.getByText('Synthetic legacy from chat',{exact:true}).count(),0);
    assert.equal(await page.getByText('測試錢包',{exact:true}).count(),0);
    assert.equal(await page.locator('#owner-credential').inputValue(),'');
  };
  const privateStorage = async (token, unrelatedCaches = []) => {
    assert.deepEqual(await ctx.cookies(),[]);
    const state = await page.evaluate(async pin => {
      const cacheNames = (await caches.keys()).sort();
      const cache = cacheNames.includes(pin.cache) ? await caches.open(pin.cache) : null;
      const keys = cache ? await cache.keys() : [], sums = {};
      for (const k of keys) {
        if (new URL(k.url).origin !== location.origin) throw new Error('cache origin');
        const b = await (await cache.match(k)).arrayBuffer();
        sums[new URL(k.url).pathname] = [...new Uint8Array(await crypto.subtle.digest('SHA-256',b))].map(x=>x.toString(16).padStart(2,'0')).join('');
      }
      const local = Object.fromEntries(Object.keys(localStorage).map(k => [k,localStorage.getItem(k)]));
      return {emptyCookie:document.cookie==='',session:sessionStorage.length,local,cacheNames,sums,
              indexHit:!!await cache?.match('/finance/index.html')};
    },pins);
    assert(state.emptyCookie && state.session === 0);
    const localPreferences={'fin-theme':['light','dark','system'],'finova-hide-archived-accounts':['0','1']};
    assert(Object.entries(state.local).every(([key,value]) => localPreferences[key]?.includes(value)));
    const namespaces = [pins.cache,...unrelatedCaches].sort();
    const missing = namespaces.filter(n => !state.cacheNames.includes(n)), extra = state.cacheNames.filter(n => !namespaces.includes(n));
    if (missing.length || extra.length) process.stderr.write(`PORTAL_FAIL cache names ${state.cacheNames.length} missing ${missing.length} extra ${extra.length} stale ${extra.includes(oldCache)} old-api ${extra.includes(originals[0])} old-app ${extra.includes(originals[1])}\n`);
    assert.deepEqual(state.cacheNames,namespaces);
    const differences = Object.keys(pins.assets).filter(p => pins.assets[p]!==state.sums[p]);
    const emptyWebKit = engine==='webkit' && playwright_version==='1.55.1' && Object.keys(state.sums).length===0 && !state.indexHit;
    if (emptyWebKit && !facts.cache_api_control) {
      // This loopback MiniBrowser fixture can expose namespaces but no readable
      // Cache entries, even from an explicit independent put. Distinguish that
      // platform limitation from a partially populated or altered app cache.
      const probe = await page.evaluate(async () => {
        const name = 'fixture-cache-capability';
        const c = await caches.open(name);
        try {
          const original = await fetch('/finance/index.html',{credentials:'omit',mode:'same-origin',redirect:'error',cache:'reload'});
          const rebuilt = new Response(await original.clone().arrayBuffer(),{headers:original.headers});
          await c.put('/finance/index.html',original);
          await c.put('/finance/index.html?fixture=cloned',rebuilt);
          await c.put('/finance/index.html?fixture=sentinel',new Response('fixture synthetic'));
          return [(await c.keys()).length,...await Promise.all(['','?fixture=cloned','?fixture=sentinel'].map(async s=>!!await c.match('/finance/index.html'+s)))];
        } finally { await caches.delete(name); }
      });
      assert.deepEqual(probe,[0,false,false,false]);
      facts.cache_api_control = probe;
    }
    if (!emptyWebKit && (differences.length || Object.keys(state.sums).length!==Object.keys(pins.assets).length)) {
      process.stderr.write(`PORTAL_FAIL cache byte pins entries ${Object.keys(state.sums).length} index-hit ${state.indexHit} changed ${differences.join(' ').replace(/[^A-Za-z0-9_./ -]/g,' ')}\n`);
    }
    if (!emptyWebKit) assert.deepEqual(state.sums,pins.assets);
    for (const name of unrelatedCaches) {
      const safe = await page.evaluate(async n => {
        const r = await (await caches.open(n)).match('/fixture-marker');
        return r ? (await r.text()) === 'unrelated fixture marker' : null;
      },name);
      assert.equal(safe,emptyWebKit ? null : true);
    }
    if (token) {
      const body = await getQueue();
      assert(!JSON.stringify(body).includes(token) && !JSON.stringify(body).includes(credential));
    }
    facts.pinned_sw_static_entries = Object.keys(state.sums).length;
    facts.no_private_browser_cache_or_auth_storage = true;
  };
  const openDocument = async (path = batch&&phase!=='portal-batch'?origin+'/finance/transactions':start) => {
    const nav = await page.goto(path);
    assert(nav.ok() && await page.evaluate(() => isSecureContext));
    assert((await nav.allHeaders())['content-type'].startsWith('text/html'));
    assert.equal((await nav.allHeaders())['referrer-policy'],'no-referrer');
    await page.waitForFunction(() => !!navigator.serviceWorker.controller,undefined,{timeout:14500});
    await locked();
  };
  const login = async (readStatus=200) => {
    await form.locator('input').fill(credential);
    const waiting = [response('POST','auth/login'),response('GET','catalog'),response('GET','transactions')];
    await form.getByRole('button').click();
    const [loginRes, cat, recent] = waiting;
    const auth = await envelope(await loginRes,200);
    const token = auth.data.access_token;
    assert.equal(auth.data.authenticated,true);
    assert.match(token,/^[A-Za-z0-9_-]{43}$/); assert.notEqual(token,credential);
    if (latch && !facts.loading_painted_before_real_response) {
      step = 'real loading state while GET is held';
      await region('已入帳').getByText('正在載入最近紀錄…',{exact:true}).waitFor();
      await shot('loading');
      assert.match(latch,/^\/tmp\/[A-Za-z0-9_./-]+\/release\.flag$/);
      writeFileSync(latch,'allow real read\n',{flag:'wx',mode:0o600});
      facts.loading_painted_before_real_response = true;
    }
    const catRes = await cat, recentRes = await recent;
    const d = await envelope(catRes,readStatus), list = await envelope(recentRes,readStatus);
    for (const r of [catRes,recentRes]) assert.equal(await r.request().headerValue('authorization'),'Bearer '+token);
    facts.ui_login = 200;
    return {token,cat:d,rec:list};
  };
  const logout = async () => {
    const ack = response('POST','auth/logout');
    await button('登出').click();
    assert.deepEqual((await envelope(await ack,200)).data,{authenticated:false});
    await locked();
    facts.ui_logout = 200;
  };
  const shot = async name => {
    if (!screens) return;
    assert.match(name,/^[a-z-]+$/);
    assert.equal(await form.count(),0);
    const file = `${engine}-${name}.png`;
    await page.screenshot({path:'/fixture/screens/'+file,animations:'disabled',caret:'hide',scale:'css'});
    (facts.screens ??= []).push(file);
  };
  const capture = async (name, amount, useKeys = false, old = false) => {
    await page.evaluate(() => scrollTo(0,0));
    const plus = button('新增記錄');
    if (useKeys) { await plus.focus(); await plus.press('Enter'); } else if (engine==='webkit') await plus.tap(); else await plus.click();
    const entry = page.locator('#entry-page');
    await entry.waitFor();
    const cat = entry.getByRole('button',{name:'測試餐飲',exact:true});
    if (useKeys) { await cat.focus(); await cat.press('Space'); } else if (engine==='webkit') await cat.tap(); else await cat.click();
    const inp = entry.getByLabel('金額',{exact:true});
    if (useKeys) { await inp.fill(''); await inp.pressSequentially(amount); } else await inp.fill(amount);
    await entry.getByLabel('名稱（選填）',{exact:true}).fill(name);
    assert.equal(await entry.getByLabel('名稱（選填）',{exact:true}).inputValue(),name);
    if (!old) {
      const picker = entry.getByRole('button',{name:v2 ? /^帳戶：/ : /^現金帳戶：/});
      await picker.click();
      const choice = entry.getByRole('button',{name:'測試零用金',exact:true});
      if (useKeys) await choice.press('Enter'); else await choice.click();
      assert.equal(await entry.getByLabel('名稱（選填）',{exact:true}).inputValue(),name);
      await entry.getByLabel('備註',{exact:true}).fill('隔離驗證・合成資料');
      if (useKeys) await entry.getByLabel('時間',{exact:true}).fill('00:00');
    }
    const save = entry.getByRole('button',{name:'儲存支出',exact:true});
    if (useKeys) await save.press('Enter'); else if (engine==='webkit') await save.tap(); else await save.click();
    await entry.waitFor({state:'detached'});
  };
  const assertBody = (draft,name) => {
    assert.equal(draft.key,draft.body.idempotency_key); assert.match(draft.key,/^web:/);
    assert.equal(draft.body.merchant,name); assert.equal(draft.body.currency,'TWD');
    assert.equal(draft.body.type,'expense'); assert.equal(draft.body.category_key,'food');
    assert.deepEqual(draft.body.tag_ids,[]); assert.equal(draft.body.project_id,null);
  };
  const pending = region('待同步'), conflict = region('同步衝突待處理');
  const offText = '未確認同步結果，已保留原紀錄，可重試。';
  const retry = button('重試同步／更新');
  const initialRequests = () => assert.equal(requests.length,0);
  const finish = (extra={}) => {
    for (const failure of failures) process.stderr.write(`PORTAL_FAIL observed ${failure}\n`);
    assert.deepEqual(failures,[]);
    return {facts,...extra};
  };
  step = 'trusted HTTPS locked and static SW';
  await openDocument();
  if(phase==='completion-batch'){
    const {token}=await login();
    const current=completionFixture.today;
    const settings=()=>bottom.getByRole('link',{name:'設定',exact:true}).click();
    const data=async waiting=>(await envelope(await waiting,200)).data;
    const scrollClick=async locator=>{await locator.evaluate(el=>el.scrollIntoView({block:'center'}));await locator.click();};
    step='post an original currency expense and attach private receipt details';
    await button('新增記錄').click();
    const entry=page.locator('#entry-page');
    await entry.locator('[data-a=e-main][data-v=food]').click();
    await entry.getByRole('button',{name:/^帳戶：/}).click();
    await entry.getByRole('button',{name:/^合成美元銀行/}).click();
    await entry.getByLabel('金額',{exact:true}).fill('3.68');
    await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成收據支出');
    let ack=txResponse();
    await scrollClick(entry.getByRole('button',{name:'儲存支出',exact:true}));
    const first=(await data(ack)).transaction;
    assert.equal(first.amount.currency,'USD');
    await entry.waitFor({state:'detached'});
    await bottom.getByRole('link',{name:'每日明細',exact:true}).click();
    await scrollClick(page.locator('[data-confirmed-id="'+first.id+'"]'));
    ack=response('GET','portal/record-extras');await scrollClick(button('商家、發票與收據'));
    const original=await data(ack);
    assert.equal(original.store,null);
    const extras=page.locator('#extras-edit');
    await extras.locator('[name=store]').fill('合成商家');
    await extras.locator('[name=invoice]').fill('AB-12345678');
    await extras.locator('[name=reward]').fill('0.27');
    ack=response('GET','portal/record-extras');
    await scrollClick(extras.getByRole('button',{name:'儲存記帳資料',exact:true}));
    const stored=await data(ack);
    assert.equal(stored.reward,'0.27');assert.equal(stored.store,'合成商家');
    const png=await page.evaluate(()=>{
      const canvas=document.createElement('canvas');canvas.width=20;canvas.height=16;
      const ctx=canvas.getContext('2d');ctx.fillStyle='#374';ctx.fillRect(0,0,20,16);
      return canvas.toDataURL().split(',')[1];
    });
    const upload=page.locator('#extras-attachment');
    await upload.locator('input[type=file]').setInputFiles({name:'fixture-receipt.png',mimeType:'image/png',buffer:Buffer.from(png,'base64')});
    ack=response('GET','portal/record-extras');
    await scrollClick(upload.getByRole('button',{name:'儲存收據照片',exact:true}));
    assert.equal((await data(ack)).photos.length,1);
    ack=response('GET','portal/receipt-photo');await scrollClick(button('查看照片'));
    assert.equal((await data(ack)).type,'image/jpeg');
    await page.getByAltText('收據照片',{exact:true}).waitFor();
    step='open a receivable then settle part of the principal';
    await settings();ack=response('GET','portal/obligations');
    await page.getByRole('link',{name:'應收應付',exact:true}).click();await data(ack);
    await scrollClick(button('新增應收應付'));
    const obligation=page.locator('#obligation-form');
    const fill=async fields=>{for(const [name,value] of Object.entries(fields))await obligation.locator('[name='+name+']').fill(value);};
    await obligation.locator('[name=account]').selectOption('SUSD');
    await fill({name:'合成應收',counterparty:'合成對象',amount:'12.45',occurred_at:current+'T00:00'});
    ack=response('GET','portal/obligations');
    await scrollClick(obligation.getByRole('button',{name:'確認建立',exact:true}));
    const cases=await data(ack);
    assert.equal(cases.rows[0].remaining,'12.45');
    await scrollClick(button('登記收回'));
    await obligation.locator('[name=account]').selectOption('SUSD');
    await fill({amount:'5.10',occurred_at:current+'T00:00'});
    ack=response('GET','portal/obligations');await scrollClick(obligation.getByRole('button',{name:'確認結清',exact:true}));
    assert.equal((await data(ack)).rows[0].remaining,'7.35');
    step='query original currency reporting and retain the filter in drilldown';
    await bottom.getByRole('link',{name:'報表',exact:true}).click();
    const report=page.locator('#portal-report-search');
    await report.locator('[name=currency]').selectOption('USD');
    await report.locator('[name=exclude_projects]').check();
    ack=response('GET','portal/report');
    await scrollClick(report.getByRole('button',{name:'查詢報表',exact:true}));
    const completed=await data(ack);
    assert.equal(completed.currency,'USD');assert(completed.exclude_projects);
    assert.equal(completed.kpi.expense.USD,'3.68');
    assert.equal(completed.merchants[0].merchant,'合成收據支出');
    await page.getByRole('heading',{name:'USD收支趨勢',exact:true}).waitFor();
    ack=response('GET','portal/search');
    await scrollClick(button('查 USD 收支明細'));
    assert.deepEqual((await data(ack)).rows.map(row=>row.id),[first.id]);
    step='save owner reminder preferences through the planning panel';
    await settings();
    await page.getByRole('link',{name:'預算、專案與目標',exact:true}).click();
    ack=response('GET','portal/reminders');await scrollClick(button('待處理'));await data(ack);
    await scrollClick(button('提醒設定'));
    const prefs=page.locator('#plan-editor');
    await prefs.locator('[name=reconcile_days]').fill('18');
    await prefs.locator('[name=card_days]').fill('5');
    ack=response('GET','portal/reminders');await scrollClick(prefs.getByRole('button',{name:'儲存規劃',exact:true}));
    assert.deepEqual((await data(ack)).settings,{card_days:5,reconcile_days:18});
    step='preview grouped expiry and leave the schedule disabled';
    await settings();await scrollClick(button('帳務整理工具'));
    const organization=page.locator('#organization-preview');
    await organization.locator('[name=action]').selectOption('purge-groups');
    ack=response('POST','portal/organization/preview');
    await scrollClick(organization.getByRole('button',{name:'預覽帳務整理',exact:true}));
    assert.equal((await data(ack)).rows.length,0);
    await page.getByText('整組到期清理排程',{exact:true}).click();
    const schedule=page.locator('#trash-schedule-form');
    assert.equal(await schedule.locator('[name=enabled]').isChecked(),false);
    await schedule.locator('[name=hour]').fill('4');
    ack=response('GET','portal/organization');await scrollClick(schedule.getByRole('button',{name:'儲存清理排程',exact:true}));
    const configured=(await data(ack)).schedule;assert.equal(configured.hour,4);assert.equal(configured.enabled,false);
    await privateStorage(token);await logout();await page.goto(origin+'/finance/settings/receivables');await locked();
    facts.completion={metadata:true,receipt_upload:true,receipt_read:true,obligation:true,partial_settlement:true,
      currency_report:true,readonly_drilldown:true,reminder_preferences:true,group_purge_preview:true,schedule_opt_in:true,logout_locked:true};
    return finish();
  }
  if(phase==='foreign-batch'){
    const {token}=await login();
    const current=foreignFixture.today;
    const settings=()=>bottom.getByRole('link',{name:'設定',exact:true}).click();
    const scrollClick=async locator=>{await locator.evaluate(el=>el.scrollIntoView({block:'center'}));await locator.click();};
    const data=async waiting=>(await envelope(await waiting,200)).data;
    const accountList=async()=>{
      const waiting=response('GET','portal/accounts');
      await bottom.getByRole('link',{name:'帳戶總覽',exact:true}).click();
      return data(waiting);
    };
    step='set up an original currency template and save through the ordinary entry queue';
    await settings();
    const templatesRead=response('GET','portal/templates');
    await page.getByRole('link',{name:'常用記帳範本',exact:true}).click();
    await data(templatesRead);await scrollClick(button('新增範本'));
    const template=page.locator('#portal-template-form');
    await template.locator('[name=name]').fill('合成美元範本');
    await template.locator('[name=account_key]').selectOption('RUSD');
    await template.locator('[name=category_key]').selectOption('food');
    await template.locator('[name=amount]').fill('12.34');
    await template.locator('[name=merchant]').fill('合成美元消費');
    let ack=response('POST','portal/templates/create');
    await scrollClick(template.getByRole('button',{name:'儲存範本',exact:true}));
    await data(ack);await page.getByText('範本已儲存；沒有新增或修改帳務。',{exact:true}).waitFor();
    await scrollClick(button('套用'));
    const entry=page.locator('#entry-page');
    await entry.getByText('支出 · USD',{exact:true}).waitFor();
    assert.equal(await entry.getByLabel('金額',{exact:true}).inputValue(),'12.34');
    assert.equal(txPosts().length,0);
    ack=txResponse();
    await entry.getByRole('button',{name:'儲存支出',exact:true}).click();
    const first=(await data(ack)).transaction;
    assert.deepEqual([first.amount.currency,first.amount.amount,first.account.account_key],['USD','12.34','RUSD']);
    await entry.waitFor({state:'detached'});
    const accounts=await accountList();
    assert.equal(accounts.foreign_accounts.find(acc=>acc.id==='RUSD').balance,'37.66');
    await page.getByRole('region',{name:'外幣帳戶餘額'}).getByText('USD · 37.66',{exact:true}).waitFor();
    step='surface recent and frequent categories after confirmation';
    await button('新增記錄').click();
    const shortcut=entry.getByRole('button',{name:'最近使用：測試餐飲',exact:true});
    await scrollClick(shortcut);
    assert.equal(await shortcut.getAttribute('aria-pressed'),'true');
    await entry.getByRole('group',{name:'常用分類',exact:true}).waitFor();
    await entry.locator('[data-a=e-close]').click();
    step='confirm one recurring USD expense and check its budget and report';
    await settings();ack=response('GET','portal/planning');
    await page.getByRole('link',{name:'預算、專案與目標',exact:true}).click();await data(ack);
    await scrollClick(button('週期提醒'));await scrollClick(button('新增週期規則'));
    const editor=page.locator('#plan-editor');
    for(const [field,value] of [['name','合成美元週期'],['amount','4.25'],['start',current],['time','00:00']])await editor.locator('[name='+field+']').fill(value);
    for(const [field,value] of [['account','RUSD'],['category','food']])await editor.locator('[name='+field+']').selectOption(value);
    ack=response('POST','portal/planning/rule');
    await scrollClick(editor.getByRole('button',{name:'儲存規劃',exact:true}));await data(ack);
    await page.getByText(/支出 · .*4\.25 USD/).waitFor();
    page.once('dialog',dialog=>dialog.accept());
    ack=response('POST','portal/planning/rule-confirm');
    await scrollClick(button('確認週期入帳'));await data(ack);
    await button('確認週期入帳').waitFor({state:'detached'});
    await scrollClick(button('月度預算'));
    const budget=page.locator('#plan-filter');
    await budget.locator('[name=currency]').selectOption('USD');
    ack=response('GET','portal/budget');
    await scrollClick(budget.getByRole('button',{name:'查看預算',exact:true}));
    assert.equal((await data(ack)).total_used,'16.59');
    ack=response('GET','portal/report');
    await bottom.getByRole('link',{name:'報表',exact:true}).click();
    assert.equal((await data(ack)).kpi.expense.USD,'16.59');
    ack=response('GET','portal/search');await scrollClick(button('查 USD 收支明細'));
    assert.equal((await data(ack)).summary.expense,'16.59');
    await page.getByText('報表明細（唯讀）',{exact:true}).waitFor();
    assert.equal(await button('批次整理收支').count(),0);
    step='bulk delete and restore a USD expense without changing its amount';
    await accountList();
    ack=response('GET','portal/search');
    await scrollClick(page.getByRole('region',{name:'外幣帳戶餘額'}).getByRole('button',{name:'查詢收支',exact:true}));
    assert.equal((await data(ack)).summary.currency,'USD');
    await scrollClick(button('批次整理收支'));
    const bulk=page.locator('#bulk-edit-form');
    await bulk.locator('[name=action]').selectOption('delete');
    await bulk.getByRole('checkbox',{name:/合成美元消費/}).check();
    ack=response('POST','portal/bulk-edit/preview');
    await scrollClick(bulk.getByRole('button',{name:'預覽批次整理',exact:true}));
    assert.equal((await data(ack)).totals_by_currency.USD.expense,'12.34');
    ack=response('POST','portal/bulk-edit/confirm');await scrollClick(button('確認批次刪除'));
    assert.deepEqual((await data(ack)).ids,[first.id]);
    await settings();
    await page.getByRole('link',{name:'最近刪除 · 30 天內復原',exact:true}).click();
    await scrollClick(button('批次復原收支'));
    await bulk.getByRole('checkbox',{name:/合成美元消費/}).check();
    ack=response('POST','portal/bulk-edit/preview');
    await scrollClick(bulk.getByRole('button',{name:'預覽批次復原',exact:true}));
    assert.equal((await data(ack)).totals_by_currency.USD.expense,'12.34');
    ack=response('POST','portal/bulk-edit/confirm');await scrollClick(button('確認批次復原'));
    assert.deepEqual((await data(ack)).ids,[first.id]);
    step='preview related categories and explicitly preserve the target budget';
    await settings();await scrollClick(button('帳務整理工具'));
    const organization=page.locator('#organization-preview');
    await organization.locator('[name=source]').selectOption('RSource');
    await organization.locator('[name=target]').selectOption('RTarget');
    const mergePreview=async()=>{
      const waiting=response('POST','portal/organization/preview');
      await scrollClick(organization.getByRole('button',{name:'預覽帳務整理',exact:true}));
      return data(waiting);
    };
    const blocked=await mergePreview();assert.equal(blocked.budget_conflicts,1);assert(blocked.blockers.length);
    assert(blocked.refs.some(row=>row.type==='child'));assert(blocked.refs.some(row=>row.type==='alias'));
    await organization.locator('[name=budget_policy]').selectOption('keep-target');
    assert.deepEqual((await mergePreview()).blockers,[]);
    const confirmation=page.locator('#organization-confirm');
    await confirmation.locator('input').fill('合成舊主分類');
    ack=response('POST','portal/organization/confirm');
    await scrollClick(confirmation.getByRole('button',{name:'確認帳務整理',exact:true}));
    assert.equal((await data(ack)).status,'updated');
    await privateStorage(token);await logout();
    assert.equal(txPosts().length,1);
    facts.foreign={template:true,original_amount:true,original_balance:true,shortcuts:true,recurring:true,budget:true,
      report:true,bulk_original_amount:true,bulk_restore:true,category_budgets:true,category_relationships:true,logout_locked:true};
    return finish();
  }
  if(phase==='planning-batch'){
    const {token}=await login();
    const current=planFixture.today;
    const settings=()=>bottom.getByRole('link',{name:'設定',exact:true}).click();
    const openPlanning=async()=>{await settings();const waiting=response('GET','portal/planning');await page.getByRole('link',{name:'預算、專案與目標',exact:true}).click();return (await envelope(await waiting,200)).data;};
    const scrollClick=async locator=>{await locator.evaluate(el=>el.scrollIntoView({block:'center'}));await locator.click();};
    const editor=page.locator('#plan-editor');
    const set=(name,value)=>editor.locator('[name='+name+']').fill(value);
    const select=(name,value)=>editor.locator('select[name='+name+']').selectOption(value);
    const save=async(action)=>{
      const committed=response('POST','portal/planning/'+action),refreshed=response('GET','portal/planning'),budget=response('GET','portal/budget');
      await scrollClick(editor.getByRole('button',{name:'儲存規劃',exact:true}));
      const applied=(await envelope(await committed,200)).data;
      const state=(await envelope(await refreshed,200)).data;
      const monthly=(await envelope(await budget,200)).data;
      await page.getByText('已更新規劃。',{exact:true}).waitFor();
      return {id:applied.id,state,monthly};
    };
    step='set current month budget and activate rollover';
    await openPlanning();
    await scrollClick(button('設定月總／分類預算'));
    await set('amount','100');
    await editor.locator('[name=rollover]').check();
    const first=await save('budget');
    assert.equal(first.monthly.lines[0].base,'100');
    assert.equal(first.monthly.lines[0].rollover,true);
    step='add an explicit same-currency budget for the next month';
    const nextDate=new Date(first.monthly.month+'-01T12:00:00Z');
    nextDate.setUTCMonth(nextDate.getUTCMonth()+1);
    const nextMonth=nextDate.toISOString().slice(0,7);
    const budgetFilter=page.locator('#plan-filter');
    const addBudget=button('設定月總／分類預算');
    const readMonth=async month=>{
      const waiting=response('GET','portal/budget');
      await budgetFilter.locator('[name=month]').fill(month);
      await scrollClick(budgetFilter.getByRole('button',{name:'查看預算',exact:true}));
      return (await envelope(await waiting,200)).data;
    };
    assert.equal((await readMonth(nextMonth)).lines[0].effective_month,first.monthly.month);
    await scrollClick(addBudget);
    await set('amount','120');
    await editor.locator('[name=rollover]').check();
    const second=(await save('budget')).monthly.lines[0];
    assert.equal(second.base,'120');
    assert.equal(second.effective_month,nextMonth);
    assert.equal(Number(second.limit),120+Math.max(0,Number(first.monthly.lines[0].remaining)));
    assert.equal((await readMonth(first.monthly.month)).lines[0].base,'100');
    step='create independent project and configure its category budget';
    await scrollClick(button('專案'));
    await scrollClick(button('新增專案'));
    await set('name','合成週末專案');
    await editor.locator('[name=count_monthly]').uncheck();
    const project=(await save('project')).id;
    const card=page.locator('details[data-plan-item="'+project+'"]');
    await card.locator('summary').click();
    await scrollClick(card.getByRole('button',{name:'設定專案預算',exact:true}));
    await select('category','food');await set('amount','100');
    await save('project-budget');
    step='assign real expense to the project from ordinary entry';
    await button('新增記錄').click();
    const entry=page.locator('#entry-page');
    await entry.locator('[data-a=e-main][data-v=food]').click();
    await entry.getByRole('button',{name:/^專案：/}).click();
    await entry.getByRole('button',{name:/^合成週末專案/}).click();
    await entry.getByLabel('金額',{exact:true}).fill('80');
    await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成專案支出');
    let ack=txResponse();await entry.getByRole('button',{name:'儲存支出',exact:true}).click();
    assert.equal((await envelope(await ack,200)).data.transaction.project.project_id,project);
    await entry.waitFor({state:'detached'});
    if(!await card.count())await openPlanning();
    const monthlyAck=response('GET','portal/budget');
    await scrollClick(button('月度預算'));
    await page.locator('#plan-filter').getByRole('button',{name:'查看預算',exact:true}).click();
    assert.equal((await envelope(await monthlyAck,200)).data.total_used,first.monthly.total_used);
    await scrollClick(button('專案'));
    const projectPanel=page.locator('details[data-plan-item="'+project+'"]');
    if(await projectPanel.getAttribute('open')===null)await projectPanel.locator('summary').click();
    await projectPanel.getByText(/已達 80%/).waitFor();
    const results=response('GET','portal/search');
    await scrollClick(projectPanel.getByRole('button',{name:'查看專案紀錄',exact:true}));
    assert.equal((await envelope(await results,200)).data.rows.length,1);
    await page.locator('[data-a=ios-history-back]').click();
    step='track manual savings and available balance without creating expenses';
    await scrollClick(button('存錢目標'));
    await scrollClick(button('新增目標'));
    await set('name','合成手動目標');await set('target','1000');await set('start_amount','100');
    const goal=(await save('goal')).id;
    const goalCard=page.locator('details[data-plan-item="'+goal+'"]');
    await goalCard.locator('summary').click();
    for(const [direction,amount,expected] of [['in','300','400'],['out','50','350']]){
      await scrollClick(goalCard.getByRole('button',{name:'記錄存入／取出',exact:true}));
      await select('direction',direction);await set('amount',amount);
      const update=await save('goal-entry');
      assert.equal(update.state.goals.find(row=>row.id===goal).current,expected);
    }
    await scrollClick(button('新增目標'));
    await set('name','合成連結目標');await set('target','1500');await select('mode','linked_account');
    await select('account','QBank');
    assert.equal((await save('goal')).state.goals.find(row=>row.name==='合成連結目標').current,'1250');
    step='show a recurring reminder and post only when explicitly confirmed';
    await scrollClick(button('週期提醒'));await scrollClick(button('新增週期規則'));
    await set('name','合成週期額度');await set('amount','20');await select('account','QBank');await select('category','food');
    await set('start',current);await set('time','00:00');
    const rule=await save('rule');
    assert(rule.state.rules[0].due);assert.equal(rule.monthly.total_used,first.monthly.total_used);
    page.once('dialog',dialog=>dialog.accept());
    ack=response('POST','portal/planning/rule-confirm');const budgetAfter=response('GET','portal/budget');
    await scrollClick(button('確認週期入帳'));
    await envelope(await ack,200);
    assert.equal(Number((await envelope(await budgetAfter,200)).data.total_used),Number(first.monthly.total_used)+20);
    assert.equal(txPosts().length,1);
    await privateStorage(token);await logout();
    await page.goto(origin+'/finance/planning');await locked();
    facts.planning={budget:true,rolled_setting:true,cross_month_add:true,project_expense:true,project_excluded:true,project_search:true,
      manual_goal:true,linked_goal:true,recurring_confirmation:true,recurring_budget_once:true,logout_locked:true};
    return finish();
  }
  if(phase==='card-fx-batch'){
    const {token}=await login();
    const {close,opening,today:currentDate}=cardFixture;
    const settings=()=>bottom.getByRole('link',{name:'設定',exact:true}).click();
    const daily=()=>bottom.getByRole('link',{name:'每日明細',exact:true}).click();
    const newEntry=async()=>{await button('新增記錄').click();return page.locator('#entry-page');};
    const scrollClick=async locator=>{await locator.evaluate(el=>el.scrollIntoView({block:'center'}));await locator.click();};
    step='record card charge from the normal expense entry';
    let entry=await newEntry();
    await entry.locator('[data-a=e-main][data-v=food]').click();
    await entry.getByRole('button',{name:/^帳戶：/}).click();
    await entry.getByRole('button',{name:'合成信用卡',exact:true}).click();
    await entry.getByLabel('金額',{exact:true}).fill('100');
    await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成信用卡消費');
    await entry.locator('#e-d').fill(close);
    await entry.locator('#e-t').fill('09:00');
    let ack=txResponse();
    await entry.getByRole('button',{name:'儲存支出',exact:true}).click();
    const charge=(await envelope(await ack,200)).data.transaction;
    assert.equal(charge.account.account_key,'PCard');
    await entry.waitFor({state:'detached'});await daily();
    await row('合成信用卡消費').click();
    step='link a partial refund to the original card charge';
    await button('登記退款').click();
    let f=page.locator('#card-refund');
    await f.getByLabel('退款金額',{exact:true}).fill('30');
    await f.getByLabel('退款日期時間（台北）',{exact:true}).fill(close+'T10:00');
    ack=response('POST','portal/cards/refund');
    await f.getByRole('button',{name:'確認退款',exact:true}).click();
    const refund=(await envelope(await ack,200)).data.id;
    await page.getByText('已登記退款 #'+refund+'。',{exact:true}).waitFor();
    step='query the selected card cycle after repaint';
    const month=close.slice(0,7);
    const loadCycle=async()=>{
      f=page.locator('#card-month');
      await f.locator('select[name=account]').selectOption('PCard');
      await f.getByLabel('帳單月份',{exact:true}).fill(month);
      await page.locator('[data-a=ios-theme]').click();
      assert.equal(await f.locator('select[name=account]').inputValue(),'PCard');
      assert.equal(await f.getByLabel('帳單月份',{exact:true}).inputValue(),month);
      const waiting=response('GET','portal/card-statement');
      await f.getByRole('button',{name:'查詢帳單',exact:true}).click();
      return (await envelope(await waiting,200)).data;
    };
    let bill=await loadCycle();
    assert.equal(bill.end,close);assert.equal(bill.summary.due_amount,'70');
    step='preview and finalize a CSV with a duplicate card line';
    const csv=cardFixture.mapped
      ? '台幣金額,交易描述,交易種類,銀行入帳日\n100,合成信用卡消費,刷卡,'+close+'\n100,合成信用卡消費,刷卡,'+close+'\n-30,合成信用卡退款,退款,'+close+'\n'
      : 'date,kind,description,amount\n'+close+',charge,合成信用卡消費,100\n'+close+',charge,合成信用卡消費,100\n'+close+',refund,合成信用卡退款,-30\n';
    f=page.locator('#card-csv');
    await f.locator('input[type=file]').setInputFiles({name:'sample.csv',mimeType:'text/csv',buffer:Buffer.from(csv)});
    await page.locator('[data-a=ios-theme]').click();
    ack=response('POST','portal/cards/preview');await f.getByRole('button',{name:'預覽匯入帳單',exact:true}).click();
    let preview=(await envelope(await ack,200)).data;
    if(cardFixture.mapped){
      assert.equal(preview.columns[0],'台幣金額');
      const mapping=page.locator('#card-csv-mapping');
      for(const [field,index] of [['date','3'],['kind','2'],['description','1'],['amount','0']])await mapping.locator('[name='+field+']').selectOption(index);
      await page.locator('[data-a=ios-theme]').click();
      ack=response('POST','portal/cards/preview');await scrollClick(mapping.getByRole('button',{name:'預覽欄位對應',exact:true}));
      preview=(await envelope(await ack,200)).data;
    }
    assert.deepEqual(preview.rows.map(r=>r.duplicate),[false,true,false]);
    ack=response('POST','portal/cards/import');await scrollClick(button('確認匯入帳單'));
    const imported=(await envelope(await ack,200)).data;assert.equal(imported.lines.length,3);
    for(const [line,id] of [[1,charge.id],[3,refund]]){
      const match=page.locator('#card-match-'+line);
      await match.locator('select[name=transaction]').selectOption(String(id));
      ack=response('POST','portal/cards/match');await scrollClick(match.getByRole('button',{name:'確認配對',exact:true}));
      assert.equal((await envelope(await ack,200)).data.lines[line-1].state,'matched');
    }
    ack=response('POST','portal/cards/ignore');await scrollClick(button('略過重複明細'));
    await envelope(await ack,200);
    ack=response('POST','portal/cards/finalize');await scrollClick(button('完成對帳'));
    bill=(await envelope(await ack,200)).data;assert(bill.finalized);assert.equal(bill.difference,'0');
    step='pay the closed card balance in two installments';
    for(const amount of ['30','40']){
      entry=await newEntry();await entry.getByRole('tab',{name:'轉帳／繳卡費',exact:true}).click();
      await entry.getByRole('button',{name:/^轉出帳戶：/}).click();
      await entry.getByRole('button',{name:'合成付款銀行',exact:true}).click();
      await entry.getByRole('button',{name:/^轉入帳戶／信用卡：/}).click();
      await entry.getByRole('button',{name:'合成信用卡',exact:true}).click();
      await entry.getByLabel('金額',{exact:true}).fill(amount);
      ack=response('POST','portal/transfers');
      await entry.getByRole('button',{name:'儲存轉帳／繳卡費',exact:true}).click();
      assert.equal((await envelope(await ack,200)).data.legs[1].type,'credit_card_payment');
      await entry.waitFor({state:'detached'});
    }
    await settings();await page.getByRole('link',{name:'信用卡帳單與對帳',exact:true}).click();
    bill=await loadCycle();
    assert.equal(bill.summary.paid_after_close,'70');assert.equal(bill.summary.remaining,'0');
    step='create a foreign account and confirm both original currency amounts';
    await settings();
    ack=response('GET','portal/fx');
    await page.getByRole('link',{name:'跨幣別轉帳',exact:true}).click();await envelope(await ack,200);
    await page.getByText('新增外幣銀行帳戶',{exact:true}).click();
    f=page.locator('#fx-account');
    await f.getByLabel('帳戶名稱',{exact:true}).fill('合成美元帳戶');
    await f.locator('select[name=currency]').selectOption('USD');
    await f.getByLabel('已核對期初日期',{exact:true}).fill(opening);
    await f.getByLabel('已核對期初金額',{exact:true}).fill('50');
    ack=response('POST','portal/fx/account');await scrollClick(f.getByRole('button',{name:'新增外幣帳戶',exact:true}));
    const dollar=(await envelope(await ack,200)).data.id;
    f=page.locator('#fx-transfer');
    await f.locator('select[name=from_account_key]').selectOption('PBank');
    await f.locator('select[name=to_account_key]').selectOption(dollar);
    await f.getByLabel('實際轉出金額',{exact:true}).fill('600');
    await f.getByLabel('實際轉入金額',{exact:true}).fill('20.25');
    await f.getByLabel('轉出幣別手續費',{exact:true}).fill('5');
    await f.locator('select[name=category]').selectOption('food');
    await f.getByLabel('日期時間（台北）',{exact:true}).fill(currentDate+'T00:00');
    ack=response('POST','portal/fx/preview');
    await scrollClick(f.getByRole('button',{name:'預覽跨幣別轉帳',exact:true}));
    const estimate=(await envelope(await ack,200)).data;
    assert.equal(estimate.rate,'0.03375');assert.equal(estimate.fee,'5');
    ack=response('POST','portal/fx/confirm');const balancesAck=response('GET','portal/fx');
    await scrollClick(button('確認跨幣別轉帳'));
    const legs=(await envelope(await ack,200)).data.legs;
    assert.deepEqual(legs.map(x=>x.amount.currency),['TWD','USD']);
    const balances=(await envelope(await balancesAck,200)).data.accounts;
    assert.equal(balances.find(r=>r.id===dollar).balance,'70.25');
    assert.equal(balances.find(r=>r.id==='PBank').balance,'1325');
    step='modify and restore both original currency legs and the fee together';
    await daily();
    const movement=page.locator('[data-confirmed-id="'+legs[0].id+'"]');
    await movement.click();await button('修改').click();
    f=page.locator('#portal-edit');
    await f.getByLabel('轉入金額',{exact:true}).fill('21.50');
    await f.getByLabel('原手續費金額',{exact:true}).fill('6');
    ack=response('POST','portal/transactions/'+legs[0].id+'/update');
    await scrollClick(f.getByRole('button',{name:'儲存修改',exact:true}));
    assert.equal((await envelope(await ack,200)).data.ids.length,3);
    await button('刪除').click();
    ack=response('POST','portal/transactions/'+legs[0].id+'/delete');await scrollClick(button('確認刪除'));
    assert.equal((await envelope(await ack,200)).data.ids.length,3);
    await settings();await page.getByRole('link',{name:'最近刪除 · 30 天內復原',exact:true}).click();
    ack=response('POST','portal/transactions/'+legs[0].id+'/restore');await scrollClick(button('復原'));
    assert.equal((await envelope(await ack,200)).data.ids.length,3);
    await privateStorage(token);await logout();
    await page.goto(origin+'/finance/settings/card-statements');await locked();
    facts.card_fx={charge:true,linked_refund:true,duplicate_csv:true,matched_and_finalized:true,split_payment:true,
                   fx_account:true,fx_quote:true,original_currencies:true,group_lifecycle:true,logout_locked:true};
    if(cardFixture.mapped)facts.card_fx.mapped_headers=true;
    return finish();
  }
  if(phase==='account-cleanup-batch'){
    const {token}=await login();
    const manager=async()=>{await bottom.getByRole('link',{name:'設定',exact:true}).click();await page.getByRole('link',{name:'帳戶管理',exact:true}).click();};
    const tools=async()=>{await manager();const ack=response('GET','portal/account-operations');await page.getByRole('link',{name:'刪除／合併與復原',exact:true}).click();return (await envelope(await ack,200)).data;};
    await tools();let f=page.locator('#account-cleanup-form');
    const preview=async()=>{const ack=response('POST','portal/account-cleanup/preview');await f.getByRole('button',{name:'預覽整理',exact:true}).click();const p=(await envelope(await ack,200)).data;await page.getByRole('region',{name:'帳戶整理確認預覽',exact:true}).waitFor();return p;};
    const confirm=async(name,label)=>{const form=page.locator('#account-cleanup-confirm-form');await form.getByLabel('完整輸入來源帳戶名稱以確認',{exact:true}).fill(name);const ack=response('POST','portal/account-cleanup/confirm');await form.getByRole('button',{name:label,exact:true}).click();return (await envelope(await ack,200)).data;};
    const settled=async()=>page.waitForFunction(()=>{const field=document.querySelector('#cleanup-kind');return field&&!field.matches(':disabled');});
    const restore=async(id,name)=>{let ack=response('POST','portal/account-cleanup/preview');await page.locator('[data-a=account-cleanup-restore][data-key="'+id+'"]').click();const p=(await envelope(await ack,200)).data;assert(p.can_confirm);await confirm(name,'確認復原整理');await page.getByText('帳戶整理已復原，原紀錄識別碼保留。',{exact:true}).waitFor();await settled();return p;};
    step='empty account preview and exact typed confirmation';
    await f.getByLabel('來源帳戶',{exact:true}).selectOption('CleanupEmpty');let p=await preview();assert(p.can_confirm&&p.transactions===0);
    let form=page.locator('#account-cleanup-confirm-form');assert(await form.getByRole('button',{name:'確認刪除空帳戶',exact:true}).isDisabled());await form.getByLabel('完整輸入來源帳戶名稱以確認',{exact:true}).fill('wrong');assert(await form.getByRole('button',{name:'確認刪除空帳戶',exact:true}).isDisabled());
    await shot('cleanup-empty-preview');step='lost cleanup acknowledgement and exact retry';
    await form.getByLabel('完整輸入來源帳戶名稱以確認',{exact:true}).fill('合成整理空帳戶');await form.getByRole('button',{name:'確認刪除空帳戶',exact:true}).click();await button('重試原整理請求').waitFor();assert(await f.getByLabel('來源帳戶',{exact:true}).isDisabled());
    let ack=response('POST','portal/account-cleanup/confirm'),listingAck=response('GET','portal/account-operations');await button('重試原整理請求').click();assert.equal((await envelope(await ack,200)).data.status,'duplicate');let listing=(await envelope(await listingAck,200)).data;
    await page.getByText('已確認原請求結果，請以最新帳戶與整理清單為準。',{exact:true}).waitFor();await settled();assert.equal(await page.locator('#cleanup-source option[value=CleanupEmpty]').count(),0);
    const retries=requests.filter(r=>r.method()==='POST'&&new URL(r.url()).pathname===api+'portal/account-cleanup/confirm');assert.equal(retries.length,2);assert.deepEqual(retries[0].postDataJSON(),retries[1].postDataJSON());
    step='restore empty account requires its own preview and typed name';
    const empty=listing.rows.find(r=>r.source==='CleanupEmpty');assert(empty);await restore(empty.id,'合成整理空帳戶');assert.equal(await page.locator('#cleanup-source option[value=CleanupEmpty]').count(),1);
    step='merge ordinary entries preserves identifiers and is reversible';
    f=page.locator('#account-cleanup-form');await f.getByLabel('操作方式',{exact:true}).selectOption('merge');await f.getByLabel('來源帳戶',{exact:true}).selectOption('CleanupSource');await f.getByLabel('合併目標',{exact:true}).selectOption('CleanupTarget');
    p=await preview();assert(p.can_confirm&&p.transactions===2);const originalIds=p.rows.map(r=>r.id);await shot('cleanup-merge-preview');
    listingAck=response('GET','portal/account-operations');await confirm('合成整理來源','確認合併帳戶');listing=(await envelope(await listingAck,200)).data;await page.getByText('帳戶整理已完成，收支總額未改變。',{exact:true}).waitFor();await settled();assert.equal(await page.locator('#cleanup-source option[value=CleanupSource]').count(),0);
    const merged=listing.rows.find(r=>r.source==='CleanupSource');assert(merged);const undo=await restore(merged.id,'合成整理來源');assert.deepEqual(undo.rows.map(r=>r.id),originalIds);assert.equal(await page.locator('#cleanup-source option[value=CleanupSource]').count(),1);
    step='a second merge can be inspected but later changes block restoration';
    f=page.locator('#account-cleanup-form');await f.getByLabel('來源帳戶',{exact:true}).selectOption('CleanupSource');await f.getByLabel('合併目標',{exact:true}).selectOption('CleanupTarget');p=await preview();assert.deepEqual(p.rows.map(r=>r.id),originalIds);
    listingAck=response('GET','portal/account-operations');await confirm('合成整理來源','確認合併帳戶');listing=(await envelope(await listingAck,200)).data;await page.getByText('帳戶整理已完成，收支總額未改變。',{exact:true}).waitFor();await settled();const second=listing.rows.find(r=>r.source==='CleanupSource');
    await manager();await page.locator('[data-a=account-edit][data-key=CleanupTarget]').click();const accountForm=page.locator('#portal-account-form');await accountForm.getByLabel('帳戶名稱',{exact:true}).fill('合成整理目標已改');ack=response('POST','portal/accounts/update');await accountForm.getByRole('button',{name:'儲存帳戶',exact:true}).click();await envelope(await ack,200);await page.getByText('已儲存。帳戶選單及餘額已更新。',{exact:true}).waitFor();
    listingAck=response('GET','portal/account-operations');await page.getByRole('link',{name:'刪除／合併與復原',exact:true}).click();await envelope(await listingAck,200);ack=response('POST','portal/account-cleanup/preview');await page.locator('[data-a=account-cleanup-restore][data-key="'+second.id+'"]').click();p=(await envelope(await ack,200)).data;assert(!p.can_confirm&&p.blockers.some(s=>s.includes('後續變更')));assert.equal(await page.locator('#account-cleanup-confirm-form').count(),0);await shot('cleanup-restore-blocked');
    step='accounts with confirmed opening expose blockers instead of execution';
    f=page.locator('#account-cleanup-form');await f.getByLabel('操作方式',{exact:true}).selectOption('empty');await f.getByLabel('來源帳戶',{exact:true}).selectOption('CleanupBlocked');p=await preview();assert(!p.can_confirm&&p.blockers.some(s=>s.includes('期初')));assert.equal(await page.locator('#account-cleanup-confirm-form').count(),0);
    if(await f.locator('option[value=merge-linked]').count()){
      step='advanced merge shows shared opening and groups transfer and fee';
      await f.getByLabel('操作方式',{exact:true}).selectOption('merge-linked');
      await f.getByLabel('來源帳戶',{exact:true}).selectOption('LinkedSource');
      await f.getByLabel('合併目標',{exact:true}).selectOption('LinkedOther');
      p=await preview();assert(!p.can_confirm&&p.blockers.some(s=>s.includes('同帳戶')));
      await f.getByLabel('合併目標',{exact:true}).selectOption('LinkedTarget');
      p=await preview();assert(p.can_confirm&&p.transactions===3&&p.moved_transactions===2);
      assert.equal(p.opening.combined,'300.75');assert.deepEqual(p.aliases,['合成進階別名']);
      assert.deepEqual(p.rows.map(r=>[r.type,r.leg,r.fee,r.moves]),[['transfer','out',false,true],['transfer','in',false,false],['expense',null,true,true]]);
      await page.getByText('合併期初 NT$ 300.75',{exact:true}).waitFor();
      await page.getByText('查看預覽紀錄（3 筆）',{exact:true}).click();await page.getByText('維持原帳戶',{exact:true}).waitFor();
      await shot('advanced-merge-preview');
      listingAck=response('GET','portal/account-operations');
      const mergedAccounts=response('GET','portal/accounts');
      await confirm('合成進階來源','確認合併帳戶');listing=(await envelope(await listingAck,200)).data;
      const after=(await envelope(await mergedAccounts,200)).data.accounts;
      assert.equal(after.find(a=>a.id==='LinkedTarget').opening_amount,'300.75');assert(!after.find(a=>a.id==='LinkedSource'));
      await settled();
      step='advanced restore restores the two original opening amounts';
      const advanced=listing.rows.find(r=>r.source==='LinkedSource'&&r.kind==='merge-linked');assert(advanced);
      const restoredAccounts=response('GET','portal/accounts');
      const restored=await restore(advanced.id,'合成進階來源');
      assert.equal(restored.opening.target,'200.5');assert.deepEqual(restored.rows.map(r=>r.id),p.rows.map(r=>r.id));
      const restoredRows=(await envelope(await restoredAccounts,200)).data.accounts;
      assert.equal(restoredRows.find(a=>a.id==='LinkedSource').opening_amount,'100.25');
      assert.equal(restoredRows.find(a=>a.id==='LinkedTarget').opening_amount,'200.5');
      facts.advanced_merge={opening_combined:true,alias_preserved:true,transfer_fee_group:true,self_transfer_refused:true,restored_openings:true};
    }
    if(await f.locator('option[value=merge-aligned]').count()){
      step='align different opening dates and restore their original anchors';
      await f.getByLabel('操作方式',{exact:true}).selectOption('merge-aligned');
      await f.getByLabel('來源帳戶',{exact:true}).selectOption('AlignedSource');
      await f.getByLabel('合併目標',{exact:true}).selectOption('AlignedTarget');
      p=await preview();
      assert(p.can_confirm);assert(p.opening.source_date<p.opening.target_date);
      assert.equal(p.opening.source_movement,'-1.25');
      assert.equal(p.opening.combined,'299.5');
      await page.getByText('合併期初 NT$ 299.50',{exact:true}).waitFor();
      assert.match(await page.locator('#account-cleanup-plan').innerText(),/歷史餘額顯示未知/);
      listingAck=response('GET','portal/account-operations');
      await confirm('合成對齊來源','確認合併帳戶');listing=(await envelope(await listingAck,200)).data;
      await settled();
      const aligned=listing.rows.find(row=>row.source==='AlignedSource'&&row.kind==='merge-aligned');
      assert(aligned);
      const undo=await restore(aligned.id,'合成對齊來源');
      assert.deepEqual(undo.opening,p.opening);
      facts.aligned_merge={boundary_preview:true,movement:true,history_scope:true,restored:true};
    }
    if(await f.locator('option[value=merge-single]').count()){
      step='merge one unknown opening with an explicitly supplied signed balance';
      await f.getByLabel('操作方式',{exact:true}).selectOption('merge-single');
      await f.getByLabel('來源帳戶',{exact:true}).selectOption('SingleSource');
      await f.getByLabel('合併目標',{exact:true}).selectOption('SingleTarget');
      await page.getByText(/請核對 合成缺期初 在/).waitFor();
      await f.getByLabel('缺少的期初（TWD，可為負數）',{exact:true}).fill('-4.25');
      p=await preview();assert(p.can_confirm);assert.equal(p.opening.provided_for,'target');assert.equal(p.opening.combined,'96');
      await page.getByText('合併期初 NT$ 96',{exact:true}).waitFor();
      await page.getByText('目標補入期初 −NT$ 4.25',{exact:true}).waitFor();
      listingAck=response('GET','portal/account-operations');
      await confirm('合成有期初','確認合併帳戶');listing=(await envelope(await listingAck,200)).data;await settled();
      const single=listing.rows.find(row=>row.source==='SingleSource'&&row.kind==='merge-single');assert(single);
      const undo=await restore(single.id,'合成有期初');assert.deepEqual(undo.opening,p.opening);
      facts.single_merge={signed_input:true,confirmed_date:true,unknown_restored:true};
    }
    if(await f.locator('option[value=merge-references]').count()){
      step='merge and restore an account template reference';
      await f.getByLabel('操作方式',{exact:true}).selectOption('merge-references');
      await f.getByLabel('來源帳戶',{exact:true}).selectOption('RefsSource');
      await f.getByLabel('合併目標',{exact:true}).selectOption('RefsTarget');
      p=await preview();assert(p.can_confirm);assert.deepEqual(p.references,[{type:'template',name:'合成轉移範本'}]);
      await page.locator('#account-cleanup-plan').getByText('範本 · 合成轉移範本',{exact:true}).waitFor();
      listingAck=response('GET','portal/account-operations');
      await confirm('合成範本來源','確認合併帳戶');listing=(await envelope(await listingAck,200)).data;await settled();
      const operation=listing.rows.find(row=>row.source==='RefsSource'&&row.kind==='merge-references');assert(operation);
      const undo=await restore(operation.id,'合成範本來源');assert.deepEqual(undo.references,p.references);
      facts.reference_merge={preview_references:true,restored_references:true};
    }
    if(await f.locator('option[value=delete-linked]').count()){
      step='expired account operations stay separate from restorable entries';
      await page.getByText('到期紀錄（1 筆）',{exact:true}).click();
      await page.getByText(/合成先前到期/).waitFor();
      assert.equal(await page.locator('details').filter({hasText:'合成先前到期'}).getByRole('button',{name:'預覽復原'}).count(),0);
      step='delete account and complete transfer group after typed preview';
      await f.getByLabel('操作方式',{exact:true}).selectOption('delete-linked');
      assert.equal(await f.getByLabel('合併目標',{exact:true}).count(),0);
      await f.getByLabel('來源帳戶',{exact:true}).selectOption('DeleteSource');
      p=await preview();
      assert(p.can_confirm&&p.transactions===5);assert.deepEqual(p.deleted_totals,{income:'0',expense:'15'});
      assert.deepEqual([...new Set(p.rows.map(row=>row.account_name))].sort(),['合成刪除來源','合成刪除對手'].sort());
      const deletionTable=page.locator('#account-cleanup-plan table');
      assert.equal(await deletionTable.locator('thead th').last().textContent(),'受影響帳戶');
      assert((await deletionTable.locator('tbody td').allTextContents()).includes('合成刪除對手'));
      listingAck=response('GET','portal/account-operations');
      await confirm('合成刪除來源','確認刪除帳戶與交易');
      listing=(await envelope(await listingAck,200)).data;await settled();
      assert(!await f.locator('option[value=DeleteSource]').count());
      assert.equal(listing.expired_count,1);
      const operation=listing.rows.find(row=>row.source==='DeleteSource'&&row.kind==='delete-linked');assert(operation);
      step='restore deleted account and original transactions';
      const restored=await restore(operation.id,'合成刪除來源');
      assert.deepEqual(restored.rows.map(row=>row.id),p.rows.map(row=>row.id));
      assert.equal(await f.locator('option[value=DeleteSource]').count(),1);
      facts.account_delete={whole_group:true,counterparty_preview:true,expense_summary:true,restore_original_ids:true,expiry_partition:true};

      step='select loaded entries for bulk category and tag changes';
      await bottom.getByRole('link',{name:'每日明細',exact:true}).click();
      await button('查詢較早紀錄').click();
      const filters=page.locator('#ios-history-search');
      await page.waitForFunction(()=>!document.querySelector('#ios-history-search button').disabled);
      await filters.getByLabel('搜尋名稱／備註').fill('合成批次支出');
      ack=response('GET','portal/search');await filters.getByRole('button',{name:'查詢',exact:true}).click();
      assert.equal((await envelope(await ack,200)).data.rows.length,2);
      await button('批次整理收支').click();
      const bulk=page.locator('#bulk-edit-form');
      const bulkPreview=async(action,valueLabel)=>{
        await bulk.getByLabel('批次操作',{exact:true}).selectOption(action);
        await bulk.getByRole('checkbox',{name:/合成批次支出0/}).check();
        await bulk.getByRole('checkbox',{name:/合成批次支出1/}).check();
        if(valueLabel)await bulk.locator('#bulk-value').selectOption({label:valueLabel});
        const ack=response('POST','portal/bulk-edit/preview');
        await bulk.getByRole('button',{name:'預覽批次整理',exact:true}).click();
        const plan=(await envelope(await ack,200)).data;
        assert.equal(plan.affected,2);assert.equal(plan.rows.length,2);
        await page.getByRole('region',{name:'批次整理確認預覽'}).waitFor();
        return plan;
      };
      await bulkPreview('category','[支出] 合成批次新分類');
      step='bulk lost acknowledgement retries the identical request';
      await button('確認批次整理').click();await button('重試原批次請求').waitFor();
      ack=response('POST','portal/bulk-edit/confirm');await button('重試原批次請求').click();
      assert.equal((await envelope(await ack,200)).data.status,'duplicate');
      await page.getByText('已確認更新 2 筆紀錄。',{exact:true}).waitFor();
      const bulkRequests=requests.filter(r=>r.method()==='POST'&&new URL(r.url()).pathname===api+'portal/bulk-edit/confirm');
      assert.equal(bulkRequests.length,2);assert.deepEqual(bulkRequests[0].postDataJSON(),bulkRequests[1].postDataJSON());
      for(const action of ['add-tag','remove-tag']){
        step='bulk '+action+' from visible selected records';
        await bulkPreview(action,'合成批次標籤');
        ack=response('POST','portal/bulk-edit/confirm');await button('確認批次整理').click();
        assert.equal((await envelope(await ack,200)).data.status,'updated');
        await page.getByText('已確認更新 2 筆紀錄。',{exact:true}).waitFor();
      }
      facts.bulk_edit={category:true,add_tag:true,remove_tag:true,selected_only:true,lost_ack_same_key:true};
      if(await bulk.locator('option[value=move]').count()){
        step='move selected ordinary transactions to a different account';
        await bulk.getByRole('button',{name:'選取已載入收支',exact:true}).click();
        assert.equal(await bulk.locator('input[name=transaction]:checked').count(),2);
        await bulk.getByRole('button',{name:'清除選取',exact:true}).click();
        assert.equal(await bulk.locator('input[name=transaction]:checked').count(),0);
        const moved=await bulkPreview('move','合成刪除對手');
        assert.deepEqual(moved.totals,{income:'0',expense:'13.75'});
        ack=response('POST','portal/bulk-edit/confirm');await button('確認批次整理').click();
        assert.equal((await envelope(await ack,200)).data.status,'updated');
        await page.getByText('已確認搬移 2 筆紀錄。',{exact:true}).waitFor();
        step='bulk delete previews the same IDs and totals';
        const deleted=await bulkPreview('delete');
        assert.deepEqual(deleted.rows.map(row=>row.id),moved.rows.map(row=>row.id));
        assert(deleted.rows.every(row=>row.account==='合成刪除對手'));
        assert.deepEqual(deleted.totals,moved.totals);
        ack=response('POST','portal/bulk-edit/confirm');await button('確認批次刪除').click();
        assert.equal((await envelope(await ack,200)).data.status,'updated');
        await page.getByText('已確認刪除 2 筆紀錄。',{exact:true}).waitFor();
        step='bulk restore through recent trash preserves ids';
        await bottom.getByRole('link',{name:'設定',exact:true}).click();
        await page.getByRole('link',{name:'最近刪除 · 30 天內復原',exact:true}).click();
        await button('批次復原收支').click();
        await bulk.getByRole('button',{name:'選取已載入收支',exact:true}).click();
        assert.equal(await bulk.locator('input[name=transaction]:checked').count(),2);
        ack=response('POST','portal/bulk-edit/preview');await button('預覽批次復原').click();
        const revived=(await envelope(await ack,200)).data;
        assert.deepEqual(revived.rows.map(row=>row.id).sort(),moved.rows.map(row=>row.id).sort());
        assert.deepEqual(revived.totals,moved.totals);
        ack=response('POST','portal/bulk-edit/confirm');await button('確認批次復原').click();
        assert.equal((await envelope(await ack,200)).data.status,'updated');
        await page.getByText('已確認復原 2 筆紀錄。',{exact:true}).waitFor();
        assert.equal(await page.getByText('目前沒有可復原的紀錄。',{exact:true}).count(),1);
        facts.bulk_financial={select_and_clear:true,move_account:true,delete_preview:true,restore_ids:true,totals:true};
      }
      await tools();await settled();
    }
    await bottom.getByRole('link',{name:'設定',exact:true}).click();
    if(await button('帳務整理工具').count()){
      step='open organization tools and preview duplicate category merge';
      ack=response('GET','portal/organization');await button('帳務整理工具').click();
      const initial=(await envelope(await ack,200)).data;
      const org=page.locator('#organization-preview');await org.waitFor();
      const plan=async()=>{
        const waiting=response('POST','portal/organization/preview');await org.getByRole('button',{name:'預覽帳務整理',exact:true}).click();
        const result=(await envelope(await waiting,200)).data;
        assert.deepEqual(result.blockers,[]);return result;
      };
      const apply=async(draft)=>{
        const confirmation=page.locator('#organization-confirm'),submit=confirmation.getByRole('button');
        assert(await submit.isDisabled());await confirmation.locator('input').fill('wrong');assert(await submit.isDisabled());
        await confirmation.locator('input').fill(draft.confirm);
        const waiting=response('POST','portal/organization/confirm'),updated=response('GET','portal/organization');
        await submit.click();assert.deepEqual((await envelope(await waiting,200)).data,{status:'updated',count:1});
        const result=(await envelope(await updated,200)).data;
        await org.locator('fieldset').and(page.locator(':enabled')).waitFor();return result;
      };
      const source=initial.categories.find(row=>row.name==='合成待合併分類');assert(source.available);
      await org.getByLabel('來源分類',{exact:true}).selectOption(source.id);
      await org.getByLabel('目標分類',{exact:true}).selectOption('food');
      const merged=await plan();assert.equal(merged.rows[0].name,'合成分類合併交易');assert.equal(merged.refs[0].name,'合成轉移範本');
      const listing=(await apply(merged));assert.equal(listing.categories.find(row=>row.id===source.id).available,false);
      step='purge one expired standalone transaction with typed confirmation';
      await org.getByLabel('整理項目',{exact:true}).selectOption('purge');
      const purge=await plan();assert.deepEqual(purge.rows.map(row=>row.name),['合成到期清理交易']);await apply(purge);
      step='undo selected bulk metadata event and refuse stale event';
      const event=initial.batches.find(row=>row.count===1&&row.name==='批次加入標籤');assert(event);
      await org.getByLabel('整理項目',{exact:true}).selectOption('bulk-undo');
      await org.getByLabel('批次操作',{exact:true}).selectOption(event.id);
      const undo=await plan();assert.deepEqual(undo.rows.map(row=>row.name),['合成批次復原交易']);
      await page.locator('#organization-plan').getByText('移除標籤「合成批次標籤」',{exact:true}).waitFor();await apply(undo);
      const waiting=response('POST','portal/organization/preview');await org.getByRole('button',{name:'預覽帳務整理',exact:true}).click();
      const blocked=(await envelope(await waiting,200)).data;assert.match(blocked.blockers[0],/已變更/);
      await page.locator('#organization-plan').getByRole('alert').waitFor();assert.equal(await page.locator('#organization-confirm').count(),0);
      facts.organization={category_merge:true,purge_preview:true,typed_confirmation:true,bulk_undo:true,changed_undo_refused:true};
    }
    await tools();await settled();
    await setOffline(true);assert.equal(await page.locator('#account-cleanup-plan').count(),0);assert(await button('重新讀取帳戶').isDisabled());await setOffline(false);await page.locator('#account-cleanup-form').waitFor();assert.equal(txPosts().length,0);await privateStorage(token);await logout();await page.goto(origin+'/finance/settings/accounts/cleanup');await locked();
    facts.account_cleanup_batch={empty_preview:true,typed_confirmation:true,lost_cleanup_ack_same_key:true,empty_restore:true,merge_preview:true,merge_preserves_ids:true,merge_restore:true,changed_restore_refused:true,blocked_dependencies:true,no_financial_rows:true,offline_disabled:true,logout_deep_link_locked:true};return finish();
  }
  if(phase==='account-tools-batch'){
    const {token}=await login();
    step='account tools route and unanchored balance query';
    await bottom.getByRole('link',{name:'設定',exact:true}).click();let ack=response('GET','portal/accounts');await page.getByRole('link',{name:'帳戶管理',exact:true}).click();
    const listing=(await envelope(await ack,200)).data;const wallet=listing.accounts.find(a=>a.name==='測試錢包');assert(wallet);
    await page.getByRole('link',{name:'批次期初與帳戶工具',exact:true}).click();let f=page.locator('#account-tools-series');await f.waitFor();
    const day=await f.getByLabel('結束日期',{exact:true}).inputValue(),past=new Date(day+'T12:00:00Z');past.setUTCDate(past.getUTCDate()-1);const previous=past.toISOString().slice(0,10);
    await f.getByLabel('帳戶',{exact:true}).selectOption(wallet.id);await f.getByLabel('開始日期',{exact:true}).fill(previous);
    ack=response('GET','portal/balance-series');await f.getByRole('button',{name:'查詢餘額走勢',exact:true}).click();let series=(await envelope(await ack,200)).data;
    assert(series.points.every(p=>p.amount===null));assert.equal(series.change,null);
    step='batch opening preview is explicit and preserves negative credit card amount';
    f=page.locator('#account-tools-batch');
    for(const [id,label,amount] of [[wallet.id,'測試錢包','1000'],['ToolsBank','合成工具銀行','2000'],['ToolsCard','合成工具信用卡','-500']]){
      await f.getByRole('checkbox',{name:label,exact:true}).check();await f.getByLabel('期初日期｜'+label,{exact:true}).fill(day);await f.getByLabel('日初餘額｜'+label,{exact:true}).fill(amount);
    }
    ack=response('POST','portal/opening-batch/preview');await f.getByRole('button',{name:'預覽整批期初',exact:true}).click();const preview=(await envelope(await ack,200)).data;
    assert.equal(preview.rows.length,3);assert.equal(preview.rows.find(r=>r.id==='ToolsCard').after,'-500');assert.equal(preview.rows.find(r=>r.id==='ToolsBank').before,null);
    assert.equal(requests.filter(r=>r.method()==='POST'&&new URL(r.url()).pathname===api+'portal/opening-batch/confirm').length,0);
    await page.getByRole('region',{name:'批次期初影響預覽',exact:true}).waitFor();await shot('tools-batch-preview');
    step='committed batch response loss retries the same request exactly once';
    await button('確認整批設定期初').click();await button('重試原批次請求').waitFor();assert(await f.getByLabel('日初餘額｜合成工具銀行',{exact:true}).isDisabled());
    ack=response('POST','portal/opening-batch/confirm');await button('重試原批次請求').click();assert.equal((await envelope(await ack,200)).data.status,'duplicate');
    await page.getByText('批次期初已儲存；沒有新增收入或支出。',{exact:true}).waitFor();
    const confirms=requests.filter(r=>r.method()==='POST'&&new URL(r.url()).pathname===api+'portal/opening-batch/confirm');assert.equal(confirms.length,2);assert.deepEqual(confirms[0].postDataJSON(),confirms[1].postDataJSON());
    step='range chart keeps preopening day unknown and negative credit balance signed';
    f=page.locator('#account-tools-series');await f.getByLabel('帳戶',{exact:true}).selectOption('ToolsBank');await f.getByLabel('開始日期',{exact:true}).fill(previous);
    ack=response('GET','portal/balance-series');await f.getByRole('button',{name:'查詢餘額走勢',exact:true}).click();series=(await envelope(await ack,200)).data;assert.deepEqual(series.points.map(p=>p.amount),[null,'2000']);
    await page.locator('#account-tools-series-result svg').waitFor();assert.equal(await page.locator('#account-tools-series-result svg circle').count(),1);
    await f.getByLabel('帳戶',{exact:true}).selectOption('ToolsCard');await f.getByLabel('開始日期',{exact:true}).fill(day);
    ack=response('GET','portal/balance-series');await f.getByRole('button',{name:'查詢餘額走勢',exact:true}).click();series=(await envelope(await ack,200)).data;assert.equal(series.points[0].amount,'-500');
    await page.locator('#account-tools-series-result p.sm').filter({hasText:/−NT\$ 500/}).waitFor();await page.locator('#account-tools-series-result').scrollIntoViewIfNeeded();await shot('tools-negative-balance');
    await page.setViewportSize({width:1280,height:900});await shot('tools-desktop');await page.setViewportSize({width:390,height:844});
    step='impact assessment exposes dependencies with no execution';
    f=page.locator('#account-tools-impact');await f.getByLabel('來源帳戶',{exact:true}).selectOption(wallet.id);await f.getByLabel('合併目標（選填）',{exact:true}).selectOption('ToolsBank');
    ack=response('POST','portal/accounts/impact');await f.getByRole('button',{name:'預覽整理影響',exact:true}).click();const impact=(await envelope(await ack,200)).data;
    assert.equal(impact.execution_available,false);assert.equal(impact.counts.transactions,1);assert(impact.empty_delete_blockers.length>0);assert(impact.merge_blockers.length>0);
    await page.locator('#account-tools-impact-result').waitFor();await shot('tools-impact');assert.equal(txPosts().length,0);
    step='editing batch inputs invalidates old preview and offline clears reads';
    f=page.locator('#account-tools-batch');await f.getByRole('checkbox',{name:'合成工具銀行',exact:true}).check();await f.getByLabel('日初餘額｜合成工具銀行',{exact:true}).fill('2100');
    ack=response('POST','portal/opening-batch/preview');await f.getByRole('button',{name:'預覽整批期初',exact:true}).click();await envelope(await ack,200);await button('確認整批設定期初').waitFor();
    await f.getByLabel('日初餘額｜合成工具銀行',{exact:true}).fill('2200');assert.equal(await button('確認整批設定期初').count(),0);
    await setOffline(true);assert.equal(await page.locator('#account-tools-series-result,#account-tools-impact-result,#account-tools-preview').count(),0);assert(await button('重新讀取帳戶').isDisabled());await setOffline(false);
    await page.locator('#account-tools-series').waitFor();await privateStorage(token);await logout();
    await page.goto(origin+'/finance/settings/accounts/tools');await locked();
    facts.account_tools_batch={range_query:true,unknown_anchor:true,negative_balance:true,chart_unknown_gap:true,batch_preview:true,explicit_confirm:true,lost_batch_ack_same_key:true,input_invalidates_preview:true,impact_readonly:true,offline_disabled:true,logout_deep_link_locked:true,no_financial_rows:true};return finish();
  }
  if(phase==='efficiency-batch'){
    const {token}=await login();
    step='live name suggestions keep typed draft and explicitly apply recent choices';
    await button('新增記錄').click();let entry=page.locator('#entry-page');
    await entry.getByRole('button',{name:'測試餐飲',exact:true}).click();await entry.getByLabel('金額',{exact:true}).fill('9.50');
    const suggestion=response('GET','portal/suggestions');await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成常用');
    const names=(await envelope(await suggestion,200)).data.rows;assert.equal(names[0].merchant,'合成常用早餐');assert.equal(names[0].use_count,2);
    await entry.getByRole('option').filter({hasText:'合成常用早餐'}).click();
    assert.equal(await entry.getByLabel('名稱（選填）',{exact:true}).inputValue(),'合成常用早餐');assert.equal(await entry.getByLabel('金額',{exact:true}).inputValue(),'9.50');
    await entry.locator('#e-note').fill('合成範本備註');
    const currentDate=await entry.locator('#e-d').inputValue(),past=new Date(currentDate+'T12:00:00Z');past.setUTCDate(past.getUTCDate()-1);const previousDate=past.toISOString().slice(0,10);await entry.locator('#e-d').fill(previousDate);
    step='save template lost acknowledgement and exact same-key retry without ledger write';
    await entry.getByRole('button',{name:'將表單存成範本',exact:true}).click();let f=page.locator('#portal-template-form');
    await f.getByLabel('範本名稱',{exact:true}).fill('合成早餐範本');await f.getByRole('button',{name:'儲存範本',exact:true}).click();
    await button('重試原範本請求').waitFor();let ack=response('POST','portal/templates/create');await button('重試原範本請求').click();assert.equal((await envelope(await ack,200)).data.status,'duplicate');
    await page.getByText('範本已儲存；沒有新增或修改帳務。',{exact:true}).waitFor();
    const creates=requests.filter(r=>r.method()==='POST'&&new URL(r.url()).pathname===api+'portal/templates/create');assert.equal(creates.length,2);assert.deepEqual(creates[0].postDataJSON(),creates[1].postDataJSON());assert(!('occurred_at' in creates[0].postDataJSON().template)&&!('idempotency_key' in creates[0].postDataJSON().template));
    assert.equal(txPosts().length,0);await button('返回原記帳表單').click();entry=page.locator('#entry-page');assert.equal(await entry.getByLabel('金額',{exact:true}).inputValue(),'9.50');assert.equal(await entry.locator('#e-note').inputValue(),'合成範本備註');assert.equal(await entry.locator('#e-d').inputValue(),previousDate);
    await entry.getByRole('button',{name:'常用範本',exact:true}).click();await page.locator('[data-a=template-use]').waitFor();await page.waitForFunction(()=>!document.querySelector('[data-a=template-use]').disabled);
    await page.locator('[data-a=template-use]').click();entry=page.locator('#entry-page');await entry.getByRole('button',{name:'常用範本',exact:true}).waitFor();
    assert.equal(await entry.getByLabel('金額',{exact:true}).inputValue(),'9.5');assert.equal(await entry.locator('#e-d').inputValue(),currentDate);assert.equal(await entry.getByLabel('名稱（選填）',{exact:true}).inputValue(),'合成常用早餐');assert.equal(txPosts().length,0);
    step='applied template keeps ordinary offline queue and requires explicit save';
    await setOffline(true);await entry.getByRole('button',{name:'儲存支出',exact:true}).click();
    await page.waitForFunction(()=>!document.querySelector('#entry-page'));let queued=await getQueue();assert.equal(queued.length,1);const draft=queued[0];assert.equal(draft.body.amount,'9.5');
    ack=txResponse();await setOffline(false);const created=(await envelope(await ack,200)).data.transaction;assert.equal(created.amount.amount,'9.5');assert.equal(txPosts()[0].postDataJSON().idempotency_key,draft.key);
    const manager=async()=>{await bottom.getByRole('link',{name:'設定',exact:true}).click();const r=response('GET','portal/templates');await page.getByRole('link',{name:'常用記帳範本',exact:true}).click();return (await envelope(await r,200)).data;};
    let list=await manager();assert.equal(list.rows.length,1);await logout();await login();list=await manager();await page.getByText('合成早餐範本',{exact:true}).waitFor();
    step='template persists across sessions and can change to an open amount';
    await page.locator('[data-a=template-edit]').click();f=page.locator('#portal-template-form');await f.getByLabel('範本名稱',{exact:true}).fill('合成彈性早餐');await f.getByLabel('固定金額（留空則每次輸入）',{exact:true}).fill('');
    ack=response('POST','portal/templates/update');await f.getByRole('button',{name:'儲存範本',exact:true}).click();await envelope(await ack,200);await page.getByText('範本已儲存；沒有新增或修改帳務。',{exact:true}).waitFor();await shot('templates-manager');
    await page.locator('[data-a=template-use]').click();entry=page.locator('#entry-page');await entry.getByRole('button',{name:'常用範本',exact:true}).waitFor();assert.equal(await entry.getByLabel('金額',{exact:true}).inputValue(),'');
    await entry.getByRole('button',{name:'常用範本',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('[data-a=template-delete]').disabled);
    page.once('dialog',d=>d.accept());ack=response('POST','portal/templates/delete');await page.locator('[data-a=template-delete]').click();await envelope(await ack,200);await page.getByText('還沒有範本，可從這裡新增，或將記帳表單／紀錄存成範本。',{exact:true}).waitFor();
    await setOffline(true);assert(await button('新增範本').isDisabled());await setOffline(false);assert.equal(txPosts().length,1);
    await privateStorage(null);await logout();assert.equal(await page.locator('#portal-template-form').count(),0);
    facts.efficiency_batch={suggestions:true,explicit_suggestion_apply:true,template_create:true,lost_template_ack_same_key:true,draft_return:true,apply_before_save:true,offline_template_entry:true,session_persistence:true,template_update:true,open_amount:true,template_delete:true,offline_management_disabled:true};return finish();
  }
  if(phase==='search-batch'){
    step='complete-query search and CSV before loading further pages';
    const {token}=await login();
    await button('查詢較早紀錄').click();
    await region('歷史收支').getByRole('button',{name:'匯出篩選結果 CSV'}).waitFor();
    await page.waitForFunction(()=>!document.querySelector('#ios-history-search button').disabled);
    let filters=page.locator('#ios-history-search');
    const today=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Taipei',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date()));
    const from=new Date(today+'T12:00:00Z');from.setUTCDate(from.getUTCDate()-3);
    await filters.getByLabel('開始日期',{exact:true}).fill(from.toISOString().slice(0,10));
    await filters.getByLabel('結束日期',{exact:true}).fill(today);
    await filters.getByLabel('搜尋名稱／備註').fill('合成查詢');
    let ack=response('GET','portal/search');await filters.getByRole('button',{name:'查詢',exact:true}).click();
    let data=(await envelope(await ack,200)).data;
    assert.equal(data.summary.count,32);assert.equal(data.summary.expense,'528');assert.equal(data.rows.length,25);
    await region('篩選結果合計').getByText('全部符合條件共 32 筆 · 已載入 25 筆',{exact:true}).waitFor();
    const checkOrder=async rows=>{
      const expected=rows.map(t=>String(t.id));
      await page.waitForFunction(ids=>JSON.stringify([...document.querySelectorAll('.ios-history [data-confirmed-id]')].map(el=>el.dataset.confirmedId))===JSON.stringify(ids),expected);
    };
    await checkOrder(data.rows);
    assert.match(await region('篩選結果合計').innerText(),/收支結餘 −528(?:\.00)?/);

    const downloadWaiting=page.waitForEvent('download');ack=response('GET','portal/export');
    await button('匯出篩選結果 CSV').click();
    const exported=(await envelope(await ack,200)).data;
    const download=await downloadWaiting;assert.equal(download.suggestedFilename(),exported.filename);
    const bytes=readFileSync(await download.path());assert(bytes.subarray(0,3).equals(Buffer.from([239,187,191])));
    assert.equal(exported.summary.count,32);assert.equal(bytes.toString('utf8'),exported.csv);
    const parsed=require('node:child_process').spawnSync('/fixture/python/bin/python3.14',['-IBS','-c',
      "import csv,io,json,sys; rows=list(csv.reader(io.StringIO(sys.stdin.read().removeprefix('\\ufeff')))); print(json.dumps({'count':len(rows)-1,'width':all(len(r)==13 for r in rows),'chinese':all('合成查詢' in r[8] and '中文查詢與匯出' in r[9] for r in rows[1:])}))"],{input:bytes,encoding:'utf8'});
    assert.equal(parsed.status,0);assert.deepEqual(JSON.parse(parsed.stdout),{count:32,width:true,chinese:true});
    let ordered=data.rows;
    ack=response('GET','portal/search');await button('載入更多歷史紀錄').click();
    data=(await envelope(await ack,200)).data;ordered=[...ordered,...data.rows];await checkOrder(ordered);

    filters=page.locator('#ios-history-search');
    await filters.getByLabel('最低金額').fill('10');await filters.getByLabel('最高金額').fill('20');
    await filters.getByLabel('排序',{exact:true}).selectOption('amount_asc');
    ack=response('GET','portal/search');await filters.getByRole('button',{name:'查詢',exact:true}).click();
    data=(await envelope(await ack,200)).data;assert.equal(data.summary.count,11);assert.equal(data.summary.expense,'165');
    assert.equal(data.rows[0].amount.amount,'10');assert.equal(data.rows[10].amount.amount,'20');
    await checkOrder(data.rows);
    for(const sort of ['oldest','newest','amount_desc','amount_asc']){
      filters=page.locator('#ios-history-search');await filters.getByLabel('排序',{exact:true}).selectOption(sort);
      ack=response('GET','portal/search');await filters.getByRole('button',{name:'查詢',exact:true}).click();
      data=(await envelope(await ack,200)).data;
      assert.equal(data.summary.count,11);assert(new Set(data.rows.map(t=>t.date)).size>1);
      const values=data.rows.map(t=>sort.startsWith('amount')?Number(t.amount.amount):Date.parse(t.occurred_at));
      assert.deepEqual(values,[...values].sort((a,b)=>['newest','amount_desc'].includes(sort)?b-a:a-b));
      await checkOrder(data.rows);
      assert.match(await region('篩選結果合計').innerText(),/收支結餘 −165(?:\.00)?/);
    }
    // Amount ordering can interleave dates on both sides of the page boundary.
    filters=page.locator('#ios-history-search');await filters.getByLabel('最低金額').fill('');await filters.getByLabel('最高金額').fill('');
    await filters.getByLabel('排序',{exact:true}).selectOption('amount_desc');
    ack=response('GET','portal/search');await filters.getByRole('button',{name:'查詢',exact:true}).click();data=(await envelope(await ack,200)).data;
    ordered=data.rows;await checkOrder(ordered);
    ack=response('GET','portal/search');await button('載入更多歷史紀錄').click();data=(await envelope(await ack,200)).data;
    ordered=[...ordered,...data.rows];await checkOrder(ordered);assert.deepEqual(ordered.map(t=>Number(t.amount.amount)),Array.from({length:32},(_,i)=>32-i));
    await shot('search-filters');
    step='report category drilldown uses complete read-only report scope';
    const reportAck=response('GET','portal/report');await bottom.getByRole('link',{name:'報表',exact:true}).click();
    const report=(await envelope(await reportAck,200)).data;
    const category=report.categories.find(c=>c.category_key==='food');assert(category);
    ack=response('GET','portal/search');await page.locator('[data-a=report-drilldown][data-category=food]').click();
    data=(await envelope(await ack,200)).data;
    assert.equal(data.coverage.scope,'recorded-non-investment-income-expenses');assert.equal(data.summary.expense,category.amount);
    await page.getByRole('list',{name:'報表唯讀明細'}).waitFor();
    assert.equal(await page.locator('.ios-history [data-confirmed-id]').count(),0);
    await shot('report-drilldown');
    await setOffline(true);assert(await button('匯出篩選結果 CSV').isDisabled());await setOffline(false);
    assert.equal(txPosts().length,0);await privateStorage(token);await logout();
    assert.equal(await page.locator('.ios-history').count(),0);
    facts.search_batch={whole_query_totals:true,export_all_pages:true,utf8_csv:true,filters:true,sort:true,cross_day_dom_sort:true,sorted_page_append:true,negative_net:true,csv_download_parsed:true,report_drilldown:true,read_only_details:true,offline_export_disabled:true,relocked:true};
    return finish();
  }
  if(phase==='accounts-batch'){
    const {token}=await login();
    const saved=async()=>page.getByText('已儲存。帳戶選單及餘額已更新。',{exact:true}).waitFor();
    const settings=async()=>{await bottom.getByRole('link',{name:'設定',exact:true}).click();await page.getByRole('link',{name:'帳戶管理',exact:true}).click();};
    const accountList=async()=>{const r=response('GET','portal/accounts');await bottom.getByRole('link',{name:'帳戶總覽',exact:true}).click();return (await envelope(await r,200)).data;};
    step='create account lost response and exact replay';
    await settings();await button('新增帳戶').click();let f=page.locator('#portal-account-form');
    await f.getByLabel('帳戶名稱',{exact:true}).fill('合成｜新銀行');await f.getByLabel('帳戶類型',{exact:true}).selectOption('bank');
    await f.getByRole('button',{name:'儲存帳戶',exact:true}).click();await button('重試原請求').waitFor();
    assert.equal(await f.getByLabel('帳戶名稱',{exact:true}).isDisabled(),true);
    let ack=response('POST','portal/accounts/create');await button('重試原請求').click();let reply=(await envelope(await ack,200)).data;
    assert.equal(reply.status,'duplicate');const id=reply.id;await saved();
    const creates=requests.filter(r=>r.method()==='POST'&&new URL(r.url()).pathname===api+'portal/accounts/create').map(r=>r.postDataJSON());
    assert.equal(creates.length,2);assert.deepEqual(creates[0],creates[1]);
    let list=await accountList();assert.equal(list.accounts.find(x=>x.id===id).amount,null);
    step='opening preview requires explicit confirmation';
    await page.getByRole('link',{name:'設定期初',exact:true}).click();f=page.locator('#portal-balance-form');
    await f.getByLabel('帳戶',{exact:true}).selectOption(id);await f.getByLabel('日初餘額（TWD）',{exact:true}).fill('1000');
    ack=response('POST','portal/opening/preview');await f.getByRole('button',{name:'預覽影響',exact:true}).click();let p=(await envelope(await ack,200)).data;
    assert.equal(p.before,null);assert.equal(p.after,'1000');await page.getByRole('region',{name:'餘額影響預覽',exact:true}).waitFor();
    await shot('accounts-opening-preview');ack=response('POST','portal/opening/confirm');await button('確認設定期初').click();await envelope(await ack,200);await saved();
    list=await accountList();assert.equal(list.accounts.find(x=>x.id===id).amount,'1000');
    await page.locator('[data-a=account-select][data-key="'+id+'"]').click();await page.getByText('帳面餘額 · 依已確認期初與帳本紀錄計算',{exact:true}).waitFor();
    step='new account immediately usable for real entry';
    await button('新增記錄').click();let entry=page.locator('#entry-page');
    await entry.getByRole('button',{name:'測試餐飲',exact:true}).click();await entry.getByLabel('金額',{exact:true}).fill('25');await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成｜新帳戶支出');
    await entry.getByRole('button',{name:/^帳戶：/}).click();await entry.getByRole('button',{name:'合成｜新銀行',exact:true}).click();
    ack=txResponse();await entry.getByRole('button',{name:'儲存支出',exact:true}).click();assert.equal((await envelope(await ack,200)).data.transaction.account.account_key,id);await entry.waitFor({state:'detached'});
    list=await accountList();assert.equal(list.accounts.find(x=>x.id===id).amount,'975');
    step='matched open difference and explicit adjustment';
    const reconcile=async(amount,resolution)=>{
      await page.getByRole('link',{name:'對帳',exact:true}).click();const form=page.locator('#portal-balance-form');
      await form.getByLabel('帳戶',{exact:true}).selectOption(id);await form.getByLabel('實際餘額（TWD）',{exact:true}).fill(amount);await form.getByLabel('差額處理',{exact:true}).selectOption(resolution);
      let r=response('POST','portal/reconcile/preview');await form.getByRole('button',{name:'預覽影響',exact:true}).click();const value=(await envelope(await r,200)).data;
      await button('確認完成對帳').waitFor();await shot('accounts-reconcile-'+resolution.replaceAll('_','-'));
      r=response('POST','portal/reconcile/confirm');await button('確認完成對帳').click();await envelope(await r,200);await saved();return value;
    };
    let result=await reconcile('975','matched');assert.equal(result.diff,'0');
    list=await accountList();result=await reconcile('970','left_open');assert.equal(result.after,'975');assert.equal(result.diff,'-5');
    list=await accountList();assert.equal(list.accounts.find(x=>x.id===id).amount,'975');
    result=await reconcile('970','adjusted');assert.equal(result.after,'970');
    list=await accountList();assert.equal(list.accounts.find(x=>x.id===id).amount,'970');assert.equal(list.accounts.find(x=>x.id===id).reconciliations.length,3);
    await page.locator('[data-a=account-select][data-key="'+id+'"]').click();await shot('accounts-final-balances');
    step='rename archive preserves history and restore';
    await settings();await page.locator('[data-a=account-edit][data-key="'+id+'"]').click();f=page.locator('#portal-account-form');await f.getByLabel('帳戶名稱',{exact:true}).fill('合成｜更名銀行');await f.getByRole('checkbox',{name:'封存帳戶',exact:true}).check();
    ack=response('POST','portal/accounts/update');await f.getByRole('button',{name:'儲存帳戶',exact:true}).click();await envelope(await ack,200);await saved();
    await bottom.getByRole('link',{name:'每日明細',exact:true}).click();await row('合成｜新帳戶支出').waitFor();
    list=await accountList();await page.locator('[data-a=account-select][data-key="'+id+'"]').click();
    step='archived visibility preference follows account lists';
    const archiveToggle=page.locator('[data-a=account-toggle-archived]');
    const accountMutations=()=>requests.filter(r=>r.method()==='POST'&&new URL(r.url()).pathname===api+'portal/accounts/update').length;
    const priorAccountMutations=accountMutations();
    await archiveToggle.click();
    assert.match(await archiveToggle.innerText(),/^顯示封存帳戶/);
    assert.equal(await page.locator('[data-a=account-select][data-key="'+id+'"]').count(),0);
    assert.equal(await page.getByRole('heading',{name:'合成｜更名銀行',exact:true}).count(),0);
    await settings();
    await archiveToggle.waitFor();
    assert.match(await archiveToggle.innerText(),/^顯示封存帳戶/);
    assert.equal(await page.locator('[data-a=account-edit][data-key="'+id+'"]').count(),0);
    await archiveToggle.click();
    await page.locator('[data-a=account-edit][data-key="'+id+'"]').waitFor();
    assert.equal(accountMutations(),priorAccountMutations);
    list=await accountList();await page.locator('[data-a=account-select][data-key="'+id+'"]').click();
    ack=response('GET','history');await button('查詢較早紀錄').click();const history=(await envelope(await ack,200)).data;assert.equal(history.coverage.account_key,id);
    assert.equal(await page.locator('#ios-history-search').getByLabel('帳戶',{exact:true}).inputValue(),id);await region('歷史現金支出').getByText('合成｜新帳戶支出',{exact:true}).click();
    await page.getByText('此紀錄包含已封存帳戶；請先到帳戶管理恢復帳戶，再修改、複製或刪除。',{exact:true}).waitFor();assert.equal(await button('修改').count(),0);
    await settings();await page.locator('[data-a=account-edit][data-key="'+id+'"]').click();f=page.locator('#portal-account-form');await f.getByRole('checkbox',{name:'封存帳戶',exact:true}).uncheck();
    ack=response('POST','portal/accounts/update');await f.getByRole('button',{name:'儲存帳戶',exact:true}).click();await envelope(await ack,200);await saved();
    await setOffline(true);assert.equal(await button('新增帳戶').isDisabled(),true);await setOffline(false);
    await privateStorage(token);await logout();
    facts.accounts_batch={create_replay:true,new_account_entry:true,opening_preview:true,opening_confirm:true,balance_refresh:true,matched:true,left_open:true,adjustment:true,archive_history:true,restore:true,offline_disabled:true};return finish();
  }
  if(phase==='daily-batch'){
    const {token}=await login();
    const settings=async()=>{await bottom.getByRole('link',{name:'設定',exact:true}).click();await page.getByRole('link',{name:'分類管理',exact:true}).waitFor();};
    step='manage category tree and tags through real forms';
    await settings();await page.getByRole('link',{name:'分類管理',exact:true}).click();
    await button('新增分類').click();let f=page.locator('#portal-metadata-form');
    await f.getByLabel('名稱',{exact:true}).fill('合成｜旅行分類');
    let ack=response('POST','portal/categories/create');await f.getByRole('button',{name:'儲存分類',exact:true}).click();
    const main=(await envelope(await ack,200)).data.id;await page.getByText('已儲存，記帳選單已更新。',{exact:true}).waitFor();
    await button('新增分類').click();f=page.locator('#portal-metadata-form');
    await f.getByLabel('名稱',{exact:true}).fill('合成｜交通子分類');await f.getByLabel('主分類',{exact:true}).selectOption(main);
    ack=response('POST','portal/categories/create');await f.getByRole('button',{name:'儲存分類',exact:true}).click();
    const child=(await envelope(await ack,200)).data.id;await page.getByText('已儲存，記帳選單已更新。',{exact:true}).waitFor();
    await settings();await page.getByRole('link',{name:'標籤管理',exact:true}).click();
    await button('新增標籤').click();f=page.locator('#portal-metadata-form');await f.getByLabel('名稱',{exact:true}).fill('合成旅行');
    ack=response('POST','portal/tags/create');await f.getByRole('button',{name:'儲存標籤',exact:true}).click();
    const tag=(await envelope(await ack,200)).data.id;await page.getByText('已儲存，記帳選單已更新。',{exact:true}).waitFor();
    await shot('daily-tags');
    step='tagged child-category expense and continuous fresh key';
    await button('新增記錄').click();let entry=page.locator('#entry-page');
    await entry.getByRole('button',{name:'合成｜旅行分類',exact:true}).click();await entry.getByRole('button',{name:'合成｜交通子分類',exact:true}).click();
    await entry.getByLabel('金額',{exact:true}).fill('11.25');await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成｜標籤收支');
    await entry.getByRole('button',{name:/^標籤：/}).click();await entry.getByRole('button',{name:'#合成旅行',exact:true}).click();await entry.getByRole('button',{name:'完成',exact:true}).click();
    ack=txResponse();await entry.getByRole('button',{name:'儲存並再記一筆',exact:true}).click();
    const saved=(await envelope(await ack,200)).data.transaction;assert.equal(saved.category.sub.category_key,child);assert.equal(saved.tags[0].tag_id,tag);
    await page.waitForFunction(()=>document.querySelector('#e-amt')?.value==='');
    assert.equal(await entry.getByLabel('名稱（選填）',{exact:true}).inputValue(),'');
    assert.match(await entry.getByRole('button',{name:/^標籤：/}).getAttribute('aria-label'),/合成旅行/);
    await entry.getByRole('button',{name:'返回上一頁',exact:true}).click();
    await bottom.getByRole('link',{name:'每日明細',exact:true}).click();
    await row('合成｜標籤收支').click();await region('支出詳情').getByText('#合成旅行',{exact:true}).waitFor();
    await button('修改').click();f=page.locator('#portal-edit');await f.getByRole('checkbox',{name:'#合成旅行',exact:true}).uncheck();await f.getByLabel('金額',{exact:true}).fill('-1');
    ack=response('POST','portal/transactions/'+saved.id+'/update');await f.getByRole('button',{name:'儲存修改',exact:true}).click();await envelope(await ack,400);
    assert.equal(await f.getByRole('checkbox',{name:'#合成旅行',exact:true}).isChecked(),false);await f.getByRole('button',{name:'取消',exact:true}).click();
    await button('複製成新的一筆').click();entry=page.locator('#entry-page');
    assert.equal(await entry.getByLabel('名稱（選填）',{exact:true}).inputValue(),'合成｜標籤收支');
    await entry.getByLabel('金額',{exact:true}).fill('12.50');ack=txResponse();await entry.getByRole('button',{name:'儲存支出',exact:true}).click();
    const copied=(await envelope(await ack,200)).data.transaction;assert.notEqual(copied.id,saved.id);assert.equal(copied.tags[0].tag_id,tag);
    const bodies=txPosts().map(x=>x.postDataJSON());assert.notEqual(bodies[0].idempotency_key,bodies[1].idempotency_key);
    step='hide parent keeps historical tagged records and restore selection';
    await settings();await page.getByRole('link',{name:'分類管理',exact:true}).click();
    await page.locator('[data-a=metadata-edit][data-key="'+main+'"]').click();f=page.locator('#portal-metadata-form');await f.getByRole('checkbox').check();
    ack=response('POST','portal/categories/update');await f.getByRole('button',{name:'儲存分類',exact:true}).click();await envelope(await ack,200);await page.getByText('已儲存，記帳選單已更新。',{exact:true}).waitFor();
    await bottom.getByRole('link',{name:'每日明細',exact:true}).click();assert.equal(await row('合成｜標籤收支').count(),2);
    await settings();await page.getByRole('link',{name:'分類管理',exact:true}).click();await page.locator('[data-a=metadata-edit][data-key="'+main+'"]').click();f=page.locator('#portal-metadata-form');await f.getByRole('checkbox').uncheck();
    ack=response('POST','portal/categories/update');await f.getByRole('button',{name:'儲存分類',exact:true}).click();await envelope(await ack,200);await page.getByText('已儲存，記帳選單已更新。',{exact:true}).waitFor();
    if(await page.locator('[data-a=metadata-structure][data-key="'+child+'"]').count()){
      step='promote and reparent category while preserving original classification ID';
      const rearrange=async (parent,order)=>{
        await page.locator('[data-a=metadata-structure][data-key="'+child+'"]').click();
        const form=page.locator('#portal-metadata-form');
        await form.getByLabel('主分類',{exact:true}).selectOption(parent);
        await form.getByLabel('排序（數字越小越靠前）',{exact:true}).fill(order);
        const changed=response('POST','portal/categories/structure'),meta=response('GET','portal/metadata');
        await form.getByRole('button',{name:'儲存層級與排序',exact:true}).click();
        assert.equal((await envelope(await changed,200)).data.id,child);
        const row=(await envelope(await meta,200)).data.categories.find(row=>row.id===child);
        assert.equal(row.parent_key,parent||null);assert.equal(row.sort_order,Number(order));
        await page.getByText('已儲存，記帳選單已更新。',{exact:true}).waitFor();
      };
      await rearrange('','-15');
      await rearrange(main,'-10');
      facts.category_structure={promoted:true,reparented:true,sorted:true,same_id:true};
    }
    step='offline transfer, durable queue and lost acknowledgement same-key replay';
    await button('新增記錄').click();entry=page.locator('#entry-page');await entry.getByRole('tab',{name:'轉帳／繳卡費',exact:true}).click();
    await entry.getByRole('button',{name:/^轉出帳戶：/}).click();await entry.getByRole('button',{name:'合成銀行',exact:true}).click();
    await entry.getByRole('button',{name:/^轉入帳戶／信用卡：/}).click();await entry.getByRole('button',{name:'測試零用金',exact:true}).click();
    await entry.getByLabel('金額',{exact:true}).fill('40');await entry.getByLabel('手續費（選填，另計支出）',{exact:true}).fill('1.25');await entry.getByLabel('手續費分類',{exact:true}).selectOption(child);await entry.getByLabel('備註',{exact:true}).fill('合成｜轉帳備註');
    await setOffline(true);await entry.getByRole('button',{name:'儲存轉帳／繳卡費',exact:true}).click();await entry.waitFor({state:'detached'});
    const queued=await getQueue();assert.equal(queued.length,1);assert.equal(queued[0].kind,'transfer');const originalKey=queued[0].key;
    await setOffline(false);await page.getByText(offText,{exact:true}).waitFor();assert.equal((await getQueue())[0].key,originalKey);await button('查看同步狀態').click();await head('設定').waitFor();await shot('daily-transfer-before-retry');
    ack=response('POST','portal/transfers');await retry.click();const transferred=(await envelope(await ack,200)).data;assert.equal(transferred.status,'duplicate');
    await page.waitForFunction(()=>!document.querySelector('.ios-pending-list [data-a=ios-discard]'));
    for(let i=0;i<40&&(await getQueue()).length;i++)await new Promise(r=>setTimeout(r,50));assert.equal((await getQueue()).length,0);
    const tid=transferred.legs[0].id;assert.equal(transferred.legs[0].transfer.fee.amount,'1.25');
    await bottom.getByRole('link',{name:'每日明細',exact:true}).click();await region('已入帳').locator('[data-confirmed-id="'+tid+'"]').click();await button('修改').click();f=page.locator('#portal-edit');
    await f.getByLabel('轉出金額',{exact:true}).fill('45');await f.getByLabel('原手續費金額',{exact:true}).fill('2.50');ack=response('POST','portal/transactions/'+tid+'/update');await f.getByRole('button',{name:'儲存修改',exact:true}).click();assert.equal((await envelope(await ack,200)).data.ids.length,3);
    await button('刪除').click();ack=response('POST','portal/transactions/'+tid+'/delete');await button('確認刪除').click();assert.equal((await envelope(await ack,200)).data.ids.length,3);
    await settings();await page.getByRole('link',{name:'最近刪除 · 30 天內復原',exact:true}).click();await button('復原').waitFor();ack=response('POST','portal/transactions/'+tid+'/restore');await button('復原').click();assert.equal((await envelope(await ack,200)).data.ids.length,3);await page.getByText('目前沒有可復原的紀錄。',{exact:true}).waitFor();
    step='card payment shares group lifecycle and remains outside spending totals';
    await button('新增記錄').click();entry=page.locator('#entry-page');await entry.getByRole('tab',{name:'轉帳／繳卡費',exact:true}).click();
    await entry.getByRole('button',{name:/^轉出帳戶：/}).click();await entry.getByRole('button',{name:'合成銀行',exact:true}).click();await entry.getByRole('button',{name:/^轉入帳戶／信用卡：/}).click();await entry.getByRole('button',{name:'合成信用卡',exact:true}).click();await entry.getByLabel('金額',{exact:true}).fill('100');
    ack=response('POST','portal/transfers');await entry.getByRole('button',{name:'儲存轉帳／繳卡費',exact:true}).click();assert.equal((await envelope(await ack,200)).data.legs[0].type,'credit_card_payment');await entry.waitFor({state:'detached'});
    await bottom.getByRole('link',{name:'報表',exact:true}).click();await page.getByRole('region',{name:'TWD 收支',exact:true}).waitFor();await shot('daily-report');
    await privateStorage(token);await logout();
    facts.daily_batch={category_tree:true,tags:true,hidden_history_preserved:true,copy_new_key:true,continuous_entry:true,offline_transfer:true,lost_transfer_ack_same_key:true,transfer_fee_group_lifecycle:true,card_payment:true};return finish();
  }
  if(phase==='home-sync'){
    assert(batch&&v2);
    const {token}=await login();
    const initial=response('GET','portal/report');
    await page.getByRole('link',{name:'首頁',exact:true}).click();
    const before=(await envelope(await initial,200)).data;
    await page.getByRole('region',{name:'TWD 收支',exact:true}).waitFor();
    const wanted=Number(before.kpi.expense.TWD??'0')+9.75;
    const refreshed=page.waitForResponse(async r=>{
      if(r.request().method()!=='GET'||new URL(r.url()).pathname!==api+'portal/report'||r.status()!==200)return false;
      const data=await r.json();return Number(data.data.kpi.expense.TWD)===wanted;
    });
    const saved=txResponse();await capture('合成｜首頁即時更新','9.75');
    assert.equal((await envelope(await saved,200)).data.status,'created');
    const after=(await envelope(await refreshed,200)).data;
    assert.equal(Number(after.kpi.expense.TWD),wanted);
    await page.getByRole('region',{name:'TWD 收支',exact:true}).waitFor();
    await shot('portal-home-after-save');
    await bottom.getByRole('link',{name:'報表',exact:true}).click();
    await button('查看同步狀態').click();
    await head('設定').waitFor();await region('待同步').waitFor();
    assert.equal(await page.locator('#ios-pending').evaluate(el=>el===document.activeElement),true);
    await privateStorage(token);await logout();
    facts.home_refresh_after_create=true;return finish();
  }
  if (phase === 'portal-batch') {
    assert(batch&&v2);
    const {token}=await login();
    step='complete-query home and report pages';
    await head('首頁概覽').waitFor();
    await page.getByRole('region',{name:'TWD 收支',exact:true}).waitFor();
    await shot('portal-home');
    const reportAck=response('GET','portal/report');
    await bottom.getByRole('link',{name:'報表',exact:true}).click();
    const reportData=(await envelope(await reportAck,200)).data;
    assert(reportData.coverage.complete_query);
    await head('收支報表').first().waitFor();
    const search=page.locator('#portal-report-search');
    await search.getByLabel('開始日期').fill('2026-11-01');
    await search.getByLabel('結束日期').fill('2026-11-30');
    const queried=response('GET','portal/report');
    await search.getByRole('button',{name:'查詢報表',exact:true}).click();
    const report=(await envelope(await queried,200)).data;
    assert.equal(report.from,'2026-11-01');assert.equal(report.to,'2026-11-30');
    await page.getByText('台幣支出分類',{exact:true}).waitFor();
    await shot('portal-reports');
    step='settings themes and real status';
    const settingsAck=response('GET','portal/settings');
    await bottom.getByRole('link',{name:'設定',exact:true}).click();
    assert.equal((await envelope(await settingsAck,200)).data.schema_version,2);
    await button('淺色').click();
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.theme),'light');
    await button('跟隨系統').click();
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.theme),undefined);
    await button('深色').click();await shot('portal-settings');
    step='modify validation preserves draft then commit';
    await bottom.getByRole('link',{name:'每日明細',exact:true}).click();
    const first=region('已入帳').locator('[data-confirmed-id]').first();
    const id=Number(await first.getAttribute('data-confirmed-id'));
    const read=response('GET','transactions/'+id);await first.click();await envelope(await read,200);
    await button('修改').click();
    let edit=page.locator('#portal-edit');
    await edit.getByLabel('金額',{exact:true}).fill('-1');
    const invalid=response('POST','portal/transactions/'+id+'/update');
    await edit.getByRole('button',{name:'儲存修改',exact:true}).click();
    await envelope(await invalid,400);
    await edit.getByRole('button',{name:'儲存修改',exact:true}).waitFor();
    assert.equal(await edit.getByLabel('金額',{exact:true}).inputValue(),'-1');
    await edit.getByLabel('金額',{exact:true}).fill('20.25');
    await edit.getByLabel('備註',{exact:true}).fill('合成｜修改備註');
    const updated=response('POST','portal/transactions/'+id+'/update');
    await edit.getByRole('button',{name:'儲存修改',exact:true}).click();
    assert.equal((await envelope(await updated,200)).data.version,2);
    await region('支出詳情').getByText('合成｜修改備註',{exact:true}).waitFor();
    await shot('portal-edited-detail');
    step='stale version never overwrites a newer update';
    await button('修改').click();edit=page.locator('#portal-edit');
    await edit.getByLabel('金額',{exact:true}).fill('29.99');
    const competing=await page.evaluate(async ({token,id})=>{
      const r=await fetch('/api/ledger/portal/transactions/'+id+'/update',{method:'POST',credentials:'omit',cache:'no-store',redirect:'error',referrerPolicy:'strict-origin',headers:{Authorization:'Bearer '+token,'Content-Type':'application/json','X-Ledger-CSRF':'1'},body:JSON.stringify({expected_version:2,patch:{note:'合成｜其他入口更新'}})});
      return {status:r.status,data:await r.json()};
    },{token,id});
    assert.equal(competing.status,200);
    const stale=response('POST','portal/transactions/'+id+'/update');
    await edit.getByRole('button',{name:'儲存修改',exact:true}).click();
    assert.equal((await envelope(await stale,409)).error.code,'VERSION_CONFLICT');
    await page.getByText('這筆已在其他地方修改，請重新讀取後再修改；本次沒有覆寫。',{exact:true}).waitFor();
    assert.equal(await edit.getByLabel('金額',{exact:true}).inputValue(),'29.99');
    await button('重新讀取這筆紀錄').click();
    await region('支出詳情').getByText('合成｜其他入口更新',{exact:true}).waitFor();
    step='delete confirmation and restore original identity';
    await button('刪除').click();await shot('portal-delete-confirm');
    const deleted=response('POST','portal/transactions/'+id+'/delete');
    await button('確認刪除').click();assert.equal((await envelope(await deleted,200)).data.action,'delete');
    await button('查詢較早紀錄').waitFor();
    assert.equal(await region('已入帳').locator('[data-confirmed-id="'+id+'"]').count(),0);
    await bottom.getByRole('link',{name:'設定',exact:true}).click();
    const trashAck=response('GET','portal/trash');
    await page.getByRole('link',{name:'最近刪除 · 30 天內復原',exact:true}).click();
    assert.equal((await envelope(await trashAck,200)).data.rows.length,1);
    await button('復原').waitFor();await shot('portal-trash');
    const restored=response('POST','portal/transactions/'+id+'/restore');
    await button('復原').click();
    const restoredData=(await envelope(await restored,200)).data;
    assert.deepEqual(restoredData.ids,[id]);assert.equal(restoredData.version,4);
    await page.getByText('目前沒有可復原的紀錄。',{exact:true}).waitFor();
    await bottom.getByRole('link',{name:'每日明細',exact:true}).click();
    const restoredRow=region('已入帳').locator('[data-confirmed-id="'+id+'"]');
    await restoredRow.waitFor();await restoredRow.click();
    await region('支出詳情').getByText('合成｜其他入口更新',{exact:true}).waitFor();
    await page.getByText('修改紀錄',{exact:true}).click();
    await page.getByText('復原',{exact:true}).waitFor();
    await shot('portal-restored-history');
    await setOffline(true);
    assert.equal(await button('修改').count(),0);assert.equal(await button('刪除').count(),0);
    await setOffline(false);
    await privateStorage(token);await logout();
    facts.portal_batch={home:true,reports:true,settings:true,edit:200,invalid_edit_draft_preserved:true,
      stale_version:409,delete:200,restore:200,original_id_preserved:true,history:true,offline_mutations_disabled:true};
    return finish();
  }
  if (phase === 'income-bank') {
    assert(v2);
    const {token} = await login();
    step = 'income uses the original form and bank account';
    await button('新增記錄').click();
    const entry=page.locator('#entry-page');
    await entry.getByRole('tab',{name:'收入',exact:true}).click();
    await entry.getByRole('button',{name:'測試收入',exact:true}).click();
    await entry.getByLabel('金額',{exact:true}).fill('1234.56');
    await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成｜收入測試');
    await entry.getByRole('button',{name:/^帳戶：/}).click();
    await entry.getByRole('button',{name:'合成銀行',exact:true}).click();
    await shot('income-entry');
    const ack=txResponse();
    await entry.getByRole('button',{name:'儲存收入',exact:true}).click();
    const income=(await envelope(await ack,200)).data.transaction;
    assert.equal(income.type,'income');assert.equal(income.direction,'in');
    assert.equal(income.account.group,'bank');assert.equal(income.amount.amount,'1234.56');
    await row('合成｜收入測試').waitFor();
    assert((await row('合成｜收入測試').locator('.amt.in').innerText()).startsWith('+'));
    await shot('income-confirmed');
    step = 'bank expense and child category queued offline';
    await button('新增記錄').click();
    await entry.getByRole('button',{name:'測試餐飲',exact:true}).click();
    await entry.getByRole('button',{name:'合成午餐分類',exact:true}).click();
    await entry.getByLabel('金額',{exact:true}).fill('12.30');
    await entry.getByLabel('名稱（選填）',{exact:true}).fill('合成｜銀行午餐');
    await entry.getByRole('button',{name:/^帳戶：/}).click();
    await entry.getByRole('button',{name:'合成銀行',exact:true}).click();
    await setOffline(true);
    await entry.getByRole('button',{name:'儲存支出',exact:true}).click();
    await pending.getByText('合成｜銀行午餐',{exact:true}).waitFor();
    const queued=await getQueue();assert.equal(queued.length,1);
    assert.equal(queued[0].body.account_key,'ESunBank');assert.equal(queued[0].body.category_key,'food.lunch');
    step = 'offline cold start preserves the bank draft and locks';
    await page.reload();await locked();assert.deepEqual(await getQueue(),queued);
    await setOffline(false);
    const replay=txResponse();await login();
    const expense=(await envelope(await replay,200)).data.transaction;
    assert.equal(expense.type,'expense');assert.equal(expense.direction,'out');
    assert.equal(expense.account.group,'bank');assert.equal(expense.amount.amount,'12.3');
    assert.equal(expense.category.sub.category_key,'food.lunch');
    await row('合成｜銀行午餐').waitFor();
    assert.deepEqual(await getQueue(),[]);
    assert.deepEqual(txPosts()[1].postDataJSON(),queued[0].body);
    const detail=response('GET','transactions/'+expense.id);
    await row('合成｜銀行午餐').click();await envelope(await detail,200);
    await region('支出詳情').getByText('合成午餐分類',{exact:false}).waitFor();
    await shot('bank-expense-detail');await button('返回').click();
    await page.setViewportSize({width:1440,height:900});
    await rail.getByRole('link',{name:'帳戶總覽',exact:true}).click();
    if(accountsBatch)await page.locator('[data-a=account-select][data-key=ESunBank]').waitFor();else await page.getByText('銀行帳戶',{exact:false}).first().waitFor();
    await shot('desktop-bank-accounts');
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth),0);
    await privateStorage();await logout();
    facts.income_bank={income_id:income.id,expense_id:expense.id,income:200,bank_expense:200,
      offline_cold_locked:true,original_key_body_preserved:true,child_category:true,queued_remaining:0};
    return finish();
  }
  if (phase === 'off' || phase === 'compat') {
    step = 'same-origin predecessor SW upgrade';
    await page.evaluate(async () => { await (await navigator.serviceWorker.getRegistration('/finance/'))?.update(); });
    // Playwright 1.55's waitForFunction treats a pending Promise as truthy.
    // Await the real async value on each probe before allowing a reload.
    const deadline = Date.now()+14500;
    let ready = false;
    while (!ready && Date.now() < deadline) {
      ready = await page.evaluate(async ([fresh,old]) => {
        const r = await navigator.serviceWorker.getRegistration('/finance/');
        const ctl = navigator.serviceWorker.controller;
        return r?.active === ctl && ctl?.state === 'activated' && await caches.has(fresh) && !await caches.has(old);
      },[pins.cache,oldCache]);
      if (!ready) await new Promise(r=>setTimeout(r,100));
    }
    assert(ready);
    await openDocument();
    assert.notEqual(oldCache,pins.cache);
    assert.deepEqual(await getQueue(),phase === 'compat' ? [] : drafts);
    await privateStorage(null,phase === 'compat' ? [] : unrelated);
    facts.predecessor_cache_replaced = true;
    facts.legacy_cache_namespace_removed_only = true;
    facts.queued_key_body_and_metadata_identical_before_login = true;
  }
  if (phase === 'compat') {
    step='compatible program rollback keeps schema 2 data';
    const {token,rec}=await login();
    assert(rec.data.rows.some(r=>r.merchant==='Synthetic legacy from chat'));
    assert(rec.data.rows.every(r=>r.type==='expense'));
    await row('Synthetic legacy from chat').waitFor();
    assert.equal(txPosts().length,0);
    await privateStorage(token);
    await logout();
    facts.compatible_fallback={original_expense_visible:true,no_database_restore:true,write_requests:0};
    return finish();
  }
  initialRequests();

  if (phase === 'history') {
    step = 'authenticated bounded history beyond the latest 25';
    const {token} = await login();
    await button('查詢較早紀錄').click();
    const history = region('歷史現金支出');
    await history.getByText('已載入 25 筆，還有更多。',{exact:true}).waitFor();
    const loaded = () => history.locator('[data-confirmed-id]');
    await shot('mobile-history');
    for (const expected of [50,65]) {
      const ack = response('GET','history');
      await button('載入更多歷史紀錄').click();
      const pageData = (await envelope(await ack,200)).data;
      assert.match(pageData.coverage.scope,v2 ? /^supported-(?:twd-)?owner-transactions$/ : /^supported-twd-cash-expenses$/);
      assert.equal(pageData.coverage.complete,searchBatch?true:expected===65);
      await page.waitForFunction(n=>document.querySelectorAll('.ios-history [data-confirmed-id]').length===n,expected);
    }
    const ids = await loaded().evaluateAll(els=>els.map(el=>el.dataset.confirmedId));
    assert.equal(ids.length,65); assert.equal(new Set(ids).size,65);
    const oldest = loaded().last(), id = await oldest.getAttribute('data-confirmed-id');
    const detail = response('GET','transactions/'+id);
    await oldest.click(); await envelope(await detail,200);
    await region('支出詳情').waitFor(); await button('返回').click(); await history.waitFor();
    const form = history.locator('form');
    await form.getByLabel(v2 ? '帳戶' : '現金帳戶',{exact:true}).selectOption('Living_Cash');
    const filtered = response('GET','history');
    await form.getByRole('button',{name:'查詢',exact:true}).click();
    const result = (await envelope(await filtered,200)).data;
    assert(result.rows.every(t=>t.account.account_key==='Living_Cash'));
    const rest = response('GET','history');
    await button('載入更多歷史紀錄').click(); await envelope(await rest,200);
    await page.waitForFunction(()=>document.querySelectorAll('.ios-history [data-confirmed-id]').length===32);
    await page.setViewportSize({width:1440,height:900}); await shot('desktop-history');
    await form.getByLabel('開始日期',{exact:true}).fill('2020-01-01');
    const invalid = response('GET','history');
    await form.getByRole('button',{name:'查詢',exact:true}).click();
    assert.equal((await envelope(await invalid,400)).error.code,'VALIDATION_ERROR');
    await history.getByRole('alert').waitFor(); assert.equal(await loaded().count(),0);
    assert.equal(txPosts().length,0);
    await privateStorage(token);
    await logout(); assert.equal(await page.locator('.ios-history').count(),0);
    facts.history={loaded_total:65,filtered_total:32,invalid_range:400,duplicate_ids:0,write_requests:0,relocked:true};
    return finish({token});
  }

  if (phase === 'layout') {
    step = 'real owner form and authenticated recent reads';
    let {cat,rec,token} = await login();
    assert(rec.data.rows.some(r => r.merchant === 'Synthetic legacy from chat'));
    step = 'mobile original five slot navigation';
    const accounts = bottom.getByRole('link',{name:'帳戶總覽',exact:true}), dailyLink = bottom.getByRole('link',{name:'每日明細',exact:true});
    await accounts.waitFor(); await dailyLink.waitFor(); await bottom.getByRole('button',{name:'新增記錄',exact:true}).waitFor();
    assert.equal(await bottom.locator(':scope > *').count(),5);
    assert.equal(await dailyLink.getAttribute('aria-current'),'page');
    assert(await bottom.locator('[aria-disabled=true]').evaluateAll(entries=>entries.every(el=>!el.hasAttribute('href'))));
    assert.equal(await bottom.locator('use[href="#i-cal"],use[href="#i-wallet"],use[href="#i-plus"]').count(),3);
    facts.mobile = await bottom.evaluate(el => {
      const fab = el.querySelector('.fab').getBoundingClientRect(), bar = el.getBoundingClientRect();
      return {width:innerWidth,height:innerHeight,scroll_width:document.documentElement.scrollWidth,bar_bottom:Math.round(bar.bottom),add_center_x:Math.round(fab.x+fab.width/2),bg:getComputedStyle(document.body).backgroundColor};
    });
    assert.equal(facts.mobile.width,facts.mobile.scroll_width);
    assert.equal(facts.mobile.bar_bottom,facts.mobile.height);
    assert.equal(facts.mobile.add_center_x,195);
    step = 'canonical account filter and unavailable balances';
    assert.deepEqual(cat.data.accounts.map(a => a.account_key).sort(),daily?['Credit','Living_Cash','Wallet_TWD']:['Living_Cash','Wallet_TWD']);
    assert(rec.data.rows.every(r => r.type==='expense' && r.amount.currency==='TWD' && cat.data.accounts.some(a => a.account_key===r.account.account_key)));
    const fixtureName = seed.wallet, livingName = seed.living;
    await row(fixtureName).waitFor();
    await shot('mobile-daily-dark');
    if (engine==='webkit') await accounts.tap(); else await accounts.click();
    await head('帳戶總覽').waitFor();
    assert.equal(await accounts.getAttribute('aria-current'),'page');
    if(accountsBatch){await page.locator('[data-a=account-select][data-key=Wallet_TWD]').waitFor();assert.equal(await page.locator('[data-a=account-select]').count(),daily?3:2);}
    else {assert.equal(await page.locator('.ios-account-list .acc-row').count(),daily?3:2);assert.equal(await page.getByText('餘額未提供',{exact:true}).count(),daily?3:2);}
    const funded = page.locator('[data-a='+ (accountsBatch?'account-select':'ios-account') +'][data-key=Wallet_TWD]');
    if (engine==='webkit') await funded.tap(); else await funded.press('Enter');
    await row(fixtureName).waitFor(); assert.equal(await row(livingName).count(),0);
    await shot('mobile-accounts-dark');
    await page.locator('[data-a='+ (accountsBatch?'account-select':'ios-account') +'][data-key=Living_Cash]').click();
    await row(livingName).waitFor(); assert.equal(await row(fixtureName).count(),0);
    await dailyLink.click(); await head('每日明細').waitFor();
    step = 'date filter and read-only detail via existing endpoint';
    await row(fixtureName).waitFor();
    const day = rec.data.rows.find(r=>r.merchant===fixtureName).date;
    const select = page.locator(`[data-a=ios-day][data-key="${day}"]`);
    if (!await select.count()) await button('較早的紀錄月份').click();
    await select.click();
    assert.equal(await select.getAttribute('aria-pressed'),'true');
    assert.equal(await region('已入帳').locator('.ios-day-group').count(),1);
    assert((await region('已入帳').innerText()).includes('非完整帳本'));
    const detailId = await row(fixtureName).getAttribute('data-confirmed-id');
    const detailAck = response('GET','transactions/'+detailId);
    await row(fixtureName).press('Enter');
    const d = (await envelope(await detailAck,200)).data;
    assert.equal(d.merchant,fixtureName); assert.equal(d.account.account_key,'Wallet_TWD');
    await region('支出詳情').getByText(fixtureName,{exact:true}).waitFor();
    assert((await region('支出詳情').innerText()).includes(batch?'修改或刪除需連線':'未開放編輯或刪除'));
    assert.equal(await region('支出詳情').getByRole('button').count(),0);
    await shot('mobile-detail-dark');
    await page.keyboard.press('Escape');
    await row(fixtureName).waitFor();
    assert(await row(fixtureName).evaluate(el => el === document.activeElement));
    await button('全部最近日期').click();
    assert((await region('已入帳').locator('.ios-day-group').count())>=2);
    const older = button('較早的紀錄月份');
    assert(await older.isEnabled());
    await older.press('Enter');
    await page.locator('.ios-calendar [data-a=ios-day]').first().press('Enter');
    assert.equal(await row(fixtureName).count(),0);
    await button('較新的紀錄月份').click();
    await button('全部最近日期').click();
    await row(fixtureName).waitFor();
    facts.read_only_detail = 200;
    facts.catalog_scope_and_canonical_filter = true;
    facts.calendar_only_known_dates = true;
    step = 'light mobile full entry and return to original tab';
    await accounts.click();
    await button('切換為淺色').click();
    assert.equal(await page.evaluate(()=>document.documentElement.dataset.theme),'light');
    const tapped = button('新增記錄');
    if (engine==='webkit') await tapped.tap(); else await tapped.press('Enter');
    await head('新增記錄').waitFor();
    const entry = page.locator('#entry-page');
    assert.equal(await entry.getByRole('button',{name:'儲存支出'}).count(),1);
    assert.equal(await page.locator('.tabbar').isVisible(),false);
    assert.equal(await entry.getByRole('tab').count(),daily?3:v2?2:0);
    assert.equal(await entry.getByLabel('金額',{exact:true}).count(),1);
    assert.equal(await entry.getByLabel('時間',{exact:true}).count(),1);
    assert.equal(await entry.getByRole('button',{name:(v2 ? '帳戶' : '現金帳戶')+'：測試零用金',exact:true}).count(),1);
    await entry.getByRole('button',{name:'測試餐飲',exact:true}).click();
    await entry.getByLabel('金額',{exact:true}).fill('85.5');
    await page.evaluate(() => scrollTo(0,0));
    facts.entry = await entry.locator('.ios-dock').evaluate(el => ({bottom:Math.round(el.getBoundingClientRect().bottom),height:innerHeight,overflow:document.documentElement.scrollWidth-innerWidth,bg:getComputedStyle(el).backgroundColor}));
    assert.equal(facts.entry.bottom,facts.entry.height); assert.equal(facts.entry.overflow,0);
    await shot('mobile-entry-light');
    await page.keyboard.press('Escape');
    await head('帳戶總覽').waitFor();
    await button('新增記錄').waitFor();
    assert(await button('新增記錄').evaluate(el => el===document.activeElement));
    assert.equal(txPosts().length,0);
    step = 'desktop original rail and same committed ledger';
    await page.setViewportSize({width:1440,height:900});
    await rail.getByRole('link',{name:'每日明細',exact:true}).waitFor();
    assert.equal(await page.locator('.tabbar').isVisible(),false);
    assert.equal(await rail.locator(':scope > *').count(),7);
    assert.equal(await rail.locator('a[href]').count(),planningBatch?7:accountsBatch?6:batch?5:2);
    assert.equal(await rail.locator('[aria-disabled=true]').count(),planningBatch?0:accountsBatch?1:batch?2:5);
    if(planningBatch)assert.equal(await rail.getByRole('link',{name:'預算與目標',exact:true}).getAttribute('href'),'/finance/planning');
    assert.equal(await rail.getByRole('link',{name:'帳戶總覽',exact:true}).getAttribute('aria-current'),'page');
    await button('切換為深色').click();
    await shot('desktop-accounts-dark');
    await rail.getByRole('link',{name:'每日明細',exact:true}).press('Enter');
    await row(fixtureName).waitFor();
    facts.desktop = await page.evaluate(() => {
      const box = s => document.querySelector(s).getBoundingClientRect();
      return {width:innerWidth,height:innerHeight,overflow:document.documentElement.scrollWidth-innerWidth,rail_width:Math.round(box('.rail').width),recent_x:Math.round(box('.ios-recent').x),calendar_x:Math.round(box('.ios-calendar').x)};
    });
    assert.equal(facts.desktop.overflow,0); assert.equal(facts.desktop.rail_width,84);
    assert(facts.desktop.calendar_x>facts.desktop.recent_x);
    await shot('desktop-daily-dark');
    const desktopDetail = response('GET','transactions/'+detailId);
    await row(fixtureName).press('Space');
    await envelope(await desktopDetail,200);
    await region('支出詳情').getByText(fixtureName,{exact:true}).waitFor();
    await shot('desktop-detail-dark');
    await button('返回').press('Enter');
    await row(fixtureName).waitFor();
    await button('切換為淺色').click();
    await button('新增記錄').press('Enter'); await head('新增記錄').waitFor();
    await shot('desktop-entry-light');
    await button('返回上一頁').press('Enter'); await head('每日明細').waitFor();
    assert.equal(txPosts().length,0);
    step = 'cache pins before sibling navigation';
    await pending.getByText('沒有等待同步的紀錄',{exact:true}).waitFor();
    await privateStorage(token);
    step = 'same-host sibling exact port and no bearer';
    const mark = requests.length;
    const noSibling = await page.evaluate(async url => {
      try { await fetch(url,{mode:'same-origin',credentials:'omit',redirect:'error'}); return false; }
      catch { return true; }
    },sibling+api+'catalog');
    assert(noSibling); assert.equal(requests.length,mark);
    await page.evaluate(url => {
      const a = document.createElement('a'); a.href=url; a.textContent='Fixture peer link'; document.body.prepend(a);
    },sibling+'/during-login');
    await page.getByRole('link',{name:'Fixture peer link'}).click();
    await head('Fixture sibling').waitFor();
    assert.equal(new URL(page.url()).origin,sibling);
    negativeCors = true;
    const denied = await page.evaluate(async url => {
      try { await fetch(url,{method:'POST',mode:'cors',credentials:'omit',headers:{'Content-Type':'application/json','X-Ledger-CSRF':'1'},body:'{}'}); return false; }
      catch { return true; }
    },origin+api+'transactions');
    assert(denied);
    // WebKit dispatches its CORS pageerror asynchronously, sometimes after the
    // subsequent back navigation has already changed page.url(). Keep this
    // exact expected-error window on the initiating sibling document instead.
    await page.waitForTimeout(100);
    negativeCors = false;
    await page.goBack(); await locked();
    const reenter = await login(); token = reenter.token;
    assert.equal(txPosts().length,0);
    await pending.getByText('沒有等待同步的紀錄',{exact:true}).waitFor();
    await privateStorage(token);
    step = 'signed in reload relocks without auto login';
    const beforeSignedReload = requests.length;
    await openDocument();
    assert.equal(requests.length,beforeSignedReload);
    facts.signed_in_reload_relocked = true;
    token = (await login()).token;
    await logout();
    const beforeReload = requests.length;
    await openDocument();
    assert.equal(requests.length,beforeReload);
    await privateStorage(null);
    if (facts.pinned_sw_static_entries===11) {
      step = 'offline cached shell contains no private data';
      await setOffline(true);
      const offline = await page.reload();
      assert(offline.ok() && offline.fromServiceWorker());
      await setOffline(true);  // mirror the hint onto the newly loaded, still-offline document
      await head('離線・等待連線').waitFor();
      assert.equal(await page.locator('#ios-confirmed,#ios-pending,.acc-row,.tx,.ios-detail').count(),0);
      assert.equal(requests.length,beforeReload);
      facts.offline_cached_shell_locked = true;
    }
    facts.sibling_cors_and_bfcache_relock = true;
    return finish({token});
  }

  if (phase === 'empty' || phase === 'error') {
    step = 'read state from real fixture';
    const readStatus = phase==='error' ? 503 : 200;
    const {token,rec} = await login(readStatus);
    if (phase==='empty') {
      assert.deepEqual(rec.data.rows,[]);
      await head('沒有可顯示的最近紀錄').waitFor();
      assert.equal(await page.locator('.ios-calendar,[data-confirmed-id]').count(),0);
    } else {
      assert.equal(rec.error.code,'DB_BUSY');
      await region('已入帳').getByText('暫時無法讀取最近紀錄',{exact:true}).waitFor();
      await button('重試讀取').waitFor();
      assert.equal(await page.locator('[data-confirmed-id]').count(),0);
    }
    await shot(phase);
    facts.actual_recent_read_status = readStatus;
    await logout();
    return finish({token});
  }

  if (phase === 'expiry') {
    step = 'real five-second grant expiry';
    const {token} = await login();
    await row('Synthetic legacy from chat').waitFor();
    await locked();
    await privateStorage(null);
    facts.elapsed_grant_relocked = true;
    return finish({token});
  }

  step = 'real login before queue operation';
  const automatic = ['off','on','retry'].includes(phase) ? txResponse() : null;
  const {token} = await login();
  await page.locator('[data-a=ios-add]:visible:enabled').waitFor();
  if (phase === 'old') {
    step = 'predecessor offline capture and real 405';
    await pending.getByText('沒有等待同步的紀錄',{exact:true}).waitFor();
    await setOffline(true);
    await capture(OLD,'73.25',false,true);
    await pending.getByText(OLD,{exact:true}).waitFor();
    const before = await getQueue(); assert.equal(before.length,1); assertBody(before[0],OLD);
    assert.equal(txPosts().length,0);
    const ack = txResponse(); await setOffline(false);
    assert.equal((await envelope(await ack,405)).error.code,'METHOD_NOT_ALLOWED');
    await pending.getByText(offText,{exact:true}).waitFor();
    assert.deepEqual(await getQueue(),before); assert.deepEqual(txPosts()[0].postDataJSON(),before[0].body);
    await privateStorage(token);
    await page.evaluate(async ([names,keep]) => {
      for (const name of [...names,...keep]) await (await caches.open(name)).put('/fixture-marker',new Response('unrelated fixture marker'));
    },[originals,unrelated]);
    facts.offline_posts = 0; facts.predecessor_post_405 = true;
    return finish({drafts:before});
  }
  if (phase === 'off') {
    step = 'new portal remains stopped and explicitly retries unchanged draft';
    assert.equal((await envelope(await automatic,405)).error.code,'METHOD_NOT_ALLOWED');
    await pending.getByText('伺服器目前不接受寫入；草稿仍留在此裝置。',{exact:true}).waitFor();
    await pending.getByText(OLD,{exact:true}).waitFor();
    assert.equal(await row(OLD).count(),0);
    const ack = txResponse(); await retry.click();
    assert.equal((await envelope(await ack,405)).error.code,'METHOD_NOT_ALLOWED');
    await retry.waitFor();
    assert.deepEqual(await getQueue(),drafts);
    assert.equal(txPosts().length,2);
    for (const x of txPosts()) assert.deepEqual(x.postDataJSON(),drafts[0].body);
    facts.upgrade_post_off=[405,405];
    await privateStorage(token,unrelated);
    await logout();
    return finish({token});
  }
  if (phase === 'on' || phase === 'retry') {
    step = 'real ON replay and acknowledgement through existing queue';
    const r = await automatic;
    assert.deepEqual(r.request().postDataJSON(),drafts[0].body);
    const d = (await envelope(r,200)).data;
    assert.equal(d.status,phase==='on'?'created':'duplicate');
    assert.equal(d.transaction.merchant,drafts[0].body.merchant);
    await row(d.transaction.merchant).waitFor();
    await pending.getByText('沒有等待同步的紀錄',{exact:true}).waitFor();
    assert.deepEqual(await getQueue(),[]);
    assert.equal(txPosts().length,1);
    await privateStorage(token,unrelated);
    await logout();
    facts.exact_body_replay=d.status;
    return finish({token,id:d.transaction.id});
  }
  if (phase === 'online-lost') {
    step = 'new online expense captured by keys with response dropped after commit';
    await page.setViewportSize({width:1440,height:900});
    await capture(ONLINE,'120+35',true);
    await pending.getByText(offText,{exact:true}).waitFor();
    const stored = await getQueue(); assert.equal(stored.length,1); assertBody(stored[0],ONLINE);
    assert.equal(stored[0].body.amount,'155'); assert.equal(stored[0].body.account_key,'Living_Cash');
    assert.match(stored[0].body.occurred_at,/T00:00:00\+08:00$/);
    assert.equal(txPosts().length,1); assert.deepEqual(txPosts()[0].postDataJSON(),stored[0].body);
    assert.equal(stored[0].error,null);
    facts.explicit_keyboard_entry_pending_after_unconfirmed_transport = true;
    await logout();
    return finish({drafts:stored});
  }
  if (phase === 'collect') {
    step = 'candidate offline capture twice without request';
    await pending.getByText('沒有等待同步的紀錄',{exact:true}).waitFor();
    await setOffline(true);
    for (const [name,amount] of [[CLASH,'34.5'],[NEXT,'41']]) {
      await capture(name,amount);
      try { await pending.getByText(name,{exact:true}).waitFor(); }
      catch (e) {
        const stored = await getQueue();
        const state = await page.evaluate(() => [!!document.querySelector('.ios-unlocked'),!!document.querySelector('#ios-pending'),navigator.onLine,location.pathname==='/finance/']);
        process.stderr.write('PORTAL_FAIL offline readback queue '+stored.length+' intended '+stored.some(v=>v.body.merchant===name)+' unlock-pending-online-home '+state.join(' ')+'\n');
        throw e;
      }
    }
    assert.equal(txPosts().length,0);
    const stored = (await getQueue()).sort((a,b)=>a.queued_at.localeCompare(b.queued_at));
    assert.equal(stored.length,2); assertBody(stored[0],CLASH); assertBody(stored[1],NEXT);
    assert.notEqual(stored[0].key,stored[1].key);
    for (const x of stored) assert.equal(x.body.account_key,'Living_Cash');
    facts.candidate_offline_posts=0;
    return finish({drafts:stored});
  }
  if (phase === 'conflict') {
    step = '409 isolates the original draft and next one confirms';
    await conflict.getByText(CLASH,{exact:true}).waitFor();
    assert.equal(await row(CLASH).count(),0);
    await row(NEXT).waitFor();
    const all = txPosts(); assert.equal(all.length,2);
    for (let i=0;i<2;i++) assert.deepEqual(all[i].postDataJSON(),drafts[i].body);
    assert.equal((await envelope(await all[0].response(),409)).error.code,conflictCode);
    assert.equal((await envelope(await all[1].response(),200)).data.status,'created');
    const saved = await getQueue(); assert.equal(saved.length,1);
    assert.deepEqual({...saved[0],error:null},drafts[0]); assert.equal(saved[0].error.code,conflictCode);
    await retry.click(); await show('重試同步／更新');
    assert.equal(txPosts().length,2);
    assert.deepEqual(await getQueue(),saved);
    facts.conflict_isolated_and_continued=[409,200];
    await privateStorage(token,unrelated);
    await logout();
    return finish({token});
  }
  throw new Error('unknown phase');
}

(async () => {
  try { console.log(JSON.stringify(await main())); }
  catch(e) {
    if(screens&&ctx){try{await ctx.pages()[0]?.screenshot({path:'/fixture/screens/'+engine+'-failure-'+phase+'.png',animations:'disabled'});}catch{}}
    const loc = e?.stack?.match(/portal_ui\.cjs:\d+:\d+/)?.[0] ?? '';
    process.stderr.write(`PORTAL_FAIL ${engine} ${phase} ${step}: ${e?.name ?? 'Error'} ${loc}\n`);
    process.exitCode = 1;
  } finally { await ctx?.close(); }
})();
