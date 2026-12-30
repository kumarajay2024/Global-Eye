#!/usr/bin/env python3
"""
Automated Multi-Asset Market Sentiment Fetcher
----------------------------------------------
Fetches free, no-API-key sentiment data and updates Market_Sentiment_Data_Sources.xlsx:
  1. Bitcoin (BTC/USD)     -> Alternative.me Crypto Fear & Greed Index API
  2. Gold, Silver, Crude Oil, Natural Gas, US30 -> Official CFTC COT Socrata API (Legacy Futures)
  3. Nifty 50, Sensex (proxy), Bank Nifty       -> NSE India /api/allIndices (India VIX & Breadth)

Updates:
  - Daily_Sentiment_Tracker tab (in-place, preserving Excel formulas & styling)
  - Sentiment_History_Log tab (appends a dated snapshot every run for EOD tracking)

Requirements:
  pip install requests openpyxl

Usage:
  python fetch_market_sentiment.py
  python fetch_market_sentiment.py --file path/to/Market_Sentiment_Data_Sources.xlsx
"""

import argparse
import datetime
import os
import sys
import time
import requests
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment

DEFAULT_EXCEL = "Market_Sentiment_Data_Sources.xlsx"

# =============================================================================
# 1. BITCOIN: Alternative.me Crypto Fear & Greed Index
# =============================================================================
def fetch_bitcoin_fng():
    url = "https://api.alternative.me/fng/?limit=1"
    resp = requests.get(url, timeout=15)
    resp.raise_for_status()
    item = resp.json()["data"][0]
    val = int(item["value"])
    label = item["value_classification"]

    # Map 0-100 scale to -2..+2 score
    if val >= 75:
        score = 2
    elif val >= 55:
        score = 1
    elif val >= 45:
        score = 0
    elif val >= 25:
        score = -1
    else:
        score = -2

    return {
        "reading": f"Alt.me F&G: {val} ({label})",
        "survey_score": score,
        "raw_value": val,
    }


# =============================================================================
# 2. COMMODITIES & US30: Official CFTC Commitment of Traders (Socrata API)
#    Dataset: 6dca-aqww (Legacy, Futures Only)
# =============================================================================
CFTC_ENDPOINT = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"

CFTC_CONTRACTS = {
    "Gold (XAU/USD & MCX)": "GOLD - COMMODITY EXCHANGE INC.",
    "Silver (XAG/USD & MCX)": "SILVER - COMMODITY EXCHANGE INC.",
    "Crude Oil (WTI / MCX)": "WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE",
    "Natural Gas (NG / MCX)": "NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE",
    "US30 (Dow Jones)": "DJIA Consolidated - CHICAGO BOARD OF TRADE",
}

CFTC_FALLBACK_KEYWORDS = {
    "Gold (XAU/USD & MCX)": "GOLD - COMMODITY",
    "Silver (XAG/USD & MCX)": "SILVER - COMMODITY",
    "Crude Oil (WTI / MCX)": "CRUDE OIL, LIGHT SWEET",
    "Natural Gas (NG / MCX)": "HENRY HUB",
    "US30 (Dow Jones)": "DJIA",
}


def _query_cftc_latest(keyword):
    params = {
        "$where": f"upper(market_and_exchange_names) like '%{keyword.upper()}%'",
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": 1,
    }
    resp = requests.get(CFTC_ENDPOINT, params=params, timeout=20)
    resp.raise_for_status()
    rows = resp.json()
    return rows[0] if rows else None


