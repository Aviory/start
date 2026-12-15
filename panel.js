'use strict';
// FIN can match a crossed book. Check both prices and the server's
// classification, then require the independent quote and final verification.
function validBook(r){
  const price=x=>(typeof x==='string'||typeof x==='number')&&Number.isFinite(+x)&&+x>0;
  return price(r?.bid)&&price(r?.ask)&&r.crossed===(+r.bid>=+r.ask);
}

const WATCH=document.documentElement.dataset.watch||"";
let qty=5000;
const CONTRACT='thor17cawwg2lsnvcne69fek6nsqkf8snma6gc5ccceshul86rl0u3q4s5l5d0a';
const CHAIN='thorchain-1', U=100000000;
const $=id=>document.getElementById(id);
const fmt=(n,d=2)=>Number(n).toLocaleString('ru-RU',{minimumFractionDigits:d,maximumFractionDigits:d});
const dollars=(n,d=2)=>'$'+fmt(n,d);
const ensure=(ok,msg)=>{if(!ok)throw Error(msg)};
const encoder=new TextEncoder();
const join=(...a)=>Uint8Array.from(a.flatMap(x=>Array.from(x)));
function varint(n){
  let q=BigInt(n),a=[];
  ensure(q>=0n && q<1n<<64n,'Некорректное unsigned число');
  do{a.push(Number(q&127n)|(q>=128n?128:0));q>>=7n}while(q);
  return a;
}
const integral=(tag,n)=>BigInt(n)===0n?[]:[...varint(8*tag),...varint(n)];
function field(tag,value){
  const raw=typeof value==='string'?encoder.encode(value):value;
  return join(varint(8*tag+2),varint(raw.length),raw);
}
const any=(type,value)=>join(field(1,type),field(2,value));
const bytes64=s=>Uint8Array.from(atob(s),c=>c.charCodeAt(0));
const hex=buf=>Array.from(buf,x=>x.toString(16).padStart(2,'0')).join('').toUpperCase();
function signedMin(r){
  const base=Math.ceil(r.limit/U)*U;
  return $('tight').checked?Math.max(base,Math.ceil(r.out*995/1000)):base;
}
function direct(r,key,index=0){
  ensure(WATCH&&[1,3].includes(r.count)&&index>=0&&index<r.count&&(r.count===1||qty===5000),"Неверная очередь");
  ensure([5000,10000].includes(r.amount) && r.amount===qty && r.address===key.bech32Address && r.address===WATCH && fullBalance(r,qty),'Сумма или адрес изменились');
  ensure(Number.isSafeInteger(r.minimum)&&r.minimum>r.amount*11000000&&r.minimum<=r.out,'Минимум вне допустимого диапазона');
  ensure(r.expires===r.block+TERM[r.term] && Number.isSafeInteger(r.block),'Неверный срок');
  ensure(key.pubKey.length===33 && [2,3].includes(key.pubKey[0]) && (!r.pub||hex(key.pubKey)===hex(bytes64(r.pub))),'Публичный ключ не совпадает');
  const coin=join(field(1,'x/ruji'),field(2,String(r.amount*U)));
  const msg=JSON.stringify({swap:{min_return:String(r.minimum),to:null,callback:null}});
  const exec=join(field(1,r.address),field(2,CONTRACT),field(3,msg),field(5,coin));
  const body=join(field(1,index===1?nativeBuy(key):any('/cosmwasm.wasm.v1.MsgExecuteContract',exec)),integral(3,r.expires));
  const pk=any('/cosmos.crypto.secp256k1.PubKey',field(1,key.pubKey));
  const signer=join(field(1,pk),field(2,field(1,integral(1,1))),integral(3,BigInt(r.sequence)+BigInt(index)));
  const auth=join(field(1,signer),field(2,integral(2,10000000)));
  return {chainId:CHAIN,bodyBytes:body,authInfoBytes:auth,accountNumber:BigInt(r.account)};
}
function rawFromResponse(doc,result){
  const signed=result.signed;
  ensure(signed.chainId===CHAIN && String(signed.accountNumber)===String(doc.accountNumber)
    && hex(signed.bodyBytes)===hex(doc.bodyBytes) && hex(signed.authInfoBytes)===hex(doc.authInfoBytes),
    'Keplr изменил параметры операции. Отправка отменена.');
  const sig=bytes64(result.signature.signature);
  ensure(sig.length===64,'Неверная длина подписи');
  return join(field(1,doc.bodyBytes),field(2,doc.authInfoBytes),field(3,sig));
}
const BUDGET=490*U, LOT=5000*U, TERM={short:30,long:72000};
const SWAPMEMO='=:THOR.RUJI:'+WATCH+':500000000000/0/1';
const WALLET_BYTES=document.documentElement.dataset.raw||"";
$('walletPanel').hidden=$('orders').hidden=!WATCH;
$('publicOnly').hidden=!!WATCH;
$('gatewallet').hidden=!WATCH;
$('buyMemo').textContent=WATCH?SWAPMEMO:"";
const note=s=>{$('note').textContent=s};
const errText=e=>String(e?.message||'Операция отклонена').slice(0,160);
let snapshot=null,plan=null,pending=null,attempted=false,busy=false,checking=false,armed=false,epoch=0,endAt=0,lastTry=0,step=0;
const queue=[];
const buyer=()=>step===1;
const ready=()=>plan&&queue.length===plan.count;
function controls(){
  const frozen=busy||!!plan||attempted;
  for(const n of [5000,10000])$('sel'+n).disabled=frozen||!snapshot||!!WATCH&&!fullBalance(snapshot,n);
  const missing=!fullBalance(snapshot,qty)||snapshot.wallet.rune<.2*U;
  $('prepare').disabled=frozen||missing||!snapshot?.priceOK||!validBook(snapshot)||snapshot.out<signedMin(snapshot);
  $('sign').disabled=missing||attempted||busy||!plan||ready()||!snapshot||snapshot.out<plan.minimum||snapshot.floor>plan.minimum;
  for(const k of ['tight','long','multi','background'])$(k).disabled=frozen;
  if(qty!==5000){$('multi').checked=false;$('multi').disabled=true}
  $('cancel').disabled=!busy&&!plan;
  $('confirm').hidden=!ready()||armed||attempted;
  $('arm').disabled=missing||!ready()||armed||attempted||!$('agree').checked||!snapshot;
  $('sign').textContent=plan?.count===3?'Подписать 3 операции по очереди':'Подписать в Keplr';
  $('mode').textContent=attempted?'ОСТАНОВЛЕНО':pending?'ЖДУ ЗАЧИСЛЕНИЕ':armed?'ОЖИДАНИЕ · ШАГ '+(step+1)+' / '+plan.count:ready()?'ПОДПИСАНО':plan?'СВЕРКА':'НАБЛЮДЕНИЕ';
}
function clearPlan(text){
  if(!plan&&!busy)return;
  epoch++;armed=false;busy=false;plan=null;pending=null;
  for(const raw of queue)raw?.fill(0);
  queue.length=0;
  attempted=!!$('hashes').childElementCount;
  step=0;
  $('agree').checked=false;$('signed').textContent='';$('account').textContent='';$('consent').textContent='';
  note(text);controls();eventLine(text);
}
function matches(p,r,buy){
  if(!(r&&r.watch===WATCH&&r.open&&r.flags?.length===0&&validBook(r)&&r.block>=p.block&&r.block<=p.expires-2&&
       r.wallet?.rune>=.2*U&&r.amount===p.amount))return false;
  if(buy)return p.count===3&&p.amount===5000&&r.wallet.stable>=BUDGET&&r.buyOK===true&&
       Number(r.buyCost)>0&&Number(r.buyCost)<=500&&r.cycle?.block===r.block&&r.cycle.qty>=LOT;
  return fullBalance(r,p.amount)&&r.priceOK&&r.out>=p.minimum&&r.floor<=p.minimum&&Number(r.net)/r.amount>.11;
}
function signalOK(r){
  return pulseValue?.live&&pulseValue.nodes===2&&pulseValue.fin&&pulseValue.eth&&pulseValue.exit&&
         pulseValue.block===r?.block&&Date.now()-lastSignal<3200;
}
async function request(path,address,side='sell',txid=''){
  const options={cache:'no-store',referrerPolicy:'no-referrer',headers:{'X-FIN':'view'}};
  if(path==='state'&&snapshot)options.headers['X-Block']=String(snapshot.block);
  if(address){
    ensure(WATCH&&address===WATCH,'Доступно только наблюдение');
    options.method='POST';
    options.body=JSON.stringify(txid?{address,side,txid}:{address,amount:qty,term:plan?.term||($('long').checked?'long':'short'),side});
    options.headers['Content-Type']='application/json'
  }
  options.signal=AbortSignal.timeout(path==='state'||path==='pulse'?3800:12000);
  const r=await fetch(path,options);
  ensure(r.ok,'Сервер недоступен');
  const val=await r.json();
  ensure(!val.error,val.error);
  return val;
}
function nativeBuy(key){
  ensure(key.address?.length===20&&hex(key.address)===WALLET_BYTES,'Проверьте адрес отправителя обмена');
  const asset=join(field(1,'ETH'),field(2,'USDC-0XA0B86991C6218B36C1D19D4A2E9EB0CE3606EB48'),field(3,'USDC'),integral(6,1));
  const coin=join(field(1,asset),field(2,String(BUDGET)));
  return any('/types.MsgDeposit',join(field(1,coin),field(2,SWAPMEMO),field(3,key.address)));
}
const clockText=()=>new Date().toLocaleTimeString('ru-RU',{hour12:false});
const signedDollar=x=>x==null?'—':(+x>=0?'+':'−')+dollars(Math.abs(+x));
function eventLine(text){
  const el=document.createElement('p');el.textContent=clockText()+'  ·  '+text;
  $('events').prepend(el);
  while($('events').childElementCount>8)$('events').lastElementChild.remove();
}
let lastGate=null,sound=null;
function tone(){
  if(!sound)return;
  for(const [f,d] of [[660,0],[880,.17]]){
    const g=sound.createGain(),o=sound.createOscillator(),t=sound.currentTime+d;
    o.frequency.value=f;g.gain.setValueAtTime(.075,t);g.gain.exponentialRampToValueAtTime(.001,t+.18);
    o.connect(g);g.connect(sound.destination);o.start(t);o.stop(t+.2);
  }
}
$('alarm').onclick=async()=>{
  try{
    if(sound){await sound.close();sound=null}
    else{sound=new AudioContext();await sound.resume();tone()}
    $('alarm').setAttribute('aria-pressed',String(!!sound));$('alarm').textContent=sound?'Звук включён':'Включить звук';
    eventLine(sound?'Звук при смене ограничений включён':'Звук выключен');
  }catch{sound=null;eventLine('Браузер не разрешил воспроизвести звук')}
};
const fullBalance=(r,q)=>!!WATCH&&r?.watch===WATCH&&Number.isSafeInteger(r?.wallet?.ruji)&&r.wallet.ruji>=q*U;
function gate(id,ok,hint){$(id).className=ok?'good':'warn';$(id).textContent=hint+' · '+(ok?'да':'нет')}

