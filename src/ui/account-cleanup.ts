import {esc} from '../lib/dom';
import {plain} from '../lib/money';
import {href} from '../router';
import {api} from '../api/ledger';
import {LedgerError,newIdempotencyKey} from '../api/client';
import type {AccountsData} from './account-pages';

export type CleanupKind='empty'|'merge'|'restore';
export type CleanupInputs={kind:CleanupKind;id:string;target:string|null;operation_id:string};
export type CleanupPreview={proof:string;kind:CleanupKind;id:string;operation_id:string;source_name:string;target_name:string|null;can_confirm:boolean;blockers:string[];transactions:number;rows:{id:number;date:string;type:string;merchant:string;amount:string}[];purge_after:string|null;notice:string};
export type CleanupOperation={id:string;kind:'empty'|'merge';source:string;target:string|null;source_name:string;target_name:string|null;created_at:string;purge_after:string;transactions:number;can_preview_restore:boolean};
export type CleanupOperations={rows:CleanupOperation[];retention_days:number;notice:string};
type Service=Pick<typeof api,'portalAccountOperations'|'portalCleanupPreview'|'portalCleanupConfirm'>;
const titles:Record<CleanupKind,string>={empty:'刪除空帳戶',merge:'合併一般收支帳戶',restore:'復原帳戶整理'};
const options=(data:AccountsData,chosen:string,active=false)=>data.accounts.filter(a=>!active||!a.archived).map(a=>`<option value="${esc(a.id)}" ${a.id===chosen?'selected':''}>${esc(a.name)}${a.archived?'（已封存）':''}</option>`).join('');

