import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); vi.resetModules(); });

it('pins account and balance preview/confirm endpoints without permitting arbitrary account writes',async()=>{
  vi.useFakeTimers();vi.stubGlobal('location',new URL('https://finova-d.test:28450/finance/'));
  vi.stubGlobal('window',Object.assign(new EventTarget(),{isSecureContext:true}));vi.stubGlobal('navigator',{onLine:true});
  const reply=(data:unknown)=>new Response(JSON.stringify({version:1,data}));
  const fetcher=vi.fn().mockResolvedValueOnce(reply({authenticated:true,access_token:'D'.repeat(43),expires_in:60})).mockImplementation(async()=>reply({}));vi.stubGlobal('fetch',fetcher);
  const {loginOwner,ownerLedgerFetch,lockOwner}=await import('../src/api/owner');await loginOwner('synthetic');
  await ownerLedgerFetch('/api/ledger/portal/accounts','GET');
  for(const path of ['accounts/create','accounts/update','opening/preview','opening/confirm','reconcile/preview','reconcile/confirm'])await ownerLedgerFetch('/api/ledger/portal/'+path,'POST',{});
  for(const [path,method] of [['accounts/delete','POST'],['accounts/update','PATCH'],['accounts/create?x=1','POST'],['accounts','POST'],['opening/confirm','GET']])expect(()=>ownerLedgerFetch('/api/ledger/portal/'+path,method,{})).toThrow();
  expect(fetcher).toHaveBeenCalledTimes(8);lockOwner();
});

it('sets strict-origin only on pinned HTTPS owner POSTs without changing their transport or GETs', async () => {
  vi.useFakeTimers();
  const origin = 'https://finova-d.test:28450';
  const location = new URL(origin + '/finance/?source=pwa');
  vi.stubGlobal('location', location);
  vi.stubGlobal('window', Object.assign(new EventTarget(), { isSecureContext: true }));
  vi.stubGlobal('navigator', { onLine: true });
  const value = 'A'.repeat(43);
  const success = (data: unknown) => new Response(JSON.stringify({ version: 1, data }));
  const fetcher = vi.fn().mockResolvedValueOnce(success({ authenticated: true, access_token: value, expires_in: 60 }))
    .mockResolvedValueOnce(success({ accounts: [] }))
    .mockResolvedValueOnce(success({ status: 'duplicate' }))
    .mockResolvedValueOnce(success({ authenticated: false }));
  vi.stubGlobal('fetch', fetcher);
  const { loginOwner, logoutOwner, ownerLedgerFetch } = await import('../src/api/owner');
  await loginOwner('fictional-input');
  await ownerLedgerFetch('/api/ledger/catalog', 'GET');
  const expense = { idempotency_key: 'web:fictional', type: 'expense' };
  await ownerLedgerFetch('/api/ledger/transactions', 'POST', expense);
  expect(() => ownerLedgerFetch('https://finova-d.test:28451/api/ledger/transactions', 'POST', expense)).toThrow();
  expect(await logoutOwner()).toBe(true);
  expect(fetcher).toHaveBeenCalledTimes(4);

  const specs = [
    ['POST', '/api/ledger/auth/login', { credential: 'fictional-input' }, false],
    ['GET', '/api/ledger/catalog', undefined, true],
    ['POST', '/api/ledger/transactions', expense, true],
    ['POST', '/api/ledger/auth/logout', {}, true],
  ] as const;
  for (const [i, [method, path, body, auth]] of specs.entries()) {
    const [url, opts] = fetcher.mock.calls[i];
    expect(url.href).toBe(origin + path);
    expect(opts).toMatchObject({ method, mode: 'same-origin', credentials: 'omit', cache: 'no-store', redirect: 'error' });
    expect(opts.headers).toEqual({ Accept: 'application/json', ...(auth ? { Authorization: 'Bearer ' + value } : {}),
      ...(method === 'POST' ? { 'X-Ledger-CSRF': '1', 'Content-Type': 'application/json' } : {}) });
    expect(opts.body).toBe(body === undefined ? undefined : JSON.stringify(body));
    if (method === 'POST') expect(opts.referrerPolicy).toBe('strict-origin');
    else expect(opts).not.toHaveProperty('referrerPolicy');
    expect(opts).not.toHaveProperty('referrer');
  }
});

