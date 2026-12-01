import {afterEach,expect,it,vi} from 'vitest';
import {AccountTools,balanceChart,type BalanceSeries,type BatchPreview} from '../src/ui/account-tools';
import {LedgerError} from '../src/api/client';
import type {AccountsData} from '../src/ui/account-pages';
const data:AccountsData={accounts:[{id:'wallet',name:'<script>',group:'cash',archived:false,revision:'x',opening_date:null,opening_amount:null,amount:null,reason:'',statement_day:null,due_day:null,credit_limit:null,series:[],snapshot:null,reconciliations:[]}],as_of:'2026-12-01T12:00:00+08:00',notice:''};
const range:BalanceSeries={account:'wallet',name:'<script>',from:'2026-11-29',to:'2026-12-01',as_of:data.as_of,points:[{date:'2026-11-29',amount:null},{date:'2026-11-30',amount:'-10.25'},{date:'2026-12-01',amount:'-12.75'}],change:null,reason:'',notice:''};
const preview:BatchPreview={proof:'a'.repeat(64),as_of:data.as_of,notice:'',rows:[{id:'wallet',name:'<script>',opening_date:'2026-11-01',opening_amount:'-10',before:null,after:'-10',event_count:0}]};
const setup=(updated=vi.fn().mockResolvedValue(undefined))=>{
 const service={portalBalanceSeries:vi.fn().mockResolvedValue(range),portalOpeningBatchPreview:vi.fn().mockResolvedValue(preview),portalOpeningBatchConfirm:vi.fn().mockResolvedValue({status:'updated',id:'batch',updated:['wallet']}),portalAccountImpact:vi.fn()};
 const hooks={canSend:()=>true,paint:vi.fn(),updated};const tools=new AccountTools(hooks,service);tools.init(data);return {tools,service,hooks};
};
afterEach(()=>vi.unstubAllGlobals());
it('keeps unknown dates out of chart paths and exposes exact signed daily numbers',()=>{
 const html=balanceChart(range);expect(html).toContain('−NT$ 12.75');expect(html).not.toContain('<script>');expect(html).toContain('未知日期不連線');expect(html).toContain('M360.00');
 const {tools}=setup();tools.series=range;const page=tools.render(data,true);expect(page).toContain('尚未確認');expect(page).toContain('−NT$ 10.25');expect(page).toContain('&lt;script&gt;');
});
it('requires an explicit preview and confirmation and retries exactly after lost acknowledgement',async()=>{
 const {tools,service}=setup();tools.openingRows.wallet={selected:true,date:'2026-11-01',amount:'-10'};
 expect(tools.render(data,true)).not.toContain('data-a="account-tools-confirm"');
 await tools.read('batch');expect(service.portalOpeningBatchConfirm).not.toHaveBeenCalled();
 service.portalOpeningBatchConfirm.mockRejectedValueOnce(new Error('lost ack'));
 await tools.confirm();expect(tools.uncertain).toBe(true);const original=structuredClone(tools.pending);
 expect(tools.render(data,true)).toContain('重試原批次請求');expect(tools.render(data,true)).toContain('<fieldset disabled>');
 await tools.send();expect(service.portalOpeningBatchConfirm.mock.calls.map(c=>c[0])).toEqual([original,original]);expect(tools.pending).toBeNull();
});
it('does not retry a confirmed write when refreshing balances fails',async()=>{
 const {tools,service}=setup(vi.fn().mockRejectedValue(new Error('read failed')));tools.openingRows.wallet={selected:true,date:'2026-11-01',amount:'1'};
 await tools.read('batch');await tools.confirm();expect(tools.uncertain).toBe(false);expect(tools.pending).toBeNull();expect(tools.message).toContain('已儲存，但最新餘額讀取失敗');await tools.send();expect(service.portalOpeningBatchConfirm).toHaveBeenCalledTimes(1);
});
it('invalidates a stale preview conflict without losing the original editable inputs',async()=>{
 const {tools,service}=setup();tools.openingRows.wallet={selected:true,date:'2026-11-01',amount:'1'};
 await tools.read('batch');service.portalOpeningBatchConfirm.mockRejectedValueOnce(new LedgerError('VERSION_CONFLICT','重新預覽',409));await tools.confirm();
 expect(tools.batch).toBeNull();expect(tools.pending).toBeNull();expect(tools.openingRows.wallet.amount).toBe('1');expect(tools.uncertain).toBe(false);
});
it('discards results after leaving, going offline or logging out',async()=>{
 for(const stop of ['leave','offline','reset'] as const){
  const {tools,service}=setup();let finish!:(r:BalanceSeries)=>void;
  service.portalBalanceSeries.mockImplementationOnce(()=>new Promise(r=>finish=r));tools.from=range.from;tools.to=range.to;
  const reading=tools.read('series');tools[stop]();finish(range);await reading;expect(tools.series).toBeNull();expect(tools.readBusy).toBe(false);
 }
});
it('clears uncertain financial settings on logout and disables every tool offline',async()=>{
 const {tools,service}=setup();await tools.read('batch');service.portalOpeningBatchConfirm.mockRejectedValueOnce(new Error('ack'));await tools.confirm();tools.reset();
 expect(tools.pending).toBeNull();expect(tools.batch).toBeNull();expect(tools.openingRows).toEqual({});expect(tools.render(data,false)).toContain('<fieldset disabled>');
});
it('associates account selectors with explicit labels independent of option names',()=>{
 const {tools}=setup();const html=tools.render(data,true);
 for(const id of ['tools-series-account','tools-source','tools-target']){expect(html).toContain(`for="${id}"`);expect(html).toContain(`id="${id}"`);}
});
