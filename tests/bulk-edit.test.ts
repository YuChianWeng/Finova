import {describe,expect,it,vi} from 'vitest';
import {BulkEditor} from '../src/ui/bulk-edit';
import type {TrashItem} from '../src/ui/portal-pages';

const trash=(id:number,type='expense'):TrashItem=>({
  id,type,merchant:'合成紀錄 '+id,date:'2026-12-02',amount:'1.25',currency:'TWD',
  deleted_at:'2026-12-02T00:00:00+08:00',purge_after:'2027-01-01T00:00:00+08:00',
});

describe('batch restore selection',()=>{
  it('builds a preview with at most 50 loaded IDs and skips transfer rows',async()=>{
    const portalBulkPreview=vi.fn(async (body:unknown)=>{
      const {ids}=body as {ids:number[]};
      return {proof:'a'.repeat(64),name:'',affected:ids.length,rows:ids.map(id=>({id,date:'2026-12-02',name:'合成',category:'餐飲',changes:true}))};
    });
    const editor=new BulkEditor({canSend:()=>true,paint:vi.fn(),updated:vi.fn().mockResolvedValue(undefined)},
      {portalBulkPreview,portalBulkConfirm:vi.fn()},true);
    editor.toggle();
    const rows=[...Array.from({length:51},(_,index)=>trash(index+1)),trash(99,'transfer')];
    const loaded={querySelectorAll:()=>rows.slice(0,51).map(item=>({value:String(item.id)}))} as unknown as HTMLFormElement;
    editor.selectLoaded(loaded,true);
    const text=editor.render(rows,null,false);
    expect(text).toContain('已選 50 筆');
    expect(text).not.toContain('value="99"');
    expect(text).not.toContain('id="bulk-value"');
    await editor.preview();
    expect(portalBulkPreview).toHaveBeenCalledWith({action:'restore',value:'',ids:rows.slice(0,50).map(r=>r.id)});
    expect(editor.render(rows,null,false)).toContain('確認批次復原');
    editor.selectLoaded(loaded,false);
    expect(editor.render(rows,null,false)).toContain('已選 0 筆');
  });
});
