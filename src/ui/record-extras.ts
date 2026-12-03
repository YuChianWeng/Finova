import { api } from '../api/ledger';
import { LedgerError,newIdempotencyKey } from '../api/client';
import { esc } from '../lib/dom';
import { PortalCommand } from './portal-command';

export type RecordExtras={id:number;currency:string;revision:string;store:string|null;invoice:string|null;
  invoice_code:string|null;reward:string|null;photos:{id:string;label:string;bytes:number}[]};
type Action='edit'|'attachment'|'remove-attachment';

async function receiptImage(file:File){
  if(!['image/jpeg','image/png','image/webp','image/heic','image/heif'].includes(file.type)||file.size>12*1024*1024){
    throw new LedgerError('VALIDATION_ERROR','請選擇 12 MB 以內可讀的照片。',400);
  }
  const image=await createImageBitmap(file);
  try{
    const canvas=document.createElement('canvas'),ctx=canvas.getContext('2d');
    if(!ctx)throw new Error('Canvas unavailable');
    for(const edge of [1400,1050,800,600,450]){
      const ratio=Math.min(1,edge/Math.max(image.width,image.height));
      canvas.width=Math.max(1,Math.round(image.width*ratio));
      canvas.height=Math.max(1,Math.round(image.height*ratio));
      ctx.fillStyle='#fff';ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.drawImage(image,0,0,canvas.width,canvas.height);
      for(const quality of [.8,.65,.5]){
        const jpg=canvas.toDataURL('image/jpeg',quality);
        const prefix='data:image/jpeg;base64,';
        if(jpg.startsWith(prefix)&&jpg.length-prefix.length<=81920)return jpg.slice(prefix.length);
      }
    }
    throw new LedgerError('VALIDATION_ERROR','這張照片無法縮小，請先裁切收據範圍。',400);
  }finally{image.close();}
}

export class RecordExtrasPanel{
  private task:PortalCommand;
  private details:RecordExtras|null=null;
  private image:{id:string;data:string}|null=null;
  private turn=0;
  private compressing=false;
  private opened=false;
  private draft:Record<string,string>={};
  private photoDraft:File|null=null;

  constructor(canSend:()=>boolean,paint:()=>void){this.task=new PortalCommand(canSend,paint);}

  reset(){this.turn++;this.task.reset();this.details=null;this.image=null;this.opened=false;this.compressing=false;this.draft={};this.photoDraft=null;}

  show(id:number){
    this.opened=true;
    return this.task.read(()=>api.portalRecordExtras(id),data=>{this.details=data;this.draft={};});
  }
  retry(){return this.task.retry();}
  photo(id:string){
    if(!this.details)return;
    if(this.image?.id===id){this.image=null;this.task.paint();return;}
    const tx=this.details.id;
    return this.task.read(()=>api.portalReceiptPhoto(tx,id),image=>{this.image=image;});
  }
  remove(id:string){
    if(this.task.disabled||!window.confirm('移除這張收據照片？'))return;
    return this.write('remove-attachment',{photo:id});
  }
  input(field:HTMLInputElement){
    if(field.form?.id==='extras-edit')this.draft[field.name]=field.value;
    if(field.form?.id==='extras-attachment'&&field.name==='photo'){
      this.photoDraft=field.files?.[0]??null;
    }
  }

  async submit(form:HTMLFormElement){
    if(this.task.disabled||this.compressing||!this.details)return;
    const values=new FormData(form);
    if(form.id==='extras-edit'){
      const fields=Object.fromEntries(['store','invoice','invoice_code','reward'].map(field=>[field,String(values.get(field)??'').trim()||null]));
      return this.write('edit',fields);
    }
    const file=this.photoDraft??values.get('photo');
    if(!(file instanceof File)||!file.size)return;
    const turn=this.turn;
    this.compressing=true;this.task.paint();
    try{
      const data=await receiptImage(file);
      if(turn!==this.turn)return;
      this.compressing=false;
      await this.write('attachment',{data,label:file.name.slice(0,120)});
    }catch(error){if(turn===this.turn)this.task.status=error instanceof LedgerError?error.message:'無法讀取這張照片，請選擇 JPEG 或 PNG。';}
    finally{if(turn===this.turn){this.compressing=false;this.task.paint();}}
  }

  private write(action:Action,fields:Record<string,unknown>){
    if(!this.details)return;
    const {id,revision}=this.details;
    const request={...fields,id,expected_revision:revision,idempotency_key:newIdempotencyKey()};
    return this.task.write(async()=>{
      await api.portalRecordExtrasChange(action,request);
      return api.portalRecordExtras(id);
    },data=>{
      this.details=data;this.draft={};this.task.status='已儲存記帳資料。';
      if(action==='attachment')this.photoDraft=null;
      if(action==='remove-attachment')this.image=null;
    });
  }

  render(id:number,online:boolean){
    if(!online)return '';
    const data=this.details;
    if(!this.opened)return `<section class="card"><button class="btn" data-a="extras-show" data-id="${id}">商家、發票與收據</button></section>`;
    const disabled=this.task.disabled||this.compressing?'disabled':'';
    const status=`<p role="status">${esc(this.compressing?'正在縮小收據照片…':this.task.status)}</p>`;
    if(!data||data.id!==id)return `<section class="card">${status}<button class="btn" data-a="extras-show" data-id="${id}" ${disabled}>讀取記帳資料</button></section>`;
    const field=(name:keyof Pick<RecordExtras,'store'|'invoice'|'invoice_code'|'reward'>,label:string,length:number)=>
      `<label>${label}<input class="in" name="${name}" value="${esc(this.draft[name]??data[name]??'')}" maxlength="${length}"></label>`;
    const photos=data.photos.map(file=>`<li><div><b>${esc(file.label)}</b><small>${Math.ceil(file.bytes/1024)} KiB</small></div><div class="portal-actions">
      <button class="btn sm" data-a="extras-photo" data-id="${esc(file.id)}" ${disabled}>${this.image?.id===file.id?'收起照片':'查看照片'}</button>
      <button class="btn sm" data-a="extras-remove" data-id="${esc(file.id)}" ${disabled}>移除照片</button></div></li>`).join('');
    return `<section class="card"><h2 class="h2">商家、發票與收據</h2>${status}
      ${this.task.uncertain?`<button class="btn" data-a="extras-retry">重試原請求</button>`:''}
      <form class="portal-edit" id="extras-edit"><fieldset ${disabled}>
      ${field('store','商家',120)}${field('invoice','發票號碼',11)}${field('invoice_code','發票隨機碼',4)}${field('reward',`回饋金額（${esc(data.currency)}）`,25)}
      <button class="btn">儲存記帳資料</button></fieldset></form>
      <ul class="portal-simple-list">${photos}</ul>
      ${this.image?`<img alt="收據照片" style="max-width:100%;height:auto" src="data:image/jpeg;base64,${esc(this.image.data)}">`:''}
      ${data.photos.length<4?`<form class="portal-edit" id="extras-attachment"><fieldset ${disabled}>
          <label>收據照片<input class="in" type="file" name="photo" accept="image/*" ${this.photoDraft?'':'required'}></label>
          ${this.photoDraft?`<p>${esc(this.photoDraft.name)}</p>`:''}
          <button class="btn">儲存收據照片</button></fieldset></form>`:''}</section>`;
  }
}
