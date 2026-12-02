import {api} from '../api/ledger';
import {LedgerError,newIdempotencyKey} from '../api/client';
import {esc} from '../lib/dom';
import type {Catalog,Transaction} from '../types/ledger';

type Action='category'|'add-tag'|'remove-tag';
type Inputs={ids:number[];action:Action;value:string};
type Request=Inputs&{expected_preview:string;idempotency_key:string};
export type BulkPreview={proof:string;name:string;affected:number;rows:{id:number;date:string;name:string;category:string;changes:boolean}[]};
type Service=Pick<typeof api,'portalBulkPreview'|'portalBulkConfirm'>;
const labels:Record<Action,string>={category:'更換分類','add-tag':'加入標籤','remove-tag':'移除標籤'};
const MAX_SELECTION=50;

export class BulkEditor {
  open=false;
  private selected=new Set<number>();
  private action:Action='category';
  private value='';
  private plan:BulkPreview|null=null;
  private inputs:Inputs|null=null;
  private pending:Request|null=null;
  private busy=false;
  private previewing=false;
  private notice='';
  private generation=0;
  private turn=0;

  constructor(private hooks:{canSend:()=>boolean;paint:()=>void;updated:()=>Promise<void>},private service:Service=api){}

  leave(){
    this.turn++;
    this.previewing=false;
    this.selected.clear();
    this.plan=null;
    this.inputs=null;
    this.value='';
    if(!this.pending){this.open=false;this.notice='';}
  }

  reset(){
    this.generation++;
    this.pending=null;
    this.busy=false;
    this.action='category';
    this.leave();
  }

  toggle(){
    if(this.pending||this.busy)return;
    if(this.open)this.leave();else this.open=true;
    this.hooks.paint();
  }

  input(field:HTMLInputElement|HTMLSelectElement){
    if(field.form?.id!=='bulk-edit-form'||this.previewing||this.busy||this.pending)return;
    if(field.name==='action'){
      this.action=field.value as Action;
      this.value='';
      this.plan=null;
      this.inputs=null;
      this.hooks.paint();
      return;
    }
    if(field.name==='value')this.value=field.value;
    if(field instanceof HTMLInputElement&&field.name==='transaction'){
      const id=Number(field.value);
      if(field.checked&&this.selected.size===MAX_SELECTION&&!this.selected.has(id)){
        field.checked=false;
        return;
      }
      if(field.checked)this.selected.add(id);else this.selected.delete(id);
    }
    this.plan=null;
    this.inputs=null;
    document.querySelector('#bulk-edit-plan')?.remove();
    const count=document.querySelector('#bulk-edit-count');
    if(count)count.textContent=`已選 ${this.selected.size} 筆，最多 ${MAX_SELECTION} 筆。`;
  }

  async preview(){
    if(!this.hooks.canSend()||this.previewing||this.busy||this.pending)return;
    if(!this.selected.size||!this.value){this.notice='請勾選紀錄並選擇分類或標籤。';this.hooks.paint();return;}
    const inputs:Inputs={ids:[...this.selected],action:this.action,value:this.value};
    const turn=++this.turn;
    this.previewing=true;this.plan=null;this.notice='';this.hooks.paint();
    try{
      const plan=await this.service.portalBulkPreview(inputs);
      if(turn!==this.turn||!this.hooks.canSend())return;
      if(plan.rows.length!==inputs.ids.length||plan.rows.some((row,index)=>row.id!==inputs.ids[index]))throw new Error('Unexpected preview');
      this.plan=plan;this.inputs=inputs;
    }catch(error){
      if(turn===this.turn)this.notice=error instanceof LedgerError?error.message:'暫時無法預覽批次整理。';
    }finally{
      if(turn===this.turn){this.previewing=false;this.hooks.paint();}
    }
  }

  async confirm(){
    if(!this.hooks.canSend()||this.previewing||this.busy||this.pending||!this.plan?.affected||!this.inputs)return;
    this.pending={...this.inputs,expected_preview:this.plan.proof,idempotency_key:newIdempotencyKey()};
    await this.send();
  }

