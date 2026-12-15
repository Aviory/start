"""FIN Monitor. Local dashboard. No wallet by default."""
import argparse
import base64
import datetime as dt
import http.client
import json
import os
import re
import runpy
import secrets
import shutil
import ssl
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D, ROUND_CEILING
from email.utils import parsedate_to_datetime
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import permutations
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
fin_book=runpy.run_path(str(ROOT/'fin_book.py'))
valid_book=fin_book['valid_book']
WATCH = ""
TLS = ssl.create_default_context()
API = ('https://api-thorchain.rorcual.xyz', 'https://gateway.liquify.com/chain/thorchain_api')
RPC = 'https://rpc-thorchain.rorcual.xyz/status'
TICKERS = 'https://api.rujira.network/api/trade/tickers'
WASM = '/cosmwasm/wasm/v1/'
UNIT = D('100000000')
# Synthetic zero recipient for read-only quotes, never accepted as a wallet.
ZERO='thor1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq4yeyjz'
K='https://api.kraken.com/0/public/'
KS='https://status.kraken.com/api/v2/summary.json'
PAIRS={}
CODEKEY='HALTWASMCS-J2HVNEPORBXW2R36GEMVNCUODKSI5L6FNMM7OJP2NUPEIWLEE4QA'
def require(ok, message):
    if not ok:
        raise ValueError(message)



def wallet_hex(address):
    """Decode one canonical THORChain account, checking the Bech32 checksum."""
    alphabet = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
    require(len(address) == 43 and address.startswith("thor1") and
            all(c in alphabet for c in address[5:]), "Нужен публичный адрес THORChain")
    values = [alphabet.index(c) for c in address[5:]]
    prefix = [ord(c) >> 5 for c in "thor"] + [0] + [ord(c) & 31 for c in "thor"]
    generators = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]
    check = 1
    for item in prefix + values:
        high = check >> 25
        check = ((check & 0x1ffffff) << 5) ^ item
        for i, mask in enumerate(generators):
            if high & (1 << i):
                check ^= mask
    require(check == 1 and address != ZERO, "Неверная контрольная сумма или пустой адрес")
    data = 0
    for item in values[:-6]:
        data = (data << 5) | item
    return data.to_bytes(20, "big").hex().upper()


def get(url):
    # Standard library HTTPS, no shell, cookies, credentials or redirects.
    loc = urlsplit(url)
    require(loc.scheme == "https" and loc.netloc in ALLOWED_HOSTS, "Неизвестный источник")
    client = http.client.HTTPSConnection(loc.hostname, timeout=7, context=TLS)
    try:
        client.request("GET", loc.path + ("?" + loc.query if loc.query else ""),
                       headers={"Accept": "application/json", "User-Agent": "FIN-monitor/1.0"})
        reply = client.getresponse()
        if reply.status != 200:
            raise RuntimeError("HTTP error: " + str(reply.status))
        if url.startswith(K + "Depth"):
            stamp = parsedate_to_datetime(reply.getheader("Date")).timestamp()
            require(-5 < time.time()-stamp < 15, "Данные Kraken устарели")
        h = reply.getheader("grpc-metadata-x-cosmos-block-height")
        data = reply.read(8_388_609)
        require(len(data) <= 8_388_608, "Слишком большой ответ")
        return json.loads(data, parse_float=D), int(h) if h else None
    finally:
        client.close()


ALLOWED_HOSTS = {urlsplit(url).netloc for url in (*API, RPC, TICKERS, K, KS)}

def check_time(iso, max_age):
    iso = re.sub(r'\.(\d+)', lambda m: '.' + m[1].ljust(6, '0')[:6], iso)
    stamp = dt.datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp()
    require(-5 <= time.time()-stamp <= max_age, 'устаревшие данные или неверные часы')


def chain_status():
    s = get(RPC)[0]['result']
    require(s['node_info']['network'] == 'thorchain-1' and s['sync_info']['catching_up'] is False,
            'нужна синхронизированная основная сеть')
    return int(s['sync_info']['latest_block_height']), s['sync_info']['latest_block_time']


def checksum(hexhash):
    require(len(hexhash) == 64, 'длина контрольной суммы')
    return base64.b32encode(bytes.fromhex(hexhash)).decode('ascii').rstrip('=')


@lru_cache(maxsize=32)
def lookup(api, code):
    # Код неизменяем для своего номера. Адрес пары может перейти на другой номер.
    items = get(api + WASM + 'code?pagination.reverse=true&pagination.limit=50')[0]['code_infos']
    item = next((r for r in items if r['code_id'] == code), None)
    if not item:
        item = get(api + WASM + 'code/' + code)[0]['code_info']
    require(item['code_id'] == code, 'номер кода не совпал')
    return checksum(item['data_hash']), item['creator']


def checked(item, tip, tolerance=2):
    data,h=item
    require(h is not None and abs(tip-h)<=tolerance,'источник отстаёт от блока')
    return data


def flag_list(m, tip, chains=(), pair=None, info=None, cs=None, uploader=None):
    required=('HALTWASMGLOBAL','HALTTRADING','HALTCHAINGLOBAL','BANKSENDENABLED')
    require(all(k in m for k in required),'неполный Mimir')
    flags=set()
    keys=['HALTTHORCHAIN','HALTCHAINGLOBAL','HALTTRADING','HALTSIGNING','HALTOUTBOUND','HALTRUJITRADING']
    if int(m['BANKSENDENABLED'])!=1:flags.add('BANKSENDENABLED=0')
    if int(m.get('NODEPAUSECHAINGLOBAL',0))>tip:flags.add('NODEPAUSECHAINGLOBAL')
    if pair:
        keys.extend(['HALTWASMGLOBAL','HALTWASMCONTRACT','HALTORACLE','HALTSECUREDGLOBAL',
                     'HALTWASMCS-'+cs,'HALTWASMCONTRACT-'+PAIRS[pair][0][-6:].upper()])
        for addr in (info['creator'],info.get('admin'),uploader):
            if addr:keys.append('HALTWASMDEPLOYER-'+addr.upper())
    for c in chains:
        keys.extend(['HALT'+c+'CHAIN','HALT'+c+'TRADING','HALTSIGNING'+c,'HALTOUTBOUND'+c,
                     'SOLVENCYHALT'+c+'CHAIN','HALTSECUREDDEPOSIT-'+c,'HALTSECUREDWITHDRAW-'+c])
    flags.update(k for k in keys if int(m.get(k,0))>0)
    return flags


