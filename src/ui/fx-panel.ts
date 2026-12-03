import { api } from '../api/ledger';
import { newIdempotencyKey } from '../api/client';
import { nowTime, today } from '../lib/dates';
import { esc } from '../lib/dom';
import { fmt } from '../lib/money';
import type { Catalog, CreateTransferRequest } from '../types/ledger';
import { PortalCommand } from './portal-command';

type Account={id:string;name:string;currency:string;decimals:number;balance:string|null};
export type FxData={accounts:Account[];currencies:{code:string;decimals:number}[]};
export type FxQuote={proof:string;from:string;to:string;currency_out:string;currency_in:string;amount_out:string;amount_in:string;fee:string|null;rate:string};
const field=(data:FormData,key:string)=>String(data.get(key)??'');
const emptyTransfer=()=>({from_account_key:'',to_account_key:'',amount_out:'',amount_in:'',
                          occurred_at:today()+'T'+nowTime(),note:'',fee:'',category:''});

export class FxPanel {
  private task:PortalCommand;
  private data:FxData|null=null;
  private quote:{body:CreateTransferRequest;result:FxQuote}|null=null;
  private transfer=emptyTransfer();
  private account={name:'',currency:'',opening_date:'',opening:''};

  constructor(canSend:()=>boolean,paint:()=>void,private refreshLedger:()=>void) {
    this.task=new PortalCommand(canSend,paint);
  }

  reset(){
    this.task.reset();this.data=null;this.quote=null;this.transfer=emptyTransfer();
    this.account={name:'',currency:'',opening_date:'',opening:''};
  }
  load(preserveStatus=false){
    const status=preserveStatus?this.task.status:'';
    return this.task.read(api.portalFx,data=>{this.data=data;this.task.status=status;});
  }
  async retry(){await this.task.retry();if(!this.data&&!this.task.uncertain)await this.load(true);}
  cancelQuote(){if(!this.task.disabled){this.quote=null;this.task.paint();}}
  input(input:HTMLInputElement){
    const id=input.form?.id;
    if(id==='fx-transfer'&&Object.hasOwn(this.transfer,input.name))
      this.transfer[input.name as keyof typeof this.transfer]=input.value;
    if(id==='fx-account'&&Object.hasOwn(this.account,input.name))
      this.account[input.name as keyof typeof this.account]=input.value;
  }
  async submit(form:HTMLFormElement){
    if(this.task.disabled)return;
    const data=new FormData(form);
    if(form.id==='fx-transfer'){
      const stamp=field(data,'occurred_at');
      const body:CreateTransferRequest={type:'transfer',idempotency_key:newIdempotencyKey(),
        from_account_key:field(data,'from_account_key'),to_account_key:field(data,'to_account_key'),
        amount_out:field(data,'amount_out'),amount_in:field(data,'amount_in'),
        occurred_at:stamp+(stamp.length===16?':00':'')+'+08:00',note:field(data,'note').trim()||null,
        fee:field(data,'fee')?{amount:field(data,'fee'),category_key:field(data,'category')}:null};
      await this.task.read(()=>api.portalFxPreview(body),result=>{this.quote={body,result};});
    }else if(form.id==='fx-account'){
      const body={idempotency_key:newIdempotencyKey(),name:field(data,'name'),currency:field(data,'currency'),
        opening_date:field(data,'opening_date')||null,opening:field(data,'opening')||null};
      await this.task.write(()=>api.portalFxAccount(body),()=>{
        this.account={name:'',currency:'',opening_date:'',opening:''};
        this.task.status='已新增外幣帳戶。';this.data=null;
      });
      if(!this.data)await this.load(true);
    }
  }
  async confirm(){
    const draft=this.quote;
    if(!draft||this.task.disabled)return;
    const request={transfer:draft.body,expected_preview:draft.result.proof};
    await this.task.write(()=>api.portalFxConfirm(request),()=>{
      this.quote=null;this.transfer=emptyTransfer();this.data=null;
      this.task.status='跨幣別轉帳已入帳。';this.refreshLedger();
    });
    if(!this.data)await this.load(true);
  }

