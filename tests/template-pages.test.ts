import {expect,it} from 'vitest';
import {templatePage,type TemplateItem} from '../src/ui/template-pages';
import type {Catalog} from '../src/types/ledger';
const item:TemplateItem={id:'webtpl:fixture',name:'<script>',revision:'a'.repeat(64),available:false,unavailable_reason:'帳戶已封存',template:{type:'expense',amount:null,currency:'TWD',account_key:'archived',category_key:'hidden',merchant:'<img>',note:'<svg>',tag_ids:['missing']}};
const catalog={accounts:[],categories:[],tags:[]} as unknown as Catalog;
it('escapes templates and exposes invalid references without silently choosing replacements',()=>{
 const html=templatePage({rows:[item],limit:50},catalog,{...item},'',false,false,true);
 expect(html).toContain('&lt;script&gt;');expect(html).not.toContain('<img>');expect(html).toContain('value="archived" selected');expect(html).toContain('value="hidden" selected');expect(html).toContain('已不存在的標籤');expect(html).toContain('帳戶已封存');
 expect(html).toMatch(/data-a="template-use"[^>]*disabled/);expect(html).toContain('每次輸入金額');
});
it('freezes edits during uncertain acknowledgements and keeps exact retry visible',()=>{
 const html=templatePage({rows:[item],limit:50},catalog,{...item},'待確認',false,true,true);
 expect(html).toContain('class="portal-edit" inert');expect(html).toContain('data-a="template-retry"');expect(html).toContain('原內容與識別碼');
});
it('disables management and applying templates offline while keeping stored rows distinguishable from empty',()=>{
 const html=templatePage(null,catalog,null,'',false,false,false);expect(html).toContain('目前離線');expect(html).not.toContain('還沒有範本');
 const empty=templatePage({rows:[],limit:50},catalog,null,'',false,false,true);expect(empty).toContain('還沒有範本');expect(empty).toContain('按儲存才會記帳');
});
