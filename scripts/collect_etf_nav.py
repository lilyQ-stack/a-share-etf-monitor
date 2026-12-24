"""Collect daily unit NAV and calculate explicitly provisional ETF net creations.
Raw clearing shares are read-only. No missing values are imputed."""
import csv, json, re, time, datetime as dt
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup

DATA=Path("data")
OUT=Path("output/nav"); OUT.mkdir(parents=True,exist_ok=True)
CODES={"510300":"沪深300","510310":"沪深300","510330":"沪深300","159919":"沪深300",
       "510050":"上证50","510180":"上证180","510500":"中证500","512100":"中证1000","588080":"科创50"}
BASE=[c for c in CODES if c!="159919"]
NOW=dt.datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()
HEALTH={"generated_at_cst":NOW,"funds":{},"method":"daily change in cleared shares × same-day per-unit NAV; indicative estimate, not actual cash flow","split_check":"event field + apparent NAV return consistency + large share change guard; official conversion announcements not independently exhaustively checked"}
EM="https://api.fund.eastmoney.com/f10/lsjz"
SINA="https://stock.finance.sina.com.cn/fundInfo/view/FundInfo_LSJZ.php"
JS="https://www.jsfund.cn/Services/cn/jsp/product/NavHistory.jsp"
# Exact official cash distribution review; cash dividends do not change the share count.
CASH_DIVIDENDS={("2026-12-02","510050"): (Decimal("0.052"),"https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-11-25/510050_20261125_6HA6.pdf")}
HEALTH["reviewed_cash_distributions"]=[{"date":d,"code":c,"cash_per_unit_cny":str(v[0]),"official_notice":v[1]} for (d,c),v in CASH_DIVIDENDS.items()]
session=requests.Session()
session.headers.update({"User-Agent":"Mozilla/5.0 (compatible; ETF-data-audit/1.0)","Accept":"*/*"})
def get(url, filename, params=None, headers=None):
    for i in range(3):
        try:
            r=session.get(url,params=params,headers=headers,timeout=(6,15))
            r.raise_for_status()
            (OUT/filename).write_bytes(r.content)
            return r
        except requests.RequestException as e:
            if i==2: raise
            time.sleep(1+i)
def num(x):
    try:
        d=Decimal(str(x).strip().replace(",","").rstrip("%"))
        return d if d.is_finite() else None
    except (InvalidOperation,ValueError): return None
def date(x):
    m=re.fullmatch(r"\s*(\d{4})[-/年](\d{1,2})[-/月](\d{1,2})日?\s*",str(x))
    if m:
        try: return dt.date(*map(int,m.groups())).isoformat()
        except ValueError: pass
    return None
def read_csv(path):
    return list(csv.DictReader(path.open(encoding="utf-8-sig"))) if path.exists() else []
def put_csv(path,rows,fields):
    temp=path.with_suffix(".tmp")
    with temp.open("w",encoding="utf-8",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)
    temp.replace(path)
def insert(out,d,nav,ret=None,event="",source=""):
    if not d or nav is None or nav<=0: return
    if d in out and out[d]["nav"]!=nav: raise ValueError("conflicting NAV "+d)
    out[d]={"nav":nav,"ret":ret,"event":event,"source":source}
def eastmoney(code,start,end):
    out={}
    for i in range(1,16):
        r=get(EM,f"{code}_em_{i}.json",{"fundCode":code,"pageIndex":i,"pageSize":20,"startDate":start,"endDate":end},{"Referer":f"https://fundf10.eastmoney.com/jjjz_{code}.html"})
        obj=r.json()
        if str(obj.get("ErrCode")) not in ("0","None"): raise ValueError("Eastmoney error")
        rows=obj["Data"]["LSJZList"]
        if not rows: break
        old=len(out)
        for row in rows:
            d=date(row.get("FSRQ"))
            if d and start<=d<=end:
                insert(out,d,num(row.get("DWJZ")),num(row.get("JZZZL")),str(row.get("FHFCZ") or ""),r.url)
        if len(out)==old: break
        if len(rows)<20 or int(obj.get("TotalCount") or 100000)<=20*i: break
    return out
def parse_html(r,source):
    # Select by semantic column labels rather than table index or closing price.
    r.encoding=r.apparent_encoding if not r.encoding or r.encoding.lower()=="iso-8859-1" else r.encoding
    soup=BeautifulSoup(r.text,"html.parser")
    out={}
    for table in soup.find_all("table"):
        idx=None
        for tr in table.find_all("tr"):
            cells=[" ".join(td.stripped_strings).replace(" ","") for td in tr.find_all(["td","th"],recursive=False)]
            if not cells: continue
            if idx is None:
                di=next((i for i,c in enumerate(cells) if "日期" in c),None)
                ni=next((i for i,c in enumerate(cells) if ("单位净值" in c or "份额净值" in c or "基金净值" in c) and "累计" not in c),None)
                ri=next((i for i,c in enumerate(cells) if "增长率" in c or "日涨跌" in c),None)
                if di is not None and ni is not None: idx=(di,ni,ri)
                continue
            di,ni,ri=idx
            if max(di,ni)>=len(cells): continue
            insert(out,date(cells[di]),num(cells[ni]),num(cells[ri]) if ri is not None and ri<len(cells) else None,"",source)
    if not out: raise ValueError("NAV table not found")
    return soup,out