def depth(book, side, qty):
    left=D(qty)
    total=D(0)
    last=None
    for p,q,*_ in book[side]:
        price,amount=D(p),D(q)
        require(price>0 and amount>0,'некорректный стакан')
        require(last is None or (price<=last if side=='bids' else price>=last),'порядок цен изменился')
        last=price
        used=min(left,amount)
        total+=used*price
        left-=used
        if not left:return total
    raise ValueError('объём не помещается в стакан Kraken')


def smart(pair,q,idx=0):
    payload=base64.b64encode(json.dumps(q,separators=(',',':')).encode()).decode()
    return API[idx]+WASM+'contract/'+PAIRS[pair][0]+'/smart/'+payload


def usdc_fee(records,tip):
    name=PAIRS['RUJI_USDC'][2].upper()
    fees=[]
    for i in range(2):
        assets=checked(records[i,'securedassets'],tip)
        s=next(x for x in assets if x['asset']==name)
        require(int(s['supply'])==int(s['depth'])>0,'покрытие secured USDC отличается от 1:1')
        costs=checked(records[i,'outbound_fees'],tip)
        fee=next(x for x in costs if x['asset']==name.replace('-','.',1))
        fees.append(D(fee['outbound_fee'])/UNIT)
    require(min(fees)>0,'нет подтверждения сбора ETH')
    return max(fees)


def usdc_trade(a,book,*,qty=None,target=None):
    # Прямой расчёт выручки или обратный расчёт нужного количества по тем же уровням.
    require((qty is None)!=(target is None),'выберите один тип расчёта')
    left=qty if target is None else target
    require(left>0,'недостаточная сумма USDC')
    total=D(0)
    prev=None
    for p,q,*_ in book['bids']:
        price,amount=D(p),D(q)
        require(price>0 and amount>0 and (prev is None or price<=prev),'стакан USDC/USD повреждён')
        prev=price
        rate=min(price,a.usdc)*(1-a.stable_bps/10000)
        capacity=amount if target is None else amount*rate
        used=min(capacity,left)
        total+=used*rate if target is None else used/rate
        left-=used
        if not left:return total
    raise ValueError('недостаточно заявок на покупку USDC')


DENOMS={'RUJI': 'x/ruji', 'USDC': 'eth-usdc-0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48', 'USDT.ETH': 'eth-usdt-0xdac17f958d2ee523a2206206994597c13d831ec7', 'BTC': 'btc-btc', 'RUNE': 'rune'}
CONTRACTS={
    'BTC_USDC': 'thor1dwsnlqw3lfhamc5dz3r57hlsppx3a2n2d7kppccxfdhfazjh06rs5077sz',
    'BTC_USDT.ETH': 'thor1sttnfysg5e92d82gu9vg7jl9dhu29h4w8mujg7hsfdy3qj6ryuwsaqwu5m',
    'RUJI_BTC': 'thor1a7jw3r8we32guc0cp0zwe5zw2fltt9ns0h9txhc923xd88d0mqlq4w9d3q',
    'RUJI_RUNE': 'thor1j9euq8fjd5zdxdkx7auser7kp84tmwtx3snuptpec6azakzwv3dqq6ahwp',
    'RUJI_USDC': 'thor17cawwg2lsnvcne69fek6nsqkf8snma6gc5ccceshul86rl0u3q4s5l5d0a',
    'RUJI_USDT.ETH': 'thor1r836nj58g6mzve87avwww72hc449canxu6a9yusxycgy44pswuyqr7ad3j',
    'RUNE_BTC': 'thor1qqql3tugjuwnslfgf9a9zfqenywn2h8zy9v025vh3398xtzpaqcsx5axyl',
    'RUNE_USDC': 'thor1y8g3yhzmnwyt6g7jque36eyregf85kgtzem6dgzqxuzrpmzpumvqts7ud7',
    'RUNE_USDT.ETH': 'thor1pvs37p0gplq9gf6d9zgyt7zkfpp88rgtr089tfh50suxh6tnar9swea8xj',
    'USDT.ETH_USDC': 'thor14qg8r6u7x4yt57565ztm6v8fwkd2t0j8wqnx6k872yt49ynx8d0q6s7kq0',
}
EDGES={}
for name,addr in CONTRACTS.items():
    a,b=name.split('_')
    EDGES[a,b]=EDGES[b,a]=name
    PAIRS[name]=(addr,DENOMS[a],DENOMS[b])
KEY=CODEKEY
PAIR='RUJI_USDC'
CONTRACT,BASE,QUOTE=PAIRS[PAIR]
SIZES=(5000,10000)
CAP=D('.10')

opts=argparse.Namespace(stable_bps=D(20),usdc=D(1))
clock=time.monotonic
def on_block(url,h):
    if h is None:return get(url)
    try:
        item=get(url)
        if item[1]!=h-1:return item
    except RuntimeError as e:
        if 'mimir?height=' not in url or 'error: 500' not in str(e):raise
    # Нода могла ещё не принять объявленный блок. Повторяем только отставший запрос.
    time.sleep(.16)
    return get(url)

