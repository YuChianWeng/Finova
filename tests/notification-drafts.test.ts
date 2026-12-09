import {afterEach,expect,it,vi} from 'vitest';
import {NotificationDraftsPanel,type NotificationDraft} from '../src/ui/notification-drafts';
import {api} from '../src/api/ledger';

afterEach(()=>{vi.unstubAllGlobals();vi.resetModules();vi.restoreAllMocks();});

const row:NotificationDraft={id:'0f0e0d0c-0b0a-4908-8706-050403020100',received_at:'2026-12-01T12:40:00+08:00',
  occurred_at:'2026-12-01T12:34:00+08:00',app:'CUBE',title:'刷卡通知',body:'<img src=x onerror=alert(1)> NT$1,280',
  amount:'1280',currency:'TWD',merchant:'<b>全家</b>',card_hint:'1234',bank:'國泰',refund:false,ambiguous:true,
  idempotency_key:'web:0f0e0d0c-0b0a-4908-8706-050403020100',suggested_account_key:'Card',suggested_category_key:'food',
  possible_duplicate:{id:7,merchant:'全家',date:'2026-12-01'}};
const catalog={accounts:[{account_key:'Card',name:'國泰 CUBE',currency:'TWD'},{account_key:'Usd',name:'美元',currency:'USD'}]};

async function loaded(rows:NotificationDraft[]){
  vi.spyOn(api,'portalNotificationDrafts').mockResolvedValue({rows,limit:200});
  const panel=new NotificationDraftsPanel(()=>true,()=>{});
  await panel.load();
  return panel;
}

it('escapes notification text and shows warnings before confirming',async()=>{
  const html=(await loaded([row])).render(true,catalog);
  expect(html).not.toContain('<img');expect(html).not.toContain('<b>全家');
  expect(html).toContain('&lt;b&gt;全家&lt;/b&gt;');expect(html).toContain('建議帳戶 國泰 CUBE');
  expect(html).toContain('多個金額');expect(html).toContain('帳本已有相近紀錄');
  expect(html).toMatch(/data-a="notice-use"[^>]*>確認記帳/);
});

it('keeps the draft key and time and leaves a foreign amount blank for another currency account',async()=>{
  const panel=await loaded([row,{...row,id:'1f0e0d0c-0b0a-4908-8706-050403020100',idempotency_key:'web:1f0e0d0c-0b0a-4908-8706-050403020100',currency:'JPY',suggested_account_key:'Usd'}]);
  expect(panel.prefill(row.id,catalog)).toEqual({key:row.idempotency_key,date:'2026-12-01',time:'12:34',amt:'1280',cur:'TWD',acc:'Card',cat:'food',m:'<b>全家</b>'});
  expect(panel.prefill('1f0e0d0c-0b0a-4908-8706-050403020100',catalog)).toMatchObject({amt:'',cur:'USD',acc:'Usd'});
  expect(panel.prefill('missing',catalog)).toBeNull();
});

it('blocks refunds from the expense form and hides drafts offline',async()=>{
  const panel=await loaded([{...row,refund:true}]);
  expect(panel.render(true,catalog)).toMatch(/data-a="notice-use"[^>]*disabled/);
  expect(panel.render(false,catalog)).not.toContain('notice-use');
});

it('allows only the exact draft endpoints for the owner',async()=>{
  vi.stubGlobal('location',new URL('https://finance-device.test/finance/'));
  vi.stubGlobal('window',Object.assign(new EventTarget(),{isSecureContext:true}));
  vi.stubGlobal('navigator',{onLine:true});
  const ok=()=>new Response(JSON.stringify({version:1,data:{authenticated:true,mode:'tailscale-device'}}));
  vi.stubGlobal('fetch',vi.fn(async()=>ok()));
  const {connectTrustedDevice,ownerLedgerFetch}=await import('../src/api/owner');
  await connectTrustedDevice();
  await ownerLedgerFetch('/api/ledger/portal/notification-drafts','GET');
  await ownerLedgerFetch('/api/ledger/portal/notification-drafts/dismiss','POST',{id:row.id});
  expect(()=>ownerLedgerFetch('/api/ledger/portal/notification-drafts/delete','POST',{})).toThrow('Unknown Finova endpoint');
  expect(()=>ownerLedgerFetch('/api/ledger/portal/notification-drafts?x=1','GET')).toThrow('Unknown Finova endpoint');
});
