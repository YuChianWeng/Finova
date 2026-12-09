/* Finova instance PWA only. No storage, cookies, renewal or cross-origin transport. */
const BASE = '/api/ledger';
const AUTH = BASE + '/auth/';
const reads = new Set([BASE + '/catalog', BASE + '/capabilities', BASE + '/transactions', BASE + '/transactions?limit=25&types=expense']);
const portalRead = (path: string) => {
  if (/^\/api\/ledger\/portal\/(settings|trash|metadata|accounts|portfolio-value|templates|account-operations|organization|cards|fx|planning|reminders|obligations|trash-schedule|notification-drafts)$/.test(path) || /^\/api\/ledger\/portal\/transactions\/[1-9][0-9]{0,15}\/history$/.test(path)) return true;
  if (/^\/api\/ledger\/portal\/record-extras\?id=[1-9][0-9]{0,15}$/.test(path) ||
      /^\/api\/ledger\/portal\/receipt-photo\?id=[1-9][0-9]{0,15}&photo=[a-f0-9-]{36}$/.test(path) ||
      /^\/api\/ledger\/portal\/project-detail\?id=[A-Za-z0-9_.%:-]{1,180}$/.test(path)) return true;
  if(path.startsWith(BASE+'/portal/budget?')&&path.length<=200){
    const params=new URLSearchParams(path.slice(path.indexOf('?')+1));
    return [...params].length===2&&params.has('currency')&&/^\d{4}-\d{2}$/.test(params.get('month')??'');
  }
  if(path.startsWith(BASE+'/portal/card-statement?')&&path.length<=400){
    const params=new URLSearchParams(path.slice(path.indexOf('?')+1));
    return [...params].length===2&&params.has('account')&&/^\d{4}-\d{2}$/.test(params.get('month')??'');
  }
  if(path.startsWith(BASE+'/portal/balance-series?')&&path.length<=750){
    const pairs=[...new URLSearchParams(path.slice(path.indexOf('?')+1))];
    return pairs.length===3&&new Set(pairs.map(([k])=>k)).size===3&&pairs.every(([k])=>['account','from','to'].includes(k));
  }
  if(path.startsWith(BASE+'/portal/suggestions?')&&path.length<=1500){
    const pairs=[...new URLSearchParams(path.slice(path.indexOf('?')+1))];
    return pairs.length===3&&new Set(pairs.map(([k])=>k)).size===3&&pairs.every(([k])=>['q','type','limit'].includes(k));
  }
  if (/^\/api\/ledger\/portal\/(search|export)\?/.test(path) && path.length<=3100) {
    const pairs=[...new URLSearchParams(path.slice(path.indexOf('?')+1))];
    const keys=pairs.map(([k])=>k);
    return keys.includes('from') && keys.includes('to') && new Set(keys).size===keys.length && keys.every(k=>['from','to','account','category','tag','type','q','min','max','sort','mode','currency','merchant','project','limit','cursor','snapshot','exclude_projects'].includes(k));
  }
  if (!path.startsWith(BASE+'/portal/report?') || path.length>180) return false;
  const pairs=[...new URLSearchParams(path.slice(path.indexOf('?')+1))];
  const keys=pairs.map(([k])=>k);
  return keys.includes('from')&&keys.includes('to')&&new Set(keys).size===keys.length&&pairs.every(([key,value])=>
    key==='from'||key==='to'?/^\d{4}-\d{2}-\d{2}$/.test(value):
    key==='currency'?/^[A-Z]{3,8}$/.test(value):key==='exclude_projects'&&['true','false'].includes(value));
};
const completionWrite=/^\/api\/ledger\/portal\/(?:record-extras\/(?:edit|attachment|remove-attachment)|obligations\/(?:open|settle|reverse)|notification-drafts\/dismiss|organization\/schedule|planning\/reminder-settings)$/;
const sessionEvent = 'finova-owner-change';
type Grant = { mode: 'bearer'; value: string; until: number; monotonicUntil: number } | { mode: 'tailscale-device' };
let active: Grant | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
let revision = 0;

export const ownerChange = sessionEvent;
export const ownerActive = () => !!active && (active.mode === 'tailscale-device' ||
  (Date.now() < active.until && performance.now() < active.monotonicUntil));
export function lockOwner() {
  revision++;
  active = null;
  clearTimeout(timer);
  window.dispatchEvent(new Event(sessionEvent));
}

function exactFetch(path: string, method: string, body: unknown, grant: Grant | null, signal?: AbortSignal) {
  const origin = location.origin;
  const url = new URL(path, origin);
  if (location.protocol !== 'https:' || !window.isSecureContext || url.origin !== origin || url.hash ||
      url.username || url.password || url.pathname + url.search !== path || !path.startsWith(BASE + '/')) {
    throw new Error('Finova requires its exact HTTPS API origin');
  }
  const write = method === 'POST';
  return fetch(url, { method, mode: 'same-origin', credentials: 'omit', cache: 'no-store', redirect: 'error',
    // WebKit can serialize POST Origin as null under the document's no-referrer policy.
    ...(write ? { referrerPolicy: 'strict-origin' as const } : {}),
    headers: { Accept: 'application/json', ...(grant?.mode === 'bearer' ? { Authorization: 'Bearer ' + grant.value } : {}),
      ...(write ? { 'Content-Type': 'application/json', 'X-Ledger-CSRF': '1' } : {}) },
    body: write ? JSON.stringify(body) : undefined,
    signal: signal ?? (typeof AbortSignal.timeout === 'function' ? AbortSignal.timeout(10000) : undefined),
  });
}