function putRow(id,values,bad){
  const row=document.createElement('tr');
  for(const v of values){const td=document.createElement('td');td.textContent=v;row.append(td)}
  if(bad)row.className='warn';
  $(id).append(row);
}
function routes(r){
  const s=r.routes;
  $('books').replaceChildren();$('routes').replaceChildren();
  $('routeTime').textContent=s?'Блок '+fmt(s.block,0)+' · '+(r.open?'только расчёт':'торги ограничены'):'Сверка симуляций…';
  $('tri').textContent=s?'Треугольники FIN · '+s.via.length+' из 12':'Треугольники FIN';
  $('runePrice').textContent=s?.runeUSD?dollars(s.runeUSD)+' · '+dollars(s.runeUSD/5000,5)+' за RUJI':'—';
  const gain=s?.native/U-5000;
  $('runeBack').textContent=s?.native?fmt(s.native/U)+' RUJI  ('+(gain>0?'+':'')+fmt(gain)+')':'—';
  $('runeBack').className=gain<0?'warn':'';
  if(!s)return;
  for(const [a,n] of Object.entries(s.direct)){
    const mid=a==='USDC'?n:s.via.find(v=>v.a===a&&v.b==='USDC')?.mid;
    const bad=!n||s.bad.includes('RUJI_'+a);
    putRow('books',[a,n?fmt(n/U,a==='BTC'?8:3)+' '+a:'—',bad?'Пересечён / нет данных':'Без пересечения',mid?fmt(mid/U)+' USDC':'—'],bad);
  }
  for(const x of s.via){
    putRow('routes',['RUJI → '+x.a+' → '+x.b+' → RUJI',fmt(x.out/U), (x.out>5000*U?'+':'')+fmt(x.out/U-5000), x.bad.length?'Проверить · '+x.bad.join(', '):'Без пересечения'],!!x.bad.length)
  }
}
function render(r){
  if(r.routes||!pulseValue?.routes)routes(r);
  $('extension').textContent=WATCH&&window.keplr?.signDirect&&window.keplr?.sendTx?'Keplr доступен · THORChain':'Keplr не обнаружен · THORChain';
  $('height').textContent='Блок '+fmt(r.block,0);
  $('time').textContent=(r.via||'HTTP')+' · '+clockText();
  $('latency').textContent=r.latency!=null?fmt(r.latency,0)+' мс':'Обновление';
  $('short').textContent=WATCH.slice(0,10)+'…'+WATCH.slice(-7);$('short').title=WATCH;$('address').textContent=WATCH;
  for(const [key,places] of [['ruji',6],['rune',8],['stable',2]])$(key).textContent=r.wallet?fmt(r.wallet[key]/U,places):'Сверка…';
  $('wtime').textContent=r.wallet?'Проверено двумя узлами в блоке '+fmt(r.wallet.height,0):'Нет согласованных данных о балансе';
  const fin=!r.flags.some(k=>k.startsWith('HALTWASM'));
  const dex=!r.flags.some(k=>['HALTETHCHAIN','HALTETHTRADING','HALTTRADING','HALTCHAINGLOBAL'].includes(k));
  const exit=!r.flags.some(k=>['HALTSECUREDWITHDRAW-ETH','HALTSECUREDGLOBAL','HALTSIGNINGETH','HALTOUTBOUNDETH','HALTETHCHAIN','HALTSIGNING','HALTOUTBOUND'].includes(k));
  const enough=fullBalance(r,qty),price=r.priceOK&&r.out>=signedMin(r),ok=r.open&&price&&(!WATCH||enough);
  gate('gatefin',fin,'FIN');gate('gateeth',dex,'Обмен ETH');gate('gateexit',exit,'Вывод USDC');
  gate('gateprice',price,'Цена выше порога');gate('gatewallet',enough,'Хватает RUJI');
  const key=[...r.flags].sort().join('|')+'-'+String(ok);
  $('status').textContent=pending?'Ожидаю зачисление после шага '+(step+1):armed&&buyer()?'Ожидаю выкуп в пуле':ok?'Условия предварительно выполнены':!r.open?'Торги ограничены · цены расчётные':WATCH&&!enough?'Нет подтверждения нужной суммы':'Цена ниже порога';
  $('notice').classList.toggle('good',ok);
  const reasons=[];
  if(!fin)reasons.push('пауза FIN');
  if(!validBook(r))reasons.push('нет подтверждения цен FIN');
  if(!dex)reasons.push('обмен ETH закрыт');
  if(!exit)reasons.push('вывод в Ethereum недоступен');
  if(WATCH&&!enough)reasons.push('недостаточно RUJI для продажи');
  if(!price)reasons.push('низкая цена');
  $('why').textContent=ok?'Цена продажи предварительная. Перед каждым шагом будет повторная проверка.':'Стоп · '+(reasons.join(' · ')||'ограничения протокола');
  if(pending)$('why').textContent='Продолжение только при подтверждении хеша и изменении баланса.';
  else if(armed&&buyer())$('why').textContent=r.buyOK?'Котировка проходит порог. Сверяю со вторым узлом.':'Нужен доступный выкуп минимум 5 000 RUJI за 490 USDC и цена с расходами до $0,10.';
  if(key!==lastGate){
    eventLine('Блок '+fmt(r.block,0)+' · '+(ok?'Проверить возможность исполнения':$('why').textContent));
    if(lastGate!==null&&ok)tone();
    lastGate=key;
  }
  document.title=(ok?'ПРОВЕРИТЬ':'ПАУЗА')+' · FIN / Цикл RUJI';
  const a=r.cases[5000],b=r.cases[10000];
  for(const n of [5000,10000]){
    const c=r.cases[n];const isActive=n===qty;
    $('row'+n).classList.toggle('selected',isActive);$('sel'+n).classList.toggle('active',isActive);$('sel'+n).setAttribute('aria-pressed',String(isActive));
    $('o'+n).textContent=fmt(c.out/U)+' USDC';$('n'+n).textContent=dollars(c.net/n,5);
    $('c'+n).textContent=c.cost?dollars(c.cost):'Мало заявок';
    $('p'+n).textContent=signedDollar(c.possible);
    $('w'+n).textContent=!WATCH?'—':!r.wallet?'Сверка…':fullBalance(r,n)?'Хватает':'Не хватает '+fmt(n-r.wallet.ruji/U,3);
    $('w'+n).className=fullBalance(r,n)?'good':'warn';
  }
  $('compare').textContent=b.possible!=null&&a.possible!=null?'Вторая половина · '+signedDollar(b.possible-a.possible):'Недостаточно глубины';
  $('comparisonNote').textContent='При удвоении объёма средняя цена FIN меняется на '+fmt(100*(b.grossPrice/a.grossPrice-1),2)+'%. В модели выкупа учтены все уровни стакана, включая заявки дороже $0,10.';
  $('token').textContent=fmt(qty,0)+' RUJI';
  $('out').textContent=fmt(r.out/U)+' USDC';
  $('size').textContent='После расходов ≈ '+dollars(r.net)+' · вывод через Ethereum';
  $('book').textContent=fmt(r.bid,5)+' / '+fmt(r.ask,5)+(r.crossed?' · цены пересекаются':'');
  $('net').textContent=dollars(+r.net/qty,5);
  const lim=plan?plan.minimum:signedMin(r);
  $('floor').textContent=fmt(lim/U,lim%U?8:0)+' USDC';
  $('left').textContent=!WATCH?'—':enough?fmt((r.wallet.ruji-qty*U)/U,6)+' RUJI':'Нехватка баланса';
  $('gap').textContent=lim>r.out?'цена ниже минимума':fmt(100*(1-lim/r.out),2)+'%';
  $('depth').textContent=fmt(r.available,3)+' RUJI';
  $('fill').style.width=Math.min(100,100*r.available/qty)+'%';
  $('fill').style.background=+r.available>=qty?'var(--mint)':'var(--amber)';
  $('coverage').textContent=+r.available>=qty?'Сверх объёма · '+fmt(r.available-qty,3)+' RUJI':'Не покроется · '+fmt(qty-r.available,3)+' RUJI';
  $('cost').textContent=r.cost?dollars(r.cost):'Мало заявок';$('pnl').textContent=signedDollar(r.possible);
  $('pool').textContent=r.cycle?.qty?fmt(r.cycle.qty/U)+' RUJI':!dex?'Обмен ETH закрыт':r.cycle?'Нет котировки':'Проверка';
  $('loop').textContent=r.cycle?.qty?fmt(r.cycle.out/U)+' USDC'+(r.cycleSignal?' · проверить':' · расчёт'):'—';
  $('ages').textContent='Стакан RUJI · '+fmt(r.rujiAge,1)+' с  /  USDC · '+fmt(r.usdcAge,1)+' с';
  $('fees').textContent='USDC / USD · '+fmt(r.usdcBid,5)+'  ·  вывод ≈ '+fmt(r.fee/U,6)+' USDC. Расчётный минимум после расходов при базовом пороге ≈ '+dollars(r.minNet)+'.';
  $('levels').replaceChildren();
  let sum=0;
  for(const [pr,sz] of r.buyLevels){
    sum+=Number(sz);const row=document.createElement('tr');
    for(const txt of [dollars(pr,4),fmt(sz,3),fmt(sum,3),+pr<=.1?'Да':'Нет']){
      const cell=document.createElement('td');cell.textContent=txt;row.append(cell)
    }
    row.lastChild.className=+pr<=.1?'good':'warn';$('levels').append(row)
  }
  $('recommend').textContent=attempted?'Отправки остановлены. Проверьте результаты по хешам.':plan?'Оставьте вкладку открытой, избегайте других исходящих операций с этого адреса.':'Чтобы просто отслеживать открытие, подписывать ничего не нужно. Выбор операций и разрешение отправки выполняются отдельно.';
  $('buyStatus').textContent='Проверка выкупа с запасом $5 и комиссией 0,20% · '+(r.cycle?.qty?fmt(r.cycle.qty/U)+' RUJI за 490 USDC · '+dollars(r.buyCost/5000,5)+' за 1 из 5 000 · '+(r.buyOK?'порог пройден':'жду цену'):'нет подтверждённой котировки пула');
  if(plan)$('signed').textContent='Продажа '+fmt(plan.amount,0)+' RUJI. Минимум '+fmt(plan.minimum/U,8)+' USDC ('+plan.minimum+'). До блока '+plan.expires+' · осталось '+Math.max(0,plan.expires-r.block)+' блоков. Операций в плане · '+plan.count+'.';
}
function choose(n){
  if(busy||!!plan||attempted||!snapshot||(!!WATCH&&!fullBalance(snapshot,n)))return;
  qty=n;snapshot={...snapshot,...snapshot.cases[qty]};render(snapshot);controls();
  eventLine('Выбран объём '+fmt(n,0)+' RUJI');
}
for(const n of [5000,10000])$('sel'+n).onclick=()=>choose(n);
setInterval(()=>{
  if(plan&&Date.now()>=endAt)clearPlan('Срок ожидания истёк. Подписи удалены из панели. Если есть хеш, проверьте его.');
  const sec=Math.ceil((endAt-Date.now())/1000);
  $('timing').textContent=attempted?'Проверить хеши':plan?'До '+(sec>=3600?fmt(sec/3600,1)+' ч':Math.max(0,sec)+' с'):'Подписи нет';
},500);
$('contract').textContent=CONTRACT;
$('tight').onchange=()=>{if(snapshot)render(snapshot);controls()};
$('prepare').onclick=async()=>{
  if(!WATCH||$('prepare').disabled)return;
  const run=++epoch;busy=true;controls();
  const term=$('long').checked?'long':'short',count=$('multi').checked?3:1;
  try{
    const k=window.keplr;
    ensure(k?.enable&&k.signDirect&&k.sendTx,'Откройте страницу в браузере с расширением Keplr.');
    note('Сверяю счёт Keplr с адресом, остатками и двумя узлами.');
    await k.enable(CHAIN);
    if(run!==epoch)return;
    const key=await k.getKey(CHAIN);
    ensure(key.algo==='secp256k1'&&!key.isNanoLedger,'Нужен обычный счёт с SignDirect.');
    if(run!==epoch)return;
    ensure(key.bech32Address===WATCH,'В Keplr выбран другой адрес. Подготовка остановлена.');
    const r=await request('prepare',WATCH);
    if(run!==epoch)return;
    const p={...r,minimum:signedMin(r),term,count,background:$('background').checked};
    ensure(p.wallet?.rune>=.2*U && p.priceOK && validBook(p) && p.minimum>=p.floor,'Недостаточный резерв или плохая цена');
    for(let i=0;i<count;i++)direct(p,key,i);
    plan=p;endAt=Date.now()+(term==='long'?432000000:165000);render(r);
    $('account').textContent='Счёт отправки и получения · '+WATCH+' · sequence '+p.sequence+(count===3?'…'+(BigInt(p.sequence)+2n):'');
    note('Сверьте минимум и срок. '+(count===3?'Три отдельные транзакции. Продажа, выкуп и следующая продажа могут исполниться раздельно.':'Одна продажа, без выкупа.')+' Отправка выключена.');
  }catch(e){if(run===epoch)clearPlan(errText(e))}
  finally{if(run===epoch){busy=false;controls()}}
};
$('sign').onclick=async()=>{
  if($('sign').disabled)return;
  const p=plan,run=epoch;busy=true;controls();
  try{
    for(let i=0;i<p.count;i++){
      const key=await window.keplr.getKey(CHAIN);
      if(run!==epoch)return;
      ensure(Date.now()<endAt&&(!snapshot||snapshot.block<=p.expires-2),'Истёк срок');
      const doc=direct(p,key,i);
      note('Подпись '+(i+1)+' из '+p.count+' · '+(i===1?'490 внутренних USDC → минимум 5 000 RUJI в нативном пуле, получатель '+WATCH:fmt(p.amount,0)+' RUJI → минимум '+fmt(p.minimum/U,8)+' USDC в FIN')+'. Несовпадающие параметры отклоните.');
      const signed=await window.keplr.signDirect(CHAIN,WATCH,{...doc,bodyBytes:doc.bodyBytes.slice(),authInfoBytes:doc.authInfoBytes.slice()},{preferNoSetFee:true,preferNoSetMemo:true});
      if(run!==epoch)return;
      ensure(Date.now()<endAt,'Истёк срок');
      queue.push(rawFromResponse(doc,signed));
    }
    const sale=fmt(p.amount,0)+' RUJI за минимум '+fmt(p.minimum/U,8)+' внутренних USDC';
    $('consent').textContent='Разрешаю автоматическую отправку до блока '+p.expires+'. Продать '+sale+'. '+
     (p.count===3?'После подтверждения потратить 490 USDC на минимум 5 000 RUJI. После зачисления снова продать '+sale+'. Максимум три отправки. Каждый шаг независим, возможна остановка с USDC или RUJI. ':'Выкупа нет. Одна попытка. ')+
     (p.background?'Разрешена отправка в фоновой вкладке. ':'Скрытие вкладки останавливает ожидание. ')+'Сеть может списать комиссию даже при неудаче.';
    note('Подписано. Автоотправка выключена. Сверьте ограничения, затем отдельно разрешите ожидание.');
  }catch(e){if(run===epoch)clearPlan('Остановлено, очередь очищена. '+errText(e))}
  finally{if(run===epoch){busy=false;controls()}}
};
$('agree').onchange=controls;
$('arm').onclick=()=>{
  if($('arm').disabled||document.hidden)return;
  if(Date.now()>=endAt)return clearPlan('Срок истёк.');
  armed=true;lastTry=0;controls();
  note('Жду разрешения FIN и ETH и подходящей цены. '+(plan.background?'Отправка в фоне разрешена.':'Скрытие вкладки отменит ожидание.'));
  verifyAndSend();
};
$('cancel').onclick=()=>clearPlan('Ожидание отменено. Отправленное не отозвано. Проверьте хеши, если они есть.');
window.addEventListener('keplr_keystorechange',()=>clearPlan('Счёт изменился. Ожидание остановлено.'));
window.addEventListener('pagehide',()=>clearPlan('Ожидание отменено.'));
document.addEventListener('visibilitychange',()=>{if(armed&&document.hidden&&!plan.background)clearPlan('Вкладка скрыта. Ожидание отменено.')});
async function checkReceipt(run){
  const prev=pending;
  if(!snapshot||!prev||snapshot.block<=prev.block||prev.last===snapshot.block)return;
  if(snapshot.block-prev.block>35)return clearPlan('Нет подтверждения за 35 блоков. Проверьте хеш. Повтор отключён.');
  prev.last=snapshot.block;
  const response=await request('receipt',WATCH,prev.side,prev.hash);
  if(epoch!==run||!armed||prev!==pending)return;
  if(response.state==='failed')return clearPlan('Ошибка исполнения или возврат. Повтор отключён, проверьте хеш.');
  if(response.state!=='confirmed'||!Number.isSafeInteger(response.height)||response.height<prev.block)return;
  const w=snapshot?.wallet;
  if(!w||w.height<response.height)return;
  const received=prev.side==='sell'?w.stable-prev.wallet.stable:w.ruji-prev.wallet.ruji;
  const spent=prev.side==='sell'?prev.wallet.ruji-w.ruji:prev.wallet.stable-w.stable;
  if(received<(prev.side==='sell'?plan.minimum:LOT)||spent!==(prev.side==='sell'?plan.amount*U:BUDGET))return;
  eventLine('Подтверждён шаг '+(step+1)+' · зачислено '+fmt(received/U,6)+(prev.side==='sell'?' внутренних USDC':' RUJI'));
  pending=null;step++;lastTry=0;try{tone()}catch{}
  if(step===plan.count)return clearPlan('Все выбранные шаги подтверждены. Новых отправок нет.');
  note(buyer()?'Продажа подтверждена. Жду минимум 5 000 RUJI за 490 USDC с проверкой верхнего предела $0,10.':'Выкуп подтверждён. Жду повторной продажи с исходным минимумом.');
}
async function verifyAndSend(){
  if(checking||attempted||!armed||!plan||!ready()||(!plan.background&&document.hidden))return;
  const run=epoch,p=plan,side=buyer()?'buy':'sell';
  checking=true;
  let handed=false;
  try{
    if(pending){await checkReceipt(run);return}
    if(!matches(p,snapshot,buyer())||!signalOK(snapshot)||Date.now()-lastTry<1300||Date.now()>=endAt)return;
    lastTry=Date.now();
    const k=window.keplr;
    const hash=hex(new Uint8Array(await crypto.subtle.digest('SHA-256',queue[step])));
    if(run!==epoch||!armed)return;
    const started=performance.now();
    const r=await request('verify',WATCH,side);
    if(run!==epoch||!armed||(!p.background&&document.hidden)||attempted||!queue[step])return;
    if(String(BigInt(p.sequence)+BigInt(step))!==r.sequence||p.account!==r.account||p.address!==r.address||r.pub!==p.pub)
      return clearPlan('Счёт или sequence изменились. Дальнейшие отправки отменены.');
    if(!matches(p,r,buyer())||!matches(p,snapshot,buyer())||!signalOK(r)||snapshot.block!==r.block||
       r.wallet.height!==r.block||Date.now()>=endAt||performance.now()-started>4400)return;
    const raw=queue[step];queue[step]=null;
    pending={hash,side,block:r.block,wallet:r.wallet};
    const line=document.createElement('p');line.textContent='Шаг '+(step+1)+' · '+hash;$('hashes').append(line);
    note('Шаг '+(step+1)+' передан Keplr. Повтор отключён.');
    handed=true;controls();
    const result=await k.sendTx(CHAIN,raw,'sync');
    if(run!==epoch)return;
    ensure(hex(result)===hash,'Не совпал хеш');
    note('Принято узлом. Жду исполнения и зачисления по данным двух узлов.');
  }catch(e){
    if(run!==epoch)return;
    if(handed)clearPlan('Результат неизвестен. Проверьте хеш. Повтор отключён. '+errText(e));
    else note((pending?'Жду подтверждения. ':'Без отправки. ')+errText(e));
  }finally{checking=false;controls()}
}
async function poll(){
  try{
    const current=await request('state');
    ensure(current.watch===WATCH&&current.cases?.[qty]?.amount===qty,'Проверьте источник данных');
    const r={...current,...current.cases[qty]};
    snapshot=r;render(r);
    if(plan&&(r.block>=plan.expires-1||Date.now()>=endAt))clearPlan('Время ожидания истекло. Для следующей попытки нужна новая подпись.');
    if(armed)verifyAndSend();
  }catch(e){
    snapshot=null;
    document.title='СВЕРКА · FIN / Цикл RUJI';
    $('notice').classList.remove('good');$('status').textContent='Пауза · данные обновляются';
    $('why').textContent=errText(e)+' · предыдущие цены могут устареть';
    if(plan&&Date.now()>=endAt)clearPlan('Время ожидания истекло.');
  }finally{controls();setTimeout(poll,snapshot?60:220)}
}
let pulseValue=null,gateKey='',lastSignal=0;
function drawPulse(p){
  const el=$('pulseInfo');
  if(!p?.live){
    el.textContent='Нет свежего ответа сети · ожидаю блок';el.className='warn';
    for(const name of ['fin','eth','exit']){$('check'+name).textContent='Сверка';$('check'+name).className='warn'}
    return;
  }
  const bits=[p.fin,p.eth,p.exit];
  el.textContent='Блок '+fmt(p.block,0)+' · '+p.nodes+'/2 узлов · '+p.via+' · '+clockText();
  el.className=p.nodes===2?'hint':'warn';
  for(const name of ['fin','eth','exit']){
    $('check'+name).textContent=p[name]?'Пауза снята':'Пауза';
    $('check'+name).className=p[name]?'good':'warn';
  }
  const key=bits.join('-');
  if(gateKey!==key){
    const msg=['FIN','Обмен ETH','Вывод USDC'].map((x,i)=>x+(bits[i]?' без паузы':' на паузе')).join(' · ');
    eventLine(msg);
    if(gateKey){tone();setTimeout(tone,480)}
    gateKey=key;
  }
  if(p.routes||!snapshot)routes({...p,open:bits.every(Boolean)&&p.nodes===2});
  if(armed&&snapshot)verifyAndSend();
}
async function watchPulse(){
  try{
    const p=await request('pulse');
    pulseValue=p;lastSignal=Date.now();drawPulse(p);
  }catch{pulseValue=null;drawPulse(null)}
  finally{setTimeout(watchPulse,980)}
}
watchPulse();

poll();
