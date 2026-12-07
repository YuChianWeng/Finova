import {esc,ic} from '../lib/dom';
import {fmt} from '../lib/money';
import {href} from '../router';

export type BalancePreview={proof:string;before:string|null;after:string|null;actual:string;diff:string|null;event_count:number;as_of:string;notice:string};
export type ManagedAccount={id:string;name:string;group:string;archived:boolean;revision:string;opening_date:string|null;opening_amount:string|null;amount:string|null;reason:string;
  statement_day:number|null;due_day:number|null;credit_limit:string|null;series:{date:string;amount:string|null}[];
  snapshot:{snapshot_date:string;snapshot_time:string;amount:string|null;currency:string}|null;
  reconciliations:{reconciliation_id:string;as_of:string;actual:string;computed:string;diff:string;resolution:string;note:string;adjustment_transaction_id:number|null}[]};
export type AccountsData={accounts:ManagedAccount[];as_of:string;notice:string;
  foreign_accounts?:{id:string;name:string;currency:string;decimals:number;balance:string|null}[]};
export type AccountDraft=Record<string,string>;
const groups:Record<string,string>={cash:'現金',bank:'銀行',stored_value:'儲值',credit_card:'信用卡'};
const amount=(v:string|null)=>v===null?'尚未確認':fmt(v,'TWD');
const link=(path:string,label:string)=>`<a class="btn" href="${href(path)}">${esc(label)}</a>`;
const banner=(message:string)=>message?`<p class="ios-banner" role="status">${esc(message)}</p>`:'';
const field=(label:string,key:string,value:string,type='text',extra='')=>`<label for="account-${key}">${label}</label><input class="in" id="account-${key}" name="${key}" type="${type}" value="${esc(value)}" ${extra}>`;
const select=(label:string,key:string,options:string)=>`<label for="account-${key}">${label}</label><select class="in" id="account-${key}" name="${key}">${options}</select>`;
const opt=(value:string,label:string,chosen:string)=>`<option value="${esc(value)}" ${value===chosen?'selected':''}>${esc(label)}</option>`;
const recovery=(uncertain:boolean,busy:boolean)=>uncertain?`<p role="alert">尚未確認儲存結果，請重試原請求。請求內容與識別碼已保留。</p><button class="btn p" data-a="account-retry" ${busy?'disabled':''}>重試原請求</button>`:'';

export function accountList(data:AccountsData|null,selected:string|null,hideArchived:boolean){
  const all=data?.accounts??[];
  const rows=hideArchived?all.filter(row=>!row.archived):all;
  return {rows,selected:rows.find(row=>row.id===selected)??rows[0],archivedCount:all.filter(row=>row.archived).length};
}

function archiveToggle(archivedCount:number,hideArchived:boolean,controls:string){
  return archivedCount?`<button type="button" class="btn" data-a="account-toggle-archived" aria-controls="${controls}">${hideArchived?'顯示':'隱藏'}封存帳戶（${archivedCount}）</button>`:'';
}

function emptyAccounts(hideArchived:boolean,archivedCount:number){
  return hideArchived&&archivedCount?'<p>目前沒有未封存的帳戶。</p>':'<p>目前沒有可管理的生活台幣帳戶。</p>';
}