def fetch_cftc_cot():
    results = {}
    for asset, primary_name in CFTC_CONTRACTS.items():
        try:
            row = _query_cftc_latest(primary_name)
            if not row:
                row = _query_cftc_latest(CFTC_FALLBACK_KEYWORDS[asset])
            if not row:
                print(f"  [WARN] No CFTC COT record matched for {asset}")
                continue

            long_pos = float(row.get("noncomm_positions_long_all", 0))
            short_pos = float(row.get("noncomm_positions_short_all", 0))
            oi = float(row.get("open_interest_all", 1))
            report_date = str(row.get("report_date_as_yyyy_mm_dd", ""))[:10]

            net = long_pos - short_pos
            net_pct_oi = (net / oi) * 100.0 if oi else 0.0

            # Map Non-Commercial Net % of Open Interest to -2..+2 institutional score
            if net_pct_oi >= 25:
                inst_score = 2
            elif net_pct_oi >= 8:
                inst_score = 1
            elif net_pct_oi > -8:
                inst_score = 0
            elif net_pct_oi > -25:
                inst_score = -1
            else:
                inst_score = -2

            results[asset] = {
                "reading": f"COT ({report_date}): Net {net:+,.0f} ({net_pct_oi:+.1f}% OI)",
                "inst_score": inst_score,
                "net_pct_oi": round(net_pct_oi, 2),
            }
        except Exception as exc:
            print(f"  [WARN] CFTC fetch failed for {asset}: {exc}")
    return results


# =============================================================================
# 3. INDIAN INDICES: NSE India Public API (Nifty 50, Bank Nifty, India VIX)
# =============================================================================
def fetch_nse_sentiment():
    session = requests.Session()
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.com/",
    }
    session.headers.update(headers)

    # Prime session cookies on NSE homepage first
    home_resp = session.get("https://www.nseindia.com", timeout=15)
    home_resp.raise_for_status()
    time.sleep(1.0)

    api_resp = session.get("https://www.nseindia.com/api/allIndices", timeout=15)
    api_resp.raise_for_status()
    payload = api_resp.json().get("data", [])

    by_name = {item.get("index"): item for item in payload}
    vix_row = by_name.get("INDIA VIX", {})
    india_vix = float(vix_row.get("last", 0) or 0)

    def _score_indian_index(idx_row):
        pct = float(idx_row.get("percentChange", 0) or 0)
        adv = int(idx_row.get("advances", 0) or 0)
        dec = int(idx_row.get("declines", 0) or 0)
        total = adv + dec
        adv_ratio = (adv / total) if total > 0 else 0.5

        # Combine breadth ratio, daily move, and India VIX
        score = 0
        if adv_ratio >= 0.65 and pct >= 0.4:
            score = 2
        elif adv_ratio >= 0.52 or pct >= 0.2:
            score = 1
        elif adv_ratio <= 0.35 and pct <= -0.4:
            score = -2
        elif adv_ratio <= 0.48 or pct <= -0.2:
            score = -1

        # High VIX dampens bullishness / amplifies fear
        if india_vix >= 22 and score > -2:
            score -= 1

        reading = f"Chg {pct:+.2f}% | A/D {adv}/{dec} | VIX {india_vix:.2f}"
        return {"reading": reading, "deriv_score": score, "vix": india_vix}

    results = {}
    if "NIFTY 50" in by_name:
        nifty_data = _score_indian_index(by_name["NIFTY 50"])
        results["Nifty 50"] = nifty_data
        # Use Nifty 50 breadth/VIX as broad Dalal Street proxy for Sensex
        results["Sensex"] = {
            "reading": f"NSE Proxy | {nifty_data['reading']}",
            "deriv_score": nifty_data["deriv_score"],
            "vix": india_vix,
        }
    if "NIFTY BANK" in by_name:
        results["Bank Nifty"] = _score_indian_index(by_name["NIFTY BANK"])

    return results