def pool_read(paths,h=None):
    with ThreadPoolExecutor(max_workers=10) as pool:
        work={k:pool.submit(on_block,v,h) for k,v in paths.items()}
        return {k:v.result() for k,v in work.items()}

def market_book(pair):
    r,h=get(K+'Depth?pair='+pair+'&count=100')
    require(not r['error'],'Kraken отклонил запрос стакана')
    b=r['result'][pair]
    require(D(b['asks'][0][0])>D(b['bids'][0][0])>0,'Некорректный стакан Kraken')
    return b

def buybook(b):
    available=sum((D(q) for p,q,*_ in b['asks'] if D(p)<=CAP),D(0))
    prices={}
    for qty in SIZES:
        try:prices[qty]=str(depth(b,'asks',D(qty))*D('1.008'))
        except ValueError:prices[qty]=None
    return dict(available=str(available),costs=prices,buyLevels=b['asks'][:4],
                krBid=b['bids'][0][0],krAsk=b['asks'][0][0])

def balances():
    records=pool_read({i:api+'/cosmos/bank/v1beta1/spendable_balances/'+WATCH for i,api in enumerate(API)})
    def coins(data):
        return tuple(sum(int(x['amount']) for x in data['balances'] if x['denom']==denom)
                     for denom in (BASE,'rune',QUOTE))
    a,h=records[0]
    b,k=records[1]
    require(h and k and abs(h-k)<=1 and coins(a)==coins(b),'Проверка баланса двумя узлами')
    ruji,rune,stable=coins(a)
    return dict(ruji=ruji,rune=rune,stable=stable,height=min(h,k))

def checkpair():
    r=get(K+'AssetPairs?pair=RUJIUSD,USDCUSD')[0]
    require(not r['error'] and all(r['result'][p]['status']=='online' for p in ('RUJIUSD','USDCUSD')),
            'Kraken не подтвердил торги')
    return True

def transfers():
    rows=get(KS)[0]['components']
    return all(any(x['name'].upper()==name and x['status']=='operational' for x in rows)
               for name in ('RUJIRA (RUJI) - THORCHAIN','USDC (USDC) - ETHEREUM'))

def tip():
    h,stamp=chain_status()
    check_time(stamp,13)
    return h

def check_crossed(h,bid,ask,tick=None):
    size=str(fin_book['PROBE'])
    paths={(i,coin):smart(PAIR,{'simulate':{'denom':coin,'amount':size}},i)
           for i in range(2) for coin in (BASE,QUOTE)}
    replies=pool_read(paths,h)
    fin_book['check_probes'](bid,ask,*(checked(replies[key],h,0)['data'] for key in paths),tick=tick)

def scan(h,final=False,qty=5000):
    paths={'book':smart(PAIR,{'book':{'limit':3,'offset':0}}),'cfg':smart(PAIR,{'config':{}}),
           'fee':API[0]+'/thorchain/outbound_fees'}
    for i,api in enumerate(API):
        paths['m'+str(i)]=api+'/thorchain/mimir'+('' if not i else '?height='+str(h))
        paths['c'+str(i)]=api+WASM+'contract/'+CONTRACT
        for amount in ((qty,) if final else SIZES):
            req={'simulate':{'denom':BASE,'amount':str(amount*10**8)}}
            paths[i,amount]=smart(PAIR,req,i)
        if final:paths['in'+str(i)]=api+'/thorchain/inbound_addresses?height='+str(h)
    if final:paths['pairs']=TICKERS
    r=pool_read(paths,None if final else h)
    if final:
        require([x['pair_id'] for x in r['pairs'][0] if x['ticker_id']==PAIR]==[CONTRACT],
                'Адрес рынка сменился')
    b=checked(r['book'],h,0)['data']
    cfg=checked(r['cfg'],h,0)['data']
    require(cfg['denoms']==[BASE,QUOTE] and D(cfg['fee_taker'])==D('0.0015'),'Сменились активы или тариф')
    require(b['base'] and b['quote'],'Нет обеих сторон FIN')
    bid,ask=fin_book['prices'](b['quote'][0]['price'],b['base'][0]['price'])
    flags=set()
    values={amount:[] for amount in ((qty,) if final else SIZES)}
    for i,api in enumerate(API):
        info=checked(r['c'+str(i)],h,0)
        ci=info['contract_info']
        require(info['address']==CONTRACT and ci['code_id']=='212' and ci['label'].startswith('rujira-fin:'),
                'Изменился контракт FIN. Нужна новая проверка кода')
        cs,creator=lookup(api,'212')
        require(cs==KEY[11:],'Неизвестная версия FIN')
        mir=checked(r['m'+str(i)],h,0)
        flags |= flag_list(mir,h,('ETH',),PAIR,ci,cs,creator)
        if final:
            chain=next((row for row in checked(r['in'+str(i)],h,0) if row['chain']=='ETH'),None)
            require(chain and all(chain.get(k) is False for k in
                    ('halted','global_trading_paused','chain_trading_paused')),'Ограничение ETH')
        for amount,answers in values.items():
            answers.append(int(checked(r[i,amount],h,0)['data']['returned']))
    for answers in values.values():
        require(min(answers)>0 and max(answers)*1000<=min(answers)*1002,'Котировки FIN не согласованы')
    fee=next(int(x['outbound_fee']) for x in checked(r['fee'],h,0) if x['asset']==QUOTE.upper().replace('-','.',1))
    require(fee>0,'Нет комиссии вывода')
    if final and not flags and bid>=ask:
        check_crossed(h,bid,ask,cfg.get('tick'))
    return dict(block=h,flags=sorted(flags),bid=str(bid),ask=str(ask),outputs={n:min(xs) for n,xs in values.items()},fee=fee,
                crossed=bid>=ask)