export function accountsPage(data:AccountsData|null,selected:string|null,message:string,online:boolean,hideArchived=false){
  if(!data)return `<section class="card"><h2 class="h2">帳戶總覽</h2>${banner(message||'正在讀取帳戶…')}<button class="btn" data-a="account-refresh" ${online?'':'disabled'}>重新讀取帳戶</button></section>`;
  const {rows,selected:a,archivedCount}=accountList(data,selected,hideArchived);
  const foreign=data.foreign_accounts??[];
  const original=foreign.length?`<section class="card" aria-label="外幣帳戶餘額"><h2 class="h2">外幣帳戶餘額</h2><ul class="portal-simple-list">${foreign.map(row=>
    `<li><div><b>${esc(row.name)}</b><small>${esc(row.currency)} · ${row.balance===null?'餘額待核對':esc(row.balance)}</small></div>
    <button class="btn sm" data-a="ios-history-open" data-key="${esc(row.id)}" data-currency="${esc(row.currency)}" ${online?'':'disabled'}>查詢收支</button></li>`).join('')}</ul></section>`:'';
  return `<section class="acc-hero"><span class="eyebrow">收支帳本</span><h2>帳戶與餘額</h2><p class="mu">${esc(data.notice)}</p><div class="portal-actions">${link('/settings/accounts','管理帳戶')}${link('/settings/accounts/tools','批次期初與帳戶工具')}${link('/settings/accounts/cleanup','刪除／合併與復原')}${link('/settings/accounts/opening','設定期初')}${link('/reconcile','對帳')}<button class="btn" data-a="account-refresh" ${online?'':'disabled'}>更新餘額</button></div><p class="xs mu">計算截至 ${esc(data.as_of.replace('T',' ').slice(0,19))}（台北）</p></section>${banner(message)}${original}
    <div class="accw ios-accounts-layout"><section class="card" aria-label="帳戶列表">${archiveToggle(archivedCount,hideArchived,'account-overview-list')}<div id="account-overview-list">${rows.map(x=>`<button class="acc-row" data-a="account-select" data-key="${esc(x.id)}" aria-pressed="${x.id===a?.id}"><span class="cat-ic">${ic('wallet')}</span><span class="tx-m"><b>${esc(x.name)}</b><span class="tx-s">${groups[x.group]}${x.archived?' · 已封存':''}</span></span><span class="num">${amount(x.amount)}</span></button>`).join('')||emptyAccounts(hideArchived,archivedCount)}</div></section>
    <div>${a?`<section class="card"><h2 class="h2">${esc(a.name)}</h2><p class="amt num">${amount(a.amount)}</p><p class="mu">${a.amount===null?esc(a.reason):'帳面餘額 · 依已確認期初與帳本紀錄計算'}</p><p class="sm">期初：${a.opening_date?esc(a.opening_date)+' 00:00 前 · '+amount(a.opening_amount):'未設定'}</p>
      ${a.group==='credit_card'?`<p>結帳日 ${a.statement_day??'未設定'} · 繳款日 ${a.due_day??'未設定'} · 額度 ${amount(a.credit_limit)}</p><p class="xs mu">欠款為負數；繳款增加餘額。帳單金額及刷卡記帳接續開放。</p>`:''}
      ${a.snapshot?`<p class="xs mu">舊快照參考：${esc(a.snapshot.snapshot_date)} ${esc(a.snapshot.snapshot_time)} · ${a.snapshot.currency==='TWD'?amount(a.snapshot.amount):esc(a.snapshot.currency)+'（不同幣別）'}。此值不當作目前餘額。</p>`:''}
      ${a.series.length?`<details><summary>近 30 日帳面餘額</summary><div class="portal-table-wrap"><table><thead><tr><th>日期（台北）</th><th>日末餘額</th></tr></thead><tbody>${a.series.map(x=>`<tr><td>${esc(x.date)}</td><td class="num">${amount(x.amount)}</td></tr>`).join('')}</tbody></table></div><p class="xs mu">今天截至上方計算時間；期初前維持未知。</p></details>`:''}</section>
      <section class="card"><h2 class="h2">最近對帳</h2>${a.reconciliations.map(r=>`<article class="portal-reconcile"><b>${esc(r.as_of.replace('T',' ').slice(0,19))}</b><p>實際 ${amount(r.actual)} · 當時帳面 ${amount(r.computed)} · 差額 ${amount(r.diff)}</p><p>${r.resolution==='adjusted'?'已建立餘額調整':r.resolution==='matched'?'核對一致':'差異保留待查'}${r.note?' · '+esc(r.note):''}</p></article>`).join('')||'<p class="mu">尚無對帳紀錄。</p>'}<p class="xs mu">保留當時核對結果；後續補記或修正交易後請重新對帳。調整只影響餘額，不計收入支出。</p></section>`:''}</div></div>`;
}

export function accountManagement(data:AccountsData|null,d:AccountDraft|null,message:string,busy:boolean,uncertain:boolean,online:boolean,hideArchived=false){
  const edit=!!d?.revision,disabled=busy||uncertain||!online;
  const {rows,archivedCount}=accountList(data,null,hideArchived);
  return `<section class="card"><h2 class="h2">帳戶管理</h2><p>新增台幣現金、銀行、儲值或信用卡。封存會停止供新增選用，歷史紀錄保留；恢復後可再使用。</p><div class="portal-actions">${link('/accounts','帳戶與餘額')}${link('/settings/accounts/opening','期初設定')}${link('/settings/accounts/tools','批次期初與帳戶工具')}${link('/settings/accounts/cleanup','刪除／合併與復原')}${link('/reconcile','對帳')}</div>${banner(message)}${recovery(uncertain,busy||!online)}
    ${d?`<form id="portal-account-form"><fieldset ${disabled?'disabled':''}><legend>${edit?'修改帳戶':'新增帳戶'}</legend>
    ${field('帳戶名稱','name',d.name,'text','required maxlength="40"')}
    ${edit?`<p>類型：${groups[d.group]} · TWD</p><label><input type="checkbox" name="archived" ${d.archived==='true'?'checked':''}> 封存帳戶</label>`:select('帳戶類型','group',Object.entries(groups).map(([key,label])=>opt(key,label,d.group)).join(''))}
    ${d.group==='credit_card'?field('每月結帳日（可留空）','statement_day',d.statement_day,'number','min="1" max="31"')+field('每月繳款日（可留空）','due_day',d.due_day,'number','min="1" max="31"')+field('信用額度（可留空）','credit_limit',d.credit_limit,'text','inputmode="decimal"')+'<p class="xs mu">日期超過當月天數時以月底為準；目前儲存設定供核對，帳單及刷卡記帳接續開放。</p>':''}
    <div class="portal-actions"><button class="btn p">儲存帳戶</button><button type="button" class="btn" data-a="account-cancel">取消</button></div></fieldset></form>`:`<div class="portal-actions"><button class="btn p" data-a="account-new" ${disabled?'disabled':''}>新增帳戶</button>${archiveToggle(archivedCount,hideArchived,'account-management-list')}</div><div id="account-management-list">${data?(rows.map(a=>`<button class="acc-row" data-a="account-edit" data-key="${esc(a.id)}" ${disabled?'disabled':''}><span class="tx-m"><b>${esc(a.name)}</b><span class="tx-s">${groups[a.group]}${a.archived?' · 已封存':''}</span></span>${ic('chev-r')}</button>`).join('')||emptyAccounts(hideArchived,archivedCount)):'<p>正在讀取…</p>'}</div>`}</section>`;
}

