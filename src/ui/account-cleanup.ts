import {esc} from '../lib/dom';
import {MINUS,plain,sign} from '../lib/money';
import {href} from '../router';
import {api} from '../api/ledger';
import {LedgerError,newIdempotencyKey} from '../api/client';
import type {AccountsData} from './account-pages';

type CleanupAction='empty'|'delete-linked'|'merge'|'merge-linked'|'merge-aligned'|'merge-single'|'merge-references'|'merge-complex';
export type CleanupKind=CleanupAction|'restore';
export type CleanupInputs={kind:CleanupKind;id:string;target:string|null;operation_id:string;missing_amount?:string};
type CleanupRow={id:number;date:string;type:string;merchant:string;amount:string;currency?:string;moves?:boolean;leg?:'in'|'out'|null;fee?:boolean;account_name?:string};
export type CleanupPreview={proof:string;kind:CleanupKind;id:string;operation_id:string;source_name:string;target_name:string|null;can_confirm:boolean;blockers:string[];transactions:number;rows:CleanupRow[];purge_after:string|null;notice:string;opening?:{date:string;source:string;target:string;combined:string;source_date?:string;target_date?:string;source_movement?:string;target_movement?:string;provided_for?:'source'|'target'}|null;aliases?:string[];moved_transactions?:number;deleted_totals?:{income:string;expense:string};references?:{type:string;name:string}[]};
export type CleanupOperation={id:string;kind:CleanupAction;source:string;target:string|null;source_name:string;target_name:string|null;created_at:string;purge_after:string;transactions:number;can_preview_restore:boolean;expired?:boolean};
export type CleanupOperations={rows:CleanupOperation[];retention_days:number;notice:string;expired_count?:number;pending_count?:number};
type Service=Pick<typeof api,'portalAccountOperations'|'portalCleanupPreview'|'portalCleanupConfirm'>;
const titles:Record<CleanupKind,string>={empty:'刪除空帳戶','delete-linked':'刪除帳戶與交易',merge:'合併一般收支帳戶','merge-linked':'進階合併（期初／轉帳／卡費）','merge-aligned':'合併不同日期期初','merge-single':'補齊單邊期初後合併','merge-references':'合併並轉移範本與週期規則','merge-complex':'合併期初、外幣轉帳與存錢目標',restore:'復原帳戶整理'};
const actions:CleanupAction[]=['empty','delete-linked','merge','merge-linked','merge-aligned','merge-single','merge-references','merge-complex'];
const isMerge=(kind:CleanupAction)=>kind==='merge'||kind==='merge-linked'||kind==='merge-aligned'||kind==='merge-single'||kind==='merge-references'||kind==='merge-complex';
const options=(data:AccountsData,chosen:string,active=false)=>data.accounts.filter(a=>!active||!a.archived).map(a=>`<option value="${esc(a.id)}" ${a.id===chosen?'selected':''}>${esc(a.name)}${a.archived?'（已封存）':''}</option>`).join('');

function transactionType(row:CleanupRow){
  if(row.fee)return '轉帳／卡費手續費';
  if(row.type==='credit_card_payment')return row.leg==='out'?'繳卡費 · 付款':'繳卡費 · 入卡';
  if(row.type==='transfer')return row.leg==='out'?'轉帳 · 轉出':'轉帳 · 轉入';
  return row.type==='income'?'收入':'支出';
}