  async send(){
    if(!this.hooks.canSend()||this.busy||!this.pending)return;
    const request=this.pending,generation=this.generation;
    this.busy=true;this.notice='';this.hooks.paint();
    try{
      const reply=await this.service.portalBulkConfirm(request);
      if(generation!==this.generation)return;
      if(!['updated','duplicate'].includes(reply.status)||!reply.ids.length||reply.ids.some(id=>!request.ids.includes(id)))throw new Error('Unexpected confirmation');
      this.pending=null;this.leave();
      await this.hooks.updated();
      if(generation===this.generation){this.open=true;this.notice=`已確認更新 ${reply.ids.length} 筆紀錄。`;}
    }catch(error){
      if(generation!==this.generation)return;
      if(!this.pending)this.notice='批次更新已完成。請重新查詢最新結果。';
      else if(error instanceof LedgerError&&error.status>=400&&error.status<500){
        this.pending=null;this.inputs=null;this.plan=null;this.notice=error.message;
      }else this.notice='尚未確認結果，請使用原請求重試。';
    }finally{
      if(generation===this.generation){this.busy=false;this.hooks.paint();}
    }
  }

  render(rows:Transaction[],catalog:Catalog|null,disabled:boolean){
    const eligible=rows.filter(row=>['expense','income'].includes(row.type)&&!row.linked_fee&&row.category!==null);
    if(!eligible.length&&!this.pending&&!this.notice)return '';
    if(!this.open&&!this.pending)return `<button class="btn" data-a="bulk-edit-toggle" ${disabled?'disabled':''}>批次整理收支</button>`;
    const locked=disabled||this.busy||this.previewing||!!this.pending;
    const options=this.action==='category'
      ? (catalog?.categories??[]).filter(cat=>!cat.is_hidden&&cat.kind!=='system').flatMap(cat=>[
        [cat.category_key,cat.name,cat.kind==='income'?'收入':'支出'],
        ...cat.children.filter(child=>!child.is_hidden).map(child=>[child.category_key,`${cat.name} › ${child.name}`,cat.kind==='income'?'收入':'支出']),
      ])
      : (catalog?.tags??[]).map(tag=>[tag.tag_id,tag.name]);
    const rowsHtml=eligible.map(row=>`<label><input type="checkbox" name="transaction" value="${row.id}" ${this.selected.has(row.id)?'checked':''}>${esc(row.date)} · ${esc(row.merchant||'未命名')} · ${esc(row.account.name)} · ${row.type==='income'?'收入':'支出'} NT$ ${esc(row.amount.amount)}</label>`).join('');
    const selectedAction=labels[this.action];
    const plan=this.plan?`<section id="bulk-edit-plan" class="portal-preview" aria-label="批次整理確認預覽">
      <p>${selectedAction}：${esc(this.plan.name)}，會更新 ${this.plan.affected} 筆。</p>
      <ul>${this.plan.rows.map(row=>`<li>${esc(row.date)} · ${esc(row.name||'未命名')} · ${esc(row.category||'未分類')} · ${row.changes?'會更新':'已符合'}</li>`).join('')}</ul>
      <button class="btn p" data-a="bulk-edit-confirm" ${locked||!this.plan.affected?'disabled':''}>確認批次整理</button></section>`:'';
    return `<section class="card bulk-edit" aria-label="批次整理收支"><h3>批次整理收支</h3>
      <button class="btn" data-a="bulk-edit-toggle" ${this.pending?'disabled':''}>關閉批次整理</button>
      ${this.notice?`<p role="status">${esc(this.notice)}</p>`:''}
      ${this.pending&&!this.busy?`<button class="btn p" data-a="bulk-edit-retry" ${disabled?'disabled':''}>重試原批次請求</button>`:''}
      <form id="bulk-edit-form"><fieldset ${locked?'disabled':''}>
        <p id="bulk-edit-count">已選 ${this.selected.size} 筆，最多 ${MAX_SELECTION} 筆。</p>
        <div class="bulk-edit-rows">${rowsHtml}</div>
        <label for="bulk-operation">批次操作</label><select class="in" id="bulk-operation" name="action">${Object.entries(labels).map(([id,label])=>`<option value="${id}" ${id===this.action?'selected':''}>${label}</option>`).join('')}</select>
        <label for="bulk-value">${selectedAction}</label><select class="in" id="bulk-value" name="value" required><option value="">請選擇</option>${options.map(([id,label,kind])=>`<option value="${esc(id)}" ${id===this.value?'selected':''}>${kind?`[${kind}] `:''}${esc(label)}</option>`).join('')}</select>
        <button class="btn">預覽批次整理</button>
      </fieldset></form>${plan}</section>`;
  }
}