  render(online:boolean,catalog:Catalog|null){
    if(!online)return '<section class="card"><p>連線後可讀取外幣帳戶及預覽轉帳。</p></section>';
    const disabled=this.task.disabled?'disabled':'';
    const balances=this.data?.accounts??[];
    const list=`<section class="card"><h2 class="h2">原幣帳戶餘額</h2>
      <p role="status">${esc(this.task.status)}</p>${this.task.uncertain?`<button class="btn" data-a="fx-retry" ${this.task.busy?'disabled':''}>重試原轉帳請求</button>`:''}
      <ul class="portal-simple-list">${balances.map(a=>`<li><b>${esc(a.name)} · ${esc(a.currency)}</b><span>${a.balance===null?'期初或金額待核對':esc(fmt(a.balance,a.currency))}</span></li>`).join('')}</ul>
      <button class="btn" data-a="fx-load" ${disabled}>重新讀取外幣帳戶</button></section>`;
    if(!this.data)return list;
    const currencies=this.data.currencies;
    const open=`<details class="card"><summary>新增外幣銀行帳戶</summary>
      <form id="fx-account" class="portal-edit"><fieldset ${disabled}>
      <label>帳戶名稱<input class="in" name="name" maxlength="40" required value="${esc(this.account.name)}"></label>
      <label>幣別<select class="in" name="currency" required><option value="">請選擇幣別</option>${currencies.map(c=>`<option value="${esc(c.code)}" ${c.code===this.account.currency?'selected':''}>${esc(c.code)}</option>`).join('')}</select></label>
      <label>已核對期初日期<input class="in" type="date" name="opening_date" value="${esc(this.account.opening_date)}"></label>
      <label>已核對期初金額<input class="in" name="opening" inputmode="decimal" value="${esc(this.account.opening)}"></label>
      <button class="btn">新增外幣帳戶</button></fieldset></form></details>`;
    if(new Set(balances.map(a=>a.currency)).size<2)return list+'<section class="card"><p>請先新增外幣帳戶，再進行跨幣別轉帳。</p></section>'+open;
    const quote=this.quote?.result;
    if(quote){
      return list+`<section class="card" aria-label="跨幣別轉帳預覽"><h2 class="h2">跨幣別轉帳預覽</h2>
        <dl class="ios-detail-facts"><div><dt>轉出 · ${esc(quote.from)}</dt><dd>${esc(quote.amount_out)} ${esc(quote.currency_out)}</dd></div>
          <div><dt>轉入 · ${esc(quote.to)}</dt><dd>${esc(quote.amount_in)} ${esc(quote.currency_in)}</dd></div>
          <div><dt>另計手續費</dt><dd>${quote.fee?`${esc(quote.fee)} ${esc(quote.currency_out)}`:'無'}</dd></div>
          <div><dt>每 1 ${esc(quote.currency_out)} 換得</dt><dd>${esc(quote.rate)} ${esc(quote.currency_in)}</dd></div></dl>
        <button class="btn p" data-a="fx-confirm" ${disabled}>確認跨幣別轉帳</button>
        <button class="btn" data-a="fx-cancel" ${disabled}>修改輸入</button></section>`;
    }
    const accounts=(value:string)=>'<option value="">請選擇帳戶</option>'+balances.map(a=>
      `<option value="${esc(a.id)}" ${a.id===value?'selected':''}>${esc(a.name)} · ${esc(a.currency)}</option>`).join('');
    const categories=catalog?.categories.filter(c=>c.kind==='expense').flatMap(c=>[c,...c.children])??[];
    return list+`<section class="card"><h2 class="h2">跨幣別轉帳</h2>
      <form id="fx-transfer" class="portal-edit"><fieldset ${disabled}>
      <label>轉出帳戶<select class="in" name="from_account_key" required>${accounts(this.transfer.from_account_key)}</select></label>
      <label>實際轉出金額<input class="in" name="amount_out" inputmode="decimal" required value="${esc(this.transfer.amount_out)}"></label>
      <label>轉入帳戶<select class="in" name="to_account_key" required>${accounts(this.transfer.to_account_key)}</select></label>
      <label>實際轉入金額<input class="in" name="amount_in" inputmode="decimal" required value="${esc(this.transfer.amount_in)}"></label>
      <label>轉出幣別手續費<input class="in" name="fee" inputmode="decimal" value="${esc(this.transfer.fee)}"></label>
      <label>手續費分類<select class="in" name="category"><option value="">請選擇分類</option>${categories.map(c=>`<option value="${esc(c.category_key)}" ${c.category_key===this.transfer.category?'selected':''}>${esc(c.name)}</option>`).join('')}</select></label>
      <label>日期時間（台北）<input class="in" type="datetime-local" name="occurred_at" required value="${esc(this.transfer.occurred_at)}"></label>
      <label>備註<input class="in" name="note" maxlength="500" value="${esc(this.transfer.note)}"></label>
      <button class="btn p">預覽跨幣別轉帳</button></fieldset></form></section>`+open;
  }
}
