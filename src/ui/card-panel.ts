import { api } from '../api/ledger';
import { LedgerError, newIdempotencyKey } from '../api/client';
import { nowTime, today } from '../lib/dates';
import { esc } from '../lib/dom';
import { fmt } from '../lib/money';
import type { Transaction } from '../types/ledger';
import { PortalCommand } from './portal-command';

type Kind='charge'|'refund'|'payment';
const kinds={charge:'刷卡',refund:'退款',payment:'繳卡費'} as const;
const states={matched:'已配對',difference:'金額有差額',duplicate:'疑似重複',unmatched:'待配對',ignored:'已略過'} as const;
export type CardAction='import'|'match'|'unmatch'|'ignore'|'finalize'|'reopen';
export type CardList={cards:{id:string;name:string;close_day:number|null}[]};
type Entry={id:number;date:string;kind:Kind;name:string;amount:string};
type StatementLine=Entry&{duplicate:boolean;matched:number|null;match:Entry|null;state:keyof typeof states;candidates:Entry[]};
export type CardStatement={
  account:string;month:string;start:string;end:string;due:string|null;
  summary:Record<Kind,string>&{open:boolean;due_amount:string|null;paid_after_close:string|null;refunded_after_close:string|null;remaining:string|null;credit:string|null};
  lines:StatementLine[];difference:string;revision:string;finalized:boolean;can_finalize:boolean;
};
export type CardImportPreview={rows:(Entry&{duplicate:boolean})[];proof:string;replace_available:boolean};
const columnLabels={date:'入帳日期',kind:'交易類型',description:'交易名稱',amount:'金額'} as const;
type Mapping=Record<keyof typeof columnLabels,number>;
const money=(amount:string|null)=>amount===null?'未知':esc(fmt(amount,'TWD'));
const formText=(form:FormData,key:string)=>String(form.get(key)??'');

export class CardPanel {
  private task: PortalCommand;
  private cards:CardList|null=null;
  private bill:CardStatement|null=null;
  private account='';
  private month=today().slice(0,7);
  private csv:{text:string;plan:CardImportPreview;mapping:Mapping|null}|null=null;
  private csvDraft:{text:string;columns:string[];mapping:Partial<Mapping>}|null=null;
  private csvFile:File|null=null;
  private charge:Transaction|null=null;
  private refundDraft={amount:'',occurred_at:'',note:''};

