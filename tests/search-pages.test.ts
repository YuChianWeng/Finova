import {expect,it} from 'vitest';
import {searchFields,searchSummary,reportRows} from '../src/ui/search-pages';
import type {Transaction} from '../src/types/ledger';
it('escapes search facets, exact report merchant and read-only rows without adding mutation controls',()=>{
  const html=searchFields({from:'2026-11-01',to:'2026-11-30',mode:'report',merchant:'<script>',category:'hidden'},
    {accounts:[],categories:[{key:'hidden',name:'<img>',parent:null}],tags:[{tag_id:'tag',name:'<svg>'}],currencies:['TWD']});
  expect(html).toContain('&lt;script&gt;');expect(html).toContain('&lt;img&gt;');expect(html).toContain('value="hidden" selected');expect(html).not.toContain('<svg>');
  const t={id:1,type:'loan_interest_payment',date:'2026-11-01',merchant:'<img>',note:'<script>',account:{name:'現金'},category:null,tags:[],amount:{currency:'TWD',amount:'10'}} as unknown as Transaction;
  const rows=reportRows([t]);expect(rows).toContain('借款利息');expect(rows).toContain('未分類／待對應');expect(rows).not.toContain('data-confirmed-id');expect(rows).not.toContain('<script>');
});
it('labels entire-query totals separately from loaded page counts and transfer principal',()=>{
  const html=searchSummary({count:32,income:'10',expense:'2.5',net:'7.5',currency:'TWD',decimals:2},25,true);
  expect(html).toContain('全部符合條件共 32 筆 · 已載入 25 筆');expect(html).toContain('轉帳、繳卡費本金不列入');
  expect(searchSummary({count:2,income:'0',expense:'2',net:'-2',currency:'TWD',decimals:2},2,false)).toContain('已能列出的紀錄');
});

import {cashGroups} from '../src/ui/private-ledger';
const row=(id:number,date:string,amount:string):Transaction=>({id,version:1,type:'expense',direction:'out',date,occurred_at:date+'T12:00:00+08:00',amount:{currency:'TWD',amount},account:{account_key:'cash',name:'合成現金',group:'cash'},category:null,merchant:'合成 '+id,note:null,tags:[],source:'web',transfer:null,project:null,recurring_rule_id:null,balance_after:null,created_at:date+'T12:00:00+08:00',updated_at:date+'T12:00:00+08:00'} as Transaction);
const renderedIds=(html:string)=>[...html.matchAll(/data-confirmed-id="(\d+)"/g)].map(m=>Number(m[1]));
it('preserves query order across dates and repeated date runs, including appended pages',()=>{
  const rows=[row(1,'2026-11-01','40'),row(2,'2026-11-03','30'),row(3,'2026-11-01','20'),row(4,'2026-11-02','10')];
  expect(renderedIds(cashGroups(rows,'紀錄',true))).toEqual([1,2,3,4]);
  const oldest=[rows[0],rows[2],rows[3],rows[1]];
  expect(renderedIds(cashGroups(oldest,'紀錄',true))).toEqual([1,3,4,2]);
  const newest=[rows[1],rows[3],rows[2],rows[0]];
  expect(renderedIds(cashGroups(newest,'紀錄',true))).toEqual([2,4,3,1]);
  expect(renderedIds(cashGroups([...rows].reverse(),'紀錄',true))).toEqual([4,3,2,1]);
  expect(renderedIds(cashGroups(rows))).toEqual([2,4,1,3]);
  expect(rows.map(t=>t.id)).toEqual([1,2,3,4]);
});
it('keeps the sign of a negative query net with the response currency precision',()=>{
  const summary={count:3,income:'0',expense:'25.5',net:'-25.5',currency:'TWD',decimals:2};
  expect(searchSummary(summary,3,true)).toContain('收支結餘 −25.50');
  expect(searchSummary({...summary,income:'50',net:'24.5'},3,true)).toContain('收支結餘 24.50');
  expect(searchSummary({...summary,income:'25.5',net:'0'},3,true)).toContain('收支結餘 0');
  expect(searchSummary({...summary,currency:'BTC',expense:'0.00000003',net:'-0.00000003',decimals:8},3,true)).toContain('收支結餘 −0.00000003');
  expect(searchSummary({...summary,expense:'-30',net:'30'},1,true)).toContain('支出 −30');
});
