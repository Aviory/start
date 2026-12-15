"""Offline tests. Run via app.py --self-test. No wallet extension or live APIs."""
import http.client
import json
import secrets
import threading
from unittest.mock import patch
from http.server import ThreadingHTTPServer


def require_rejection(f):
    try:
        f()
    except ValueError:
        return
    raise AssertionError("should reject")


def fake_account():
    # Synthetic 20-byte account used only on localhost, no private key.
    data = [0] * 31 + [1]
    hrp = "thor"
    mod = 1
    for v in [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp] + data + [0]*6:
        previous = mod
        mod = ((mod & 0x1ffffff) << 5) ^ v
        for index, value in enumerate((0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)):
            if previous & (1 << (25+index)):
                mod ^= value
    chars = data + [((mod ^ 1) >> (5*n)) & 31 for n in reversed(range(6))]
    return hrp+"1"+"".join("qpzry9x8gf2tvdw0s3jn54khce6mua7l"[i] for i in chars)


def run(app):
    assert not app.WATCH
    fake = fake_account()
    assert app.wallet_hex(fake) == "0"*39 + "1"
    for wrong in [app.ZERO, "hello", fake.upper(), fake[:-1]+"q", fake+"\n", app.CONTRACT]:
        if wrong != fake:
            require_rejection(lambda: app.wallet_hex(wrong))
    quote = {"asks":[["1.001","50000"]],"bids":[["0.999","50000"]]}
    ruji = app.buybook({"asks":[["0.09","20000"]],"bids":[["0.08","20000"]]})
    data = dict(block=1, fee=20000000, flags=[], bid="0.12", ask="0.13", crossed=False,
                outputs={5000:610*10**8,10000:1160*10**8})
    assert app.plan(quote,data,ruji)["priceOK"]
    # Replay the opening block with the actual FIN book and 0.1-unit probes.
    h = 29112505
    crossed = dict(data, block=h, bid="0.1214392348049015", ask="0.09565", crossed=True,
                   outputs={5000:60425220565, 10000:1160*10**8})
    plan = app.plan(quote, crossed, ruji)
    assert plan["open"] and plan["priceOK"] and plan["crossed"]
    for changes in (dict(crossed=False), dict(bid="0"), dict(ask="-1"), dict(ask=None),
                    dict(bid="Infinity"), dict(ask="NaN"), dict(flags=[app.KEY])):
        assert not app.plan(quote, dict(crossed, **changes), ruji)["open"]
    assert app.valid_book(dict(crossed, bid=crossed["ask"]))
    thin = dict(crossed, outputs={5000:550*10**8, 10000:1100*10**8})
    assert not app.plan(quote, thin, ruji)["priceOK"]

    def probe(out, fee, height=h):
        return {"data":{"returned":str(out), "fee":str(fee)}}, height

    probes = {(i,coin): value for i in range(2) for coin,value in (
        (app.BASE,probe(1212570,1821)), (app.QUOTE,probe(104399510,156834)))}
    def verify():
        app.check_crossed(h, crossed["bid"], crossed["ask"])
    with patch.object(app, "pool_read", return_value=probes):
        verify()
        for bad in (probe(1212571,1821), probe(1212570,0), probe(1212570,1821,h-1)):
            with patch.dict(probes, {(1,app.BASE):bad}):
                require_rejection(verify)
        require_rejection(lambda: app.check_crossed(h, "0.14", crossed["ask"]))
        require_rejection(lambda: app.check_crossed(h, crossed["bid"], "0.08"))
    sell = probe(1198699,1800)[0]["data"]
    buy = probe(98464887,147919)[0]["data"]
    def rounded(bid, ask, tick):
        app.fin_book["check_probes"](bid, ask, sell, buy, sell, buy, tick=tick)
    rounded("0.120049989587671351", "0.1015", 4)
    require_rejection(lambda: rounded("0.12005", "0.1015", None))
    require_rejection(lambda: rounded("0.12005", "0.1016", 4))
    require_rejection(lambda: rounded("0.12015", "0.1015", 4))
    print("PASS: crossed FIN quotes, probes on both sides, fees, stale data and halts")
    assert not app.plan(quote,dict(data,flags=[app.KEY]),ruji)["open"]
    assert not app.plan(quote,dict(data,outputs={5000:550*10**8,10000:1100*10**8}),ruji)["priceOK"]
    assert app.KEY in app.flag_list(dict(HALTWASMGLOBAL=0,HALTTRADING=0,HALTCHAINGLOBAL=0,
        BANKSENDENABLED=1,**{app.KEY:1}),1,(),"RUJI_USDC",{"creator":"test"},app.KEY[11:])
    with ThreadingHTTPServer(("127.0.0.1",0),app.Handler) as s:
        s.expected = "127.0.0.1:"+str(s.server_port)
        s.market = app.Market()
        s.prefix = "/" + secrets.token_urlsafe(24) + "/"
        s.review_lock = threading.Lock()
        require_rejection(lambda:s.market.guard(5000,"sell",True))
        thread = threading.Thread(target=s.serve_forever,daemon=True)
        thread.start()
        def request(method,path,code):
            conn = http.client.HTTPConnection("127.0.0.1",s.server_port,timeout=4)
            try:
                conn.request(method,path,headers={"X-FIN":"view","Origin":"http://"+s.expected})
                response = conn.getresponse()
                assert response.status==code, response.status
                return response.read().decode("utf-8")
            finally:
                conn.close()
        try:
            page = request("GET",s.prefix,200)
            assert 'data-watch=""' in page and 'id="orders" hidden' in page
            assert "signDirect" in request("GET",s.prefix+"panel.js",200)
            assert not json.loads(request("GET",s.prefix+"pulse",200))["live"]
            request("GET","/app.py",403)
            request("POST",s.prefix+"prepare",403)
            app.WATCH = fake
            assert fake in request("GET",s.prefix,200)
            assert fake not in request("GET",s.prefix+"panel.js",200)
        finally:
            app.WATCH = ""
            s.shutdown()
            thread.join(3)
    print("PASS: local server, read-only default, address checksum, price and trading guards")


if "app" in globals():
    run(app)
