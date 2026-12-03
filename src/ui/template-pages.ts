import {esc} from '../lib/dom';
import {curInfo} from '../lib/money';
import type {Catalog} from '../types/ledger';
export type TemplateBody={type:'expense'|'income';amount:string|null;currency:string;account_key:string;category_key:string;merchant:string;note:string|null;tag_ids:string[];project_id?:string};
export type TemplateItem={id:string;name:string;template:TemplateBody;revision:string;available:boolean;unavailable_reason:string|null};
export type TemplateData={rows:TemplateItem[];limit:number};
export type TemplateDraft={id:string;name:string;template:TemplateBody;revision?:string};
export function templatePage(data:TemplateData|null,c:Catalog|null,draft:TemplateDraft|null,status:string,busy:boolean,uncertain:boolean,online:boolean){
 const disabled=busy||uncertain||!online;
 let form='';
 if(draft&&c){
  const t=draft.template,accounts=c.accounts.filter(a=>a.group!=='credit_card'),cats=c.categories.filter(x=>x.kind===t.type).flatMap(x=>[x,...x.children]);
  const projects=c.projects_active??[];
  const decimals=curInfo(t.currency).decimals;
  const opts=(items:{key:string;name:string}[],chosen:string)=>`<option value="">請選擇</option>${!items.some(x=>x.key===chosen)&&chosen?`<option value="${esc(chosen)}" selected>原選項目前無法新增，請重新選擇</option>`:''}${items.map(x=>`<option value="${esc(x.key)}" ${x.key===chosen?'selected':''}>${esc(x.name)}</option>`).join('')}`;
  form=`<section class="card"><h2 class="h2">${draft.revision?'修改':'新增'}常用範本</h2><form id="portal-template-form" class="portal-edit" ${disabled?'inert':''}>
  <label>範本名稱<input class="in" name="name" value="${esc(draft.name)}" maxlength="40" required></label>
  <label for="template-type">收支類型</label><select id="template-type" class="in" name="type"><option value="expense" ${t.type==='expense'?'selected':''}>支出</option><option value="income" ${t.type==='income'?'selected':''}>收入</option></select>
  <label>固定金額（留空則每次輸入）<input class="in" name="amount" inputmode="decimal" value="${esc(t.amount??'')}" pattern="[0-9]+${decimals?'(\\.[0-9]{1,'+decimals+'})?':''}"></label>
  <label for="template-account">帳戶</label><select id="template-account" class="in" name="account_key" required>${opts(accounts.map(a=>({key:a.account_key,name:a.name+' · '+a.currency})),t.account_key)}</select>
  <label for="template-category">分類</label><select id="template-category" class="in" name="category_key" required>${opts(cats.map(x=>({key:x.category_key,name:x.name})),t.category_key)}</select>
  ${t.type==='expense'&&(projects.length||t.project_id)?`<label for="template-project">專案（選填）</label>
    <select id="template-project" class="in" name="project_id">${opts(projects.map(p=>({key:p.project_id,name:p.name})),t.project_id??'')}</select>`:''}
  <label>名稱<input class="in" name="merchant" value="${esc(t.merchant)}" maxlength="120"></label><label>備註<textarea class="in" name="note" maxlength="500">${esc(t.note??'')}</textarea></label>
  <fieldset><legend>標籤（最多 10 個）</legend>${[...c.tags,...t.tag_ids.filter(id=>!c.tags.some(x=>x.tag_id===id)).map(id=>({tag_id:id,name:'已不存在的標籤，請取消'}))].map(x=>`<label><input type="checkbox" name="tag_ids" value="${esc(x.tag_id)}" ${t.tag_ids.includes(x.tag_id)?'checked':''}> ${esc(x.name)}</label>`).join('')}</fieldset>
  <div class="portal-actions"><button class="btn p" ${disabled?'disabled':''}>儲存範本</button><button type="button" class="btn" data-a="template-cancel" ${busy||uncertain?'disabled':''}>取消</button></div></form></section>`;
 }
 return `<section class="card"><a class="btn sm" href="/finance/settings">返回設定</a><h2 class="h2">常用記帳範本</h2><p class="sm mu">範本儲存在帳本設定，最多 ${data?.limit??50} 個。套用後先檢查表單，按儲存才會記帳；日期採當下台北日期與時間。</p><div class="portal-actions"><button class="btn p" data-a="template-new" ${disabled||!data||!c?'disabled':''}>新增範本</button><button class="btn" data-a="template-refresh" ${busy||!online?'disabled':''}>重新讀取範本</button></div><p role="status">${esc(status||(!online?'目前離線，範本管理須連線。':!data?'正在讀取範本…':''))}</p>${uncertain?'<p>儲存結果尚未確認，保留原內容與識別碼重試。</p><button class="btn" data-a="template-retry" '+(!online||busy?'disabled':'')+'>重試原範本請求</button>':''}</section>${form}
 <section class="card"><h2 class="h2">已儲存範本</h2><ul class="portal-simple-list">${(data?.rows??[]).map(x=>`<li><div><b>${esc(x.name)}</b><small>${x.template.type==='income'?'收入':'支出'} · ${x.template.amount===null?'每次輸入金額':esc(x.template.currency)+' '+esc(x.template.amount)}</small>${!x.available?`<small role="status">${esc(x.unavailable_reason??'請修改範本後再使用')}</small>`:''}<div class="portal-actions"><button class="btn sm" data-a="template-use" data-key="${esc(x.id)}" ${disabled||!x.available?'disabled':''}>套用</button><button class="btn sm" data-a="template-edit" data-key="${esc(x.id)}" ${disabled?'disabled':''}>修改</button><button class="btn sm" data-a="template-delete" data-key="${esc(x.id)}" ${disabled?'disabled':''}>刪除範本</button></div></div></li>`).join('')}</ul>${data&&!data.rows.length?'<p class="mu">還沒有範本，可從這裡新增，或將記帳表單／紀錄存成範本。</p>':''}</section>`;
}
