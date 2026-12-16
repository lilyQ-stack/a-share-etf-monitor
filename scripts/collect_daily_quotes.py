import csv,json,datetime,pathlib,requests
from decimal import Decimal as D
from zoneinfo import ZoneInfo
now=datetime.datetime.now(ZoneInfo("Asia/Shanghai"))
today=now.date().isoformat()
codes=["sh000001","sz159622","sh510300","sh510310","sh510330","sh510050","sh510180","sh510500","sh512100","sh588080"]
out=pathlib.Path("output");out.mkdir(exist_ok=True)
path=pathlib.Path("data/daily_quotes.csv")
fields="date,code,open,high,low,close,volume,turnover_cny,pct_change,source,validation,captured_at_cst".split(",")
old={}
if path.exists():
    with path.open() as f:
        old={(r["date"],r["code"]):r for r in csv.DictReader(f)}
rows=dict(old); diagnostics=[]; failures=[]
def get(url,**kw):
    r=requests.get(url,timeout=20,**kw);r.raise_for_status();return r
for code in codes:
    try:
        t=get("https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",params={"param":f"{code},day,,,60,"}).json()["data"][code]["day"]
        raw=get("https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20data=/CN_MarketDataService.getKLineData",params={"symbol":code,"scale":240,"ma":"no","datalen":60},headers={"Referer":"https://finance.sina.com.cn/","User-Agent":"Mozilla/5.0"}).text
        sina={r["day"]:r for r in json.loads(raw[raw.index("["):raw.rindex("]")+1])}
        q=[]
        try: q=get("https://qt.gtimg.cn/q="+code).text.split("~")
        except Exception: pass
        accepted=[]; conflicts=[]; differences=[]
        for i,a in enumerate(t):
            day=a[0]
            if day>today or (day==today and (now.hour,now.minute)<(15,30)): continue
            if day not in sina: continue
            b=sina[day]
            o,c,h,l,v=map(D,a[1:6]);v*=100
            tol=D("0.005") if code=="sh000001" else D("0.000001")
            if not (0<l<=min(o,c)<=max(o,c)<=h and v>=0 and all(abs(z-D(b[k]))<=tol for z,k in zip((o,h,l,c),("open","high","low","close"))) and abs(v-D(b["volume"]))<= (D(0) if code=="sh000001" else D(50))):
                conflicts.append(day)
                differences.append(dict(date=day,tencent=a,sina=b,price_deltas=[str(z-D(b[k])) for z,k in zip((o,h,l,c),("open","high","low","close"))],volume_delta=str(v-D(b["volume"]))))
                continue
            turnover=""
            if len(q)>37 and q[30][:8]==day.replace("-","") and q[30][8:12]>="1500":
                try:
                    parts=q[35].split("/")
                    if D(parts[1])*100==v and D(parts[0])==c and D(parts[2])>=0: turnover=str(D(parts[2]))
                except Exception: pass
            pct=str(round((c/D(t[i-1][2])-1)*100,4)) if i else ""
            key=(day,code[2:])
            record=dict(zip(fields,[day,code[2:],str(o),str(h),str(l),str(c),str(D(b["volume"])),turnover,pct,"tencent_price+sina_volume","dual_verified",now.isoformat()]))
            if key in old:
                if any(D(old[key][k])!=D(record[k]) for k in ("open","high","low","close","volume")):
                    conflicts.append(day);continue
                record=old[key].copy()
                if turnover and not record["turnover_cny"]: record["turnover_cny"]=turnover
            rows[key]=record;accepted.append(day)
        diagnostics.append(dict(code=code,accepted=accepted,conflicts=conflicts,differences=differences,latest_source_date=t[-1][0]))
        if not accepted or conflicts: failures.append(code)
        if (now.hour,now.minute)>=(15,30) and t[-1][0]==today and today not in accepted: failures.append(code)
    except Exception as e:
        diagnostics.append(dict(code=code,error=str(e)));failures.append(code)
report=dict(captured_at_cst=now.isoformat(),results=diagnostics,failures=failures)
(out/"quotes_diagnostic.json").write_text(json.dumps(report,ensure_ascii=False,indent=2))
print(json.dumps(report,ensure_ascii=False))
if rows!=old:
    path.parent.mkdir(exist_ok=True)
    with path.open("w",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows[k] for k in sorted(rows))
if failures: raise SystemExit("Incomplete or conflicting quotes; inspect diagnostic")
