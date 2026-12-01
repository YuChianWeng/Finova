import { afterEach, describe, expect, it, vi } from 'vitest';

afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); vi.useRealTimers(); vi.resetModules(); });
const success = (data: unknown) => new Response(JSON.stringify({version:1,data}), {headers:{'Content-Type':'application/json'}});

describe('private sandbox auth adapter', () => {
  it('uses explicit login, no-store same-origin cookies, and no bearer header', async () => {
    vi.stubEnv('VITE_SANDBOX_AUTH', 'true'); vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValue(success({authenticated:true,expires_in:60})); vi.stubGlobal('fetch', fetcher);
    const auth = await import('../src/api/sandbox-auth');
    await auth.loginSandbox('synthetic-input-only');
    const [url, opts] = fetcher.mock.calls[0];
    expect(url).toBe('/api/ledger/auth/login');
    expect(opts.credentials).toBe('same-origin'); expect(opts.cache).toBe('no-store');
    expect(opts.headers['X-Ledger-CSRF']).toBe('1'); expect(opts.headers.Authorization).toBeUndefined();
    expect(JSON.parse(opts.body)).toEqual({credential:'synthetic-input-only'});
    expect(auth.sandboxState.authenticated).toBe(true);
    expect(JSON.stringify(auth.sandboxState)).not.toContain('synthetic-input-only');
  });
  it('sends CSRF header for bodyless writes and keeps read requests unchanged', async () => {
    vi.stubEnv('VITE_SANDBOX_AUTH','true');
    const fetcher = vi.fn().mockImplementation(async () => success({restored:[]})); vi.stubGlobal('fetch', fetcher);
    const {request} = await import('../src/api/client');
    await request('POST','/trash/transactions/1/restore');
    expect(fetcher.mock.calls[0][1].headers).toMatchObject({'X-Ledger-CSRF':'1','Content-Type':'application/json'});
    await request('GET','/catalog');
    expect(fetcher.mock.calls[1][1].headers['X-Ledger-CSRF']).toBeUndefined();
  });
  it('does not alter ordinary CF Access builds', async () => {
    vi.stubEnv('VITE_SANDBOX_AUTH','false');
    const fetcher = vi.fn().mockResolvedValue(success({})); vi.stubGlobal('fetch', fetcher);
    const auth = await import('../src/api/sandbox-auth');
    await auth.checkSandboxSession(); expect(fetcher).not.toHaveBeenCalled();
    const {request} = await import('../src/api/client');
    await request('POST','/trash/transactions/1/restore');
    expect(fetcher.mock.calls[0][1].headers['X-Ledger-CSRF']).toBeUndefined();
  });
  it('expiry status and logout clear auth without silent refresh credentials', async () => {
    vi.stubEnv('VITE_SANDBOX_AUTH','true'); vi.useFakeTimers();
    const fetcher = vi.fn().mockResolvedValueOnce(success({authenticated:true,expires_in:5}))
      .mockResolvedValueOnce(success({authenticated:false})).mockResolvedValueOnce(success({authenticated:false}));
    vi.stubGlobal('fetch',fetcher);
    const auth=await import('../src/api/sandbox-auth');
    await auth.loginSandbox('synthetic-input-only');
    await vi.advanceTimersByTimeAsync(6000);
    expect(auth.sandboxState.authenticated).toBe(false);
    expect(fetcher.mock.calls[1][0]).toBe('/api/ledger/auth/session');
    expect(fetcher.mock.calls[1][1].method).toBe('GET');
    await auth.logoutSandbox();
    expect(fetcher.mock.calls[2][0]).toBe('/api/ledger/auth/logout');
    expect(fetcher.mock.calls[2][1].body).toBe('{}');
  });
  it('does not apply a stale iOS session response or accept an ambiguous logout', async () => {
    vi.stubEnv('MODE','ios-pwa'); vi.stubEnv('VITE_SANDBOX_AUTH','true');
    let finish!: (res: Response) => void;
    const fetcher = vi.fn().mockReturnValueOnce(new Promise<Response>(r => { finish = r; }))
      .mockResolvedValueOnce(success({}));
    vi.stubGlobal('fetch', fetcher);
    const auth = await import('../src/api/sandbox-auth');
    const checking = auth.checkSandboxSession();
    auth.lockSandboxSession();
    finish(success({authenticated:true,expires_in:60}));
    await checking;
    expect(auth.sandboxState.authenticated).toBe(false);
    await expect(auth.logoutSandbox()).rejects.toThrow('未能確認登出');
  });
  it('does not repeat a PWA write inside the HTTP client after a retryable failure', async () => {
    vi.stubEnv('MODE','ios-pwa');
    const fetcher = vi.fn().mockImplementation(async () => new Response(JSON.stringify({
      version: 1, error: {code: 'DB_BUSY', message: 'Fixture busy'},
    }), {status: 503, headers: {'Content-Type': 'application/json'}}));
    vi.stubGlobal('fetch', fetcher);
    vi.stubGlobal('location', new URL('https://finova-d.test:12345/finance/'));
    vi.stubGlobal('window', Object.assign(new EventTarget(), {isSecureContext: true}));
    vi.stubGlobal('navigator', {onLine: true});
    const { request } = await import('../src/api/client');
    const { loginOwner, lockOwner, ownerLedgerFetch } = await import('../src/api/owner');
    await expect(request('POST', '/transactions', {body: {}})).rejects.toMatchObject({code:'NETWORK'});
    expect(fetcher).not.toHaveBeenCalled();
    fetcher.mockResolvedValueOnce(success({authenticated:true,expires_in:60,access_token:'A'.repeat(43)}));
    await loginOwner('fictional');
    expect(() => ownerLedgerFetch('//finova-d.test:12346/api/ledger/catalog', 'GET')).toThrow();
    await expect(request('POST', '/transactions', {body: {}, retries: [0]})).rejects.toMatchObject({code:'DB_BUSY'});
    expect(fetcher).toHaveBeenCalledTimes(2);
    const [url, opts] = fetcher.mock.calls[1];
    expect(url.origin).toBe('https://finova-d.test:12345');
    expect(opts).toMatchObject({credentials:'omit', redirect:'error', mode:'same-origin', cache:'no-store',
      headers:{ Authorization:'Bearer ' + 'A'.repeat(43), 'X-Ledger-CSRF':'1' }});
    lockOwner();
  });
});