export function balanceForm(kind:'opening'|'reconcile',data:AccountsData|null,d:AccountDraft|null,p:BalancePreview|null,message:string,busy:boolean,uncertain:boolean,online:boolean){
  const opening=kind==='opening',disabled=busy||uncertain||!online;
  const a=data?.accounts.find(x=>x.id===d?.id);
  return `<section class="card"><h2 class="h2">${opening?'期初設定':'帳戶對帳'}</h2><p>${opening?'請填入所選日期 00:00 第一筆交易之前的餘額。若只知道現在餘額，請先核對當日紀錄，勿直接把現在餘額當作日初。會先預覽，再由您確認寫入。':'填入銀行、錢包或信用卡顯示的實際餘額與核對時間。信用卡欠款輸入負數；尚無期初時請先完成期初設定。'}</p><div class="portal-actions">${link('/accounts','帳戶與餘額')}${link(opening?'/reconcile':'/settings/accounts/opening',opening?'開始對帳':'設定期初')}</div>${banner(message)}${recovery(uncertain,busy||!online)}
  ${d?`<form id="portal-balance-form"><fieldset ${disabled?'disabled':''}><legend>${opening?'期初資料':'核對資料'}</legend>
    ${select('帳戶','account_key',(data?.accounts??[]).filter(x=>!x.archived).map(x=>opt(x.id,x.name,d.id)).join(''))}
    ${opening?field('期初日期（日初）','opening_date',d.opening_date,'date','required'):''}
    ${field('核對時間（台北）','as_of',d.as_of,'datetime-local','required step="1"')}
    ${field(opening?'日初餘額（TWD）':'實際餘額（TWD）','amount',d.amount,'text','required inputmode="text"')}
    ${a?.group==='credit_card'?'<p class="xs mu">信用卡尚欠 1,000 元請填 -1000；溢繳餘額填正數。</p>':''}
    ${!opening?select('差額處理','resolution',opt('matched','核對一致（差額須為零）',d.resolution)+opt('left_open','保留差異待查，不修改餘額',d.resolution)+opt('adjusted','建立餘額調整（不計收支）',d.resolution))+field('對帳備註','note',d.note,'text','maxlength="500"'):''}
    <button class="btn" ${disabled?'disabled':''}>${busy?'處理中…':'預覽影響'}</button></fieldset></form>`:data?'<p>沒有可操作的帳戶，請先新增或恢復帳戶。</p>'+link('/settings/accounts','管理帳戶'):'<p>正在讀取可用帳戶…</p>'}
    ${p?`<section class="portal-preview" aria-label="餘額影響預覽"><h3>確認預覽</h3><dl class="ios-detail-facts"><div><dt>原帳面餘額</dt><dd>${amount(p.before)}</dd></div><div><dt>${opening?'設定後帳面餘額':'處理後帳面餘額'}</dt><dd>${amount(p.after)}</dd></div>${opening?`<div><dt>期初至核對時間的已記錄變動</dt><dd>${p.event_count} 筆</dd></div>`:`<div><dt>實際與帳面差額</dt><dd>${amount(p.diff)}</dd></div>`}</dl><p class="sm mu">${esc(p.notice)}</p><p>${opening?'確認將更改計算起點，不新增收入支出。':d?.resolution==='adjusted'?'確認將新增一筆對帳調整，改變帳戶餘額。':'確認只儲存核對結果，不改變帳戶餘額。'}</p><button class="btn p" data-a="account-confirm" ${disabled?'disabled':''}>確認${opening?'設定期初':'完成對帳'}</button></section>`:''}</section>`;
}
