import {it,expect} from 'vitest';
import {accountList,accountsPage,balanceForm,accountManagement,type AccountsData,type ManagedAccount} from '../src/ui/account-pages';
const a:ManagedAccount={id:'wallet',name:'<img src=x>',group:'cash',archived:false,revision:'a'.repeat(64),opening_date:null,opening_amount:null,amount:null,reason:'請確認期初',statement_day:null,due_day:null,credit_limit:null,series:[],snapshot:{snapshot_date:'2026-11-30',snapshot_time:'12:00:00',amount:'1234',currency:'TWD'},reconciliations:[]};
const data:AccountsData={accounts:[a],as_of:'2026-12-01T10:00:00+08:00',notice:'依已確認期初計算'};
it('keeps an unanchored account unknown and labels snapshots separately',()=>{
 const html=accountsPage(data,null,'',true);
 expect(html).toContain('尚未確認');expect(html).toContain('此值不當作目前餘額');expect(html).not.toContain('<img src=x>');expect(html).toContain('&lt;img src=x&gt;');
});
it('requires a preview before exposing balance confirmation and preserves negative card drafts',()=>{
 const d={id:'wallet',as_of:'2026-12-01T10:00:00',amount:'-500',opening_date:'2026-12-01',note:'',resolution:'adjusted'};
 expect(balanceForm('opening',data,d,null,'',false,false,true)).not.toContain('data-a="account-confirm"');
 const html=balanceForm('reconcile',data,d,{proof:'a',before:'-600',after:'-500',actual:'-500',diff:'100',event_count:0,as_of:data.as_of,notice:'依紀錄'},'',false,false,true);
 expect(html).not.toContain('name="id"');expect(html).toContain('value="-500"');expect(html).toContain('將新增一筆對帳調整');expect(html).toContain('data-a="account-confirm"');
});
it('freezes uncertain requests and gives an exact retry action',()=>{
 const html=accountManagement(data,{id:'wallet',name:'<script>',revision:a.revision,group:'cash',archived:'false'},'請重試',false,true,true);
 expect(html).toContain('<fieldset disabled>');expect(html).toContain('data-a="account-retry"');expect(html).not.toContain('<script>');
});
it('shows archived accounts and immutable historic reconciliation differences',()=>{
 const html=accountsPage({...data,accounts:[{...a,archived:true,amount:'-100',reconciliations:[{reconciliation_id:'id',as_of:data.as_of,actual:'-110',computed:'-100',diff:'-10',resolution:'left_open',note:'<script>',adjustment_transaction_id:null}]}]},null,'',true);
 expect(html).toContain('已封存');expect(html).toContain('差異保留待查');expect(html).toContain('&lt;script&gt;');
});

it('hides archived rows and their selected details in both account lists',()=>{
 const archived={...a,id:'old-account',name:'合成｜舊帳戶',archived:true};
 const mixed={...data,accounts:[archived,a],foreign_accounts:[{id:'usd',name:'合成｜美元',currency:'USD',decimals:2,balance:'10'}]};
 expect(accountsPage(mixed,archived.id,'',true)).toContain('隱藏封存帳戶（1）');
 const hidden=accountsPage(mixed,archived.id,'',true,true);
 expect(hidden).toContain('顯示封存帳戶（1）');
 expect(hidden).not.toContain('合成｜舊帳戶');
 expect(hidden).toContain('合成｜美元');
 expect(accountList(mixed,archived.id,true).selected?.id).toBe(a.id);
 expect(accountManagement(mixed,null,'',false,false,true,true)).not.toContain('合成｜舊帳戶');
 expect(accountManagement(mixed,null,'',false,false,true,false)).toContain('合成｜舊帳戶');
});

it('offers show again even when all accounts are archived',()=>{
 const onlyArchived={...data,accounts:[{...a,archived:true}]};
 const html=accountsPage(onlyArchived,a.id,'',true,true);
 expect(html).toContain('目前沒有未封存的帳戶。');
 expect(html).toContain('顯示封存帳戶（1）');
 expect(html).not.toContain('data-a="account-select"');
 expect(accountList(onlyArchived,a.id,true).selected).toBeUndefined();
 expect(accountsPage(data,null,'',true,true)).not.toContain('data-a="account-toggle-archived"');
});
