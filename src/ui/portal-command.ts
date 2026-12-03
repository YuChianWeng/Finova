import { LedgerError } from '../api/client';

/** Keep an uncertain online mutation available for same-key retry until logout. */
export class PortalCommand {
  busy = false;
  status = '';
  private session = 0;
  private pending: (() => Promise<void>) | null = null;

  constructor(public canSend:()=>boolean, public paint:()=>void) {}

  get uncertain() { return this.pending !== null; }
  get disabled() { return this.busy || this.uncertain || !this.canSend(); }

  reset() {
    this.session++;
    this.pending=null;
    this.busy=false;
    this.status='';
  }

  async read<T>(request:()=>Promise<T>,apply:(value:T)=>void) {
    if(this.disabled)return;
    const session=this.session;
    this.busy=true;
    this.status='';
    this.paint();
    try {
      const result=await request();
      if(session===this.session)apply(result);
    } catch(error) {
      if(session===this.session)this.status=error instanceof LedgerError?error.message:'暫時無法讀取，請重試。';
    } finally {
      if(session===this.session){this.busy=false;this.paint();}
    }
  }

  async write<T>(request:()=>Promise<T>,apply:(value:T)=>void) {
    if(this.disabled)return;
    const session=this.session;
    this.pending=async()=>{
      const result=await request();
      if(session===this.session){this.pending=null;apply(result);}
    };
    await this.retry();
  }

  async retry() {
    if(this.busy||!this.pending||!this.canSend())return;
    const session=this.session;
    this.busy=true;
    this.status='';
    this.paint();
    try {
      await this.pending();
    } catch(error) {
      if(session!==this.session)return;
      if(error instanceof LedgerError&&error.status>=400&&error.status<500) {
        this.pending=null;
        this.status=error.message;
      } else this.status='尚未確認結果，可重試原請求。';
    } finally {
      if(session===this.session){this.busy=false;this.paint();}
    }
  }
}
