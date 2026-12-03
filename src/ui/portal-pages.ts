/** Owner portal views. All financial values come from complete server queries. */
import {esc,ic} from '../lib/dom';
import {fmt,plain,curInfo} from '../lib/money';
import {href} from '../router';
import type {Catalog,Transaction} from '../types/ledger';

export type PortalReport = {
  from:string; to:string; granularity:string; currency?:string; exclude_projects?:boolean; currency_decimals?:Record<string,number>;
  kpi:{income:Record<string,string>;expense:Record<string,string>;net:Record<string,string>;savings_rate:number|null};
  series:{date:string;income:string;expense:string}[];
  categories:{category_key:string;name:string;amount:string;ratio:number}[];
  merchants:{merchant:string;amount:string;count:number}[];
  coverage:{scope:string;complete_query:boolean;as_of:string;notice:string;rules:string};
};
export type PortalSettings={schema_version:number;timezone:string;currency:string;records:number;data_notice:string;balances_available:boolean};
export type TrashItem={id:number;merchant:string|null;amount:string;currency:string;type:string;date:string;deleted_at:string;purge_after:string};
export type Change={action:string;actor:string;at:string;changed_fields:string[]};
export const reportScope='統計帳本內整段期間的收入與支出，包含借款利息，信用卡退款沖減支出；轉帳、繳卡費、本金、餘額調整及投資帳戶不列入。';
const amount=(v:string|undefined,c='TWD',decimals?:number)=>esc(decimals===undefined?fmt(v??'0',c):`${v?.startsWith('-')?'−':''}${curInfo(c).symbol} ${plain(v??'0',c,decimals)}`);
const go=(path:string,label:string,icon:string)=>`<a class="btn" href="${href(path)}">${ic(icon,'s')} ${label}</a>`;
export function reportKpis(data:PortalReport){
  const currencies=[...new Set(['TWD',...Object.keys(data.kpi.income),...Object.keys(data.kpi.expense)])];
  return currencies.map(c=>`<section aria-label="${esc(c)} 收支"><p class="eyebrow">${esc(c)} · ${esc(data.from)} — ${esc(data.to)}</p><div class="portal-kpis">${[['收入',data.kpi.income[c],'portal-income'],['支出',data.kpi.expense[c],'portal-expense'],['收支結餘',data.kpi.net[c],'']].map(([label,value,cls])=>`<div class="card"><span class="mu">${label}</span><strong class="num ${cls}">${amount(value,c,data.currency_decimals?.[c])}</strong></div>`).join('')}</div></section>`).join('');
}
export function homePage(data:PortalReport|null,status:string){
  return `<section class="acc-hero"><span class="eyebrow">FINOVA · 生活帳本</span><h2>把每一筆收支記清楚</h2><p class="mu">本月至今日 · 台北時間。收支結餘是期間差額，帳戶餘額另待期初與對帳確認。</p><div class="portal-actions"><button class="btn p" data-a="ios-add">${ic('plus','s')} 記一筆</button>${go('/transactions','查看明細','list')}${go('/reports','查看報表','chart')}</div></section>
    ${data?reportKpis(data):`<section class="card"><p role="status">${esc(status)}</p><button class="btn" data-a="portal-retry">重新讀取</button></section>`}
    <section class="card"><h2 class="h2">目前可以做什麼</h2><p>新增原幣收支、轉帳與繳卡費，管理分類／標籤、複製記錄、修正與復原。</p><div class="portal-actions">${go('/accounts','帳戶與餘額','wallet')}${go('/settings/accounts','帳戶管理','wallet')}${go('/settings/accounts/opening','期初設定','wallet')}${go('/reconcile','對帳','scale')}${go('/settings','設定與同步','gear')}</div></section>
    <section class="card"><p class="sm mu">${esc(data?.coverage.notice??'報表依帳本既有紀錄計算，未記錄的收支不在統計內。')}</p></section>`;
}
export function reportPage(data:PortalReport|null,from:string,to:string,status:string,busy:boolean, options?:{currency:string;excludeProjects:boolean;currencies:string[]}){
  const select=options?`<label>統計幣別<select class="in" name="currency" ${busy?'disabled':''}>${options.currencies.map(code=>`<option value="${esc(code)}" ${code===options.currency?'selected':''}>${esc(code)}</option>`).join('')}</select></label><label><input type="checkbox" name="exclude_projects" ${busy?'disabled':''} ${options.excludeProjects?'checked':''}> 排除專案支出</label>`:'';
  const form=`<section class="card"><h2 class="h2">收支報表</h2><div class="portal-actions" aria-label="常用報表期間">${[['today','今天'],['week','本週'],['month','本月'],['year','今年']].map(([v,l])=>`<button class="btn sm" data-a="portal-period" data-key="${v}" ${busy?'disabled':''}>${l}</button>`).join('')}</div>
    <form id="portal-report-search" class="portal-report-form"><label>開始日期<input class="in" type="date" name="from" value="${esc(from)}" required></label><label>結束日期<input class="in" type="date" name="to" value="${esc(to)}" required></label>${select}<button class="btn p" ${busy?'disabled':''}>${busy?'查詢中…':'查詢報表'}</button></form><p class="xs mu">每次最多 366 天 · 台北時間</p>${status?`<p role="status">${esc(status)}</p>`:''}</section>`;
  if(!data)return form;
  const categories=data.categories;
  const currency=data.currency??'TWD';
  const show=(value:string)=>amount(value,currency,data.currency_decimals?.[currency]);
  const dimension=`data-currency="${esc(currency)}"`;
  const currencyLabel=currency==='TWD'?'台幣':esc(currency);
  const foreignDetails=[...new Set([...Object.keys(data.kpi.income),...Object.keys(data.kpi.expense)])].filter(c=>c!=='TWD')
    .map(c=>`<button class="btn" data-a="report-drilldown" data-currency="${esc(c)}">查 ${esc(c)} 收支明細</button>`).join('');
  const max=Math.max(1,...data.series.map(p=>Math.max(Number(p.income),Number(p.expense))));
  const bars=data.series.map((p,index)=>`<div class="portal-chart-col" title="${esc(p.date)} 收入 ${esc(p.income)}／支出 ${esc(p.expense)}"><div class="portal-bar-pair"><i class="portal-bar income" style="height:${Math.max(0,Math.min(100,Number(p.income)/max*100))}%"></i><i class="portal-bar expense" style="height:${Math.max(0,Math.min(100,Number(p.expense)/max*100))}%"></i></div><small>${index%Math.max(1,Math.ceil(data.series.length/5))===0||index===data.series.length-1?esc(p.date.slice(5)):''}</small></div>`).join('');
  return form+`<section class="card"><div class="portal-actions"><button class="btn" data-a="report-drilldown" data-type="income">查台幣收入明細</button><button class="btn" data-a="report-drilldown">查台幣收支明細</button>${foreignDetails}</div></section>`+reportKpis(data)+`<section class="card"><h2 class="h2">${currencyLabel}收支趨勢</h2><p class="xs mu">綠色：收入 · 紅色：支出 · ${data.granularity==='day'?'每日':'每月'}</p><div class="portal-chart" aria-hidden="true">${bars}</div><details><summary>查看趨勢數字</summary><div class="portal-table-wrap"><table class="portal-table"><thead><tr><th>日期</th><th>收入 ${esc(currency)}</th><th>支出 ${esc(currency)}</th></tr></thead><tbody>${data.series.map(p=>`<tr><td>${esc(p.date)}</td><td>${show(p.income)}</td><td>${show(p.expense)}</td></tr>`).join('')}</tbody></table></div></details></section>
    <section class="card"><h2 class="h2">${currencyLabel}支出分類</h2>${categories.length?categories.map(c=>`<div class="portal-category"><div><button class="btn sm" data-a="report-drilldown" data-type="expense" ${dimension} data-category="${esc(c.category_key)}">${esc(c.name)} · 查明細</button><b class="num">${show(c.amount)}</b></div><progress value="${Math.max(0,Math.min(1,c.ratio))}" max="1" aria-label="${esc(c.name)} 支出比例"></progress></div>`).join(''):'<p class="mu">這段期間沒有該幣別支出。</p>'}</section>
    <section class="card"><h2 class="h2">${currencyLabel}消費名稱前十名</h2>${data.merchants.length?`<ul class="portal-simple-list">${data.merchants.map(m=>`<li><span><button class="btn sm" data-a="report-drilldown" data-type="expense" ${dimension} data-merchant="${esc(m.merchant)}">${esc(m.merchant)} · 查明細</button> <small class="mu">${m.count} 筆</small></span><b class="num">${show(m.amount)}</b></li>`).join('')}</ul>`:'<p class="mu">沒有可統計的名稱。</p>'}</section>
    <section class="card"><p class="sm">${esc(reportScope)}</p><p class="sm mu">其他幣別收支分開列示，趨勢、分類與名稱排行依所選幣別。</p><p class="sm mu">${esc(data.coverage.notice)}</p><p class="xs mu">資料時間：${esc(data.coverage.as_of)}</p></section>`;
}
export function settingsPage(data:PortalSettings|null,catalog:Catalog|null,theme:string,status:string){
  const cats=catalog?.categories.flatMap(c=>[c.name,...c.children.map(k=>'↳ '+k.name)])??[];
  return `<section class="card"><h2 class="h2">顯示與裝置</h2><div class="portal-actions"><button class="btn" data-a="portal-theme" data-key="light" aria-pressed="${theme==='light'}">淺色</button><button class="btn" data-a="portal-theme" data-key="dark" aria-pressed="${theme==='dark'}">深色</button><button class="btn" data-a="portal-theme" data-key="system" aria-pressed="${theme==='system'}">跟隨系統</button></div><p class="sm mu">主題設定儲存在這部裝置。</p><button class="btn" data-a="portal-check-update">檢查 App 更新</button><p role="status">${esc(status)}</p></section>
    <section class="card"><h2 class="h2">帳本與資料</h2><p>時區：Asia/Taipei · 依帳戶原幣記帳</p><p>${data?`目前帳本 ${data.records} 筆紀錄`:'正在讀取帳本狀態…'}</p><div class="portal-actions">${go('/settings/trash','最近刪除 · 30 天內復原','trash')}${go('/accounts','帳戶與餘額','wallet')}${go('/settings/accounts','帳戶管理','wallet')}${go('/settings/accounts/opening','期初設定','wallet')}${go('/reconcile','對帳','scale')}${go('/settings/categories','分類管理','grid')}${go('/settings/tags','標籤管理','tag')}${go('/settings/templates','常用記帳範本','star')}</div><p class="sm mu">${esc(data?.data_notice??'依帳本既有紀錄顯示。')}</p><p class="sm mu">期初確認後可查看帳面餘額；對帳差異可保留待查或明確建立調整。分類與標籤可由上方管理。</p></section>
    <section class="card"><h2 class="h2">目前記帳分類</h2><div class="portal-catalog">${cats.map(n=>`<span>${esc(n)}</span>`).join('')}</div></section><p class="xs mu">Finova · 2026.12.03-S</p>`;
}
export function trashPage(items:TrashItem[]|null,status:string,busy:boolean){
  return `<section class="card"><h2 class="h2">最近刪除</h2><p class="sm mu">可復原支援的收支及轉帳，刪除後 30 天內有效。轉帳包含兩個帳戶及原手續費，整組復原。復原沿用原紀錄，不會重複新增。</p><p role="status">${esc(status)}</p>${items?items.length?`<ul class="portal-simple-list">${items.map(t=>`<li><div><b>${esc(t.merchant||'未命名紀錄')}</b><small>${esc(t.date)} · ${t.type==='credit_card_payment'?'繳卡費':t.type==='transfer'?'轉帳':t.type==='income'?'收入':t.type==='adjustment'?'信用卡退款':'支出'} · ${amount(t.amount,t.currency)}</small><small>可復原至 ${esc(t.purge_after.slice(0,10))}</small></div><button class="btn sm" data-a="portal-restore" data-id="${t.id}" ${busy?'disabled':''}>復原</button></li>`).join('')}</ul>`:'<p>目前沒有可復原的紀錄。</p>':'<p>正在讀取最近刪除…</p>'}<button class="btn" data-a="portal-retry" ${busy?'disabled':''}>重新讀取</button></section>`;
}
export function editForm(t:Transaction,c:Catalog,error:string,busy:boolean,draft:Record<string,string>={},offline=false){
  const value=(key:string,fallback:string)=>draft[key]??fallback;
  if(t.transfer)return transferEditForm(t,c,error,busy,draft,offline);
  const cats=c.categories.filter(x=>x.kind===t.type).flatMap(x=>[{key:x.category_key,name:x.name},...x.children.map(k=>({key:k.category_key,name:x.name+' › '+k.name}))]);
  const key=value("category_key",t.category?.sub?.category_key??t.category?.main.category_key??"");
  if(!cats.some(x=>x.key===key)&&t.category)cats.push({key,name:[t.category.main.name,t.category.sub?.name].filter(Boolean).join(' › ')+'（已隱藏）'});
  const project=value('project_id',t.project?.project_id??'');
  const projects=[...(c.projects_active??[])];
  if(t.project&&!projects.some(p=>p.project_id===t.project?.project_id))
    projects.push({project_id:t.project.project_id,name:t.project.name,start_date:'',end_date:''});
  const chosenTags:string[]=draft.tags_json?JSON.parse(draft.tags_json):t.tags.map(x=>x.tag_id);
  const allTags=[...c.tags,...t.tags.filter(t=>!c.tags.some(x=>x.tag_id===t.tag_id))];
  return `<section class="card"><h2 class="h2">修改${t.type==='credit_card_payment'?'繳卡費':t.type==='transfer'?'轉帳':t.type==='income'?'收入':'支出'}</h2><p class="sm mu">儲存時會核對紀錄版本。其他入口已修改時，請先重新讀取。</p><form id="portal-edit" class="portal-edit" ${busy||offline?'inert':''}>
    <label>金額<input class="in" name="amount" inputmode="decimal" value="${esc(value("amount",t.amount.amount))}" required></label>
    <label>帳戶<select class="in" name="account_key">${c.accounts.filter(a=>a.currency===t.amount.currency&&(a.group==='credit_card')===(t.account.group==='credit_card')).map(a=>`<option value="${esc(a.account_key)}" ${a.account_key===value('account_key',t.account.account_key)?'selected':''}>${esc(a.name)}</option>`).join('')}</select></label>
    <label>分類<select class="in" name="category_key">${cats.map(a=>`<option value="${esc(a.key)}" ${a.key===key?'selected':''}>${esc(a.name)}</option>`).join('')}</select></label>
${t.type==='expense'&&projects.length?`<label for="edit-project">專案</label><select class="in" id="edit-project" name="project_id"><option value="">無專案</option>${projects.map(p=>`<option value="${esc(p.project_id)}" ${p.project_id===project?'selected':''}>${esc(p.name)}</option>`).join('')}</select>`:''}
    <label>日期時間<input class="in" type="datetime-local" name="occurred_at" value="${esc(value('occurred_at',t.occurred_at.slice(0,19)))}" step="1" required></label>
    <label>名稱<input class="in" name="merchant" maxlength="120" value="${esc(value('merchant',t.merchant??''))}"></label><label>備註<textarea class="in" name="note" maxlength="2000">${esc(value('note',t.note??''))}</textarea></label>
    <fieldset><legend>標籤（最多 10 個）</legend>${allTags.map(x=>`<label class="portal-tag-option"><input type="checkbox" name="tag_ids" value="${esc(x.tag_id)}" ${chosenTags.includes(x.tag_id)?'checked':''}> #${esc(x.name)}</label>`).join('')||'<p class="mu">可到設定新增標籤。</p>'}</fieldset>
    <div class="portal-actions"><button class="btn p" ${busy?'disabled':''}>${busy?'儲存中…':'儲存修改'}</button><button class="btn" type="button" data-a="portal-edit-cancel" ${busy?'disabled':''}>取消</button></div></form><p role="alert">${esc(error|| (offline?'目前離線，請連線後再儲存修改。':''))}</p>${error?'<button class="btn" data-a="ios-detail-retry">重新讀取這筆紀錄</button>':''}</section>`;
}
export function changeList(changes:Change[]|null,failed=false){
  const labels:Record<string,string>={create:'新增',update:'修改',delete:'刪除',restore:'復原',migrate:'資料升級'};
  return `<details class="card"><summary>修改紀錄</summary>${failed?'<p class="mu">暫時無法讀取修改紀錄，請重新讀取這筆紀錄。</p>':changes?changes.length?`<ul class="portal-simple-list">${changes.map(h=>`<li><div><b>${labels[h.action]??'更新'}</b><small>${esc(h.at)} · ${esc(h.actor)}</small></div></li>`).join('')}</ul>`:'<p class="mu">此紀錄沒有新版修改紀錄；舊紀錄的原始稽核資料仍保留。</p>':'<p class="mu">開啟明細後讀取。</p>'}</details>`;
}

function transferEditForm(t:Transaction,c:Catalog,error:string,busy:boolean,draft:Record<string,string>,offline:boolean){
  const tr=t.transfer!,out=tr.leg==='out',value=(key:string,fallback:string)=>draft[key]??fallback;
  const from=out?t.account.account_key:tr.counterpart.account_key,to=out?tr.counterpart.account_key:t.account.account_key;
  const options=(selected:string,source=false)=>c.accounts.filter(a=>!source||a.group!=='credit_card').map(a=>`<option value="${esc(a.account_key)}" ${a.account_key===selected?'selected':''}>${esc(a.name)}</option>`).join('');
  const cats=c.categories.filter(x=>x.kind==='expense').flatMap(x=>[{key:x.category_key,name:x.name},...x.children.map(k=>({key:k.category_key,name:x.name+' › '+k.name}))]);
  const feeKey=value('fee_category_key',tr.fee_category_key??'');
  if(feeKey&&!cats.some(x=>x.key===feeKey))cats.push({key:feeKey,name:'原手續費分類（已隱藏）'});
  return `<section class="card"><h2 class="h2">修改${t.type==='credit_card_payment'?'繳卡費':'轉帳'}</h2><p class="sm mu">兩個帳戶與原手續費會一起更新。轉帳與繳卡費類型保留；若需改類型，請刪除後重新記錄。</p><form id="portal-edit" class="portal-edit" ${busy||offline?'inert':''}>
    <label>轉出金額<input class="in" name="amount_out" inputmode="decimal" value="${esc(value('amount_out',out?t.amount.amount:tr.counterpart.amount.amount))}" required></label>
    ${t.transfer_accounts_archived!==undefined?`<p>轉出帳戶 ${esc(out?t.account.name:tr.counterpart.account_name)} · ${esc(out?t.amount.currency:tr.counterpart.amount.currency)}</p>
    <p>轉入帳戶 ${esc(out?tr.counterpart.account_name:t.account.name)} · ${esc(out?tr.counterpart.amount.currency:t.amount.currency)}</p>
    <label>轉入金額<input class="in" name="amount_in" inputmode="decimal" value="${esc(value('amount_in',out?tr.counterpart.amount.amount:t.amount.amount))}" required></label>`:
    `<label>轉出帳戶<select class="in" name="from_account_key">${options(value('from_account_key',from),true)}</select></label>
    <label>轉入帳戶<select class="in" name="to_account_key">${options(value('to_account_key',to))}</select></label>`}
    <label>日期時間<input class="in" type="datetime-local" name="occurred_at" value="${esc(value('occurred_at',t.occurred_at.slice(0,19)))}" step="1" required></label>
    ${tr.fee?`<label>原手續費金額<input class="in" name="fee_amount" inputmode="decimal" value="${esc(value('fee_amount',tr.fee.amount))}" required></label><label>手續費分類<select class="in" name="fee_category_key">${cats.map(x=>`<option value="${esc(x.key)}" ${x.key===feeKey?'selected':''}>${esc(x.name)}</option>`).join('')}</select></label>`:''}
    <label>備註<textarea class="in" name="note" maxlength="500">${esc(value('note',t.note??''))}</textarea></label><div class="portal-actions"><button class="btn p" ${busy?'disabled':''}>儲存修改</button><button class="btn" type="button" data-a="portal-edit-cancel" ${busy?'disabled':''}>取消</button></div></form><p role="alert">${esc(error||(offline?'目前離線，連線後才能修改。':''))}</p>${error?'<button class="btn" data-a="ios-detail-retry">重新讀取這筆紀錄</button>':''}</section>`;
}
