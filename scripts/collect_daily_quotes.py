import csv,json,datetime, pathlib, requests
from zoneinfo import ZoneInfo
from decimal import Decimal
now=datetime.datetime.now(ZoneInfo("Asia/Shanghai"))
codes=["sh000001","sz159622","sh510300","sh510310","sh510330","sh510050","sh510180","sh510500","sh512100","sh588080"]
out=pathlib.Path("output");out.mkdir(exist_ok=True)
results=[]
for code in codes:
    for provider in ("tencent","sina","eastmoney"):
        try:
            if provider=="tencent":
                url="https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
                j=requests.get(url,params={"param":f"{code},day,,,10,"},timeout=20).json()
                rows=j["data"][code]["day"]
                sample=rows[-3:]
                try:
                    quote=requests.get("https://qt.gtimg.cn/q="+code,timeout=15)
                    quote.raise_for_status()
                    fields=quote.text.split("~")
                    results.append(dict(code=code,provider="tencent_snapshot",ok=len(fields)>45,sample=fields[:50]))
                except Exception as e:
                    results.append(dict(code=code,provider="tencent_snapshot",ok=False,error=str(e)))
            elif provider=="sina":
                url="https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20data=/CN_MarketDataService.getKLineData"
                resp=requests.get(url,params={"symbol":code,"scale":240,"ma":"no","datalen":10},headers={"Referer":"https://finance.sina.com.cn/","User-Agent":"Mozilla/5.0"},timeout=15)
                resp.raise_for_status()
                raw=resp.text
                sample=json.loads(raw[raw.index("["):raw.rindex("]")+1])[-3:]
            else:
                url="https://push2his.eastmoney.com/api/qt/stock/kline/get"
                j=requests.get(url,params={"secid":("1." if code.startswith("sh") else "0.")+code[2:],"klt":101,"fqt":0,"lmt":10,"end":"20500101","fields1":"f1,f2,f3,f4,f5,f6","fields2":"f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"},timeout=20).json()
                sample=j["data"]["klines"][-3:]
            results.append(dict(code=code,provider=provider,ok=bool(sample),sample=sample,url=url))
        except Exception as e:
            results.append(dict(code=code,provider=provider,ok=False,error=str(e)))
report={"mode":"probe_only","captured_at_cst":now.isoformat(),"results":results}
(out/"quotes_diagnostic.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report,ensure_ascii=False,indent=2))
if not all(any(x["ok"] for x in results if x["code"]==c) for c in codes):
    raise SystemExit("At least one symbol has no available source")
