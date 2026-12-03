import {api} from '../api/ledger';
import {LedgerError,newIdempotencyKey} from '../api/client';
import {esc} from '../lib/dom';
import {PortalCommand} from './portal-command';

const actions={ 'category-merge':'合併分類',purge:'永久清理到期交易','purge-groups':'永久清理到期整組交易','bulk-undo':'復原批次分類、標籤或專案' } as const;
type Action=keyof typeof actions;
type BudgetPolicy=''|'keep-target'|'use-source';
type Inputs={action:Action;source:string;target:string;budget_policy?:BudgetPolicy};
const referenceLabels:Record<string,string>={rule:'週期規則',template:'範本',child:'子分類',alias:'別名',budget:'預算',group:'交易組'};
export type OrganizationData={
  categories:{id:string;name:string;parent:string|null;kind:'income'|'expense';available:boolean}[];
  batches:{id:string;date:string;name:string;count:number}[];
  schedule?:{enabled:boolean;hour:number;revision:string;last:{at:string;groups:number;rows:number}|null};
};
export type OrganizationPreview={
  title:string;confirm:string;rows:{id:number;date:string;name:string;account:string;amount:string|null;currency?:string;kind:string;change?:string}[];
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
  private scheduleTask:PortalCommand;
  constructor(private canSend:()=>boolean,private paint:()=>void,private updated:()=>Promise<void>){
    this.scheduleTask=new PortalCommand(()=>this.open&&this.canSend(),this.paint);
  }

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

  reset(){this.session++;this.pending=null;this.scheduleTask.reset();this.leave();}

  schedule(form?:HTMLFormElement){
    if(!form)return this.scheduleTask.retry();
    if(this.busy||this.pending||!this.data?.schedule)return;
    const fields=new FormData(form),enabled=fields.has('enabled');
    const request={enabled,hour:Number(fields.get('hour')),confirmation:enabled?String(fields.get('confirmation')??'').trim():'',
      expected_revision:this.data.schedule.revision,idempotency_key:newIdempotencyKey()};
    return this.scheduleTask.write(async()=>{
      await api.portalTrashSchedule(request);
      return api.portalOrganization();
    },data=>{this.data=data;this.scheduleTask.status='排程已更新。';});
  }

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
    if(field.name==='source'){this.inputs.source=field.value;this.inputs.target='';delete this.inputs.budget_policy;}
    if(field.name==='target'){this.inputs.target=field.value;delete this.inputs.budget_policy;}
    if(field.name==='budget_policy')this.inputs.budget_policy=field.value as BudgetPolicy;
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
    const locked=this.busy||!!this.pending||!online||this.scheduleTask.busy||this.scheduleTask.uncertain;
    const {action,source,target,budget_policy}=this.inputs;
    const categories=this.data?.categories??[];
    const kind=categories.find(row=>row.id===source)?.kind;
    const select=(id:string,label:string,items:{id:string;name:string}[],value:string)=>
      `<label for="organization-${id}">${label}</label><select class="in" id="organization-${id}" name="${id}" required><option value="">請選擇</option>${items.map(item=>`<option value="${esc(item.id)}" ${item.id===value?'selected':''}>${esc(item.name)}</option>`).join('')}</select>`;
    const choices=`<label for="organization-budget-policy">重複預算處理方式</label><select id="organization-budget-policy" class="in" name="budget_policy">
      <option value="">發現重複時先停下</option><option value="keep-target" ${budget_policy==='keep-target'?'selected':''}>保留目標預算</option>
      <option value="use-source" ${budget_policy==='use-source'?'selected':''}>採用來源預算</option></select>`;
    const filters=action==='category-merge'?select('source','來源分類',categories,source)+select('target','目標分類',categories.filter(row=>row.id!==source&&row.kind===kind&&row.available),target)+choices:
      action==='bulk-undo'?select('source','批次操作',(this.data?.batches??[]).map(batch=>({id:batch.id,name:`${batch.date.slice(0,19).replace('T',' ')} · ${batch.name} · ${batch.count} 筆`})),source):'';
    const draft=this.plan;
    const preview=draft?`<section id="organization-plan" aria-label="帳務整理預覽"><h3>${esc(draft.title)}</h3><p>${esc(draft.notice)}</p><p>涉及 ${draft.rows.length} 筆交易</p>
      ${draft.rows.length?`<details open><summary>交易清單</summary><ul>${draft.rows.map(row=>`<li>${esc(row.date)} · ${esc(row.name)} · ${esc(row.account)}${row.amount===null?'':` · ${row.kind==='income'?'收入':'支出'} ${esc(row.currency==='TWD'||!row.currency?'NT$':row.currency)} ${esc(row.amount)}`} · #${row.id}${row.change?`<div>${esc(row.change)}</div>`:''}</li>`).join('')}</ul></details>`:''}
      ${draft.refs.length?`<ul>${draft.refs.map(row=>`<li>${esc(referenceLabels[row.type]??row.type)} · ${esc(row.name)}</li>`).join('')}</ul>`:''}
      ${draft.blockers.length?`<ul role="alert">${draft.blockers.map(message=>`<li>${esc(message)}</li>`).join('')}</ul>`:`<form id="organization-confirm" class="portal-edit"><label>輸入「${esc(draft.confirm)}」確認<input class="in" autocomplete="off" value="${esc(this.confirmation)}" ${locked?'disabled':''}></label><button class="btn p" ${locked||this.confirmation!==draft.confirm?'disabled':''}>確認帳務整理</button></form>`}</section>`:'';
    const schedule=this.data?.schedule;
    const scheduleForm=schedule?`<details class="card"><summary>整組到期清理排程</summary>
      <p>按台北時間每日清理已完整到期的帳戶刪除與轉帳組。啟用後到期資料將永久清除。</p>
      ${schedule.last?`<p>最近一次 ${esc(schedule.last.at.slice(0,16).replace('T',' '))} · ${schedule.last.groups} 組、${schedule.last.rows} 筆</p>`:''}
      <p role="status">${esc(this.scheduleTask.status)}</p>
      ${this.scheduleTask.uncertain?'<button class="btn" data-a="trash-schedule-retry">重試原排程設定</button>':''}
      <form class="portal-edit" id="trash-schedule-form"><fieldset ${locked?'disabled':''}>
      <label><input type="checkbox" name="enabled" ${schedule.enabled?'checked':''}> 啟用自動清理</label>
      <label>每日清理時間（時）<input class="in" name="hour" type="number" min="0" max="23" value="${schedule.hour}" required></label>
      <label>啟用時輸入「啟用到期清理」<input class="in" name="confirmation" autocomplete="off"></label>
      <button class="btn">儲存清理排程</button></fieldset></form></details>`:'';
    return `<section class="card" aria-label="帳務整理工具"><h2 class="h2">帳務整理工具</h2>
      <button class="btn" data-a="organization-open" ${this.pending?'disabled':''}>關閉帳務整理</button>
      <p role="status">${esc(this.message)}</p>
      ${this.pending?`<button class="btn" data-a="organization-retry" ${this.busy||!online?'disabled':''}>重試原整理請求</button>`:''}
      ${this.data?`<form class="portal-edit" id="organization-preview"><fieldset ${locked?'disabled':''}><label for="organization-action">整理項目</label>
      <select class="in" id="organization-action" name="action">${Object.entries(actions).map(([id,label])=>`<option value="${id}" ${id===action?'selected':''}>${label}</option>`).join('')}</select>
      ${filters}<button class="btn">預覽帳務整理</button></fieldset></form>`:''}${preview}</section>${scheduleForm}`;
  }
}
