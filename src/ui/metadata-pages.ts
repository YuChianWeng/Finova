import {esc} from '../lib/dom';
export type MetaItem={id:string;name:string;revision:string;sort_order:number;kind?:'income'|'expense';parent_key?:string|null;is_hidden?:boolean};
export type Metadata={categories:MetaItem[];tags:MetaItem[]};
export function metadataPage(kind:'categories'|'tags',data:Metadata|null,draft:Record<string,string>|null,status:string,busy:boolean,uncertain:boolean,online:boolean,structureEnabled=false){
  const categories=kind==='categories',items=data?.[kind]??[],selected=items.find(x=>x.id===draft?.id);
  const parents=data?.categories.filter(c=>!c.parent_key&&!c.is_hidden&&c.kind===(draft?.kind??'expense'))??[];
  const structure=draft?.mode==='structure'&&selected;
  const hasChildren=items.some(item=>item.parent_key===selected?.id);
  const structureParents=parents.filter(p=>p.id!==selected?.id);
  const currentParent=items.find(p=>p.id===selected?.parent_key);
  const structureForm=structure?`<section class="card"><h2 class="h2">調整分類層級與排序</h2><p>${esc(selected.name)} · ${selected.kind==='income'?'收入':'支出'}</p>
  <p class="sm mu">變更主分類會影響歷史報表的分類歸組。交易仍使用原分類。</p>
  <form id="portal-metadata-form" class="portal-edit" ${busy||uncertain||!online?'inert':''}>
  <label for="metadata-structure-parent">主分類</label><select class="in" id="metadata-structure-parent" name="parent_key" ${hasChildren?'disabled':''}>
  <option value="">作為主分類</option>${structureParents.map(p=>`<option value="${esc(p.id)}" ${draft.parent_key===p.id?'selected':''}>${esc(p.name)}</option>`).join('')}
  ${currentParent&&!structureParents.some(p=>p.id===currentParent.id)?`<option value="${esc(currentParent.id)}" ${draft.parent_key===currentParent.id?'selected':''}>${esc(currentParent.name)}（目前主分類）</option>`:''}</select>
  ${hasChildren?'<p class="sm mu">有子分類的主分類可調整排序。</p>':''}
  <label for="metadata-order">排序（數字越小越靠前）</label><input class="in" id="metadata-order" name="sort_order" type="number" min="-9999" max="9999" step="1" value="${esc(draft.sort_order)}" required>
  <div class="portal-actions"><button class="btn p">儲存層級與排序</button><button class="btn" type="button" data-a="metadata-cancel">取消</button></div></form></section>`:'';
  const form=structure?structureForm:draft?`<section class="card"><h2 class="h2">${selected?'修改':'新增'}${categories?'分類':'標籤'}</h2><form id="portal-metadata-form" class="portal-edit" ${busy||uncertain||!online?'inert':''}>
    <label>名稱<input class="in" name="name" maxlength="40" value="${esc(draft.name??'')}" required></label>
    ${categories?!selected?`<label for="metadata-kind">類型</label><select id="metadata-kind" class="in" name="kind"><option value="expense" ${draft.kind!=='income'?'selected':''}>支出</option><option value="income" ${draft.kind==='income'?'selected':''}>收入</option></select><label for="metadata-parent">主分類</label><select id="metadata-parent" class="in" name="parent_key"><option value="">建立主分類</option>${parents.map(p=>`<option value="${esc(p.id)}" ${draft.parent_key===p.id?'selected':''}>${esc(p.name)}</option>`).join('')}</select>`:`<label><input type="checkbox" name="is_hidden" ${draft.is_hidden==='true'?'checked':''}> 隱藏（保留舊紀錄）</label>`:''}
    <div class="portal-actions"><button class="btn p" ${busy?'disabled':''}>儲存${categories?'分類':'標籤'}</button><button class="btn" type="button" data-a="metadata-cancel">取消</button></div></form>
    ${selected&&!categories?`<button class="btn" data-a="metadata-delete" ${busy||uncertain||!online?'disabled':''}>刪除此標籤</button><p class="xs mu">仍被紀錄、最近刪除或週期範本使用的標籤會保留。</p>`:''}</section>`:'';
  return `<section class="card"><a class="btn sm" href="/finance/settings">返回設定</a><h2 class="h2">${categories?'分類管理':'標籤管理'}</h2><p class="sm mu">${categories?'收入／支出最多兩層。隱藏主分類也會暫停其子分類供新增選用；舊明細與報表保留。':'標籤可用於新增及修改收支，每筆最多 10 個。'}</p><div class="portal-actions"><button class="btn p" data-a="metadata-new" ${busy||uncertain||!data||!online?'disabled':''}>新增${categories?'分類':'標籤'}</button><button class="btn" data-a="portal-retry" ${busy||!online?'disabled':''}>重新讀取</button></div><p role="status">${esc(status||(!online?'目前離線，請連線後管理。':!data?'正在讀取…':''))}</p>${uncertain?'<button class="btn" data-a="metadata-retry">重試原請求</button><p class="xs mu">結果尚未確認，保留相同內容及識別碼重試。</p>':''}</section>${form}
    <section class="card"><h2 class="h2">${categories?'全部可管理分類':'全部標籤'}</h2><ul class="portal-simple-list">${items.map(x=>`<li><div><b>${esc(x.name)}</b>${categories?`<small>${x.kind==='income'?'收入':'支出'}${x.parent_key?' · '+esc(items.find(p=>p.id===x.parent_key)?.name??'主分類')+' › 子分類':' · 主分類'}${x.is_hidden?' · 已隱藏':''}</small>`:''}</div><button class="btn sm" data-a="metadata-edit" data-key="${esc(x.id)}" ${busy||uncertain||!online?'disabled':''}>修改</button>${categories&&structureEnabled?`<button class="btn sm" data-a="metadata-structure" data-key="${esc(x.id)}" ${busy||uncertain||!online?'disabled':''}>調整層級與排序</button>`:''}</li>`).join('')}</ul>${data&&!items.length?'<p class="mu">目前沒有項目。</p>':''}</section>`;
}