def scenario(stable,network,book,amount):
    out=network['outputs'][amount]
    fee=D(network['fee'])/UNIT
    target=D('.11')*amount
    needed=usdc_trade(opts,stable,target=target+D('5.01')).quantize(D('0.000001'),rounding=ROUND_CEILING)
    floor=int((needed+fee)*UNIT)
    minimum=((floor+99999999)//100000000)*100000000
    def proceeds(units):
        coins=(D(units)/UNIT-fee).quantize(D('0.000001'),rounding='ROUND_FLOOR')
        return usdc_trade(opts,stable,qty=coins)-5 if coins>0 else D(-5)
    net=proceeds(out)
    cost=book['costs'][amount]
    return dict(floor=floor,limit=floor,out=out,amount=amount,cost=cost,
                priceOK=out>=minimum and net>target,net=str(net),
                minNet=str(proceeds(minimum)),grossPrice=str(D(out)/UNIT/amount),
                possible=str(net-D(cost)) if cost else None)

def plan(stable,network,book,qty=5000):
    cases={n:scenario(stable,network,book,n) for n in SIZES}
    return dict(**cases[qty],cases=cases,open=not network['flags'] and valid_book(network),
                usdcBid=stable['bids'][0][0],**book,**network)

ASSETS=('USDC','RUNE','USDT.ETH','BTC')
VOLUME=5000*10**8
SPEND=490*10**8
MIN_GAS=20_000_000
TIMEOUT={'short':30,'long':72000}
def order(a,b,amount):
    return smart(EDGES[a,b],{'simulate':{'denom':DENOMS[a],'amount':str(amount)}})

def snapshot_batch(paths,h):
    def task(pair):
        k,url=pair
        try:return k,checked(get(url),h,0)['data']
        except Exception:return k,None
    with ThreadPoolExecutor(5) as pool:
        return dict(pool.map(task,paths.items()))

def returned(value):
    try:return max(0,int(value['returned']))
    except (TypeError,ValueError,KeyError):return 0

# Ни один из этих маршрутов не используется для отправки. Сравниваются только симуляции одного блока.
def routes(h):
    paths={x:order('RUJI',x,VOLUME) for x in ASSETS}
    paths.update({pair:smart(pair,{'book':{'limit':1,'offset':0}}) for pair in CONTRACTS})
    a=snapshot_batch(paths,h)
    direct={x:returned(a[x]) for x in ASSETS}
    blocked=[]
    for name in CONTRACTS:
        try:
            b=a[name]
            if 0<D(b['quote'][0]['price'])<D(b['base'][0]['price']):continue
        except Exception:pass
        blocked.append(name)
    pairs=[(x,y) for x,y in permutations(ASSETS,2) if direct[x]]
    b=snapshot_batch({(x,y):order(x,y,direct[x]) for x,y in pairs},h)
    c=snapshot_batch({(x,y):order(y,'RUJI',returned(b[x,y])) for x,y in pairs if returned(b[x,y])},h)
    via=[]
    for x,y in pairs:
        output=returned(c.get((x,y)))
        if not output:continue
        bad=[p for p in (EDGES['RUJI',x],EDGES[x,y],EDGES[y,'RUJI']) if p in blocked]
        via.append(dict(a=x,b=y,out=output,mid=returned(b[x,y]),bad=bad))
    require(any(direct.values()),'Перепроверка маршрутов')
    return dict(block=h,direct=direct,bad=blocked,via=sorted(via,key=lambda z:-z['out']))

quote_mutex=threading.Lock()
previous=0
def quote(source,amount,idx,h):
    global previous
    url=API[idx]+'/thorchain/quote/swap?from_asset='+source+'&to_asset=THOR.RUJI&amount='+str(amount)
    dest = WATCH or ZERO
    url+='&streaming_interval=0&streaming_quantity=1&destination='+dest
    with quote_mutex:
        time.sleep(max(0,previous+1.12-clock()))
        previous=clock()
        q=checked(get(url),h,0)
    require(q['expiry']>time.time()+45 and q['fees']['asset'].upper()=='THOR.RUJI' and
            int(q['fees']['outbound'])==0 and int(q['fees']['affiliate'])==0 and
            int(q['streaming_swap_blocks'])==1 and int(q['expected_amount_out'])>0,'Нет свежей однократной котировки')
    require(q.get('memo','').split(':')[:3]==['=','THOR.RUJI',dest],'Другое назначение котировки')
    return int(q['expected_amount_out'])

def loop_data(h):
    q=quote(QUOTE.upper(),SPEND,0,h)
    out=returned(checked(get(order('RUJI','USDC',VOLUME)),h,0)['data'])
    return dict(block=h,qty=q,out=out)

def receipt(txid,kind,h):
    require(re.fullmatch('[0-9A-F]{64}',txid) and kind in ('sell','buy'),'Ошибка хеша')
    requests={(i,'cosmos'):api+'/cosmos/tx/v1beta1/txs/'+txid for i,api in enumerate(API)}
    if kind=='buy':
        requests.update({(i,'thor'):api+'/thorchain/tx/status/'+txid for i,api in enumerate(API)})
    try:rows=pool_read(requests)
    except Exception:return dict(state='waiting')
    heights=[]
    for i in range(2):
        tx=checked(rows[i,'cosmos'],h,1)
        r=tx['tx_response']
        require(r['txhash']==txid and 0<int(r['height'])<=h,'Нет согласованной квитанции')
        heights.append(int(r['height']))
        if int(r['code'])!=0:return dict(state='failed')
        msgs=tx['tx']['body']['messages']
        require(len(msgs)==1,'Неожиданный размер операции')
        msg=msgs[0]
        if kind=='sell':
            require(msg['@type']=='/cosmwasm.wasm.v1.MsgExecuteContract' and msg['sender']==WATCH and
                    msg['contract']==CONTRACTS['RUJI_USDC'],'Неверный контракт или отправитель')
        else:
            require(msg['@type']=='/types.MsgDeposit' and msg['signer']==WATCH and
                    msg['memo']=='=:THOR.RUJI:'+WATCH+':500000000000/0/1' and
                    len(msg['coins'])==1 and msg['coins'][0]['asset'].upper()==QUOTE.upper() and
                    int(msg['coins'][0]['amount'])==SPEND,'Неожиданный обмен')
            t=checked(rows[i,'thor'],h,1)
            require(t['tx']['id']==txid and t['tx']['from_address']==WATCH,'Неверная квитанция пула')
            if any(o['refund'] for o in t.get('planned_out_txs') or []):return dict(state='failed')
            if not t['stages'].get('swap_finalised',{}).get('completed'):return dict(state='waiting')
            ok=any(o['to_address']==WATCH and o['chain']=='THOR' and o['memo']=='OUT:'+txid and
                   any(c['asset']=='THOR.RUJI' and int(c['amount'])>=VOLUME for c in o['coins'])
                   for o in t.get('out_txs') or [])
            if not ok:return dict(state='waiting')
    require(heights[0]==heights[1],'Узлы расходятся по высоте')
    return dict(state='confirmed',height=heights[0])

class Feed:
    def __init__(self):
        self.lock=threading.Lock()
        self.cache={}
        self.stop=threading.Event()
        self.active=clock()
        self.seen=0
        self.loop_event=threading.Event()
        self.notify=threading.Condition(self.lock)
        self.via='HTTP'
        self.last_event=0
        self.latency=None
        self.watcher=None
    def update(self,k,f):
        start=clock()
        try:v=f()
        except Exception as e:
            v=None
            err=(str(e) if isinstance(e,ValueError) else 'Нет ответа от '+k)[:130]
        with self.notify:
            self.cache[k]=(start,v,err if v is None else '')
            if k=='FIN' and v and self.seen==v['block']:
                self.latency=int((clock()-self.last_event)*1000)
            self.notify.notify_all()
    def publish(self,h,mode,received):
        with self.notify:
            if h<=self.seen:return
            self.seen=h
            self.via=mode
            self.last_event=received
            self.latency=None
            self.cache['tip']=(clock(),h,'')
            self.changed.set()
            self.notify.notify_all()

    def stream(self):
        # select() on a subprocess pipe is not portable to Windows. The Node
        # watchdog closes the stream on stalled headers. HTTP polls independently.
        exe = shutil.which("node")
        if not exe or Path(exe).resolve().parent in (ROOT, Path.cwd()):
            return
        env = {k:os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        while not self.stop.is_set():
            if not self.running():
                self.stop.wait(1)
                continue
            try:
                child = subprocess.Popen([exe, str(ROOT/"blocks.mjs")], stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                    creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                self.watcher = child
                try:
                    while self.running() and child.poll() is None:
                        line = child.stdout.readline(512)
                        if not line:
                            break
                        try:
                            value, iso = json.loads(line)
                            check_time(iso,14)
                            h = int(value)
                        except (ValueError,TypeError):
                            continue
                        with self.lock:
                            prev = self.seen
                        if prev and prev < h <= prev+2:
                            self.publish(h, "WebSocket", clock())
                finally:
                    if child.poll() is None:
                        child.terminate()
                    try:
                        child.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()
                    child.stdin.close()
                    child.stdout.close()
                    self.watcher = None
            except OSError:
                return
            self.stop.wait(10)

    def ticker(self):
        while not self.stop.is_set():
            if not self.running():self.stop.wait(1);continue
            t=clock()
            with self.lock:ws_fresh=self.via=='WebSocket' and t-self.last_event<7.1
            if not ws_fresh:
                try:
                    h=tip()
                    self.publish(h,'HTTP',clock())
                    with self.lock:
                        if self.seen==h:self.cache['tip']=(t,h,'')
                except Exception:
                    with self.lock:
                        if self.last_event<t:self.cache['tip']=(t,None,'Нет свежего блока')
            self.stop.wait(max(.05,1+t-clock()))
    def balance_loop(self):
        while not self.stop.is_set():
            if WATCH and self.running() and clock()-self.active<90:self.update('кошелёк',balances)
            self.stop.wait(12 if self.running() else 1)
    def funding(self):
        while not self.stop.is_set():
            if self.running():self.update('переводы',transfers)
            self.stop.wait(24)
    def start(self):
        self.changed=threading.Event()
        for func in (self.kraken,self.ticker,self.chain,self.funding,self.cycle,self.stream,self.balance_loop):
            threading.Thread(target=func,daemon=True).start()
    def latest(self,strict=False,qty=5000):
        with self.lock:
            cache=self.cache.copy()
            mode,latency=self.via,self.latency
        def read(k,age):
            require(k in cache,'Загрузка · '+k)
            t,v,err=cache[k]
            require(v is not None,err)
            require(0<=clock()-t<=age,'Обновление · '+k)
            return v
        h=read('tip',8 if mode=='WebSocket' else 2.9)
        network=read('FIN',12)
        require(network['block']==h,'Новый блок · сверяю FIN')
        require(read('торги',88) and read('переводы',60),'Переводы Kraken приостановлены')
        b=read('RUJI',8)
        s=read('USDC',3.5 if strict else 6)
        info=plan(s,network,b,qty)
        try:
            wallet=read('кошелёк',25)
            require(-1<=h-wallet['height']<=4,'Баланс устарел')
        except Exception:wallet=None
        info.update(via=mode,latency=latency,wallet=wallet,watch=WATCH,seenAt=time.time(),
                    rujiAge=round(clock()-cache['RUJI'][0],1),usdcAge=round(clock()-cache['USDC'][0],1))
        try:
            loop=read('цикл',12)
            if loop['block']==h:
                info['cycle']=loop
                loop_ok=info['open'] and loop.get('qty',0)>=5000*10**8
                if loop_ok:
                    fee=D(network['fee'])/UNIT
                    net=usdc_trade(opts,s,qty=D(loop['out'])/UNIT-fee)-5
                    info['cycleSignal']=net>D(loop['qty'])/UNIT*D('.11')
        except Exception: pass
        return info
class Market(Feed):
    def __init__(self):
        super().__init__()
        self.alerted=threading.Event()
        self.signal=None
        self.previous_gate=None
        self.deadline=clock()+120*3600
    def publish(self,h,mode,received):
        super().publish(h,mode,received)
        self.alerted.set()
    def running(self):
        # Активная страница или первые 5 дней работы приложения в Терминале.
        return not self.stop.is_set() and (clock()<self.deadline or clock()-self.active<90)
    def monitor(self):
        while not self.stop.is_set():
            if not self.alerted.wait(1):continue
            self.alerted.clear()
            h=self.seen
            def check(idx):
                url=API[idx]+'/thorchain/mimir'+('' if not idx else '?height='+str(h))
                try:
                    row=checked(on_block(url,h),h,0)
                    require(all(k in row for k in ['HALTWASMGLOBAL','HALTTRADING','HALTCHAINGLOBAL','BANKSENDENABLED']),'Mimir')
                    def off(keys):return any(int(row.get(k,0))>0 for k in keys)
                    return (off(['HALTWASMGLOBAL','HALTWASMCONTRACT',KEY,'HALTWASMCONTRACT-'+CONTRACTS['RUJI_USDC'][-6:].upper()]),
                            off(['HALTETHCHAIN','HALTETHTRADING','HALTTRADING','HALTCHAINGLOBAL']),
                            off(['HALTETHCHAIN','HALTSECUREDWITHDRAW-ETH','HALTSECUREDGLOBAL','HALTSIGNINGETH','HALTOUTBOUNDETH','HALTSIGNING','HALTOUTBOUND']))
                except Exception:return None
            with ThreadPoolExecutor(2) as pool:
                a,b=pool.map(check,range(2))
            good=[v for v in (a,b) if v is not None]
            if not good or len(set(good))!=1:continue
            gate=good[0]
            with self.lock:
                self.signal=(clock(),dict(block=h,fin=not gate[0],eth=not gate[1],exit=not gate[2],nodes=len(good)))
            if self.previous_gate!=gate:
                line=' • '.join(k+(' приостановлен' if paused else ' без паузы') for k,paused in zip(('FIN','Обмен ETH','Вывод ETH'),gate))
                print(time.strftime('%H:%M:%S')+' | '+str(h)+' | '+line,flush=True)
                if self.previous_gate is not None:print('\a',end='',flush=True)
                self.previous_gate=gate
    def pulse(self):
        with self.lock:
            signal=self.signal
            h=self.seen
            via=self.via
            t,data,_=self.cache.get('routes',(0,None,''))
            tm,book,_=self.cache.get('RUNE',(0,None,''))
        a=dict(via=via,live=False,seen=h)
        if signal and clock()-signal[0]<13 and 0<=h-signal[1]['block']<=1:
            a.update(signal[1],live=True)
        if data and 0<=h-data['block']<=12 and clock()-t<70:
            a['routes']=dict(data)
            if data['direct']['RUNE'] and book and clock()-tm<25:
                try:a['routes']['runeUSD']=str(depth(book,'bids',D(data['direct']['RUNE'])/UNIT)*D('.992'))
                except Exception:pass
        return a
    def chain(self):
        while not self.stop.is_set():
            if not self.changed.wait(1):continue
            self.changed.clear()
            h=self.seen
            for attempt in range(2):
                if h!=self.seen or clock()-self.active>90:break
                self.update('FIN',lambda:scan(h))
                with self.lock:ok=self.cache['FIN'][1] is not None
                if ok:
                    if h==self.seen:self.loop_event.set()
                    break
                if self.stop.wait(.48) or clock()-self.last_event>3.1:break
    def kraken(self):
        n=0
        while not self.stop.is_set():
            if not self.running() or clock()-self.active>90:self.stop.wait(1);continue
            now=clock()
            if n%54==2:self.update('торги',checkpair)
            elif n%12==4:self.update('RUNE',lambda:market_book('RUNEUSD'))
            elif n%2==1:self.update('USDC',lambda:market_book('USDCUSD'))
            else:self.update('RUJI',lambda:buybook(market_book('RUJIUSD')))
            n+=1
            self.stop.wait(max(.15,1.12+now-clock()))
    def research(self):
        last=0
        while not self.stop.wait(.35):
            if not self.running() or clock()-self.active>90:continue
            with self.lock:
                h=self.seen
                net=self.cache.get('FIN',(None,None))[1]
                stamp=self.last_event
            if not h or h<last or not .65 <= clock()-stamp <= 1.45:continue
            try:
                val=routes(h)
                if val['direct']['RUNE']:
                    try:val['native']=quote('THOR.RUNE',val['direct']['RUNE'],1,h)
                    except Exception:pass
                with self.lock:self.cache['routes']=(clock(),val,'')
                last=h+(8 if not net or KEY in net['flags'] else 4)
            except Exception:last=h+5
    def start(self):
        threading.Thread(target=self.monitor,daemon=True).start()
        super().start()
        threading.Thread(target=self.research,daemon=True).start()
    def cycle(self):
        while not self.stop.is_set():
            if not self.loop_event.wait(1):continue
            self.loop_event.clear()
            h=self.seen
            with self.lock:net=self.cache.get('FIN',('',None))[1]
            if not net or net['block']!=h:continue
            if net['flags'] or not valid_book(net):self.update('цикл',lambda:dict(block=h,qty=0,out=0))
            else:self.update('цикл',lambda:loop_data(h))
    def latest(self,strict=False,qty=5000):
        s=super().latest(strict,qty)
        with self.lock:
            tr,report,_=self.cache.get('routes',(0,None,''))
            tm,book,_=self.cache.get('RUNE',(0,None,''))
            stable=self.cache['USDC'][1]
        if report and 0<=s['block']-report['block']<=12 and clock()-tr<70:
            s['routes']=dict(report)
            if report['direct']['RUNE'] and book and clock()-tm<25:
                try:
                    q=D(report['direct']['RUNE'])/UNIT
                    s['routes']['runeUSD']=str(depth(book,'bids',q)*D('.992'))
                except ValueError:pass
        s['buyOK']=False
        if stable:
            cost=depth(stable,'asks',D(490))*D('1.002')+5
            s['buyCost']=str(cost)
            s['buyOK']=bool(s['open'] and cost<=500 and s.get('cycle',{}).get('qty',0)>=VOLUME)
        return s
    def account_at(self,h):
        # После продажи на счёте может уже не быть RUJI. Проверка расходуемой монеты зависит от шага.
        urls={(i,k):api+path+'?height='+str(h) for i,api in enumerate(API) for k,path in (
            ('gas','/thorchain/network'),('user','/cosmos/auth/v1beta1/accounts/'+WATCH),
            ('bank','/cosmos/bank/v1beta1/spendable_balances/'+WATCH))}
        checks=pool_read(urls,h)
        rows=[]
        for i in range(2):
            data=checked(checks[i,'user'],h,0)['account']
            require(data['address']==WATCH and data['@type']=='/cosmos.auth.v1beta1.BaseAccount','Другой счёт')
            pk=data.get('pub_key')
            require(not pk or pk['@type']=='/cosmos.crypto.secp256k1.PubKey','Тип ключа изменился')
            gas=checked(checks[i,'gas'],h,0)
            require(0<int(gas['native_tx_fee_rune'])<=10_000_000,'Проверьте комиссию THORChain')
            coins=checked(checks[i,'bank'],h,0)['balances']
            ruji,rune,stable=[sum(int(c['amount']) for c in coins if c['denom']==d) for d in (BASE,'rune',QUOTE)]
            require(rune>=MIN_GAS,'Проверьте резерв 0,2 RUNE')
            rows.append(dict(address=WATCH,account=str(int(data['account_number'])),sequence=str(int(data['sequence'])),
                             pub=pk['key'] if pk else '',wallet=dict(ruji=ruji,rune=rune,stable=stable,height=h)))
        require(rows[0]==rows[1],'Узлы расходятся по счёту')
        return rows[0]
    def exit_at(self,h):
        # На шлюзе ответы без номера блока могут кэшироваться, в том числе комиссии.
        return pool_read({(i,k):api+'/thorchain/'+k+'?height='+str(h)
                          for i,api in enumerate(API) for k in ('securedassets','outbound_fees')},h)
    def sell_review(self,amount,final):
        first=self.latest(qty=amount)
        require(first['wallet'] and first['wallet']['ruji']>=amount*10**8,'Проверьте свободный баланс')
        require(first['priceOK'] and valid_book(first),'Недостаточная цена или глубина')
        require(not final or first['open'],'Торги остановлены')
        h=first['block']
        with ThreadPoolExecutor(3) as pool:
            account=pool.submit(self.account_at,h)
            fees=pool.submit(self.exit_at,h)
            if final:verification=pool.submit(scan,h,True,amount)
            acc=account.result()
            records=fees.result()
            require(all(ht==h for _,ht in records.values()),'Нужны свежие данные USDC')
            commission=usdc_fee(records,h)
            if final:
                checked_net=verification.result()
                require(not checked_net['flags'] and valid_book(checked_net) and checked_net['block']==h,'Пауза сети')
        result=self.latest(strict=final,qty=amount)
        require(result['block']==h and result['priceOK'] and valid_book(result),'Изменился рынок')
        if final:
            require(result['open'] and (result['bid'],result['ask'])==(checked_net['bid'],checked_net['ask']),'Сменились цены или статус FIN')
            result['out']=min(result['out'],checked_net['outputs'][amount])
        result['floor']+=max(0,int(commission*UNIT)-result['fee'])
        result['limit']=max(result['floor'],result['limit'])
        require(result['limit']<=result['out'],'Выросли расходы')
        result.update(acc)
        return result
    def guard(self,amount,side,final):
        require(WATCH and amount in SIZES and side in ("sell","buy"), "Недоступная операция")
        buying=side=='buy'
        if buying:
            require(amount==5000 and final,'Только выкуп 5 000')
            start=self.latest(True)
            h=start['block']
            require(start['buyOK'] and start['wallet'] and start['wallet']['stable']>=SPEND,'Нет условий для выкупа')
            with ThreadPoolExecutor(4) as pool:
                args=pool.submit(self.account_at,h)
                fees=pool.submit(self.exit_at,h)
                state=pool.submit(scan,h,True,amount)
                second=quote(QUOTE.upper(),SPEND,1,h)
                records=fees.result()
                acc=args.result()
                chain=state.result()
            require(all(ht==h for _,ht in records.values()) and usdc_fee(records,h)>0,'Нужна проверка USDC')
            require(not chain['flags'] and valid_book(chain),'Пауза сети')
            result=self.latest(True)
            require(result['block']==h and result['buyOK'] and second>=VOLUME and
                    max(second,result['cycle']['qty'])*1000<=min(second,result['cycle']['qty'])*1002,
                    'Нет согласованной цены выкупа')
            result.update(acc)
        else:
            result=self.sell_review(amount,final)
            h=result['block']
        wallet=result['wallet']
        require(wallet['stable']>=SPEND if buying else wallet['ruji']>=amount*10**8,'Недостаточный баланс')
        require(tip()==h,'Смена блока. Повторная проверка')
        return result

class LocalHandler(BaseHTTPRequestHandler):
    def log_message(self,*_):pass
    def reply(self,body,ctype='application/json',code=200):
        if not isinstance(body,bytes):body=json.dumps(body,ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type',ctype+'; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        try:self.wfile.write(body)
        except (BrokenPipeError,ConnectionResetError):pass
    def do_GET(self):
        server=self.server
        if (self.headers.get('Host')!=server.expected or not self.path.startswith(server.prefix)
            or self.headers.get('Sec-Fetch-Site','none') not in ('none','same-origin')):
            return self.reply({},code=403)
        action=self.path[len(server.prefix):]
        if self.headers.get('X-FIN')!='view':return self.reply({},code=403)
        if action!='state':return self.reply({},code=404)
        server.market.active=clock()
        # Длинный локальный запрос завершается сразу, когда обе ноды дали новый срез.
        last=self.headers.get('X-Block','')
        if last.isdecimal() and len(last)<13:
            with server.market.notify:
                server.market.notify.wait_for(lambda:server.market.seen!=int(last),timeout=1)
        try:
            info=server.market.latest()
            return self.reply(info)
        except Exception as e:return self.reply({'error':str(e)[:130]})
class Handler(LocalHandler):
    def do_GET(self):
        s=self.server
        if self.headers.get('Host')==s.expected and self.headers.get('Sec-Fetch-Site','none') in ('none','same-origin'):
            if self.path==s.prefix+'pulse' and self.headers.get('X-FIN')=='view':
                s.market.active=clock()
                return self.reply(s.market.pulse())
            if self.path==s.prefix:
                page=(ROOT/'panel.html').read_text(encoding='utf-8')
                page=page.replace('__ACCOUNT__',WATCH).replace('__RAW__',wallet_hex(WATCH) if WATCH else '')
                return self.reply(page.encode('utf-8'),'text/html')
            if self.path==s.prefix+'panel.js':return self.reply((ROOT/'panel.js').read_bytes(),'text/javascript')
        return super().do_GET()
    def do_POST(self):
        s=self.server
        if (not WATCH or self.headers.get('Host')!=s.expected or self.headers.get('Origin')!='http://'+s.expected
            or self.headers.get('X-FIN')!='view' or not self.path.startswith(s.prefix)):
            return self.reply({},code=403)
        try:
            action=self.path[len(s.prefix):]
            require(action in ('prepare','verify','receipt'),'Ошибка запроса')
            n=int(self.headers.get('Content-Length',0))
            require(0<n<=280,'Размер запроса')
            obj=json.loads(self.rfile.read(n))
            require(obj.get('address')==WATCH and obj.get('side') in ('sell','buy'),'Другой адрес или операция')
            require(s.review_lock.acquire(blocking=False),'Проверка уже идёт')
            try:
                if action=='receipt':
                    result=receipt(obj['txid'],obj['side'],tip())
                else:
                    require(type(obj.get('amount'))==int and obj['amount'] in SIZES and obj.get('term') in TIMEOUT,'Проверьте параметры')
                    result=s.market.guard(obj['amount'],obj['side'],action=='verify')
                    if action=='prepare':
                        require(set(result['flags'])<={KEY,'HALTETHTRADING','HALTSECUREDWITHDRAW-ETH'},'Другие ограничения сети')
                        result['expires']=result['block']+TIMEOUT[obj['term']]
            finally:s.review_lock.release()
            return self.reply(result)
        except Exception as e:
            return self.reply({'error':str(e)[:125] if isinstance(e,ValueError) else 'Нет согласованного ответа узлов'})
def main():
    global WATCH
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--check',action='store_true')
    p.add_argument('--no-browser',action='store_true')
    p.add_argument("--wallet", action="store_true", help="Запросить публичный адрес для Keplr")
    p.add_argument("--self-test", action="store_true", help="Локальная проверка без внешней сети")
    a=p.parse_args()
    if a.self_test:
        runpy.run_path(str(ROOT/"selftest.py"), init_globals={"app":sys.modules[__name__]})
        return 0
    if a.wallet:
        try:
            WATCH=input("Только свой публичный адрес thor1… (никогда не вводите секреты) > ").strip()
            wallet_hex(WATCH)
        except (ValueError,EOFError):
            print("Не удалось проверить адрес THORChain. Запуск отменён.")
            return 2
    else:
        print("Режим наблюдения. Кошелёк отключён.")
    market=Market()
    market.start()
    try:
        if a.check:
            last='Нет данных'
            for _ in range(72):
                try:
                    r=market.latest()
                    if not WATCH or r['wallet']:
                        print(json.dumps({k:r.get(k) for k in ('block','flags','crossed','cases','routes')},ensure_ascii=False))
                        return 0
                except Exception as e:last=str(e)
                time.sleep(.4)
            print('Повторите проверку.',last)
            return 1
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as s:
            s.market=market
            s.expected='127.0.0.1:'+str(s.server_port)
            s.prefix='/'+secrets.token_urlsafe(24)+'/'
            s.review_lock=threading.Lock()
            url='http://'+s.expected+s.prefix
            print('FIN • Цикл RUJI. Наблюдение без ключей. Проверка до пяти суток без вкладки. Остановка — Ctrl+C в этом окне.\n'+url,flush=True)
            if not a.no_browser:webbrowser.open(url)
            s.serve_forever()
    finally:
        market.stop.set()
        child=market.watcher
        if child and child.poll() is None:
            try:child.terminate()
            except ProcessLookupError:pass
if __name__=='__main__':
    try:raise SystemExit(main())
    except KeyboardInterrupt:print('Остановлено.')