  constructor(canSend:()=>boolean,paint:()=>void,private changed:()=>void) {
    this.task=new PortalCommand(canSend,paint);
  }
  reset(){
    this.task.reset();this.cards=null;this.bill=null;this.csv=null;this.csvDraft=null;this.csvFile=null;this.charge=null;
    this.account='';this.month=today().slice(0,7);
    this.refundDraft={amount:'',occurred_at:'',note:''};
  }
  async load(){
    await this.task.read(api.portalCards,data=>{
      this.cards=data;
      if(!data.cards.some(card=>card.id===this.account))this.account=data.cards[0]?.id??'';
    });
  }
  refundFor(charge:Transaction){
    if(this.task.uncertain)return false;
    this.charge=charge;
    this.refundDraft={amount:'',occurred_at:today()+'T'+nowTime(),note:''};
    return true;
  }
  input(target:HTMLInputElement){
    const form=target.form?.id;
    if(form==='card-month'){
      if(target.name==='account')this.account=target.value;
      if(target.name==='month')this.month=target.value;
    }else if(form==='card-csv'&&target.name==='csv'){
      this.csvFile=target.files?.[0]??null;
    }else if(form==='card-csv-mapping'&&this.csvDraft&&Object.hasOwn(columnLabels,target.name)){
      const field=target.name as keyof Mapping;
      if(target.value==='')delete this.csvDraft.mapping[field];
      else this.csvDraft.mapping[field]=Number(target.value);
    }else if(form==='card-refund'&&['amount','occurred_at','note'].includes(target.name)){
      this.refundDraft[target.name as keyof typeof this.refundDraft]=target.value;
    }
  }
  async submit(form:HTMLFormElement){
    if(this.task.disabled)return;
    const fields=new FormData(form);
    if(form.id==='card-month'){
      this.account=formText(fields,'account');this.month=formText(fields,'month');this.bill=null;this.csv=null;this.csvDraft=null;this.csvFile=null;
      await this.task.read(()=>api.portalCardStatement(this.account,this.month),data=>{this.bill=data;});
    }else if(form.id==='card-csv'&&this.bill){
      const file=this.csvFile??fields.get('csv'),{account,month}=this.bill;
      this.csv=null;this.csvDraft=null;
      await this.task.read(async()=>{
        if(!(file instanceof File)||!file.size||file.size>6500)throw new LedgerError('VALIDATION_ERROR','請選擇 6,500 bytes 以內的 CSV 或 TSV 檔案。',400);
        const bytes=await file.arrayBuffer();
        let text:string;
        try{text=new TextDecoder('utf-8',{fatal:true}).decode(bytes);}
        catch{
          try{text=new TextDecoder('big5',{fatal:true}).decode(bytes);}
          catch{throw new LedgerError('VALIDATION_ERROR','請使用 UTF-8 或 Big5 編碼的帳單。',400);}
        }
        return {text,plan:await api.portalCardPreview({account,month,csv:text,mapping:null})};
      },({text,plan})=>{
        this.csvFile=null;
        if('columns' in plan)this.csvDraft={text,columns:plan.columns,mapping:{}};
        else this.csv={text,plan,mapping:null};
      });
    }else if(form.id==='card-csv-mapping'&&this.bill&&this.csvDraft){
      const {account,month}=this.bill,draft=this.csvDraft;
      const mapping=Object.fromEntries(Object.keys(columnLabels).map(key=>[key,Number(formText(fields,key))])) as Mapping;
      draft.mapping=mapping;
      await this.task.read(async()=>{
        const plan=await api.portalCardPreview({account,month,csv:draft.text,mapping});
        if('columns' in plan)throw new LedgerError('VALIDATION_ERROR','請核對 CSV 欄位對應。',400);
        return plan;
      },plan=>{this.csv={text:draft.text,plan,mapping};this.csvDraft=null;});
    }else if(form.id.startsWith('card-match-')){
      await this.action('match',{line:Number(formText(fields,'line')),transaction:Number(formText(fields,'transaction'))});
    }else if(form.id==='card-refund'&&this.charge){
      const charge=this.charge;
      const stamp=formText(fields,'occurred_at');
      const request={charge_id:charge.id,expected_version:charge.version,amount:formText(fields,'amount'),
                     occurred_at:stamp+(stamp.length===16?':00':'')+'+08:00',note:formText(fields,'note').trim()||null,
                     idempotency_key:newIdempotencyKey()};
      await this.task.write(()=>api.portalCardRefund(request),result=>{
        this.charge=null;this.bill=null;this.csv=null;this.csvDraft=null;this.csvFile=null;this.task.status='已登記退款 #'+result.id+'。';this.changed();
      });
    }
  }
  async action(action:CardAction,extras:Record<string,unknown>={}){
    const bill=this.bill;
    if(!bill||this.task.disabled)return;
    const csv=this.csv;
    if(action==='import'&&!csv?.plan.replace_available)return;
    const command={account:bill.account,month:bill.month,idempotency_key:newIdempotencyKey(),
                   expected_revision:action==='import'?csv!.plan.proof:bill.revision,
                   ...(action==='import'?{csv:csv!.text,...(csv!.mapping?{mapping:csv!.mapping}:{})}:extras)};
    await this.task.write(()=>api.portalCardChange(action,command),result=>{
      this.bill=result;this.csv=null;this.csvDraft=null;
      this.task.status=action==='import'?'帳單明細已匯入。':'帳單已更新。';
    });
  }
  retry(){return this.task.retry();}
  closeRefund(){if(!this.task.busy&&!this.task.uncertain){this.charge=null;this.task.paint();}}

  render(online:boolean){
    if(!online)return '<section class="card"><p>連線後可讀取信用卡帳單。</p></section>';
    const disabled=this.task.disabled?'disabled':'';
    const dis=this.bill?.finalized?'disabled':disabled;
    const refund=this.charge?'<section class="card"><h2 class="h2">登記信用卡退款</h2>'+
      `<p>原刷卡 #${this.charge.id} · ${esc(this.charge.account.name)} · ${money(this.charge.amount.amount)}</p>
       <form id="card-refund" class="portal-edit"><fieldset ${disabled}>
       <label>退款金額<input class="in" name="amount" inputmode="decimal" required value="${esc(this.refundDraft.amount)}"></label>
       <label>退款日期時間（台北）<input class="in" name="occurred_at" type="datetime-local" required value="${esc(this.refundDraft.occurred_at)}"></label>
       <label>退款備註<input class="in" name="note" maxlength="500" value="${esc(this.refundDraft.note)}"></label>
       <button class="btn p">確認退款</button><button type="button" class="btn" data-a="card-close-refund">取消</button></fieldset></form></section>`:'';
    const status=`<p role="status">${esc(this.task.status)}</p>${this.task.uncertain?`<button class="btn" data-a="card-retry" ${this.task.busy?'disabled':''}>重試原帳單請求</button>`:''}`;
    const cards=this.cards?.cards??[];
    const picker=cards.length?`<form id="card-month" class="portal-edit"><fieldset ${disabled}>
       <label>信用卡<select class="in" name="account" required>${cards.map(card=>`<option value="${esc(card.id)}" ${card.id===this.account?'selected':''}>${esc(card.name)}${card.close_day===null?'（待設定結帳日）':''}</option>`).join('')}</select></label>
       <label>帳單月份<input class="in" type="month" name="month" required value="${esc(this.month)}"></label>
       <button class="btn">查詢帳單</button></fieldset></form>`:
      this.cards?'<p>請先到帳戶管理新增信用卡並設定結帳日。</p>':`<button class="btn" data-a="card-load" ${disabled}>讀取信用卡</button>`;
    return refund+`<section class="card"><h2 class="h2">信用卡帳單</h2>${status}${picker}</section>`+
      (this.bill?this.renderBill(this.bill,dis,disabled):'');
  }

