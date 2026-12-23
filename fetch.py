"""SEC EDGAR에서 재무 데이터를, Alpha Vantage에서 최근 종가와 기업 개요(Forward P/E·PEG)를 받아 data.json을 만든다."""
import json, os, time, urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

COMPANIES = {"AAPL": 320193, "MSFT": 789019, "NVDA": 1045810, "GOOGL": 1652044,
             "AMZN": 1018724, "META": 1326801, "AVGO": 1730168, "TSLA": 1318605}

# 회사마다 항목 이름이 달라서 후보를 여러 개 둔다
FLOW = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"],
    "op_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],   # 브로드컴은 FY2025부터 ProfitLoss
    "cfo": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "sbc": ["ShareBasedCompensation", "AllocatedShareBasedCompensationExpense"],
    "da": ["DepreciationDepletionAndAmortization", "DepreciationAmortizationAndAccretionNet",
           "DepreciationAndAmortization", "DepreciationAmortizationAndOther",
           "CostOfGoodsAndServicesSoldDepreciationAndAmortization"],
    "eps": ["EarningsPerShareDiluted"],
}
# 감가상각비를 한 줄로 공시하지 않는 회사는 감가상각 + 무형자산상각을 더한다
DA_PARTS = ["Depreciation", "AmortizationOfIntangibleAssets"]
SHARES = ["WeightedAverageNumberOfDilutedSharesOutstanding"]
STOCK = {
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "investments": ["MarketableSecuritiesCurrent", "ShortTermInvestments",
                    "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "investments_lt": ["MarketableSecuritiesNoncurrent", "AvailableForSaleSecuritiesDebtSecuritiesNoncurrent"],
    "debt_long": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "debt_short": ["LongTermDebtCurrent", "DebtCurrent",
                   "LongTermDebtAndCapitalLeaseObligationsCurrent"],
    "op_lease": ["OperatingLeaseLiability"],
    "fin_lease": ["FinanceLeaseLiability"],
}
PARTS = {"op_lease": ["OperatingLeaseLiabilityCurrent", "OperatingLeaseLiabilityNoncurrent"],
         "fin_lease": ["FinanceLeaseLiabilityCurrent", "FinanceLeaseLiabilityNoncurrent"]}

def d(s):
    return date.fromisoformat(s)

def rows(facts, tag):
    units = facts.get("us-gaap", {}).get(tag, {}).get("units", {})
    return units.get("USD") or units.get("USD/shares") or units.get("shares") or []

def dur(r):
    return (d(r["end"]) - d(r["start"])).days if "start" in r else None

def latest_by_period(facts, tag):
    """{(start, end): 값}. 같은 기간이 여러 번 나오면 가장 나중에 제출된 값."""
    out = {}
    for r in sorted(rows(facts, tag), key=lambda r: r["filed"]):
        if "start" in r and r.get("form", "")[:4] in ("10-K", "10-Q"):
            out[(r["start"], r["end"])] = r["val"]
    return out

def annual(facts, tags):
    """{회계연도 말일: 값}. 1년치 값만."""
    out = {}
    for tag in tags:
        found = {}
        for r in sorted(rows(facts, tag), key=lambda r: r["filed"]):
            if r.get("form", "").startswith("10-K") and "start" in r and 340 <= dur(r) <= 380:
                found[r["end"]] = r["val"]
        for end, val in found.items():
            out.setdefault(end, val)   # 앞 순서 태그 우선
    return out

def near(a, b, days=7):
    return abs((d(a) - d(b)).days) <= days

def ttm_one(facts, tag):
    """최근 4분기 합계 = 최근 회계연도 + 올해 누적 분기 − 작년 같은 누적 분기.
    (값, 기간 말일, 누적 증가율) 또는 None."""
    per = latest_by_period(facts, tag)
    years = {e: v for (s, e), v in per.items() if 340 <= (d(e) - d(s)).days <= 380}
    if not years:
        return None
    fye = max(years)
    ytd = [(s, e, v) for (s, e), v in per.items() if e > fye and near(s, (d(fye) + timedelta(1)).isoformat())]
    if not ytd:
        return years[fye], fye, None
    s, e, v = max(ytd, key=lambda x: x[1])
    length = (d(e) - d(s)).days
    prev = [pv for (ps, pe), pv in per.items()
            if near(pe, (d(e) - timedelta(364)).isoformat()) and abs((d(pe) - d(ps)).days - length) <= 7]
    if not prev:
        return years[fye], fye, None
    growth = v / prev[-1] - 1 if prev[-1] else None
    return years[fye] + v - prev[-1], e, growth

def ttm(facts, tags):
    best = None
    for tag in tags:
        got = ttm_one(facts, tag)
        if got and (best is None or got[1] > best[1]):
            best = got
    return best

def recent_shares(facts):
    """가장 최근 분기(없으면 회계연도)의 희석 가중평균 주식수."""
    cand = []
    for tag in SHARES:
        for (s, e), v in latest_by_period(facts, tag).items():
            n = (d(e) - d(s)).days
            if 80 <= n <= 100 or 340 <= n <= 380:
                cand.append((e, -n, v))
    return max(cand)[2] if cand else None

def at(facts, tags, end):
    """end 시점 잔액과 사용한 항목 이름. 없으면 (None, None)."""
    for tag in tags:
        hit = [r for r in sorted(rows(facts, tag), key=lambda r: r["filed"]) if r["end"] == end and "start" not in r]
        if hit:
            return hit[-1]["val"], tag
    return None, None

def sec_get(url, agent):
    req = urllib.request.Request(url, headers={"User-Agent": agent})
    with urllib.request.urlopen(req, timeout=60) as res:
        return res.read()

def extension_value(cik, end, agent, prefix):
    """us-gaap에 없는 회사 자체 항목(예: nvda:MarketableSecurities...)을 해당 시점 10-K/10-Q XBRL 원본에서 찾는다.
    companyfacts에는 회사 자체 항목이 없어서 필요하다. 못 찾으면 None."""
    sub = json.loads(sec_get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", agent))
    r = sub["filings"]["recent"]
    for form, acc, doc, rep in zip(r["form"], r["accessionNumber"], r["primaryDocument"], r["reportDate"]):
        if form in ("10-K", "10-Q") and rep == end:
            break
    else:
        return None
    url = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/"
           f"{doc.rsplit('.', 1)[0]}_htm.xml")
    root = ET.fromstring(sec_get(url, agent))
    x = "{http://www.xbrl.org/2003/instance}"
    ok_ctx = {c.get("id") for c in root.iter(x + "context")
              if c.findtext(f"{x}period/{x}instant") == end and not list(c.iter(x + "segment")) and not list(c.iter(x + "scenario"))}
    for el in root:
        ns, _, name = el.tag[1:].partition("}")
        if ("us-gaap" not in ns and name.startswith(prefix) and not name.endswith("Noncurrent")
                and el.get("contextRef") in ok_ctx and (el.text or "").strip()):
            print("   확장 항목 사용:", name, el.text)
            return float(el.text)
    return None

def build(facts, cik, agent):
    series = {k: annual(facts, v) for k, v in FLOW.items()}
    series["shares"] = annual(facts, SHARES)
    ends = sorted(series["revenue"])[-4:]
    if not ends:
        raise ValueError("매출 데이터를 찾지 못함")
    years = [{"end": e, **{k: series[k].get(e) for k in series}} for e in ends]

    # 최근 4분기(TTM)
    t = {"end": None}
    got = ttm(facts, FLOW["revenue"])
    if got:
        t["revenue"], t["end"], t["growth"] = got
    for k, tags in FLOW.items():
        if k == "revenue":
            continue
        got = ttm(facts, tags)
        # 매출과 같은 기간의 값만 쓴다 (오래된 항목이 섞이지 않게)
        t[k] = got[0] if got and got[1] == t["end"] else None
    # 감가상각비 대체: 감가상각 + 무형자산상각
    if t.get("da") is None:
        parts = [ttm(facts, [p]) for p in DA_PARTS]
        if parts[0] and parts[0][1] == t["end"]:
            t["da"] = parts[0][0] + (parts[1][0] if parts[1] and parts[1][1] == t["end"] else 0)
            t["da_source"] = "+".join(DA_PARTS)
    for y in years:
        if y["da"] is None:
            dep = annual(facts, [DA_PARTS[0]]).get(y["end"])
            if dep is not None:
                y["da"] = dep + (annual(facts, [DA_PARTS[1]]).get(y["end"]) or 0)
    if t.get("growth") is None and len(years) >= 2 and years[-2]["revenue"]:
        t["growth"] = years[-1]["revenue"] / years[-2]["revenue"] - 1
    t["shares"] = recent_shares(facts)

    # 잔액은 현금 항목이 있는 가장 최근 분기 말
    cash_ends = [r["end"] for r in rows(facts, "CashAndCashEquivalentsAtCarryingValue") if "start" not in r]
    end = max(cash_ends) if cash_ends else ends[-1]
    balance, src = {"end": end}, {}
    for k, tags in STOCK.items():
        balance[k], src[k] = at(facts, tags, end)
    for k, parts in PARTS.items():
        if balance[k] is None:
            vals = [at(facts, [p], end)[0] for p in parts]
            if any(v is not None for v in vals):
                balance[k], src[k] = sum(v or 0 for v in vals), "+".join(parts)
    # 테슬라: 비유동 차입금 표준 항목이 없고 LongTermDebt(유동분 포함)만 있다
    if balance["debt_long"] is None:
        total, _ = at(facts, ["LongTermDebt"], end)
        if total is not None:
            balance["debt_long"] = total - (at(facts, ["LongTermDebtCurrent"], end)[0] or 0)
            src["debt_long"] = "LongTermDebt-LongTermDebtCurrent"
    # 엔비디아: 유가증권을 회사 자체 항목으로 공시한다
    if balance["investments"] is None:
        try:
            balance["investments"] = extension_value(cik, end, agent, "MarketableSecurities")
            src["investments"] = "extension:MarketableSecurities" if balance["investments"] is not None else None
        except Exception as e:
            print("   확장 항목 조회 실패:", e)
    # 차입금 항목에 금융리스가 이미 들어 있으면 따로 더하지 않는다
    if "CapitalLease" in (src.get("debt_long") or "") + (src.get("debt_short") or ""):
        balance["fin_lease"], src["fin_lease"] = None, "차입금에 포함"
    balance["sources"] = src
    return {"years": years, "ttm": t, "balance": balance}

def av_price(ticker, key):
    """Alpha Vantage 무료 API(GLOBAL_QUOTE)에서 최근 종가와 거래일."""
    q = av_call(f"function=GLOBAL_QUOTE&symbol={ticker}", key).get("Global Quote") or {}
    if not q.get("05. price"):
        raise ValueError("응답에 종가가 없음 (키 또는 호출 한도 확인)")
    return {"close": float(q["05. price"]), "date": q["07. latest trading day"], "source": "Alpha Vantage"}

def da_tags(facts):
    """로그용: 감가상각 관련 항목 이름과 가장 최근 기간 말일 (회사 자체 항목 포함)."""
    out = {}
    for ns, tags in facts.items():
        for tag, body in tags.items():
            if "Depreciation" in tag or tag == "AmortizationOfIntangibleAssets":
                ends = [r["end"] for u in body.get("units", {}).values() for r in u if "start" in r]
                if ends:
                    out[f"{ns}:{tag}"] = max(ends)
    return out

def av_call(params, key):
    url = "https://www.alphavantage.co/query?" + params + f"&apikey={key}"
    with urllib.request.urlopen(urllib.request.Request(url), timeout=30) as res:
        d = json.loads(res.read().decode())
    if "Information" in d or "Note" in d:
        msg = str(d.get("Information") or d.get("Note")).replace(key, "***")[:300]
        raise ValueError("Alpha Vantage 안내: " + msg)
    return d

def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None   # "None", "-", 빈 값

def av_overview(ticker, key):
    """Alpha Vantage 기업 개요(OVERVIEW)의 애널리스트 추정 기반 멀티플."""
    d = av_call(f"function=OVERVIEW&symbol={ticker}", key)
    if d.get("Symbol") != ticker:
        raise ValueError("응답에 기업 개요가 없음")
    return {"forward_pe": num(d.get("ForwardPE")), "peg": num(d.get("PEGRatio")),
            "trailing_pe": num(d.get("TrailingPE")), "latest_quarter": d.get("LatestQuarter"),
            "fetched": datetime.now(timezone.utc).date().isoformat(), "source": "Alpha Vantage"}

def previous_data():
    """지난번 배포된 data.json. 호출이 실패하면 이전 값을 그대로 쓰기 위함."""
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" not in repo:
        return {}
    owner, name = repo.split("/", 1)
    try:
        with urllib.request.urlopen(f"https://{owner.lower()}.github.io/{name}/data.json", timeout=30) as res:
            return json.loads(res.read().decode()).get("companies", {})
    except Exception as e:
        print("이전 data.json을 못 읽음:", type(e).__name__, e)
        return {}

def overview_stale(prev):
    """기업 개요는 천천히 바뀌므로 7일에 한 번만 새로 받는다 (무료 한도 하루 25회)."""
    ov = (prev or {}).get("overview")
    if not ov or not ov.get("fetched"):
        return True
    age = datetime.now(timezone.utc).date() - datetime.fromisoformat(ov["fetched"]).date()
    return age.days >= 7

def main():
    agent = f"bigtech-multiples {os.environ['SEC_EMAIL']}"
    key = os.environ.get("ALPHAVANTAGE_KEY", "").strip()
    if not key:
        print("ALPHAVANTAGE_KEY 비밀값이 없어 종가와 기업 개요는 건너뜀")
    prev = previous_data()
    result = {}
    for ticker, cik in COMPANIES.items():
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        facts = json.loads(sec_get(url, agent))["facts"]
        c = build(facts, cik, agent)
        p = prev.get(ticker, {})
        c["price"] = p.get("price")
        c["overview"] = p.get("overview")
        result[ticker] = c
        print(ticker, "FY", c["years"][-1]["end"], "TTM", c["ttm"]["end"], "잔액", c["balance"]["end"])
        print("   TTM:", {k: v for k, v in c["ttm"].items()})
        print("   잔액:", c["balance"])
        print("   감가상각 항목:", da_tags(facts))
        time.sleep(0.5)
    if key:
        # 기업 개요를 먼저 받는다: 7일에 한 번이라 한도에 걸려도 다음 날 종가로 채워진다
        for ticker, c in result.items():
            if overview_stale(c):
                try:
                    c["overview"] = av_overview(ticker, key)
                except Exception as e:
                    print("  ", ticker, "기업 개요 조회 실패, 이전 값 유지:", type(e).__name__, e)
                time.sleep(13)   # 무료 키는 분당 호출 수가 적다
            print("  ", ticker, "기업 개요:", c["overview"])
        for ticker, c in result.items():
            try:
                c["price"] = av_price(ticker, key)
            except Exception as e:
                print("  ", ticker, "주가 조회 실패, 이전 값 유지:", type(e).__name__, e)
            time.sleep(13)
            print("  ", ticker, "주가:", c["price"])
    with open("data.json", "w") as f:
        json.dump({"updated": datetime.now(timezone.utc).date().isoformat(), "companies": result}, f)

if __name__ == "__main__":
    main()
