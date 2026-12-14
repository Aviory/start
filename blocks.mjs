// Public header stream only. No addresses, signatures or transaction submission.
if (typeof WebSocket === 'undefined') process.exit(1);
const w=new WebSocket('wss://rpc-thorchain.rorcual.xyz/websocket');
let last=Date.now();
w.onopen=()=>w.send(JSON.stringify({jsonrpc:'2.0',method:'subscribe',id:'fin',params:{query:"tm.event='NewBlockHeader'"}}));
w.onmessage=event=>{
  if(typeof event.data!=='string'||event.data.length>131072)return;
  try{
    const h=JSON.parse(event.data).result?.data?.value?.header;
    if(h?.chain_id==='thorchain-1'&&/^[0-9]{7,11}$/.test(h.height)&&Number.isFinite(Date.parse(h.time))){
      last=Date.now();
      process.stdout.write(JSON.stringify([String(h.height),h.time])+'\n');
    }
  }catch{}
};
w.onerror=()=>process.exit(1);
w.onclose=()=>process.exit(0);
process.stdout.on('error',()=>process.exit(0));
process.stdin.resume();
process.stdin.on('end',()=>process.exit(0));
setInterval(()=>{if(Date.now()-last>19000)process.exit(1)},3000).unref();
