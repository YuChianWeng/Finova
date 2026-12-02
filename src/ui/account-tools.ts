import {esc} from '../lib/dom';
import {plain,sign,MINUS} from '../lib/money';
import {today,monthStart,monthOf} from '../lib/dates';
import {href} from '../router';
import {api} from '../api/ledger';
import {LedgerError,newIdempotencyKey} from '../api/client';
import type {AccountsData} from './account-pages';

export type BalanceSeries={account:string;name:string;from:string;to:string;as_of:string;points:{date:string;amount:string|null}[];change:string|null;reason:string;notice:string};
export type BatchRow={id:string;name:string;opening_date:string;opening_amount:string;before:string|null;after:string|null;event_count:number};
export type BatchPreview={proof:string;rows:BatchRow[];as_of:string;notice:string};
export type AccountImpact={id:string;name:string;target:string|null;target_name:string|null;counts:Record<string,number>;target_counts:Record<string,number>|null;empty_delete_blockers:string[];merge_blockers:string[];execution_available:false;notice:string};
type OpeningRow={selected:boolean;date:string;amount:string};
type Service=Pick<typeof api,'portalBalanceSeries'|'portalOpeningBatchPreview'|'portalOpeningBatchConfirm'|'portalAccountImpact'>;
const cash=(value:string|null)=>value===null?'尚未確認':(sign(value)<0?MINUS:'')+'NT$ '+plain(value,'TWD',2);
const field=(label:string,name:string,value:string,type='text',extra='')=>`<label>${label}<input class="in" name="${name}" type="${type}" value="${esc(value)}" ${extra}></label>`;
const options=(data:AccountsData,chosen:string,active=false)=>data.accounts.filter(a=>!active||!a.archived).map(a=>`<option value="${esc(a.id)}" ${a.id===chosen?'selected':''}>${esc(a.name)}${a.archived?'（已封存）':''}</option>`).join('');
const counts:Record<string,string>={transactions:'已入帳交易列',transactions_trash:'待復原交易列',transfer_groups:'涉及轉帳／卡費組',account_aliases:'帳戶別名',balance_snapshots:'餘額快照',reconciliations:'對帳紀錄',loans:'連結借款',loan_payments:'還款紀錄',savings_goals:'連結存錢目標',templates:'常用記帳範本',recurring_rules:'週期規則',self_transfer_groups_after_merge:'合併後形成同帳戶轉帳組'};

export function balanceChart(data:BalanceSeries){
  const known=data.points.filter(p=>p.amount!==null);
  if(!known.length)return `<p class="mu">${esc(data.reason||'所選期間尚無已確認期初，餘額維持未知。')}</p>`;
  const values=known.map(p=>Number(p.amount)),low=Math.min(...values),high=Math.max(...values),span=high-low||1;
  const x=(i:number)=>40+(data.points.length===1?0:i/(data.points.length-1)*640);
  const y=(v:number)=>30+(high-v)/span*170;
  const paths:string[]=[];let path='';
  data.points.forEach((p,i)=>{if(p.amount===null){if(path)paths.push(path);path='';return;}path+=(path?'L':'M')+x(i).toFixed(2)+','+y(Number(p.amount)).toFixed(2);});
  if(path)paths.push(path);
  return `<svg class="account-balance-chart" viewBox="0 0 720 235" role="img" aria-label="${esc(data.name)}日末餘額走勢，${esc(data.from)}至${esc(data.to)}"><title>日末餘額走勢；未知日期不連線</title><line x1="40" y1="210" x2="680" y2="210" stroke="currentColor" opacity=".2"/>${paths.map(d=>`<path d="${d}" fill="none" stroke="var(--accent, #635bff)" stroke-width="3"/>`).join('')}${data.points.map((p,i)=>p.amount===null?'':`<circle cx="${x(i).toFixed(2)}" cy="${y(Number(p.amount)).toFixed(2)}" r="2.5" fill="currentColor"><title>${esc(p.date)}：${esc(cash(p.amount))}</title></circle>`).join('')}<text x="40" y="230" font-size="12" fill="currentColor">${esc(data.from)}</text><text x="680" y="230" text-anchor="end" font-size="12" fill="currentColor">${esc(data.to)}</text></svg><p class="sm">期間日末最高 ${cash(String(high))} · 最低 ${cash(String(low))} · 首末日末差 ${cash(data.change)}</p>`;
}

