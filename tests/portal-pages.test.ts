import {expect,it} from 'vitest';
import {homePage,reportPage,reportKpis,trashPage,type PortalReport} from '../src/ui/portal-pages';
import {privateNav} from '../src/ui/private-ledger';
import {trendPoints} from '../src/ui/report-trend';
const report:PortalReport={from:'2026-11-01',to:'2026-11-30',granularity:'day',
  kpi:{income:{TWD:'100',USD:'5'},expense:{TWD:'12.3',USD:'2'},net:{TWD:'87.7',USD:'3'},savings_rate:.877},
  series:[{date:'2026-11-01',income:'100',expense:'12.3'}],categories:[{category_key:'food',name:'<img src=x>',amount:'12.3',ratio:1}],
  merchants:[{merchant:'<script>evil()</script>',amount:'12.3',count:1}],
  coverage:{scope:'recorded-non-investment-income-expenses',complete_query:true,as_of:'2026-11-30T12:00:00+08:00',notice:'既有資料',rules:'rules'}};
it('opens home, reports and settings in the original navigation while keeping unfinished features disabled',()=>{
  const nav=privateNav('home',true,true);
  expect(nav.bottom.match(/class="ios-tab-link"/g)).toHaveLength(4);
  expect(nav.rail).toContain('href="/finance/" aria-label="概覽" aria-current="page"');
  expect(nav.rail).toContain('href="/finance/transactions"');
  expect(nav.rail).toContain('href="/finance/reports"');
  expect(nav.rail).toContain('href="/finance/settings"');
  expect(nav.rail.match(/aria-disabled="true"/g)).toHaveLength(1);
});
it('renders separate currency totals and reveals report scope without inventing account balances',()=>{
  const html=reportKpis(report);
  expect(html).toContain('aria-label="TWD 收支"');expect(html).toContain('aria-label="USD 收支"');
  expect(html).toContain('收支結餘');expect(html).not.toContain('總資產');
  const home=homePage(report,'',{recent:'<h2>最近 5 筆</h2>'});
  expect(home).not.toMatch(/FINOVA · 生活帳本|把每一筆收支記清楚|帳戶餘額另待期初與對帳確認/);
  expect(home.indexOf('收支結餘')).toBeLessThan(home.indexOf('最近 5 筆'));
});
it('escapes all report labels, keeps exact text amounts and exposes chart data as a table',()=>{
  const html=reportPage(report,report.from,report.to,'',false);
  expect(html).toContain('&lt;script&gt;evil()&lt;/script&gt;');expect(html).toContain('&lt;img src=x&gt;');
  expect(html).not.toContain('<script>');expect(html).toContain('查看趨勢數字');
  expect(html).toContain('轉帳、繳卡費、本金、餘額調整及投資帳戶不列入');
  expect(html).toContain('其他幣別收支分開列示');
});
it('does not show an empty report as if a failed request returned zero',()=>{
  const html=reportPage(null,report.from,report.to,'讀取失敗',false);
  expect(html).toContain('讀取失敗');expect(html).not.toContain('收支結餘');
  expect(trashPage(null,'離線',false)).toContain('離線');
});

it('preserves full first and last month ranges and exact signed cumulative amounts',()=>{
  const crossYear={...report,from:'2026-11-26',to:'2027-01-04',granularity:'month',
    series:[{date:'2026-11-26',income:'0.10',expense:'0.30'},{date:'2026-12-01',income:'0.20',expense:'0'},
      {date:'2027-01-01',income:'0.33',expense:'0.12'}]};
  expect(trendPoints(crossYear).map(p=>[p.from,p.to,p.cumulative])).toEqual([
    ['2026-11-26','2026-11-30','-0.2'],['2026-12-01','2026-12-31','0'],['2027-01-01','2027-01-04','0.21'],
  ]);
  expect(reportPage(crossYear,crossYear.from,crossYear.to,'',false)).toContain('2027-01-01 ～ 2027-01-04');
});

import {metadataPage,type Metadata} from '../src/ui/metadata-pages';
import {editForm} from '../src/ui/portal-pages';
import {isPortalTransaction} from '../src/ui/private-ledger';
import type {Catalog,Transaction} from '../src/types/ledger';
it('keeps metadata names escaped and blocks new edits while a result is uncertain',()=>{
  const data:Metadata={categories:[{id:'main',name:'<img src=x>',kind:'expense',parent_key:null,is_hidden:true,revision:'a'.repeat(64),sort_order:0}],tags:[]};
  const html=metadataPage('categories',data,{id:'main',name:'<script>',is_hidden:'true'},'請核對',false,true,true);
  expect(html).toContain('&lt;img src=x&gt;');expect(html).not.toContain('<script>');
  expect(html).toContain('data-a="metadata-retry"');expect(html).toContain('class="portal-edit" inert');
  expect(html).toContain('保留舊紀錄');
});
it('keeps a hidden original category selectable while editing an existing transaction',()=>{
  const t={type:'expense',amount:{amount:'1',currency:'TWD'},account:{account_key:'cash'},category:{main:{category_key:'hidden',name:'舊分類'},sub:null},tags:[],occurred_at:'2026-12-01T12:00:00+08:00',note:null,merchant:null} as unknown as Transaction;
  const c={accounts:[{account_key:'cash',name:'現金',group:'cash'}],categories:[],tags:[]} as unknown as Catalog;
  const html=editForm(t,c,'',false);
  expect(html).toContain('value="hidden" selected');expect(html).toContain('舊分類（已隱藏）');
});
it('accepts paired card-payment representations but refuses unpaired legacy transfers',()=>{
  const t={id:1,type:'credit_card_payment',direction:'in',account:{group:'credit_card'},amount:{currency:'TWD'},transfer:{group_id:'web:x',leg:'in'}} as Transaction;
  expect(isPortalTransaction(t)).toBe(true);expect(isPortalTransaction({...t,transfer:null})).toBe(false);
});
