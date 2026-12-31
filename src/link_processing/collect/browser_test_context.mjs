// Fixed Chrome QA lifecycle. Page access remains in the ordinary mediator.
// Never copy cookies or inspect existing targets. Disconnect destroys this context.
import readline from 'node:readline';

let socket, context, stopped=false, sequence=0;
const pending=new Map();
const lines=readline.createInterface({input:process.stdin});
const emit=value=>process.stdout.write(JSON.stringify(value)+'\n');
const call=(method,params={})=>new Promise((resolve,reject)=>{
  const id=++sequence;
  const timer=setTimeout(()=>{pending.delete(id);reject(new Error());},10000);
  pending.set(id,{resolve,reject,timer});
  socket.send(JSON.stringify({id,method,params}));
});
async function stop() {
  if(stopped)return;
  stopped=true;
  let disposed=!context;
  try {if(context){await call('Target.disposeBrowserContext',{browserContextId:context});disposed=true;}}catch{}
  emit({status:disposed?'disposed':'cleanup-failed'});
  socket?.close();
  process.exit(disposed?0:1);
}
process.on('SIGTERM',stop);
process.on('SIGINT',stop);
setTimeout(stop,180000);
let started=false;
lines.on('line',async line=>{
  if(started){await stop();return;}
  started=true;
  try {
    if(line.length>4096)throw new Error();
    const input=JSON.parse(line), url=new URL(input.endpoint);
    if(Object.keys(input).join()!=='endpoint' || !['ws:','wss:'].includes(url.protocol) ||
       !['localhost','127.0.0.1','[::1]'].includes(url.hostname) || url.username || url.password ||
       !url.pathname.startsWith('/devtools/browser/'))throw new Error();
    socket=new WebSocket(url);
    socket.addEventListener('message',event=>{
      try {
        if(typeof event.data!=='string'||event.data.length>65536)throw new Error();
        const data=JSON.parse(event.data), request=pending.get(data.id);
        if(!request)return;
        pending.delete(data.id);clearTimeout(request.timer);
        if(data.error || !data.result || typeof data.result!=='object')request.reject(new Error());
        else request.resolve(data.result);
      }catch {socket.close();}
    });
    socket.addEventListener('error',()=>{});
    await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(new Error()),10000);
      socket.addEventListener('open',()=>{clearTimeout(timer);resolve();},{once:true});
      socket.addEventListener('error',()=>{clearTimeout(timer);reject(new Error());},{once:true});
    });
    const created=await call('Target.createBrowserContext',{disposeOnDetach:true});
    if(typeof created.browserContextId!=='string'||! /^[a-zA-Z0-9_-]{1,128}$/.test(created.browserContextId))throw new Error();
    context=created.browserContextId;
    const target=await call('Target.createTarget',{url:'about:blank',browserContextId:context});
    if(typeof target.targetId!=='string'||! /^[a-zA-Z0-9_-]{1,128}$/.test(target.targetId))throw new Error();
    emit({status:'created',target_id:target.targetId});
  }catch {emit({status:'unavailable'});await stop();}
});
lines.on('close',stop);