# =============================================================================
# 4. EXCEL UPDATER (Preserves formulas in Daily_Sentiment_Tracker + Logs History)
# =============================================================================
def ensure_history_sheet(wb):
    sheet_name = "Sentiment_History_Log"
    if sheet_name in wb.sheetnames:
        return wb[sheet_name]

    ws = wb.create_sheet(title=sheet_name)
    headers = [
        "Date",
        "Asset / Index",
        "Source Reading",
        "Survey Score",
        "Institutional Score",
        "Derivatives/VIX Score",
    ]
    header_fill = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

    for col_idx, text in enumerate(headers, start=1):
        c = ws.cell(row=1, column=col_idx, value=text)
        c.fill = header_fill
        c.font = header_font
        c.alignment = Alignment(horizontal="center", vertical="center")

    ws.freeze_panes = "A2"
    widths = [14, 26, 44, 15, 19, 22]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    return ws


def update_workbook(filepath, updates):
    if not os.path.exists(filepath):
        print(f"[ERROR] File not found: {filepath}")
        print("Place Market_Sentiment_Data_Sources.xlsx in the same folder or pass --file.")
        sys.exit(1)

    wb = openpyxl.load_workbook(filepath)
    if "Daily_Sentiment_Tracker" not in wb.sheetnames:
        print("[ERROR] 'Daily_Sentiment_Tracker' sheet not found in workbook.")
        sys.exit(1)

    ws = wb["Daily_Sentiment_Tracker"]
    hist_ws = ensure_history_sheet(wb)
    today_str = datetime.date.today().isoformat()

    updated_count = 0
    for row in range(5, ws.max_row + 1):
        asset_name = ws.cell(row=row, column=1).value
        if not asset_name or asset_name not in updates:
            continue

        data = updates[asset_name]
        ws.cell(row=row, column=2, value=today_str)
        if "reading" in data:
            ws.cell(row=row, column=3, value=data["reading"])
        if "survey_score" in data:
            ws.cell(row=row, column=4, value=data["survey_score"])
        if "inst_score" in data:
            ws.cell(row=row, column=5, value=data["inst_score"])
        if "deriv_score" in data:
            ws.cell(row=row, column=6, value=data["deriv_score"])

        # Append daily snapshot to Sentiment_History_Log
        hist_ws.append([
            today_str,
            asset_name,
            data.get("reading", ""),
            data.get("survey_score", ws.cell(row=row, column=4).value),
            data.get("inst_score", ws.cell(row=row, column=5).value),
            data.get("deriv_score", ws.cell(row=row, column=6).value),
        ])
        updated_count += 1

    wb.save(filepath)
    print(f"\n[DONE] Updated {updated_count} assets in '{filepath}' and logged EOD history.")


def main():
    parser = argparse.ArgumentParser(description="Fetch free market sentiment data into Excel.")
    parser.add_argument("--file", default=DEFAULT_EXCEL, help="Path to Market_Sentiment_Data_Sources.xlsx")
    args = parser.parse_args()

    all_updates = {}

    print("1/3 Fetching Bitcoin Fear & Greed (Alternative.me)...")
    try:
        all_updates["Bitcoin (BTC/USD)"] = fetch_bitcoin_fng()
        print("  OK:", all_updates["Bitcoin (BTC/USD)"]["reading"])
    except Exception as exc:
        print(f"  [WARN] Bitcoin fetch failed: {exc}")

    print("2/3 Fetching CFTC COT Positioning (Gold, Silver, Crude Oil, Natural Gas, US30)...")
    cot_data = fetch_cftc_cot()
    for k, v in cot_data.items():
        all_updates[k] = v
        print(f"  OK [{k}]: {v['reading']}")

    print("3/3 Fetching NSE Breadth & India VIX (Nifty 50, Sensex proxy, Bank Nifty)...")
    try:
        nse_data = fetch_nse_sentiment()
        for k, v in nse_data.items():
            all_updates[k] = v
            print(f"  OK [{k}]: {v['reading']}")
    except Exception as exc:
        print(f"  [WARN] NSE fetch failed (NSE occasionally blocks headless requests): {exc}")

    if all_updates:
        update_workbook(args.file, all_updates)
    else:
        print("[ERROR] No sentiment data could be fetched. Check your internet connection.")


if __name__ == "__main__":
    main()