  private renderBill(bill:CardStatement,disabled:string,commandDisabled:string){
    const s=bill.summary;
    const stats=[['刷卡',s.charge],['退款',s.refund],['週期內繳款',s.payment],
                 [s.open?'截至目前欠款':'結帳時欠款',s.due_amount],['結帳後已抵本期的繳款',s.paid_after_close],
                 ['結帳後已抵本期的退款',s.refunded_after_close],['本期剩餘',s.remaining],['目前帳戶溢繳',s.credit]];
    const preview=this.csv?.plan;
    const draft=this.csvDraft;
    const mapping=draft?`<form id="card-csv-mapping" class="portal-edit"><fieldset ${disabled}><legend>對應 CSV 欄位</legend>
      ${(Object.keys(columnLabels) as (keyof Mapping)[]).map(field=>`<label>${columnLabels[field]}<select class="in" name="${field}" required>
      <option value="">請選擇欄位</option>${draft.columns.map((label,index)=>`<option value="${index}" ${draft.mapping?.[field]===index?'selected':''}>${index+1} · ${esc(label)}</option>`).join('')}</select></label>`).join('')}
      <button class="btn">預覽欄位對應</button></fieldset></form>`:'';
    const importPlan=preview?`<h3>帳單匯入預覽</h3><ul class="portal-simple-list">${preview.rows.map(row=>
      `<li><div><b>${esc(row.name)}</b><small>${esc(row.date)} · ${kinds[row.kind]}${row.duplicate?' · 疑似重複':''}</small></div><span>${money(row.amount)}</span></li>`).join('')}</ul>
      ${preview.replace_available?`<button class="btn p" data-a="card-action" data-key="import" ${disabled}>確認匯入帳單</button>`:'<p>請先解除既有配對，再更換本期帳單。</p>'}`:'';
    return `<section class="card"><h2 class="h2">${esc(bill.month)} 結帳</h2><p>${esc(bill.start)} — ${esc(bill.end)} · 繳款期限 ${esc(bill.due??'未設定')}</p>
      <dl class="ios-detail-facts">${stats.map(([label,value])=>`<div><dt>${label}</dt><dd>${money(value)}</dd></div>`).join('')}</dl>
      ${s.due_amount===null?'<p>設定已核對的期初餘額後，才可推算欠款與應繳金額。</p>':''}</section>
      <section class="card"><h2 class="h2">電子帳單逐筆核對</h2>
      ${bill.finalized?'<p>已完成對帳</p>':`<form id="card-csv" class="portal-edit"><fieldset ${disabled}>
      <label>帳單 CSV<input class="in" type="file" name="csv" accept=".csv,.tsv,.txt,text/csv,text/tab-separated-values" ${this.csvFile?'':'required'}></label>
      ${this.csvFile?`<p>${esc(this.csvFile.name)}</p>`:''}
      <p class="sm mu">支援 UTF-8、Big5 的 CSV 或 TSV，以及西元或三碼民國日期。欄名可手動對應。刷卡金額為正，退款與繳款為負。</p>
      <button class="btn">預覽匯入帳單</button></fieldset></form>`}${mapping}${importPlan}
      ${bill.lines.length?`<p>對帳差額 ${money(bill.difference)}</p><ul class="portal-simple-list">${bill.lines.map(line=>this.renderLine(line,disabled)).join('')}</ul>`:''}
      ${bill.finalized?`<button class="btn" data-a="card-action" data-key="reopen" ${commandDisabled}>重新開啟對帳</button>`:
        bill.lines.length?`<button class="btn p" data-a="card-action" data-key="finalize" ${bill.can_finalize?disabled:'disabled'}>完成對帳</button>`:''}</section>`;
  }

  private renderLine(line:StatementLine,disabled:string){
    const action=(value:CardAction,label:string)=>`<button class="btn sm" data-a="card-action" data-key="${value}" data-id="${line.id}" ${disabled}>${label}</button>`;
    return `<li><div><b>${esc(line.name)} · ${money(line.amount)}</b><small>${esc(line.date)} · ${kinds[line.kind]} · ${states[line.state]}</small>
      ${line.matched!==null?`<small>帳本 #${line.matched}${line.match?' · '+money(line.match.amount):' · 找不到原紀錄'}</small>`+action('unmatch','解除配對'):
      line.state==='ignored'?action('unmatch','恢復核對'):
      `${line.candidates.length?`<form id="card-match-${line.id}" class="portal-edit"><input type="hidden" name="line" value="${line.id}"><label>帳本候選紀錄<select class="in" name="transaction" required ${disabled}>
      <option value="">請選擇</option>${line.candidates.map(item=>`<option value="${item.id}">${esc(item.date)} · ${esc(item.name)} · ${money(item.amount)} · #${item.id}</option>`).join('')}</select></label><button class="btn sm" ${disabled}>確認配對</button></form>`:'<small>附近日期沒有可配對紀錄</small>'}
      ${line.duplicate?action('ignore','略過重複明細'):''}`}</div></li>`;
  }
}
