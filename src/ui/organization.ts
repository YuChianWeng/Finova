import {api} from '../api/ledger';
import {LedgerError,newIdempotencyKey} from '../api/client';
import {esc} from '../lib/dom';

const actions={ 'category-merge':'合併分類',purge:'永久清理到期交易','bulk-undo':'復原批次分類或標籤' } as const;
type Action=keyof typeof actions;
type Inputs={action:Action;source:string;target:string};
export type OrganizationData={
  categories:{id:string;name:string;parent:string|null;kind:'income'|'expense';available:boolean}[];
  batches:{id:string;date:string;name:string;count:number}[];
};
export type OrganizationPreview={
  title:string;confirm:string;rows:{id:number;date:string;name:string;account:string;amount:string|null;kind:string;change?:string}[];
  refs:{type:string;name:string}[];blockers:string[];notice:string;proof:string;
};
type Request=Inputs&{confirmation:string;expected_preview:string;idempotency_key:string};

export class OrganizationPanel {
  private open=false;
  private busy=false;
  private data:OrganizationData|null=null;
  private plan:OrganizationPreview|null=null;
  private inputs:Inputs={action:'category-merge',source:'',target:''};
  private confirmation='';
  private pending:Request|null=null;
  private message='';
  private turn=0;
  private session=0;
  constructor(private canSend:()=>boolean,private paint:()=>void,private updated:()=>Promise<void>){}

  leave(){
    this.turn++;
    this.open=false;
    if(!this.pending)this.busy=false;
    this.data=null;
    this.plan=null;
    this.inputs={action:'category-merge',source:'',target:''};
    this.confirmation='';
    if(!this.pending)this.message='';
  }

  reset(){this.session++;this.pending=null;this.leave();}

  async show(){
    if(!this.canSend())return;
    if(this.open){
      if(!this.pending){this.leave();this.paint();}
      return;
    }
    this.open=true;
    this.paint();
    if(this.pending)return;
    await this.read();
  }

  private async read(){
    const turn=++this.turn;
    this.busy=true;this.paint();
    try{
      const data=await api.portalOrganization();
      if(turn===this.turn&&this.canSend())this.data=data;
    }catch(error){
      if(turn===this.turn)this.message=error instanceof LedgerError?error.message:'暫時無法載入整理資料。';
    }finally{
      if(turn===this.turn){this.busy=false;this.paint();}
    }
  }

  input(field:HTMLInputElement|HTMLSelectElement){
    if(this.busy||this.pending)return;
    if(field.form?.id==='organization-confirm'){
      this.confirmation=field.value;
      const button=field.form.querySelector('button');
      if(button)button.disabled=!this.canSend()||this.plan?.confirm!==this.confirmation;
      return;
    }
    if(field.form?.id!=='organization-preview')return;
    if(field.name==='action')this.inputs={action:field.value as Action,source:'',target:''};
    if(field.name==='source'){this.inputs.source=field.value;this.inputs.target='';}
    if(field.name==='target')this.inputs.target=field.value;
    this.plan=null;this.confirmation='';this.message='';this.paint();
  }

  async preview(){
    if(!this.canSend()||this.busy||this.pending)return;
    const turn=++this.turn,inputs={...this.inputs};
    this.busy=true;this.plan=null;this.confirmation='';this.message='';this.paint();
    try{
      const plan=await api.portalOrganizationPreview(inputs);
      if(turn===this.turn&&this.canSend())this.plan=plan;
    }catch(error){
      if(turn===this.turn)this.message=error instanceof LedgerError?error.message:'暫時無法取得預覽。';
    }finally{
      if(turn===this.turn){this.busy=false;this.paint();}
    }
  }

  async confirm(){
    if(!this.canSend()||this.busy||this.pending||!this.plan||this.plan.blockers.length||this.plan.confirm!==this.confirmation)return;
    this.pending={...this.inputs,confirmation:this.confirmation,expected_preview:this.plan.proof,idempotency_key:newIdempotencyKey()};
    await this.send();
  }

