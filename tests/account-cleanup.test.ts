import {afterEach,expect,it,vi} from 'vitest';
import {AccountCleanup,type CleanupPreview,type CleanupInputs} from '../src/ui/account-cleanup';
import {LedgerError} from '../src/api/client';
import type {AccountsData} from '../src/ui/account-pages';
const data:AccountsData={accounts:[{id:'source',name:'<script>',group:'bank',archived:false,revision:'x',opening_date:null,opening_amount:null,amount:null,reason:'',statement_day:null,due_day:null,credit_limit:null,series:[],snapshot:null,reconciliations:[]}],as_of:'2026-12-01T12:00:00+08:00',notice:''};
const plan:CleanupPreview={proof:'a'.repeat(64),kind:'empty',id:'source',operation_id:'webop:fixture',source_name:'<script>',target_name:null,can_confirm:true,blockers:[],transactions:0,rows:[],purge_after:null,notice:'依明確確認處理'};
const setup=(updated=vi.fn().mockResolvedValue(undefined))=>{
 const service={portalAccountOperations:vi.fn().mockResolvedValue({rows:[],retention_days:30,notice:''}),portalCleanupPreview:vi.fn().mockImplementation(async(b:CleanupInputs)=>({...plan,...b})),portalCleanupConfirm:vi.fn().mockResolvedValue({status:'updated',id:'source'})};
 const hooks={canSend:()=>true,paint:vi.fn(),updated};const tools=new AccountCleanup(hooks,service);tools.init(data);return {tools,service,hooks};
};
afterEach(()=>vi.unstubAllGlobals());
it('requires preview and the exact typed account name before sending confirmation',async()=>{
 const {tools,service}=setup();await tools.confirm();expect(service.portalCleanupConfirm).not.toHaveBeenCalled();await tools.preview();
 tools.confirmName='wrong';await tools.confirm();expect(service.portalCleanupConfirm).not.toHaveBeenCalled();tools.confirmName='<script>';await tools.confirm();expect(service.portalCleanupConfirm).toHaveBeenCalledTimes(1);
});
it('escapes account names and freezes all edits after a lost acknowledgement',async()=>{
 const {tools,service}=setup();await tools.preview();tools.confirmName='<script>';service.portalCleanupConfirm.mockRejectedValueOnce(new Error('lost ack'));await tools.confirm();
 expect(tools.uncertain).toBe(true);const html=tools.render(data,true);expect(html).toContain('&lt;script&gt;');expect(html).not.toContain('<script>');expect(html).toContain('<fieldset disabled>');expect(html).toContain('重試原整理請求');
 const original=structuredClone(tools.pending);await tools.send();expect(service.portalCleanupConfirm.mock.calls.map(c=>c[0])).toEqual([original,original]);
});
it('never turns a refused or blocked preview into an executable action',async()=>{
 const {tools,service}=setup();service.portalCleanupPreview.mockImplementationOnce(async b=>({...plan,...b,can_confirm:false,blockers:['已有期初']}));await tools.preview();tools.confirmName='<script>';await tools.confirm();
 expect(service.portalCleanupConfirm).not.toHaveBeenCalled();expect(tools.render(data,true)).toContain('目前無法確認');expect(tools.render(data,true)).not.toContain('id="account-cleanup-confirm-form"');
});
it('keeps a confirmed operation acknowledged when reloading the view fails',async()=>{
 const {tools,service}=setup(vi.fn().mockRejectedValue(new Error('read')));await tools.preview();tools.confirmName='<script>';await tools.confirm();
 expect(tools.pending).toBeNull();expect(tools.uncertain).toBe(false);expect(tools.message).toContain('已完成，但最新畫面讀取失敗');await tools.send();expect(service.portalCleanupConfirm).toHaveBeenCalledTimes(1);
});
it('rejects stale confirmation without discarding the editable source and target',async()=>{
 const {tools,service}=setup();await tools.preview();tools.confirmName='<script>';service.portalCleanupConfirm.mockRejectedValueOnce(new LedgerError('VERSION_CONFLICT','重新預覽',409));await tools.confirm();expect(tools.plan).toBeNull();expect(tools.pending).toBeNull();expect(tools.source).toBe('source');expect(tools.uncertain).toBe(false);
});
it('drops late preview responses after navigation, offline or logout',async()=>{
 for(const stop of ['leave','offline','reset'] as const){const {tools,service}=setup();let finish!:(p:CleanupPreview)=>void;let inputs!:CleanupInputs;service.portalCleanupPreview.mockImplementationOnce(b=>{inputs=b;return new Promise(r=>finish=r);});const reading=tools.preview();tools[stop]();finish({...plan,...inputs});await reading;expect(tools.plan).toBeNull();expect(tools.readBusy).toBe(false);}
});
it('restores only an explicitly selected eligible operation and requires another typed confirmation',async()=>{
 const {tools,service}=setup();tools.operations={rows:[{id:'webop:restore',kind:'merge',source:'source',target:'target',source_name:'來源',target_name:'目標',created_at:'now',purge_after:'later',transactions:2,can_preview_restore:true}],retention_days:30,notice:''};
 await tools.preview('webop:restore');expect(service.portalCleanupPreview).toHaveBeenCalledWith({kind:'restore',id:'source',target:'target',operation_id:'webop:restore'});expect(service.portalCleanupConfirm).not.toHaveBeenCalled();expect(tools.confirmName).toBe('');
});
it('clears uncertain operation state on logout and disables controls offline',async()=>{
 const {tools,service}=setup();await tools.preview();tools.confirmName='<script>';service.portalCleanupConfirm.mockRejectedValueOnce(new Error('ack'));await tools.confirm();tools.reset();expect(tools.pending).toBeNull();expect(tools.operations).toBeNull();expect(tools.source).toBe('');expect(tools.render(data,false)).toContain('<fieldset disabled>');
});
it('blocks new cleanup while device drafts need attention but still permits exact uncertain retries',async()=>{
 let reason='';const service={portalAccountOperations:vi.fn(),portalCleanupPreview:vi.fn().mockImplementation(async(b:CleanupInputs)=>({...plan,...b})),portalCleanupConfirm:vi.fn().mockRejectedValueOnce(new Error('lost')).mockResolvedValue({status:'duplicate',id:'source'})};
 const tools=new AccountCleanup({canSend:()=>true,paint:vi.fn(),updated:vi.fn().mockResolvedValue(undefined),blockedReason:()=>reason},service);tools.init(data);reason='仍有待處理紀錄';await tools.preview();expect(service.portalCleanupPreview).not.toHaveBeenCalled();expect(tools.render(data,true)).toContain('仍有待處理紀錄');
 reason='';await tools.preview();tools.confirmName='<script>';await tools.confirm();reason='仍有待處理紀錄';await tools.send();expect(service.portalCleanupConfirm).toHaveBeenCalledTimes(2);expect(tools.pending).toBeNull();
});
it('shows exact two-decimal preview amounts even before currency metadata is loaded',()=>{
 const {tools}=setup();tools.plan={...plan,rows:[{id:1,date:'2026-12-01',type:'expense',merchant:'合成',amount:'9.25'}],transactions:1};expect(tools.render(data,true)).toContain('NT$ 9.25');
});
it('shows both sides of an advanced merge and sends the selected target',async()=>{
 const {tools,service}=setup();tools.kind='merge-linked';tools.target='target';
 service.portalCleanupPreview.mockImplementationOnce(async b=>({...plan,...b,target_name:'目標',opening:{date:'2026-12-01',source:'-100.25',target:'-200.50',combined:'-300.75'},aliases:['別名'],transactions:2,moved_transactions:1,rows:[
  {id:1,date:'2026-12-01',type:'transfer',leg:'out',merchant:'轉出',amount:'9.25',moves:true},
  {id:2,date:'2026-12-01',type:'transfer',leg:'in',merchant:'轉入',amount:'9.25',moves:false},
 ]}));
 await tools.preview();expect(service.portalCleanupPreview).toHaveBeenCalledWith(expect.objectContaining({kind:'merge-linked',target:'target'}));
 const html=tools.render(data,true);expect(html).toContain('合併期初 −NT$ 300.75');expect(html).toContain('來源別名保留在原帳戶');expect(html).toContain('轉帳 · 轉入');expect(html).toContain('維持原帳戶');
});
it('shows linked deletion totals and keeps expired entries out of the restore controls',()=>{
 const {tools}=setup();
 tools.plan={...plan,kind:'delete-linked',transactions:1,deleted_totals:{income:'0',expense:'4.25'},
   rows:[{id:1,date:'2026-12-01',type:'expense',merchant:'費用',amount:'4.25',account_name:'<對手>',fee:true}]};
 tools.operations={rows:[{id:'expired',kind:'delete-linked',source:'source',target:null,source_name:'舊帳戶',target_name:null,
   created_at:'earlier',purge_after:'later',transactions:1,can_preview_restore:false,expired:true}],retention_days:30,notice:'',expired_count:25};
 const html=tools.render(data,true);
 expect(html).toContain('到期紀錄（25 筆）');expect(html).not.toContain('data-key="expired"');
 expect(html).toContain('支出 NT$ 4.25');expect(html).toContain('&lt;對手&gt;');expect(html).toContain('確認刪除帳戶與交易');
});
