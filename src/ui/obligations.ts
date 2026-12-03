import {api} from '../api/ledger';
import {newIdempotencyKey} from '../api/client';
import {today,nowTime} from '../lib/dates';
import {esc} from '../lib/dom';
import {PortalCommand} from './portal-command';

export type ObligationsData={
  accounts:{id:string;name:string;currency:string}[];
  rows:{id:string;kind:'receivable'|'payable';name:string;counterparty:string;currency:string;due:string|null;
    amount:string;remaining:string;revision:string;outstanding:number;movements:{action:string;amount:string;at:string;key:string;reverses:string|null}[]}[];
};
type Action='open'|'settle'|'reverse';
type Fields=Record<string,string>;
const movements:Record<string,string>={open:'建立款項',settle:'結清',reverse:'沖回結清'};

export class ObligationsPanel{
  private task:PortalCommand;
  private data:ObligationsData|null=null;
  private draft:{action:Action;id:string;fields:Fields}|null=null;
  private selected:string|null=null;

  constructor(canSend:()=>boolean,paint:()=>void,private changed:()=>void){this.task=new PortalCommand(canSend,paint);}
  reset(){this.task.reset();this.data=null;this.draft=null;this.selected=null;}
  load(){return this.task.read(api.portalObligations,data=>{this.data=data;});}
  retry(){return this.task.retry();}

  open(action:Action,id:string){
    if(this.task.disabled)return;
    this.selected=id;
    this.draft={action,id,fields:{occurred_at:today()+'T'+nowTime(),kind:'receivable',account:'',amount:'',name:'',counterparty:'',due:''}};
    this.task.paint();
    document.getElementById('obligation-form')?.scrollIntoView({block:'center'});
  }
  cancel(){if(!this.task.disabled){this.draft=null;this.task.paint();}}
  input(field:HTMLInputElement|HTMLSelectElement){
    if(this.draft&&field.form?.id==='obligation-form')this.draft.fields[field.name]=field.value;
  }
  submit(form:HTMLFormElement){
    if(!this.draft||this.task.disabled)return;
    const {action,id}=this.draft;
    const fields=Object.fromEntries([...new FormData(form)].map(([key,value])=>[key,String(value)]));
    const date=fields.occurred_at;
    const entry=this.data?.rows.find(row=>row.id===id);
    if(action!=='open'&&!entry)return;
    const body={...fields,occurred_at:date+(date.length===16?':00':'')+'+08:00',idempotency_key:newIdempotencyKey(),
                ...(entry?{id,expected_revision:entry.revision}:{}),...(action==='open'?{due:fields.due||null}:{})};
    return this.task.write(async()=>{
      const result=await api.portalObligationChange(action,body);
      return {id:result.id,data:await api.portalObligations()};
    },({id,data})=>{this.selected=id;this.data=data;this.draft=null;this.task.status='款項已更新。';this.changed();});
  }
  render(online:boolean){
    if(!online)return '<section class="card"><p>連線後可查看應收應付。</p></section>';
    const disabled=this.task.disabled?'disabled':'';
    const rows=this.data?.rows??[];
    return `<section class="card"><h2 class="h2">應收應付</h2><div class="portal-actions">
      <button class="btn" data-a="obligation-open" data-action="open" ${disabled}>新增應收應付</button>
      <button class="btn" data-a="obligation-load" ${disabled}>重新讀取</button></div>
      <p role="status">${esc(this.task.status)}</p>${this.task.uncertain?'<button class="btn" data-a="obligation-retry">重試原款項操作</button>':''}</section>
      ${this.draft?this.renderForm(disabled):''}
      ${rows.map(row=>`<details class="card" ${this.selected===row.id?'open':''}><summary>${row.kind==='receivable'?'應收':'應付'} · ${esc(row.name)} · ${row.outstanding?'待結清':'已結清'}</summary>
        <p>${esc(row.counterparty)} · ${esc(row.currency)} ${esc(row.remaining)} ／ ${esc(row.amount)}${row.due?' · 到期 '+esc(row.due):''}</p>
        <ul class="portal-simple-list">${row.movements.map(move=>`<li><span>${esc(movements[move.action]??move.action)} · ${esc(move.at.slice(0,16).replace('T',' '))}</span><strong>${esc(row.currency)} ${esc(move.amount)}</strong></li>`).join('')}</ul>
        <div class="portal-actions">${row.outstanding?`<button class="btn" data-a="obligation-open" data-action="settle" data-id="${esc(row.id)}" ${disabled}>${row.kind==='receivable'?'登記收回':'登記付款'}</button>`:''}
        ${row.movements.some(move=>move.action==='settle'&&!row.movements.some(reverse=>reverse.reverses===move.key))?
          `<button class="btn" data-a="obligation-open" data-action="reverse" data-id="${esc(row.id)}" ${disabled}>沖回最近一筆結清</button>`:''}</div></details>`).join('')}`;
  }

  private renderForm(disabled:string){
    const {action,fields,id}=this.draft!;
    const row=this.data?.rows.find(item=>item.id===id);
    const state=(key:string)=>esc(fields[key]??'');
    const input=(key:string,label:string,extras='')=>`<label>${label}<input class="in" name="${key}" value="${state(key)}" ${extras}></label>`;
    const accounts=this.data?.accounts.filter(account=>!row||account.currency===row.currency)??[];
    return `<section class="card"><h3>${action==='open'?'新增款項':action==='settle'?'登記結清':'沖回最近一筆結清'}</h3>
      <form id="obligation-form" class="portal-edit"><fieldset ${disabled}>
      ${action==='open'?`<label>款項類型<select class="in" name="kind"><option value="receivable" ${fields.kind==='receivable'?'selected':''}>應收</option><option value="payable" ${fields.kind==='payable'?'selected':''}>應付</option></select></label>
        ${input('name','款項名稱','required maxlength="40"')}${input('counterparty','往來對象','required maxlength="40"')}${input('due','到期日','type="date"')}`:''}
      ${action!=='reverse'?`<label>實際收付帳戶<select class="in" name="account" required><option value="">請選擇</option>${accounts.map(account=>
        `<option value="${esc(account.id)}" ${fields.account===account.id?'selected':''}>${esc(account.name)} · ${esc(account.currency)}</option>`).join('')}</select></label>
        ${input('amount','原幣金額','required inputmode="decimal"')}`:'<p>依原收付帳戶新增一組反向轉帳。</p>'}
      ${input('occurred_at','日期時間（台北）','required type="datetime-local"')}
      <button class="btn p">確認${action==='open'?'建立':action==='settle'?'結清':'沖回'}</button>
      <button class="btn" type="button" data-a="obligation-cancel">取消</button></fieldset></form></section>`;
  }
}