function linkedPreview(plan:CleanupPreview){
  const {opening,aliases,moved_transactions:moved}=plan;
  if(moved===undefined)return '';
  const restore=plan.kind==='restore';
  const summary=restore?`將 ${moved} 筆搬回來源，整組共 ${plan.transactions} 筆更新版本。`:`將 ${moved} 筆搬至目標，整組共 ${plan.transactions} 筆更新版本。`;
  const openingLabel=(amount:string)=>`${sign(amount)<0?MINUS:''}NT$ ${plain(amount,'TWD',2)}`;
  const sourceLabel=opening?.provided_for==='source'?'來源補入期初':'來源原期初';
  const targetLabel=opening?.provided_for==='target'?'目標補入期初':'目標原期初';
  const breakdown=opening?`<p>${esc(opening.date)} 日初期初（TWD）</p><ul><li>${sourceLabel} ${openingLabel(opening.source)}</li><li>${targetLabel} ${openingLabel(opening.target)}</li><li>合併期初 ${openingLabel(opening.combined)}</li></ul>${restore?'<p>確認後會恢復目標原期初。</p>':''}`:'';
  const alignment=opening?.source_date&&opening.target_date
    ? `<p>合併期初採較晚的 ${esc(opening.date)} 台北日初。合併後，這一天之前的歷史餘額顯示未知。</p>
    <ul><li>來源原期初日 ${esc(opening.source_date)}，期間淨變動 ${openingLabel(opening.source_movement??'0')}</li>
    <li>目標原期初日 ${esc(opening.target_date)}，期間淨變動 ${openingLabel(opening.target_movement??'0')}</li></ul>`:'';
  const supplied=opening?.provided_for
    ? `<p>${opening.provided_for==='source'?'來源':'目標'}原期初未知。此次確認以 ${esc(opening.date)} 台北日初的手動輸入金額合併。新期初前的餘額顯示未知。${restore?' 復原後，原本未設定的一側回到未知。':''}</p>`:'';
  const sourceAliases=aliases?.length?`<details><summary>來源別名保留在原帳戶（${aliases.length} 個）</summary><p>合併期間，這些別名不會改指向目標。</p><ul>${aliases.map(alias=>`<li>${esc(alias)}</li>`).join('')}</ul></details>`:'';
  const refs=plan.references?`<p>${restore?'復原':'轉移'} ${plan.references.length} 項關聯</p><ul>${plan.references.map(ref=>`<li>${ref.type==='rule'?'週期規則':ref.type==='goal'?'連結存錢目標':'範本'} · ${esc(ref.name)}</li>`).join('')}</ul>`:'';
  return `<p>${summary}</p>${breakdown}${alignment}${supplied}${sourceAliases}${refs}`;
}

function transactionPreview(plan:CleanupPreview){
  if(!plan.rows.length)return '';
  const linked=plan.moved_transactions!==undefined;
  const deleting=plan.deleted_totals!==undefined;
  const accountHeading=linked?'<th>帳戶歸屬</th>':deleting?'<th>受影響帳戶</th>':'';
  return `<details ${deleting?'open':''}><summary>查看預覽紀錄（${plan.rows.length} 筆）</summary><div class="portal-table-wrap"><table><thead><tr><th>日期</th><th>名稱</th><th>類型</th><th>金額</th>${accountHeading}</tr></thead><tbody>${plan.rows.map(r=>`<tr><td>${esc(r.date)}</td><td>${esc(r.merchant||'未命名')}</td><td>${transactionType(r)}</td><td>${r.currency&&r.currency!=='TWD'?esc(r.currency)+' '+esc(r.amount):'NT$ '+plain(r.amount,'TWD',2)}</td>${linked?`<td>${r.moves?'搬移':'維持原帳戶'}</td>`:deleting?`<td>${esc(r.account_name??'')}</td>`:''}</tr>`).join('')}</tbody></table></div></details>`;
}

function deletePreview(plan:CleanupPreview){
  const {deleted_totals:totals}=plan;
  if(!totals||!plan.rows.length)return '';
  const verb=plan.kind==='restore'?'復原':'移除';
  return `<p>將${verb}帳戶與 ${plan.transactions} 筆紀錄。</p>
    <p>所列紀錄跨日期合計收入 NT$ ${plain(totals.income,'TWD',2)}、支出 NT$ ${plain(totals.expense,'TWD',2)}（含手續費）。</p>`;
}

function operationList(data:CleanupOperations, off:string){
  const pending=data.rows.filter(row=>!row.expired);
  const expired=data.rows.filter(row=>row.expired);
  const description=(row:CleanupOperation)=>isMerge(row.kind)
    ? (row.kind==='merge-aligned'?'對齊期初並合併至 ':row.kind==='merge-linked'?'進階合併至 ':'合併至 ')+esc(row.target_name??'') : titles[row.kind];
  const active=pending.map(row=>`<article class="portal-reconcile"><b>${esc(row.source_name)}</b><p>${description(row)} · ${row.transactions} 筆紀錄</p><p class="xs mu">整理時間 ${esc(row.created_at)} · 可復原至 ${esc(row.purge_after)}</p><button class="btn" data-a="account-cleanup-restore" data-key="${esc(row.id)}" ${off||!row.can_preview_restore?'disabled':''}>預覽復原</button>${row.can_preview_restore?'':'<p class="xs mu">整理狀態已變更，不能直接復原。</p>'}</article>`).join('');
  const history=expired.length?`<details><summary>到期紀錄（${data.expired_count??expired.length} 筆）</summary><p class="mu">顯示最近 ${expired.length} 筆。已超過復原期限，保留稽核與識別碼。</p><ul>${expired.map(row=>`<li>${esc(row.source_name)} · ${description(row)} · ${esc(row.purge_after)}</li>`).join('')}</ul></details>`:'';
  return (active||'<p class="mu">目前沒有待復原的帳戶整理。</p>')+history;
}

