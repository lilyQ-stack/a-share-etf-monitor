#!/usr/bin/env python3
"""Independent, fail-closed validation collector for SZSE 159919 clearing shares.
Never changes SSE records. Dates are the exchange's explicit post-clearing dates.
"""
import csv
import json
import os
import time
from datetime import datetime, timedelta, date
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

CODE = "159919"
INDEX = "沪深300"
URL = "https://www.szse.cn/api/report/ShowReport/data"
PAGE = "https://www.szse.cn/market/fund/volume/etf/index.html"
DATA = Path("data/szse_shares.csv")
SSE = Path("data/sse_shares.csv")
OUT = Path("output")
FIELDS = ["date","code","index","shares_10k","shares","source","captured_at_cst"]
TZ = ZoneInfo("Asia/Shanghai")

def parse_block(obj, first, last, expected_page, now):
    if not isinstance(obj, list) or len(obj) != 1 or not isinstance(obj[0], dict):
        raise ValueError("unexpected response root")
    b = obj[0]
    if b.get("error"):
        raise ValueError("exchange error: " + str(b["error"]))
    m = b["metadata"]
    if m.get("catalogid") != "scsj_fund_jjgm" or m.get("tabkey") != "tab1":
        raise ValueError("unexpected report identity")
    if "当日清算后数据" not in str(m.get("footer", "")):
        raise ValueError("missing exchange post-clearing definition")
    if "万份" not in str(m["cols"].get("current_size", "")):
        raise ValueError("missing official share unit")
    if int(m["pageno"]) != expected_page:
        raise ValueError("wrong pagination")
    pages, count = int(m["pagecount"]), int(m["recordcount"])
    if count < 0 or pages < 0 or pages > 15:
        raise ValueError("unexpected pagination totals")
    rows = b["data"]
    if not isinstance(rows, list):
        raise ValueError("invalid data rows")
    selected = []
    for r in rows:
        if str(r["fund_code"]).strip() != CODE:
            raise ValueError("unexpected fund code")
        if "沪深300" not in str(r["security_short_name"]) or "嘉实" not in str(r["security_short_name"]):
            raise ValueError("unexpected fund identity")
        day = date.fromisoformat(str(r["size_date"]).strip())
        if not (first <= day <= last) or day.weekday() >= 5:
            raise ValueError("unexpected clearing date")
        vol = Decimal(str(r["current_size"]).replace(",", "").strip())
        shares = vol * 10000
        if not vol.is_finite() or vol <= 0 or shares != shares.to_integral_value():
            raise ValueError("invalid share count")
        selected.append(dict(date=day.isoformat(), code=CODE, index=INDEX,
                             shares_10k=format(vol,"f"), shares=str(int(shares)),
                             source=URL, captured_at_cst=now.isoformat()))
    return selected, pages, count

def fetch(now, raw):
    # 90 calendar days on every run, within exchange's 6-month range.
    # Re-query overlapping data so missed trigger dates recover automatically.
    last = now.date()
    first = last - timedelta(days=90)
    session = requests.Session()
    session.headers.update({"User-Agent":"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/125.0 Safari/537.36",
                            "Referer":PAGE,"Accept":"application/json, text/javascript, */*; q=0.01"})
    selected = []
    expected = None
    num = 1
    while True:
        params = {"SHOWTYPE":"JSON","CATALOGID":"scsj_fund_jjgm","TABKEY":"tab1",
                  "txtDm":CODE,"txtStart":first.isoformat(),"txtEnd":last.isoformat(),
                  "jjlb":"ETF","tab1PAGENO":str(num)}
        for attempt in range(3):
            try:
                response = session.get(URL, params=params, timeout=30)
                response.raise_for_status()  # TLS verification stays enabled.
                obj = response.json()
                break
            except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
                if attempt == 2:
                    raise
                print(f"SZSE connection attempt {attempt+1} failed: {type(exc).__name__}; retrying")
                time.sleep(2 ** (attempt+1))
        raw.append({"request_url":response.url,"response":obj})
        rows, pages, count = parse_block(obj,first,last,num,now)
        if expected is None:
            expected = (pages,count)
        elif expected != (pages,count):
            raise ValueError("pagination totals changed")
        selected.extend(rows)
        if num >= pages:
            break
        num += 1
        time.sleep(1)
    if not selected or len(selected) != expected[1] or len({r["date"] for r in selected}) != len(selected):
        raise ValueError("incomplete/duplicate historical response")
    # Existing SSE archive supplies the known trading dates for an overlap check.
    with SSE.open(newline="",encoding="utf-8") as f:
        sse = {r["date"] for r in csv.DictReader(f)}
    returned = {r["date"] for r in selected}
    overlap = sorted(sse & returned)
    if len(overlap) < 6:
        raise ValueError("fewer than six verified overlapping trading days")
    lo, hi = max(first.isoformat(), min(sse)), min(max(sse), max(returned))
    expected_dates = {d for d in sse if lo <= d <= hi}
    missing = sorted(expected_dates - returned)
    if missing:
        raise ValueError(f"missing known trading dates: {missing}")
    return selected, overlap, sorted(d for d in sse if hi < d <= last.isoformat())

def persist(rows):
    old = []
    if DATA.exists():
        with DATA.open(newline="",encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != FIELDS:
                raise ValueError("unexpected stored schema")
            old = list(reader)
    by_key = {(r["date"],r["code"]): r for r in old}
    if len(by_key) != len(old) or any(r["code"] != CODE for r in old):
        raise ValueError("invalid historical keys")
    for r in rows:
        key = (r["date"],r["code"])
        if key in by_key and by_key[key]["shares"] != r["shares"]:
            raise ValueError(f"exchange history revision {key}; manual review")
        by_key.setdefault(key,r)
    added = len(by_key)-len(old)
    if added:
        DATA.parent.mkdir(parents=True,exist_ok=True)
        tmp = DATA.with_suffix(".tmp")
        with tmp.open("w",newline="",encoding="utf-8") as f:
            writer=csv.DictWriter(f,fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(sorted(by_key.values(),key=lambda r:r["date"]))
        os.replace(tmp,DATA)
    return added

def main():
    now=datetime.now(TZ)
    OUT.mkdir(parents=True,exist_ok=True)
    raw=[]
    diag={"code":CODE,"source":URL,"source_page":PAGE,"captured_at_cst":now.isoformat(),
          "status":"not_verified","new_rows":0}
    try:
        rows, overlap, recent_missing=fetch(now,raw)
        diag.update({"rows":len(rows),"min_date":min(r["date"] for r in rows),
                     "max_date":max(r["date"] for r in rows),"overlap_days":len(overlap),
                     "newer_sse_dates_not_yet_available":recent_missing,
                     "date_basis":"official post-clearing date","unit":"shares"})
        diag["new_rows"]=persist(rows)
        diag["status"]="verified_delayed" if recent_missing else "verified"
    except Exception as exc:
        diag["error"]=f"{type(exc).__name__}: {exc}"
    finally:
        (OUT/"szse_diagnostic.json").write_text(json.dumps(diag,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        (OUT/"szse_raw.json").write_text(json.dumps(raw,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(diag,ensure_ascii=False,indent=2))
    if diag["status"] not in ("verified","verified_delayed"):
        raise SystemExit("No verified SZSE data; see diagnostic")
if __name__=="__main__":
    main()
