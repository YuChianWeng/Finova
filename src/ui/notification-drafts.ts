import {api} from '../api/ledger';
import {esc} from '../lib/dom';
import {PortalCommand} from './portal-command';

export type NotificationDraft={
  id:string;received_at:string;occurred_at:string;app:string;title:string;body:string;
  amount:string;currency:string;merchant:string|null;card_hint:string|null;bank:string|null;
  refund:boolean;ambiguous:boolean;idempotency_key:string;
  suggested_account_key:string|null;suggested_category_key:string|null;
  possible_duplicate:{id:number;merchant:string|null;date:string}|null;
};
export type NotificationDrafts={rows:NotificationDraft[];limit:number};
export type DraftPrefill={key:string;date:string;time:string;amt:string;cur:string;acc:string;cat:string;m:string};
type Catalog={accounts:{account_key:string;name:string;currency:string}[]}|null;

const stamp=(value:string)=>value.slice(0,16).replace('T',' ');

/** Read-only inbox of iPhone bank notifications. Confirming opens the normal entry form. */
export class NotificationDraftsPanel{
  private task:PortalCommand;
  private data:NotificationDrafts|null=null;

  constructor(canSend:()=>boolean,paint:()=>void){this.task=new PortalCommand(canSend,paint);}
  reset(){this.task.reset();this.data=null;}
  load(){return this.task.read(api.portalNotificationDrafts,data=>{this.data=data;});}
  retry(){return this.task.retry();}
  get busy(){return this.task.disabled;}
  fail(text:string){this.task.status=text;this.task.paint();}

  /** Entry fields for a draft; the stable key makes a resend or second confirm record it once. */
  prefill(id:string,catalog:Catalog):DraftPrefill|null{
    const row=this.data?.rows.find(item=>item.id===id);
    if(!row)return null;
    const account=catalog?.accounts.find(item=>item.account_key===row.suggested_account_key);
    return {key:row.idempotency_key,date:row.occurred_at.slice(0,10),time:row.occurred_at.slice(11,16),
      amt:account?.currency===row.currency||!account&&row.currency==='TWD'?row.amount:'',cur:account?.currency??row.currency,
      acc:account?.account_key??'',cat:row.suggested_category_key??'',m:row.merchant??''};
  }

  dismiss(id:string){
    if(this.task.disabled||!this.data?.rows.some(row=>row.id===id))return;
    return this.task.write(async()=>{
      await api.portalNotificationDismiss({id});
      return api.portalNotificationDrafts();
    },data=>{this.data=data;this.task.status='已略過這筆通知。';});
  }

  render(online:boolean,catalog:Catalog){
    if(!online)return '<section class="card"><p>連線後可查看通知草稿。</p></section>';
    const disabled=this.task.disabled?'disabled':'';
    const rows=this.data?.rows??[];
    const name=(key:string|null)=>catalog?.accounts.find(item=>item.account_key===key)?.name;
    return `<section class="card"><h2 class="h2">通知草稿${rows.length?` <span class="finance-count">${rows.length}</span>`:''}</h2>
      <p class="mu">iPhone 收到銀行刷卡通知後會先存在這裡，不影響餘額與報表。確認後才會成為正式紀錄。</p>
      <div class="portal-actions"><button class="btn" data-a="notice-load" ${disabled}>重新讀取</button></div>
      <p role="status">${esc(this.task.status)}</p>${this.task.uncertain?'<button class="btn" data-a="notice-retry">重試</button>':''}</section>
      ${this.data&&!rows.length?'<section class="card"><p class="mu">目前沒有待確認的通知。</p></section>':''}
      ${rows.map(row=>{
        const warnings=[
          row.refund?'看起來是退款，請改用信用卡退款登記或略過。':'',
          row.ambiguous?'通知裡有多個金額，請核對。':'',
          row.currency!=='TWD'?`外幣通知（${esc(row.currency)}），請填入實際入帳的帳戶幣別金額。`:'',
          row.possible_duplicate?`帳本已有相近紀錄：${esc(row.possible_duplicate.date)} ${esc(row.possible_duplicate.merchant??'')}`:'',
        ].filter(Boolean);
        const account=name(row.suggested_account_key);
        return `<section class="card notice-draft"><div class="finance-card-head"><h3>${esc(row.merchant??'未辨識商家')}</h3>
          <strong class="num">${esc(row.currency)} ${esc(row.amount)}</strong></div>
          <p class="mu">${esc(stamp(row.occurred_at))} · ${esc(row.app||row.bank||'通知')}${row.card_hint?' · 卡號末四碼 '+esc(row.card_hint):''}${account?' · 建議帳戶 '+esc(account):''}</p>
          ${warnings.map(text=>`<p role="note">${text}</p>`).join('')}
          <details><summary>通知原文</summary><p>${esc(row.title)}</p><p>${esc(row.body)}</p></details>
          <div class="portal-actions"><button class="btn p" data-a="notice-use" data-id="${esc(row.id)}" ${disabled||row.refund?'disabled':''}>確認記帳</button>
          <button class="btn" data-a="notice-dismiss" data-id="${esc(row.id)}" ${disabled}>略過</button></div></section>`;
      }).join('')}`;
  }
}