async function authenticatedFetch(path: string, method: string, body?: unknown, signal?: AbortSignal) {
  if (!ownerActive() || !active || !navigator.onLine) throw new Error('Finova is locked or offline');
  const grant = active;
  const res = await exactFetch(path, method, body, grant, signal);
  if (grant !== active || !ownerActive()) throw new Error('Finova is locked');
  if (res.status === 401 || (res.status === 403 && grant.mode === 'tailscale-device')) lockOwner();
  return res;
}

export function ownerLedgerFetch(path: string, method: string, body?: unknown, signal?: AbortSignal) {
  const history = path.startsWith(BASE + '/history?') && path.length <= 1820 && (() => {
    const query = new URLSearchParams(path.slice(path.indexOf('?') + 1));
    const keys = [...query.keys()];
    return keys.includes('from') && keys.includes('to') && new Set(keys).size === keys.length &&
      keys.every(k => ['from', 'to', 'limit', 'account', 'cursor'].includes(k));
  })();
  if (!(method === 'GET' && (reads.has(path) || portalRead(path) || history || /^\/api\/ledger\/transactions\/[1-9][0-9]{0,15}$/.test(path))) &&
      !(method === 'POST' && (completionWrite.test(path) || path === BASE + '/transactions' || path === BASE+'/portal/transfers' || path === BASE+'/portal/categories/structure' || /^\/api\/ledger\/portal\/planning\/(?:budget|budget-remove|project|project-budget|project-budget-remove|goal|goal-entry|rule|rule-confirm|rule-skip)$/.test(path) || /^\/api\/ledger\/portal\/(?:cards\/(?:refund|preview|import|match|unmatch|ignore|finalize|reopen)|fx\/(?:preview|confirm|account))$/.test(path) || /^\/api\/ledger\/portal\/(account-cleanup|bulk-edit|organization)\/(preview|confirm)$/.test(path) || /^\/api\/ledger\/portal\/(opening-batch\/(preview|confirm)|accounts\/impact)$/.test(path) || /^\/api\/ledger\/portal\/templates\/(create|update|delete)$/.test(path) || /^\/api\/ledger\/portal\/(?:accounts\/(?:create|update|archive)|(?:opening|reconcile)\/(?:preview|confirm))$/.test(path) || /^\/api\/ledger\/portal\/(categories|tags)\/(create|update|delete)$/.test(path) || /^\/api\/ledger\/portal\/transactions\/[1-9][0-9]{0,15}\/(update|delete|restore)$/.test(path)))) throw new Error('Unknown Finova endpoint');
  return authenticatedFetch(path, method, body, signal);
}

export async function loginOwner(credential: string) {
  if (!navigator.onLine) throw new Error('Finova is offline');
  const turn = ++revision, requested = Date.now(), monotonic = performance.now();
  const res = await exactFetch(AUTH + 'login', 'POST', { credential }, null);
  if (!res.ok) throw new Error('Finova login refused');
  const reply = await res.json();
  const d = reply?.data;
  if (reply?.version !== 1 || d?.authenticated !== true || typeof d.access_token !== 'string' ||
      !/^[A-Za-z0-9_-]{43}$/.test(d.access_token) || !Number.isInteger(d.expires_in) || d.expires_in < 1 || d.expires_in > 900) {
    throw new Error('Invalid Finova login reply');
  }
  if (turn !== revision) return;
  const until = requested + d.expires_in * 1000;
  active = { mode: 'bearer', value: d.access_token, until, monotonicUntil: monotonic + d.expires_in * 1000 };
  clearTimeout(timer);
  if (!ownerActive()) { lockOwner(); return; }
  timer = setTimeout(lockOwner, Math.max(0, until - Date.now()));
  window.dispatchEvent(new Event(sessionEvent));
}

export async function connectTrustedDevice() {
  if (!navigator.onLine) throw new Error('Finova is offline');
  const turn = ++revision;
  const res = await exactFetch(AUTH + 'session', 'GET', undefined, null);
  if (!res.ok) throw new Error('Finova device refused');
  const reply = await res.json();
  if (reply?.version !== 1 || reply.data?.authenticated !== true || reply.data?.mode !== 'tailscale-device') {
    throw new Error('Invalid Finova device reply');
  }
  if (turn !== revision) return;
  clearTimeout(timer);
  active = { mode: 'tailscale-device' };
  window.dispatchEvent(new Event(sessionEvent));
}

export async function checkOwner() {
  if (!ownerActive() || !active) return;
  const grant = active;
  try {
    const res = await authenticatedFetch(AUTH + 'session', 'GET');
    if (!res.ok || (await res.json())?.data?.authenticated !== true) throw new Error('Invalid Finova session');
  } catch { if (grant === active && navigator.onLine) lockOwner(); }
}

export async function logoutOwner() {
  const grant = ownerActive() ? active : null;
  lockOwner();  // invalidate this page before the network await
  if (!grant || !navigator.onLine) return false;
  if (grant.mode === 'tailscale-device') return true;
  const res = await exactFetch(AUTH + 'logout', 'POST', {}, grant);
  return res.status === 401 || (res.ok && (await res.json())?.data?.authenticated === false);
}