def sina(code,start,end):
    # Public historical-table pagination API, inspected in actual returned HTML source.
    endpoint="https://stock.finance.sina.com.cn/fundInfo/api/openapi.php/CaihuiFundInfoService.getNav"
    merged={}
    r=get(SINA,f"{code}_sina_1.html",{"symbol":code})
    soup,out=parse_html(r,r.url)
    if code not in soup.get_text(" ",strip=True): raise ValueError("fund identity not found")
    for d,v in out.items():
        if start<=d<=end: merged[d]=v
    if min(out)<=start: return merged
    for i in range(1,16):
        resp=get(endpoint,f"{code}_sina_api_{i}.json",{"symbol":code,"datefrom":start,"dateto":end,"page":i},{"Referer":r.url})
        info=resp.json()["result"]["data"]; rows=info["data"] or []
        if not rows: break
        for row in rows:
            d=date(str(row.get("fbrq",""))[:10])
            v=num(row.get("jjjz"))
            if not d or v is None or v<=0: raise ValueError("invalid Sina API row")
            if not start<=d<=end: continue
            if d in merged and merged[d]["nav"]!=v: raise ValueError("Sina page and API disagree "+d)
            if d not in merged: insert(merged,d,v,None,"",resp.url)
        if i*20>=int(info.get("total_num") or 0): break
    return merged
def jsfund(code,start,end):
    r=get(JS,f"{code}_official.html",{"FundCode":code,"SiteID":"1"})
    soup,out=parse_html(r,r.url)
    if code!="159919" or "嘉实沪深300ETF" not in soup.get_text(" ",strip=True): raise ValueError("manager fund identity not found")
    return {d:v for d,v in out.items() if start<=d<=end}