export class AccountCleanup {
  kind:'empty'|'merge'='empty';source='';target='';confirmName='';message='';
  operations:CleanupOperations|null=null;plan:CleanupPreview|null=null;pending:Record<string,unknown>|null=null;
  readBusy=false;writeBusy=false;uncertain=false;
  private inputs:CleanupInputs|null=null;private owner=0;private turn=0;
  constructor(private hooks:{canSend:()=>boolean;paint:()=>void;updated:()=>Promise<void>;blockedReason?:()=>string},private service:Service=api){}
  init(data:AccountsData){if(!data.accounts.some(a=>a.id===this.source))this.source=data.accounts[0]?.id??'';if(!data.accounts.some(a=>a.id===this.target&&!a.archived))this.target=data.accounts.find(a=>a.id!==this.source&&!a.archived)?.id??'';}
  leave(){this.turn++;this.readBusy=false;this.plan=null;this.inputs=null;this.confirmName='';this.operations=null;}
  offline(){this.leave();this.message='目前離線，連線後才能預覽、確認或復原帳戶整理。';}
  reset(){this.owner++;this.leave();this.kind='empty';this.source='';this.target='';this.message='';this.pending=null;this.writeBusy=false;this.uncertain=false;}
  input(target:HTMLInputElement|HTMLSelectElement){
    if(this.readBusy||this.writeBusy||this.uncertain||!target.name)return;
    if(target.form?.id==='account-cleanup-form'){
      if(target.name==='kind')this.kind=target.value as 'empty'|'merge';else if(target.name==='source')this.source=target.value;else if(target.name==='target')this.target=target.value;
      this.plan=null;this.inputs=null;this.confirmName='';document.querySelector('#account-cleanup-plan')?.remove();
      if(target.name==='kind')this.hooks.paint();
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
    else body={kind:this.kind,id:this.source,target:this.kind==='merge'?this.target:null,operation_id:'webop:'+crypto.randomUUID()};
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
      this.message=result.status==='duplicate'?'已確認原請求結果，請以最新帳戶與整理清單為準。':request.kind==='restore'?'帳戶整理已復原，原紀錄識別碼保留。':'帳戶整理已完成，收支總額未改變。';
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
    const title=`<section class="card"><h2 class="h2">刪除／合併與復原</h2><p>先預覽，再輸入來源帳戶名稱確認。空帳戶可移至最近整理；合併只搬移一般收支，保留原識別碼、日期、金額及修改紀錄。</p><p class="mu">本批須沒有期初、別名或其他待遷移關聯；轉帳／卡費與相關費用、專案及週期紀錄另待接續。來源最多 500 筆。整理後若有後續變更，無法直接復原。</p>${nav}${status}</section>`;
    if(!data)return title+'<section class="card"><p>連線後重新讀取帳戶，才能預覽與確認。</p></section>';
    return title+`<section class="card"><h2 class="h2">預覽帳戶整理</h2><form id="account-cleanup-form"><fieldset ${off}><label for="cleanup-kind">操作方式</label><select class="in" name="kind" id="cleanup-kind"><option value="empty" ${this.kind==='empty'?'selected':''}>刪除空帳戶</option><option value="merge" ${this.kind==='merge'?'selected':''}>合併一般收支帳戶</option></select><label for="cleanup-source">來源帳戶</label><select class="in" name="source" id="cleanup-source">${options(data,this.source)}</select>${this.kind==='merge'?`<label for="cleanup-target">合併目標</label><select class="in" name="target" id="cleanup-target"><option value="">請選目標帳戶</option>${options(data,this.target,true)}</select>`:''}<button class="btn" ${!data.accounts.length?'disabled':''}>預覽整理</button></fieldset></form></section>
      ${this.plan?`<section id="account-cleanup-plan" class="card portal-preview" aria-label="帳戶整理確認預覽"><h2 class="h2">${titles[this.plan.kind]}</h2><p><b>${esc(this.plan.source_name)}</b>${this.plan.target_name?' → '+esc(this.plan.target_name):''}</p><p>${this.plan.kind==='restore'?`復原原整理的 ${this.plan.transactions} 筆收支，保留之後的版本紀錄。`:this.plan.kind==='empty'?'帳戶移至最近整理；原識別碼與稽核保留，不新增或刪除收支。':`將 ${this.plan.transactions} 筆一般收支移至目標，來源移至最近整理。原金額、日期、分類及標籤保留，收支總額不變；餘額仍須依已核實期初計算。`}</p>${this.plan.purge_after?`<p>可復原至 ${esc(this.plan.purge_after.replace('T',' ').slice(0,19))}（台北）</p>`:''}${this.plan.rows.length?`<details><summary>查看預覽紀錄（${this.plan.rows.length} 筆）</summary><div class="portal-table-wrap"><table><thead><tr><th>日期</th><th>名稱</th><th>類型</th><th>金額</th></tr></thead><tbody>${this.plan.rows.map(r=>`<tr><td>${esc(r.date)}</td><td>${esc(r.merchant||'未命名')}</td><td>${r.type==='income'?'收入':'支出'}</td><td>NT$ ${plain(r.amount,'TWD',2)}</td></tr>`).join('')}</tbody></table></div></details>`:''}${this.plan.can_confirm?`<form id="account-cleanup-confirm-form"><fieldset ${off}><label for="cleanup-confirm-name">完整輸入來源帳戶名稱以確認</label><input class="in" id="cleanup-confirm-name" name="confirm_name" value="${esc(this.confirmName)}" autocomplete="off" required><p class="xs mu">請輸入：${esc(this.plan.source_name)}</p><button class="btn p" ${off||this.confirmName!==this.plan.source_name?'disabled':''}>確認${this.plan.kind==='restore'?'復原整理':this.plan.kind==='empty'?'刪除空帳戶':'合併帳戶'}</button></fieldset></form>`:`<div role="alert"><b>目前無法確認</b><ul>${this.plan.blockers.map(s=>`<li>${esc(s)}</li>`).join('')}</ul></div>`}<p class="xs mu">${esc(this.plan.notice)}</p></section>`:''}
      <section class="card"><h2 class="h2">最近帳戶整理</h2><p>30 天內可先預覽再復原；原本封存的帳戶復原後維持封存。過期保留稽核與識別碼。</p>${this.operations?this.operations.rows.map(op=>`<article class="portal-reconcile"><b>${esc(op.source_name)}</b><p>${op.kind==='empty'?'刪除空帳戶':'合併至 '+esc(op.target_name??'')} · ${op.transactions} 筆收支</p><p class="xs mu">整理時間 ${esc(op.created_at)} · 可復原至 ${esc(op.purge_after)}</p><button class="btn" data-a="account-cleanup-restore" data-key="${esc(op.id)}" ${off||!op.can_preview_restore?'disabled':''}>預覽復原</button>${!op.can_preview_restore?'<p class="xs mu">已過期或整理狀態已改變，不能直接復原。</p>':''}</article>`).join('')||'<p class="mu">目前沒有待復原的帳戶整理。</p>':'<p class="mu">尚未讀取整理清單。</p>'}</section>`;
  }
}