export class AccountCleanup {
  kind:CleanupAction='empty';source='';target='';missingAmount='';confirmName='';message='';
  operations:CleanupOperations|null=null;plan:CleanupPreview|null=null;pending:Record<string,unknown>|null=null;
  readBusy=false;writeBusy=false;uncertain=false;
  private inputs:CleanupInputs|null=null;private owner=0;private turn=0;
  constructor(private hooks:{canSend:()=>boolean;paint:()=>void;updated:()=>Promise<void>;blockedReason?:()=>string},private service:Service=api){}
  init(data:AccountsData){if(!data.accounts.some(a=>a.id===this.source))this.source=data.accounts[0]?.id??'';if(!data.accounts.some(a=>a.id===this.target&&!a.archived))this.target=data.accounts.find(a=>a.id!==this.source&&!a.archived)?.id??'';}
  leave(){this.missingAmount='';this.turn++;this.readBusy=false;this.plan=null;this.inputs=null;this.confirmName='';this.operations=null;}
  offline(){this.leave();this.message='目前離線，連線後才能預覽、確認或復原帳戶整理。';}
  reset(){this.owner++;this.leave();this.kind='empty';this.source='';this.target='';this.missingAmount='';this.message='';this.pending=null;this.writeBusy=false;this.uncertain=false;}
  input(target:HTMLInputElement|HTMLSelectElement){
    if(this.readBusy||this.writeBusy||this.uncertain||!target.name)return;
    if(target.form?.id==='account-cleanup-form'){
      if(target.name==='kind')this.kind=target.value as CleanupAction;else if(target.name==='source')this.source=target.value;else if(target.name==='target')this.target=target.value;
      if(target.name==='missing_amount')this.missingAmount=target.value;
      else if(['merge-single','merge-complex'].includes(this.kind))this.missingAmount='';
      this.plan=null;this.inputs=null;this.confirmName='';document.querySelector('#account-cleanup-plan')?.remove();
      if(target.name==='kind'||['merge-single','merge-complex'].includes(this.kind)&&target.name!=='missing_amount')this.hooks.paint();
    }else if(target.form?.id==='account-cleanup-confirm-form'){
      this.confirmName=target.value;
      const button=document.querySelector<HTMLButtonElement>('#account-cleanup-confirm-form button');
      if(button)button.disabled=!this.plan?.can_confirm||this.confirmName!==this.plan.source_name||!this.hooks.canSend();
    }
  }
  async load(){
    if(!this.hooks.canSend())return;
    const owner=this.owner,turn=++this.turn;this.readBusy=true;this.hooks.paint();
    try{const data=await this.service.portalAccountOperations();if(owner===this.owner&&turn===this.turn&&this.hooks.canSend())this.operations=data;}
    catch(error){if(owner===this.owner&&turn===this.turn)this.message=error instanceof LedgerError?error.message:'暫時無法讀取最近整理，請重新讀取。';}
    finally{if(owner===this.owner&&turn===this.turn){this.readBusy=false;this.hooks.paint();}}
  }
  async preview(operationId?:string){
    if(this.hooks.blockedReason?.())return;
    if(!this.hooks.canSend()||this.readBusy||this.writeBusy||this.uncertain)return;
    let body:CleanupInputs;
    if(operationId){const op=this.operations?.rows.find(row=>row.id===operationId&&row.can_preview_restore);if(!op)return;body={kind:'restore',id:op.source,target:op.target,operation_id:op.id};}
    else body={kind:this.kind,id:this.source,target:isMerge(this.kind)?this.target:null,operation_id:'webop:'+crypto.randomUUID(),...(['merge-single','merge-complex'].includes(this.kind)?{missing_amount:this.missingAmount.trim()}:{})};
    const owner=this.owner,turn=++this.turn;this.readBusy=true;this.plan=null;this.inputs=null;this.confirmName='';this.message='';this.hooks.paint();
    try{
      const plan=await this.service.portalCleanupPreview(body);
      if(owner!==this.owner||turn!==this.turn||!this.hooks.canSend())return;
      if(plan.id!==body.id||plan.kind!==body.kind||plan.operation_id!==body.operation_id)throw new Error('Unexpected preview');
      this.plan=plan;this.inputs=body;
    }catch(error){if(owner===this.owner&&turn===this.turn)this.message=error instanceof LedgerError?error.message:'無法取得整理預覽，本次未確認操作。';}
    finally{if(owner===this.owner&&turn===this.turn){this.readBusy=false;this.hooks.paint();}}
  }
  async confirm(){
    if(this.hooks.blockedReason?.())return;
    if(!this.hooks.canSend()||this.readBusy||this.writeBusy||this.uncertain||!this.plan?.can_confirm||!this.inputs||this.confirmName!==this.plan.source_name)return;
    this.pending={...this.inputs,expected_preview:this.plan.proof,confirm_name:this.confirmName,idempotency_key:newIdempotencyKey()};return this.send();
  }
  async send(){
    if(!this.hooks.canSend()||this.readBusy||this.writeBusy||!this.pending)return;
    const request=this.pending,owner=this.owner;this.writeBusy=true;this.message='';this.hooks.paint();let acknowledged=false;
    try{
      const result=await this.service.portalCleanupConfirm(request);
      if(owner!==this.owner)return;
      if(result.id!==request.id||!['updated','restored','duplicate'].includes(result.status))throw new Error('Unconfirmed cleanup');
      acknowledged=true;this.pending=null;this.uncertain=false;this.plan=null;this.inputs=null;this.confirmName='';this.operations=null;
      this.message=result.status==='duplicate'?'已確認原請求結果，請以最新帳戶與整理清單為準。':request.kind==='restore'?'帳戶整理已復原，原紀錄識別碼保留。':request.kind==='delete-linked'?'帳戶與預覽交易已移至最近帳戶整理。':'帳戶整理已完成，收支總額未改變。';
      await this.hooks.updated();
    }catch(error){
      if(owner!==this.owner)return;
      if(acknowledged)this.message='帳戶整理已完成，但最新畫面讀取失敗，請重新讀取帳戶。';
      else{
        this.uncertain=!(error instanceof LedgerError&&error.status>=400&&error.status<500);
        this.message=this.uncertain?'尚未確認整理結果，請重試原請求。':(error as LedgerError).message;
        if(!this.uncertain){this.pending=null;this.plan=null;this.inputs=null;}
      }
    }finally{if(owner===this.owner){this.writeBusy=false;this.hooks.paint();}}
  }
  render(data:AccountsData|null,online:boolean){
    const queueReason=this.hooks.blockedReason?.()??'';
    const off=this.readBusy||this.writeBusy||this.uncertain||!online||queueReason?'disabled':'';
    const nav=`<div class="portal-actions"><a class="btn" href="${href('/settings/accounts')}">帳戶管理</a><a class="btn" href="${href('/settings/accounts/tools')}">期初與餘額工具</a><button class="btn" data-a="account-refresh" ${off}>重新讀取帳戶</button></div>`;
    const status=`${queueReason?`<p class="ios-banner" role="status">${esc(queueReason)}</p>`:''}${this.message?`<p class="ios-banner" role="status">${esc(this.message)}</p>`:''}${this.uncertain?`<p role="alert">已保留原內容與識別碼，請勿另建同一操作。</p><button class="btn p" data-a="account-cleanup-retry" ${!online||this.writeBusy?'disabled':''}>重試原整理請求</button>`:''}`;
    const title=`<section class="card"><h2 class="h2">刪除／合併與復原</h2><p>先預覽，再輸入來源帳戶名稱確認。可刪除空帳戶、連同交易刪除帳戶，或合併兩個同類型台幣帳戶。</p><p class="mu">合併限同類型台幣帳戶。進階合併或連同交易刪除最多處理 500 筆紀錄（含轉帳兩腿及手續費）。整理後若有後續變更，無法直接復原。</p>${nav}${status}</section>`;
    const source=data?.accounts.find(a=>a.id===this.source);
    const target=data?.accounts.find(a=>a.id===this.target);
    const missingSide=source&&target&&Boolean(source.opening_date)!==Boolean(target.opening_date)
      ? (source.opening_date?target:source) : null;
    const knownDate=source?.opening_date??target?.opening_date;
    const singleInput=this.kind==='merge-single'||this.kind==='merge-complex'&&missingSide?`<p>${missingSide&&knownDate?`請核對 ${esc(missingSide.name)} 在 ${esc(knownDate)} 台北日初的期初。`:'請選擇恰有一邊缺少期初的兩個帳戶。'}</p>
      <label for="cleanup-missing-amount">缺少的期初（TWD，可為負數）</label><input class="in" id="cleanup-missing-amount" name="missing_amount" inputmode="decimal" value="${esc(this.missingAmount)}" required>`:'';
    if(!data)return title+'<section class="card"><p>連線後重新讀取帳戶，才能預覽與確認。</p></section>';
    return title+`<section class="card"><h2 class="h2">預覽帳戶整理</h2><form id="account-cleanup-form"><fieldset ${off}><label for="cleanup-kind">操作方式</label><select class="in" name="kind" id="cleanup-kind">${actions.map(action=>`<option value="${action}" ${this.kind===action?'selected':''}>${titles[action]}</option>`).join('')}</select><label for="cleanup-source">來源帳戶</label><select class="in" name="source" id="cleanup-source">${options(data,this.source)}</select>${isMerge(this.kind)?`<label for="cleanup-target">合併目標</label><select class="in" name="target" id="cleanup-target"><option value="">請選目標帳戶</option>${options(data,this.target,true)}</select>`:''}${singleInput}<button class="btn" ${!data.accounts.length?'disabled':''}>預覽整理</button></fieldset></form></section>
      ${this.plan?`<section id="account-cleanup-plan" class="card portal-preview" aria-label="帳戶整理確認預覽"><h2 class="h2">${titles[this.plan.kind]}</h2><p><b>${esc(this.plan.source_name)}</b>${this.plan.target_name?' → '+esc(this.plan.target_name):''}</p>${this.plan.deleted_totals?deletePreview(this.plan):this.plan.moved_transactions!==undefined?linkedPreview(this.plan):`<p>${this.plan.kind==='restore'?`復原原整理的 ${this.plan.transactions} 筆收支，保留之後的版本紀錄。`:this.plan.kind==='empty'?'帳戶移至最近整理；原識別碼與稽核保留，不新增或刪除收支。':`將 ${this.plan.transactions} 筆一般收支移至目標，來源移至最近整理。原金額、日期、分類及標籤保留，收支總額不變；餘額仍須依已核實期初計算。`}</p>`}${this.plan.purge_after?`<p>可復原至 ${esc(this.plan.purge_after.replace('T',' ').slice(0,19))}（台北）</p>`:''}${transactionPreview(this.plan)}${this.plan.can_confirm?`<form id="account-cleanup-confirm-form"><fieldset ${off}><label for="cleanup-confirm-name">完整輸入來源帳戶名稱以確認</label><input class="in" id="cleanup-confirm-name" name="confirm_name" value="${esc(this.confirmName)}" autocomplete="off" required><p class="xs mu">請輸入：${esc(this.plan.source_name)}</p><button class="btn p" ${off||this.confirmName!==this.plan.source_name?'disabled':''}>確認${this.plan.kind==='restore'?'復原整理':isMerge(this.plan.kind)?'合併帳戶':titles[this.plan.kind]}</button></fieldset></form>`:`<div role="alert"><b>目前無法確認</b><ul>${this.plan.blockers.map(s=>`<li>${esc(s)}</li>`).join('')}</ul></div>`}<p class="xs mu">${esc(this.plan.notice)}</p></section>`:''}
      <section class="card"><h2 class="h2">最近帳戶整理</h2><p>30 天內可先預覽再復原；原本封存的帳戶復原後維持封存。過期保留稽核與識別碼。</p>${this.operations?operationList(this.operations,off):'<p class="mu">尚未讀取整理清單。</p>'}</section>`;
  }
}