  async send(){
    if(!this.canSend()||this.busy||!this.pending)return;
    const session=this.session,request=this.pending;
    this.busy=true;this.paint();
    try{
      const result=await api.portalOrganizationConfirm(request);
      if(session!==this.session)return;
      if(!['updated','duplicate'].includes(result.status)||!Number.isSafeInteger(result.count))throw new Error('Unknown result');
      this.pending=null;this.plan=null;this.confirmation='';
      this.message=`已確認${actions[request.action]}完成，涉及 ${result.count} 筆交易。`;
      if(this.open&&this.canSend()){await this.updated();await this.read();}
    }catch(error){
      if(session!==this.session)return;
      if(!this.pending){this.message='整理已完成，請重新載入最新資料。';}
      else if(error instanceof LedgerError&&error.status>=400&&error.status<500){
        this.pending=null;this.plan=null;this.confirmation='';this.message=error.message;
      }else this.message='尚未確認結果，請重試原整理請求。';
    }finally{
      if(session===this.session){this.busy=false;this.paint();}
    }
  }

  render(online:boolean){
    if(!this.open)return `<section class="card"><button class="btn" data-a="organization-open" ${online?'':'disabled'}>帳務整理工具</button></section>`;
    const locked=this.busy||!!this.pending||!online;
    const {action,source,target}=this.inputs;
    const categories=this.data?.categories??[];
    const kind=categories.find(row=>row.id===source)?.kind;
    const select=(id:string,label:string,items:{id:string;name:string}[],value:string)=>
      `<label for="organization-${id}">${label}</label><select class="in" id="organization-${id}" name="${id}" required><option value="">請選擇</option>${items.map(item=>`<option value="${esc(item.id)}" ${item.id===value?'selected':''}>${esc(item.name)}</option>`).join('')}</select>`;
    const filters=action==='category-merge'?select('source','來源分類',categories,source)+select('target','目標分類',categories.filter(row=>row.id!==source&&row.kind===kind&&row.available),target):
      action==='bulk-undo'?select('source','批次操作',(this.data?.batches??[]).map(batch=>({id:batch.id,name:`${batch.date.slice(0,19).replace('T',' ')} · ${batch.name} · ${batch.count} 筆`})),source):'';
    const draft=this.plan;
    const preview=draft?`<section id="organization-plan" aria-label="帳務整理預覽"><h3>${esc(draft.title)}</h3><p>${esc(draft.notice)}</p><p>涉及 ${draft.rows.length} 筆交易</p>
      ${draft.rows.length?`<details open><summary>交易清單</summary><ul>${draft.rows.map(row=>`<li>${esc(row.date)} · ${esc(row.name)} · ${esc(row.account)}${row.amount===null?'':` · ${row.kind==='income'?'收入':'支出'} NT$ ${esc(row.amount)}`} · #${row.id}${row.change?`<div>${esc(row.change)}</div>`:''}</li>`).join('')}</ul></details>`:''}
      ${draft.refs.length?`<ul>${draft.refs.map(row=>`<li>${row.type==='rule'?'週期規則':'範本'} · ${esc(row.name)}</li>`).join('')}</ul>`:''}
      ${draft.blockers.length?`<ul role="alert">${draft.blockers.map(message=>`<li>${esc(message)}</li>`).join('')}</ul>`:`<form id="organization-confirm" class="portal-edit"><label>輸入「${esc(draft.confirm)}」確認<input class="in" autocomplete="off" value="${esc(this.confirmation)}" ${locked?'disabled':''}></label><button class="btn p" ${locked||this.confirmation!==draft.confirm?'disabled':''}>確認帳務整理</button></form>`}</section>`:'';
    return `<section class="card" aria-label="帳務整理工具"><h2 class="h2">帳務整理工具</h2>
      <button class="btn" data-a="organization-open" ${this.pending?'disabled':''}>關閉帳務整理</button>
      <p role="status">${esc(this.message)}</p>
      ${this.pending?`<button class="btn" data-a="organization-retry" ${this.busy||!online?'disabled':''}>重試原整理請求</button>`:''}
      ${this.data?`<form class="portal-edit" id="organization-preview"><fieldset ${locked?'disabled':''}><label for="organization-action">整理項目</label>
      <select class="in" id="organization-action" name="action">${Object.entries(actions).map(([id,label])=>`<option value="${id}" ${id===action?'selected':''}>${label}</option>`).join('')}</select>
      ${filters}<button class="btn">預覽帳務整理</button></fieldset></form>`:''}${preview}</section>`;
  }
}
