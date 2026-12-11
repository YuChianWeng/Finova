import {esc} from '../lib/dom';
import type {HistoryQuery,SearchFacets,SearchSummary} from '../types/portal';
import type {Transaction} from '../types/ledger';
import {plain,sign,MINUS} from '../lib/money';
import {transactionTitle} from './components';
export function formQuery(form:HTMLFormElement,previous:HistoryQuery):HistoryQuery{
  const data=new FormData(form),q:Record<string,string|number>={limit:25};
  for(const k of ['from','to','account','category','tag','type','q','min','max','sort','currency','project']){const v=String(data.get(k)??'').trim();if(v)q[k]=v;}
  if(previous.mode)q.mode=previous.mode;
  if(previous.merchant)q.merchant=previous.merchant;
  if(previous.exclude_projects)q.exclude_projects=previous.exclude_projects;
  if(!data.has('project')&&previous.project)q.project=previous.project;
  return q as HistoryQuery;
}
export function searchFields(q:HistoryQuery,facets?:SearchFacets){
  const select=(key:keyof HistoryQuery,label:string,items:[string,string][],empty='全部')=>`<div class="search-field"><label for="search-${key}">${label}</label><select id="search-${key}" class="in" name="${key}">${empty?`<option value="">${empty}</option>`:''}${items.map(([k,n])=>`<option value="${esc(k)}" ${String(q[key]??'')===k?'selected':''}>${esc(n)}</option>`).join('')}</select></div>`;
  const input=(key:keyof HistoryQuery,label:string)=>`<label>${label}<input class="in" name="${key}" value="${esc(String(q[key]??''))}" ${key==='q'?'maxlength="200"':'inputmode="decimal" pattern="[0-9]+(\\.[0-9]+)?"'}></label>`;
  const cats=facets?.categories??[];
  return `${q.mode==='report'?'<p class="sm mu">報表明細（唯讀）</p>':''}${q.merchant?`<p>消費名稱：${esc(q.merchant)}（精確比對）</p>`:''}
    ${input('q','搜尋名稱／備註')}${select('type','交易類型',[['income','收入'],['expense',q.mode==='report'?'支出（含借款利息）':'支出'],...(q.mode==='report'?[]:[['transfer','轉帳'],['credit_card_payment','繳卡費']] as [string,string][])])}
    ${select('category','分類',[...cats.map(c=>[c.key,(c.parent?'↳ ':'')+c.name] as [string,string]),['__unclassified__','未分類／待對應']])}
    ${facets?.projects?.length?select('project','專案',facets.projects.map(p=>[p.key,p.name])):''}
    ${select('tag','標籤',(facets?.tags??[]).map(t=>[t.tag_id,t.name]))}${input('min','最低金額')}${input('max','最高金額')}
    ${(facets?.currencies.length??0)>1?select('currency','幣別',(facets?.currencies??['TWD']).map(c=>[c,c]),''):''}
    ${select('sort','排序',[['newest','時間由新到舊'],['oldest','時間由舊到新'],['amount_desc','金額由大到小'],['amount_asc','金額由小到大']],'')}`;
}
export function searchSummary(s:SearchSummary,loaded:number,complete:boolean){
  const value=(amount:string)=>esc((sign(amount)<0?MINUS:'')+plain(amount,s.currency,s.decimals));
  return `<section aria-label="篩選結果合計"><p role="status">${complete?'全部符合條件':'已能列出的紀錄'}共 ${s.count} 筆 · 已載入 ${loaded} 筆</p><p>收入 ${esc(s.currency)} ${value(s.income)} · 支出 ${value(s.expense)} · 收支結餘 ${value(s.net)}</p><p class="xs mu">依整段篩選結果計算，轉帳、繳卡費本金不列入收支。</p></section>`;
}
export function reportRows(rows:Transaction[]){
  return `<ul class="portal-simple-list" aria-label="報表唯讀明細">${rows.map(t=>`<li><div><b>${esc(transactionTitle(t,'未命名紀錄'))}</b><small>${esc(t.date)} · ${esc(t.account.name)} · ${t.card_refund_of?'信用卡退款':t.type==='income'?'收入':t.type==='loan_interest_payment'?'借款利息':'支出'}</small><small>${esc(t.category?.main?.name??'未分類／待對應')}${t.category?.sub?' › '+esc(t.category.sub.name):''}</small><small>${esc(t.note??'')}${t.tags.length?' · '+t.tags.map(x=>esc(x.name)).join(' / '):''}</small></div><b class="num">${t.card_refund_of?MINUS:''}${esc(t.amount.currency)} ${esc(t.amount.amount)}</b></li>`).join('')}</ul>`;
}