def write_health():
    (DATA/"etf_nav_health.json").write_text(json.dumps(HEALTH,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
def main():
    shares={}
    for fn in ("sse_shares.csv","szse_shares.csv"):
        for row in read_csv(DATA/fn):
            d,c=row["date"],row["code"]
            if c not in CODES or row["index"]!=CODES[c]: raise ValueError("unexpected shares identity")
            val=num(row["shares"])
            if not date(d) or val is None or val<=0 or (d,c) in shares: raise ValueError("invalid or duplicate clearing shares")
            shares[d,c]=val
    if not shares: raise ValueError("no shares files")
    first_sse=min(d for d,c in shares if c in BASE)
    days=sorted({d for d,c in shares if d>=first_sse})
    nav_path=DATA/"etf_nav.csv"
    existing={(r["date"],r["code"]):r for r in read_csv(nav_path)}
    navs=dict(existing)
    warnings={}
    for code in CODES:
        target=sorted(d for d,c in shares if c==code)
        if not target: continue
        missing=[d for d in target if (d,code) not in existing or existing[d,code]["verification"] not in ("official_manager","dual_public")]
        start=min([target[max(0,len(target)-7)]]+missing);end=target[-1]
        sources={}; errors={}
        for source,func in [("eastmoney",eastmoney),("sina",sina)]+([("jsfund_official",jsfund)] if code=="159919" else []):
            try: sources[source]=func(code,start,end)
            except Exception as e: errors[source]=str(e)[:300]; print(code,source,"ERROR",str(e)[:300],flush=True)
        conflicts=[]; accepted=0
        for d in target:
            if not start<=d<=end: continue
            candidates={s:rows[d] for s,rows in sources.items() if d in rows}
            if not candidates: continue
            vals={t["nav"] for t in candidates.values()}
            if len(vals)>1:
                conflicts.append(d);warnings[d,code]="source_conflict";continue
            quality="official_manager" if "jsfund_official" in candidates else ("dual_public" if len(candidates)>=2 else "single_public")
            # Single public source is diagnostic only and cannot be used for amounts.
            value=next(iter(vals))
            if (d,code) in existing:
                old=existing[d,code]
                if num(old["unit_nav"])!=value:
                    warnings[d,code]="historical_correction_unverified";conflicts.append(d);continue
                if old["verification"] in ("official_manager","dual_public") and quality=="single_public":
                    continue
            ret=next((v["ret"] for v in candidates.values() if v["ret"] is not None),None)
            navs[d,code]={"date":d,"code":code,"index":CODES[code],"unit_nav":str(value),"verification":quality,
                          "reported_return_pct":str(ret) if ret is not None else "",
                          "event":candidates.get("eastmoney",{}).get("event",""),
                          "sources":" | ".join(f"{s}:{v['source']}" for s,v in candidates.items()),"captured_at_cst":NOW}
            accepted+=1
        HEALTH["funds"][code]={"expected":len(target),"requested_start":start,"requested_end":end,
             "source_counts":{s:len(rows) for s,rows in sources.items()},"errors":errors,"conflicts":conflicts,
             "collected_or_refreshed":accepted,"quality_counts":{q:sum((d,code) in navs and navs[d,code]["verification"]==q and (d,code) not in warnings for d in target) for q in ("official_manager","dual_public","single_public")},
             "latest_expected":end,"latest_verified":max((d for d in target if (d,code) in navs and navs[d,code]["verification"]!="single_public" and (d,code) not in warnings),default=None)}
        print(code,json.dumps(HEALTH["funds"][code],ensure_ascii=False),flush=True)
    for k,reason in warnings.items():
        if k in navs:
            navs[k]=dict(navs[k],verification=reason)
    navfields=["date","code","index","unit_nav","verification","reported_return_pct","event","sources","captured_at_cst"]
    put_csv(nav_path,[navs[k] for k in sorted(navs)],navfields)
    flow={}
    for di,d in enumerate(days):
        for code in CODES:
            if (d,code) not in shares: continue
            prev=days[di-1] if di else ""
            cur=navs.get((d,code),{});prior=navs.get((prev,code),{})
            v=num(cur.get("unit_nav"));p=num(prior.get("unit_nav"));ret=num(cur.get("reported_return_pct"))
            delta=shares[d,code]-shares[prev,code] if (prev,code) in shares else None
            amount=None
            event=cur.get("event","").strip()
            cash=CASH_DIVIDENDS.get((d,code))
            cash_verified=cash is not None and num(event)==cash[0]
            event_review=cash[1] if cash_verified else ""
            good=("official_manager","dual_public")
            if delta is None: status="missing_previous_clearing_day"
            elif cur.get("verification") not in good: status="unverified_current_nav"
            elif prior.get("verification") not in good or not p or ret is None: status="unverified_split_check"
            elif event not in ("","-","—","--","无","None") and not cash_verified: status="distribution_or_conversion_event_review"
            elif abs(((v+(cash[0] if cash_verified else Decimal(0)))/p-1)*100-ret)>Decimal("0.30") or abs(delta/shares[prev,code])>Decimal("0.20"): status="possible_conversion_review"
            else:
                amount=delta*v
                status="provisional_estimate"
            flow[d,code]={"date":d,"previous_date":prev,"code":code,"index":CODES[code],"shares":str(shares[d,code]),
              "previous_shares":str(shares[prev,code]) if (prev,code) in shares else "",
              "delta_shares":str(delta) if delta is not None else "","unit_nav":str(v) if v is not None else "",
              "nav_verification":cur.get("verification","missing"),"event_review":event_review,"estimated_net_cny":str(amount) if amount is not None else "","status":status}
    flowfields=["date","previous_date","code","index","shares","previous_shares","delta_shares","unit_nav","nav_verification","event_review","estimated_net_cny","status"]
    put_csv(DATA/"etf_net_flows.csv",[flow[k] for k in sorted(flow)],flowfields)
    summary={"as_of_clearing_date":days[-1],"generated_at_cst":NOW,"note":"indicative net creation estimates, not actual cash flow; conversion announcement verification pending","samples":{}}
    for name,codes in (("baseline_8",BASE),("expanded_9",list(CODES))):
        groups={g:[c for c in codes if CODES[c]==g] for g in dict.fromkeys(CODES.values())}
        groups["all"]=codes
        result={}
        for win in (1,5,20):
            ds=days[-win:];result[str(win)]={}
            for group,cs in groups.items():
                rows=[flow.get((d,c),{}) for d in ds for c in cs]
                valid=[num(r.get("estimated_net_cny")) for r in rows if r.get("status")=="provisional_estimate"]
                full=len(ds)==win and len(valid)==win*len(cs) and all(v is not None for v in valid)
                directions=[]
                for c in cs:
                    vals=[num(flow.get((d,c),{}).get("delta_shares")) for d in ds]
                    if len(ds)<win or any(v is None for v in vals): directions.append("missing")
                    else:
                        s=sum(vals);directions.append("up" if s>0 else "down" if s<0 else "flat")
                direction="missing" if "missing" in directions else ("mixed" if "up" in directions and "down" in directions else "up" if "up" in directions else "down" if "down" in directions else "flat")
                result[str(win)][group]={"complete":full,"verified_daily_rows":len(valid),"required_daily_rows":win*len(cs),"estimated_net_cny":str(sum(valid)) if full else None,"share_direction":direction,"fund_directions":dict(zip(cs,directions))}
        summary["samples"][name]=result
    (DATA/"etf_flow_summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    HEALTH["latest_clearing_date"]=days[-1]
    HEALTH["nav_rows"]=len(navs)
    HEALTH["provisional_daily_flow_rows"]=sum(r["status"]=="provisional_estimate" for r in flow.values())
    HEALTH["flow_complete"]= {k:{w:g["all"]["complete"] for w,g in v.items()} for k,v in summary["samples"].items()}
    write_health()
    print("HEALTH",json.dumps(HEALTH,ensure_ascii=False),flush=True)
if __name__=="__main__": main()