export class AccountTools {
  openingRows:Record<string,OpeningRow>={};batch:BatchPreview|null=null;series:BalanceSeries|null=null;impact:AccountImpact|null=null;
  account='';from=monthStart(monthOf(today()));to=today();source='';target='';asOf='';message='';
  readBusy=false;writeBusy=false;uncertain=false;
  pending:Record<string,unknown>|null=null;
  private owner=0;private turn=0;private previewBody:Record<string,unknown>|null=null;
  constructor(private hooks:{canSend:()=>boolean;paint:()=>void;updated:()=>Promise<void>},private service:Service=api){}
  reset(){this.owner++;this.turn++;this.openingRows={};this.batch=null;this.series=null;this.impact=null;this.account='';this.source='';this.target='';this.asOf='';this.pending=null;this.previewBody=null;this.readBusy=false;this.writeBusy=false;this.uncertain=false;this.message='';this.from=monthStart(monthOf(today()));this.to=today();}
  leave(){this.turn++;this.readBusy=false;this.series=null;this.impact=null;this.batch=null;this.previewBody=null;}
  offline(){this.leave();this.message='目前離線，連線後才能查詢或確認帳戶工具。';}
  init(data:AccountsData){
    if(!data.accounts.some(a=>a.id===this.account))this.account=data.accounts[0]?.id??'';
    if(!data.accounts.some(a=>a.id===this.source))this.source=this.account;
    for(const a of data.accounts)if(!a.archived&&!this.openingRows[a.id])this.openingRows[a.id]={selected:false,date:a.opening_date??today(),amount:''};
    this.asOf=data.as_of;
  }
  input(target:HTMLInputElement|HTMLSelectElement){
    if(this.readBusy||this.writeBusy||this.uncertain||!target.name)return;
    const form=target.form?.id;
    if(form==='account-tools-batch'){
      const separator=target.name.indexOf('|'),key=target.name.slice(0,separator),id=target.name.slice(separator+1),row=this.openingRows[id];if(separator<0||!row)return;
      if(key==='selected')row.selected=(target as HTMLInputElement).checked;else if(key==='date')row.date=target.value;else if(key==='amount')row.amount=target.value;
      this.batch=null;this.previewBody=null;document.querySelector('#account-tools-preview')?.remove();
    }else if(form==='account-tools-series'){if(target.name==='account')this.account=target.value;else if(target.name==='from')this.from=target.value;else if(target.name==='to')this.to=target.value;this.series=null;document.querySelector('#account-tools-series-result')?.remove();}
    else if(form==='account-tools-impact'){if(target.name==='source')this.source=target.value;else if(target.name==='target')this.target=target.value;this.impact=null;document.querySelector('#account-tools-impact-result')?.remove();}
  }
  async read(kind:'batch'|'series'|'impact'){
    if(!this.hooks.canSend()||this.readBusy||this.writeBusy||this.uncertain)return;
    const owner=this.owner,turn=++this.turn;this.readBusy=true;this.message='';
    if(kind==='batch'){this.batch=null;this.previewBody=null;}else if(kind==='series')this.series=null;else this.impact=null;
    this.hooks.paint();
    try{
      if(kind==='batch'){
        const rows=Object.entries(this.openingRows).filter(([,r])=>r.selected).map(([id,r])=>({id,opening_date:r.date,amount:r.amount}));
        const body={as_of:this.asOf,rows};const result=await this.service.portalOpeningBatchPreview(body);
        if(owner!==this.owner||turn!==this.turn||!this.hooks.canSend())return;
        this.batch=result;this.previewBody=body;
      }else if(kind==='series'){
        const account=this.account,from=this.from,to=this.to;
        const result=await this.service.portalBalanceSeries(account,from,to);
        if(owner!==this.owner||turn!==this.turn||!this.hooks.canSend())return;
        if(result.account!==account||result.from!==from||result.to!==to)throw new Error('Unexpected range');
        this.series=result;
      }else{
        const result=await this.service.portalAccountImpact({id:this.source,target:this.target||null});
        if(owner!==this.owner||turn!==this.turn||!this.hooks.canSend())return;
        this.impact=result;
      }
    }catch(error){if(owner===this.owner&&turn===this.turn)this.message=error instanceof LedgerError?error.message:'暫時無法取得結果，請重新查詢或預覽。';}
    finally{if(owner===this.owner&&turn===this.turn){this.readBusy=false;this.hooks.paint();}}
  }
  async confirm(){
    if(!this.hooks.canSend()||this.writeBusy||this.readBusy)return;
    if(!this.pending){if(!this.batch||!this.previewBody)return;this.pending={...this.previewBody,expected_preview:this.batch.proof,idempotency_key:newIdempotencyKey()};}
    return this.send();
  }
  async send(){
    if(!this.hooks.canSend()||!this.pending||this.writeBusy||this.readBusy)return;
    const owner=this.owner,request=this.pending;this.writeBusy=true;this.message='';this.hooks.paint();
    let acknowledged=false;
    try{
      const reply=await this.service.portalOpeningBatchConfirm(request);
      if(owner!==this.owner)return;
      if(!['updated','duplicate'].includes(reply.status))throw new Error('Unconfirmed result');
      acknowledged=true;this.pending=null;this.uncertain=false;this.batch=null;this.previewBody=null;
      this.openingRows={};this.series=null;this.impact=null;
      this.message='批次期初已儲存；沒有新增收入或支出。';
      await this.hooks.updated();
    }catch(error){
      if(owner!==this.owner)return;
      if(acknowledged){this.message='批次期初已儲存，但最新餘額讀取失敗，請重新讀取帳戶。';}
      else{
        this.uncertain=!(error instanceof LedgerError&&error.status>=400&&error.status<500);
        this.message=this.uncertain?'尚未確認整批儲存結果，請重試原請求。':(error as LedgerError).message;
        if(!this.uncertain){this.pending=null;this.batch=null;this.previewBody=null;}
      }
    }finally{if(owner===this.owner){this.writeBusy=false;this.hooks.paint();}}
  }
  render(data:AccountsData|null,online:boolean){
    const disabled=this.readBusy||this.writeBusy||this.uncertain||!online,off=disabled?'disabled':'';
    const nav=`<div class="portal-actions"><a class="btn" href="${href('/accounts')}">帳戶與餘額</a><a class="btn" href="${href('/settings/accounts')}">帳戶管理</a></div>`;
    const status=`${this.message?`<p class="ios-banner" role="status">${esc(this.message)}</p>`:''}${this.uncertain?`<p role="alert">原批次內容與識別碼已保留，請勿另建同一批。</p><button class="btn p" data-a="account-tools-retry" ${!online||this.writeBusy?'disabled':''}>重試原批次請求</button>`:''}`;
    if(!data)return `<section class="card"><h2 class="h2">批次期初與帳戶工具</h2>${nav}${status}<p>連線後讀取帳戶，才能使用工具。</p><button class="btn" data-a="account-refresh" ${online?'':'disabled'}>重新讀取帳戶</button></section>`;
    return `<section class="card"><h2 class="h2">批次期初與帳戶工具</h2>${nav}<a class="btn" href="${href('/settings/accounts/cleanup')}">刪除／合併與復原</a><button class="btn" data-a="account-refresh" ${off}>重新讀取帳戶</button>${status}</section>
    <section class="card"><h2 class="h2">自選期間餘額走勢</h2><p class="mu">最多 366 天；日末依台北時間，今天截至查詢時間。未確認期初的日期保持未知。</p>
    <form id="account-tools-series"><fieldset ${off}><label for="tools-series-account">帳戶</label><select class="in" id="tools-series-account" name="account">${options(data,this.account)}</select>${field('開始日期','from',this.from,'date','required')}${field('結束日期','to',this.to,'date',`required max="${today()}"`)}<button class="btn p">查詢餘額走勢</button></fieldset></form>
    ${this.series?`<div id="account-tools-series-result"><h3>${esc(this.series.name)} · 日末餘額</h3>${balanceChart(this.series)}<p class="xs mu">${esc(this.series.notice)} 查詢截至 ${esc(this.series.as_of)}</p><details><summary>查看逐日數字</summary><div class="portal-table-wrap"><table><thead><tr><th>日期（台北）</th><th>日末餘額</th></tr></thead><tbody>${this.series.points.map(p=>`<tr><td>${esc(p.date)}</td><td class="num">${cash(p.amount)}</td></tr>`).join('')}</tbody></table></div></details></div>`:''}</section>
    <section class="card"><h2 class="h2">多帳戶批次期初</h2><p>逐項勾選並輸入所選日期 00:00 第一筆變動之前的餘額。空白不當作零；信用卡欠款填負數。最多 50 個帳戶，先預覽再整批確認。</p><p class="xs mu">預覽餘額截至 ${esc(this.asOf)}；需要更新時間時請重新讀取帳戶。</p>
    <form id="account-tools-batch"><fieldset ${off}><div class="account-tools-openings">${data.accounts.filter(a=>!a.archived).map(a=>{const r=this.openingRows[a.id]??{selected:false,date:today(),amount:''};return `<div class="account-tools-opening"><label><input type="checkbox" name="selected|${esc(a.id)}" ${r.selected?'checked':''}> ${esc(a.name)}</label>${a.opening_date?`<p class="xs mu">目前期初 ${esc(a.opening_date)} · ${cash(a.opening_amount)}；確認後會取代。</p>`:'<p class="xs mu">尚未設定期初</p>'}${field('期初日期｜'+esc(a.name),'date|'+a.id,r.date,'date')}${field('日初餘額｜'+esc(a.name),'amount|'+a.id,r.amount,'text','inputmode="text"')}</div>`;}).join('')}</div><button class="btn p">預覽整批期初</button></fieldset></form>
    ${this.batch?`<section id="account-tools-preview" class="portal-preview" aria-label="批次期初影響預覽"><h3>確認 ${this.batch.rows.length} 個帳戶</h3><div class="portal-table-wrap"><table><thead><tr><th>帳戶／期初日期</th><th>日初餘額</th><th>原帳面</th><th>設定後帳面</th></tr></thead><tbody>${this.batch.rows.map(r=>`<tr><td>${esc(r.name)}<br>${esc(r.opening_date)}</td><td>${cash(r.opening_amount)}</td><td>${cash(r.before)}</td><td>${cash(r.after)}</td></tr>`).join('')}</tbody></table></div><p>確認將更新以上帳戶的計算起點，不新增收入或支出；任一項變更衝突，整批均不寫入。</p><button class="btn p" data-a="account-tools-confirm" ${off}>確認整批設定期初</button></section>`:''}</section>
    <section class="card"><h2 class="h2">帳戶刪除／合併影響評估</h2><p>先檢視來源帳戶的關聯及合併阻擋原因。這裡提供唯讀評估；需要執行時，請前往刪除／合併與復原，依支援範圍重新預覽。</p>
    <form id="account-tools-impact"><fieldset ${off}><label for="tools-source">來源帳戶</label><select class="in" id="tools-source" name="source">${options(data,this.source)}</select><label for="tools-target">合併目標（選填）</label><select class="in" id="tools-target" name="target"><option value="">只評估刪除影響</option>${options(data,this.target)}</select><button class="btn">預覽整理影響</button></fieldset></form>
    ${this.impact?`<div id="account-tools-impact-result"><h3>${esc(this.impact.name)}${this.impact.target_name?' → '+esc(this.impact.target_name):''}</h3><div class="portal-table-wrap"><table><thead><tr><th>關聯</th><th>來源帳戶</th>${this.impact.target?'<th>目標帳戶</th>':''}</tr></thead><tbody>${Object.entries(counts).map(([k,label])=>`<tr><td>${label}</td><td>${this.impact!.counts[k]??0}</td>${this.impact!.target?`<td>${k==='self_transfer_groups_after_merge'?'—':this.impact!.target_counts?.[k]??0}</td>`:''}</tr>`).join('')}</tbody></table></div><h4>空帳戶刪除評估</h4><p>${this.impact.empty_delete_blockers.map(esc).join('；')||'目前未發現空帳戶刪除的關聯阻擋；請到整理頁核對支援範圍後再預覽。'}</p><h4>一般收支合併評估</h4><p>${this.impact.merge_blockers.map(esc).join('；')||'目前未發現上述合併阻擋；請到整理頁核對支援範圍後再預覽。'}</p><p class="mu">${esc(this.impact.notice)}</p></div>`:''}</section>`;
  }
}
