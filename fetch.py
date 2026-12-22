"""SEC EDGAR에서 최근 회계연도 재무 데이터를 받아 data.json을 만든다."""
import json, os, time, urllib.request
from datetime import date, datetime, timezone

COMPANIES = {"AAPL": 320193, "MSFT": 789019, "NVDA": 1045810, "GOOGL": 1652044,
             "AMZN": 1018724, "META": 1326801, "AVGO": 1730168, "TSLA": 1318605}

# 회사마다 항목 이름이 달라서 후보를 여러 개 둔다
FLOW = {
    "revenue": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"],
    "op_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss"],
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

def build(facts):
    series = {k: annual(facts, v) for k, v in FLOW.items()}
    ends = sorted(series["revenue"])[-4:]
    if not ends:
        raise ValueError("매출 데이터를 찾지 못함")
    years = [{"end": e, **{k: series[k].get(e) for k in FLOW}} for e in ends]
    balance = {k: at(facts, v, ends[-1]) for k, v in STOCK.items()}
    return {"years": years, "balance": balance}

def main():
    agent = f"bigtech-multiples {os.environ['SEC_EMAIL']}"
    result = {}
    for ticker, cik in COMPANIES.items():
        url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
        req = urllib.request.Request(url, headers={"User-Agent": agent})
        with urllib.request.urlopen(req, timeout=60) as res:
            result[ticker] = build(json.load(res)["facts"])
        print(ticker, result[ticker]["years"][-1]["end"], "OK")
        time.sleep(0.5)
    with open("data.json", "w") as f:
        json.dump({"updated": datetime.now(timezone.utc).date().isoformat(), "companies": result}, f)

if __name__ == "__main__":
    main()
