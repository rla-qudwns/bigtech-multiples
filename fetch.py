"""SEC EDGAR에서 최근 회계연도 재무 데이터를 받아 data.json을 만든다."""
import json, os, time, urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone

COMPANIES = {"AAPL": 320193, "MSFT": 789019, "NVDA": 1045810, "GOOGL": 1652044,
             "AMZN": 1018724, "META": 1326801, "AVGO": 1730168, "TSLA": 1318605}

# 회사마다 항목 이름이 달라서 후보를 여러 개 둔다
FLOW = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"],
    "op_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],   # 브로드컴은 FY2025부터 ProfitLoss
    "cfo": ["NetCashProvidedByUsedInOperatingActivities"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "shares": ["WeightedAverageNumberOfDilutedSharesOutstanding"],
}
STOCK = {
    "cash": ["CashAndCashEquivalentsAtCarryingValue"],
    "investments": ["MarketableSecuritiesCurrent", "ShortTermInvestments",
                    "AvailableForSaleSecuritiesDebtSecuritiesCurrent"],
    "debt_long": ["LongTermDebtNoncurrent", "LongTermDebtAndCapitalLeaseObligations"],
    "debt_short": ["LongTermDebtCurrent", "DebtCurrent", "LongTermDebtAndCapitalLeaseObligationsCurrent"],
}

def rows(facts, tag):
    units = facts.get("us-gaap", {}).get(tag, {}).get("units", {})
    return units.get("USD") or units.get("shares") or []

def annual(facts, tags):
    """{회계연도 말일: 값}. 10-K의 1년치 값만, 정정 공시가 있으면 최신 것."""
    out = {}
    for tag in tags:
        found = {}
        for r in sorted(rows(facts, tag), key=lambda r: r["filed"]):
            if not r.get("form", "").startswith("10-K") or "start" not in r:
                continue
            days = (date.fromisoformat(r["end"]) - date.fromisoformat(r["start"])).days
            if 340 <= days <= 380:
                found[r["end"]] = r["val"]
        for end, val in found.items():
            out.setdefault(end, val)   # 앞 순서 태그 우선
    return out

def at(facts, tags, end):
    """회계연도 말일 시점의 잔액. 없으면 None."""
    for tag in tags:
        hit = [r for r in sorted(rows(facts, tag), key=lambda r: r["filed"]) if r["end"] == end]
        if hit:
            return hit[-1]["val"]
    return None

def sec_get(url, agent):
    req = urllib.request.Request(url, headers={"User-Agent": agent})
    with urllib.request.urlopen(req, timeout=60) as res:
        return res.read()

def extension_value(cik, end, agent, prefix):
    """us-gaap에 없는 회사 자체 항목(예: nvda:MarketableSecurities...)을 최신 10-K XBRL 원본에서 찾는다.
    companyfacts에는 회사 자체 항목이 없어서 필요하다. 못 찾으면 None."""
    sub = json.loads(sec_get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", agent))
    r = sub["filings"]["recent"]
    for form, acc, doc, rep in zip(r["form"], r["accessionNumber"], r["primaryDocument"], r["reportDate"]):
        if form == "10-K" and rep == end:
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
    ends = sorted(series["revenue"])[-4:]
    if not ends:
        raise ValueError("매출 데이터를 찾지 못함")
    years = [{"end": e, **{k: series[k].get(e) for k in FLOW}} for e in ends]
    end = ends[-1]
    balance = {k: at(facts, v, end) for k, v in STOCK.items()}
    # 테슬라: 비유동 차입금 표준 항목이 없고 LongTermDebt(유동분 제외 차입금)만 있다
    if balance["debt_long"] is None:
        total = at(facts, ["LongTermDebt"], end)
        if total is not None:
            balance["debt_long"] = total - (at(facts, ["LongTermDebtCurrent"], end) or 0)
    # 엔비디아: 유가증권을 회사 자체 항목으로 공시한다
    if balance["investments"] is None:
        try:
            balance["investments"] = extension_value(cik, end, agent, "MarketableSecurities")
        except Exception as e:
            print("   확장 항목 조회 실패:", e)
    return {"years": years, "balance": balance}

def main():
    agent = f"bigtech-multiples {os.environ['SEC_EMAIL']}"
    result = {}
    for ticker, cik in COMPANIES.items():
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        result[ticker] = build(json.loads(sec_get(url, agent))["facts"], cik, agent)
        print(ticker, result[ticker]["years"][-1]["end"], "OK", result[ticker]["balance"])
        time.sleep(0.5)
    with open("data.json", "w") as f:
        json.dump({"updated": datetime.now(timezone.utc).date().isoformat(), "companies": result}, f)

if __name__ == "__main__":
    main()