it('allows only bounded history selectors without broadening the owner write surface', async () => {
  vi.useFakeTimers();
  vi.stubGlobal('location', new URL('https://finova-d.test:28450/finance/'));
  vi.stubGlobal('window', Object.assign(new EventTarget(), { isSecureContext: true }));
  vi.stubGlobal('navigator', { onLine: true });
  const reply = (data: unknown) => new Response(JSON.stringify({version:1,data}));
  const fetcher = vi.fn().mockResolvedValueOnce(reply({authenticated:true,access_token:'A'.repeat(43),expires_in:60}))
    .mockImplementation(async () => reply({}));
  vi.stubGlobal('fetch',fetcher);
  const {loginOwner,ownerLedgerFetch,lockOwner} = await import('../src/api/owner');
  await loginOwner('synthetic-only');
  await ownerLedgerFetch('/api/ledger/capabilities','GET');
  await ownerLedgerFetch('/api/ledger/history?from=2026-11-01&to=2026-11-30&account=Wallet&limit=25','GET');
  for (const [path,method] of [
    ['/api/ledger/history?from=2026-11-01&to=2026-11-30&types=income','GET'],
    ['/api/ledger/history?from=2026-11-01&from=2026-11-02&to=2026-11-30','GET'],
    ['/api/ledger/history?from=2026-11-01&to=2026-11-30','POST'],
    ['/api/ledger/transactions/1','PATCH'],
    ['https://finova-d.test:28451/api/ledger/history?from=2026-11-01&to=2026-11-30','GET'],
  ]) expect(() => ownerLedgerFetch(path,method)).toThrow();
  expect(fetcher).toHaveBeenCalledTimes(3);
  for (const [,options] of fetcher.mock.calls.slice(1)) {
    expect(options).toMatchObject({method:'GET',mode:'same-origin',credentials:'omit',cache:'no-store',redirect:'error'});
    expect(options.headers['X-Ledger-CSRF']).toBeUndefined();
  }
  lockOwner();
});

it('allows only the explicit portal reports and lifecycle POSTs on the exact owner origin',async()=>{
  vi.useFakeTimers();
  vi.stubGlobal('location',new URL('https://finova-d.test:28450/finance/'));
  vi.stubGlobal('window',Object.assign(new EventTarget(),{isSecureContext:true}));
  vi.stubGlobal('navigator',{onLine:true});
  const reply=(data:unknown)=>new Response(JSON.stringify({version:1,data}));
  const fetcher=vi.fn().mockResolvedValueOnce(reply({authenticated:true,access_token:'B'.repeat(43),expires_in:60})).mockImplementation(async()=>reply({}));
  vi.stubGlobal('fetch',fetcher);
  const {loginOwner,ownerLedgerFetch,lockOwner}=await import('../src/api/owner');
  await loginOwner('synthetic-only');
  for(const path of ['/portal/report?from=2026-11-01&to=2026-11-30','/portal/settings','/portal/trash','/portal/transactions/1/history'])await ownerLedgerFetch('/api/ledger'+path,'GET');
  for(const action of ['update','delete','restore'])await ownerLedgerFetch('/api/ledger/portal/transactions/1/'+action,'POST',{});
  for(const [method,path] of [
    ['GET','/portal/report?from=2026-11-01&to=2026-11-30&from=2026-11-02'],
    ['GET','/portal/report?from=2026-11-01&to=2026-11-30&q=x'],['POST','/portal/report'],
    ['GET','/portal/transactions/1/update'],['POST','/portal/transactions/01/delete'],
    ['POST','/portal/transactions/1/bulk'],['PATCH','/portal/transactions/1/update'],
  ])expect(()=>ownerLedgerFetch('/api/ledger'+path,method,{})).toThrow();
  expect(()=>ownerLedgerFetch('https://finova-d.test:28451/api/ledger/portal/transactions/1/delete','POST',{})).toThrow();
  expect(fetcher).toHaveBeenCalledTimes(8);
  for(const [,opts] of fetcher.mock.calls.slice(-3))expect(opts).toMatchObject({method:'POST',credentials:'omit',cache:'no-store',redirect:'error',referrerPolicy:'strict-origin'});
  lockOwner();
});
