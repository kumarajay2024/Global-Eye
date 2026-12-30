#!/usr/bin/env python3
"""
Upgraded Multi-Asset Sentiment Collector for GitHub Actions (Global-Eye)
- Updates sentiment_data.json with:
  1. Date & IST timestamp
  2. India VIX (current & % change)
  3. FII & DII Cash (Buy, Sell, Net in Rs. Cr)
  4. ETHUSDT & SOLUSDT (Binance 24h momentum) + BTC (Alternative.me) + CFTC COT + NSE Breadth
- Does NOT overwrite your custom Tailwind index.html.
"""
import argparse
import datetime
import json
import os
import time
import requests

DATA_FILE = "sentiment_data.json"

def clamp10(val):
    return round(max(-10.0, min(10.0, float(val))), 1)

def fetch_bitcoin_fng():
    resp = requests.get("https://api.alternative.me/fng/?limit=1", timeout=15)
    resp.raise_for_status()
    item = resp.json()["data"][0]
    val = int(item["value"])
    classification = item["value_classification"]
    return {
        "score": clamp10((val - 50.0) / 5.0),
        "reading": f"Alternative.me F&G: {val}/100 ({classification})",
        "source": "Alternative.me",
    }

def fetch_binance_crypto(symbol):
    resp = requests.get(f"https://api.binance.com/api/v3/ticker/24hr?symbol={symbol}", timeout=15)
    resp.raise_for_status()
    d = resp.json()
    price = float(d.get("lastPrice", 0))
    pct = float(d.get("priceChangePercent", 0))
    score10 = clamp10((pct / 8.0) * 10.0)
    return {
        "score": score10,
        "reading": f"Binance Live: ${price:,.2f} ({pct:+.2f}% 24h)",
        "source": "Binance",
    }

CFTC_ENDPOINT = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
CFTC_MAP = {
    "Gold (XAU/USD & MCX)": ("GOLD - COMMODITY EXCHANGE INC.", "GOLD - COMMODITY"),
    "Silver (XAG/USD & MCX)": ("SILVER - COMMODITY EXCHANGE INC.", "SILVER - COMMODITY"),
    "Crude Oil (WTI / MCX)": ("WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE", "CRUDE OIL, LIGHT SWEET"),
    "Natural Gas (NG / MCX)": ("NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE", "HENRY HUB"),
    "US30 (Dow Jones)": ("DJIA Consolidated - CHICAGO BOARD OF TRADE", "DJIA"),
}

def _query_cftc(keyword):
    params = {
        "$where": f"upper(market_and_exchange_names) like '%{keyword.upper()}%'",
        "$order": "report_date_as_yyyy_mm_dd DESC",
        "$limit": 1,
    }
    r = requests.get(CFTC_ENDPOINT, params=params, timeout=20)
    r.raise_for_status()
    rows = r.json()
    return rows[0] if rows else None

def fetch_cftc_cot():
    out = {}
    for asset, (primary, fallback) in CFTC_MAP.items():
        try:
            row = _query_cftc(primary) or _query_cftc(fallback)
            if not row:
                continue
            long_p = float(row.get("noncomm_positions_long_all", 0))
            short_p = float(row.get("noncomm_positions_short_all", 0))
            oi = float(row.get("open_interest_all", 1))
            dt = str(row.get("report_date_as_yyyy_mm_dd", ""))[:10]
            net = long_p - short_p
            net_pct_oi = (net / oi) * 100.0 if oi else 0.0
            out[asset] = {
                "score": clamp10(net_pct_oi / 3.5),
                "reading": f"CFTC COT ({dt}): Net {net/1000:+.1f}K ({net_pct_oi:+.1f}% OI)",
                "source": "CFTC COT",
            }
        except Exception as exc:
            print(f"[WARN] CFTC fetch failed for {asset}: {exc}")
    return out

def fetch_nse_all():
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nseindia.com/",
    })
    session.get("https://www.nseindia.com", timeout=15).raise_for_status()
    time.sleep(1.0)

    assets_out = {}
    pulse_out = {}

    # 1. Indices + India VIX
    resp = session.get("https://www.nseindia.com/api/allIndices", timeout=15)
    resp.raise_for_status()
    by_name = {item.get("index"): item for item in resp.json().get("data", [])}
    vix_row = by_name.get("INDIA VIX", {})
    vix_val = float(vix_row.get("last", 0) or 0)
    vix_chg = float(vix_row.get("percentChange", 0) or 0)
    if vix_val > 0:
        pulse_out["vix"] = {
            "value": round(vix_val, 2),
            "changePct": round(vix_chg, 2),
            "date": datetime.datetime.now().strftime("%d %b %Y"),
        }

    def _score_idx(row):
        pct = float(row.get("percentChange", 0) or 0)
        adv = int(row.get("advances", 0) or 0)
        dec = int(row.get("declines", 0) or 0)
        tot = adv + dec
        breadth_c = (((adv / tot) - 0.5) * 12.0) if tot else 0.0
        price_c = max(-4.0, min(4.0, pct * 2.5))
        vix_pen = -1.5 if vix_val >= 22 else (0.5 if 0 < vix_val <= 13 else 0.0)
        return {
            "score": clamp10(breadth_c + price_c + vix_pen),
            "reading": f"Chg {pct:+.2f}% | A/D {adv}/{dec} | VIX {vix_val:.2f}",
            "source": "NSE India",
        }

    if "NIFTY 50" in by_name:
        nifty = _score_idx(by_name["NIFTY 50"])
        assets_out["Nifty 50"] = nifty
        assets_out["Sensex"] = {
            "score": nifty["score"],
            "reading": f"NSE Proxy | {nifty['reading']}",
            "source": "NSE / BSE Proxy",
        }
    if "NIFTY BANK" in by_name:
        assets_out["Bank Nifty"] = _score_idx(by_name["NIFTY BANK"])

    # 2. FII & DII Cash Buy/Sell/Net
    try:
        fii_resp = session.get("https://www.nseindia.com/api/fiidiiTradeReact", timeout=15)
        fii_resp.raise_for_status()
        for row in fii_resp.json():
            cat = str(row.get("category", "")).upper()
            buy = float(row.get("buyValue", 0) or 0)
            sell = float(row.get("sellValue", 0) or 0)
            net = float(row.get("netValue", buy - sell) or 0)
            dt = str(row.get("date", ""))
            if "FII" in cat or "FPI" in cat:
                pulse_out["fii"] = {"buy": buy, "sell": sell, "net": net, "date": dt}
            elif "DII" in cat:
                pulse_out["dii"] = {"buy": buy, "sell": sell, "net": net, "date": dt}
    except Exception as exc:
        print(f"[WARN] NSE FII/DII fetch failed: {exc}")

    return assets_out, pulse_out

def load_state():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "market_pulse": {},
        "sessions": {
            "4:00 PM IST": {"updated_at": None, "assets": {}},
            "10:30 PM IST": {"updated_at": None, "assets": {}},
        }
    }

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", choices=["4:00 PM IST", "10:30 PM IST"], default=None)
    args = parser.parse_args()
    now = datetime.datetime.now()
    session_name = args.session or ("10:30 PM IST" if (now.hour > 22 or (now.hour == 22 and now.minute >= 30)) else "4:00 PM IST")

    collected = {}
    pulse = {}

    try:
        collected["Bitcoin (BTC/USD)"] = fetch_bitcoin_fng()
    except Exception as exc:
        print(f"[WARN] Bitcoin failed: {exc}")

    for sym in ("ETHUSDT", "SOLUSDT"):
        try:
            collected[sym] = fetch_binance_crypto(sym)
        except Exception as exc:
            print(f"[WARN] {sym} failed: {exc}")

    collected.update(fetch_cftc_cot())

    try:
        nse_assets, nse_pulse = fetch_nse_all()
        collected.update(nse_assets)
        pulse.update(nse_pulse)
    except Exception as exc:
        print(f"[WARN] NSE failed: {exc}")

    state = load_state()
    if pulse:
        state.setdefault("market_pulse", {}).update(pulse)
    state["sessions"][session_name] = {
        "updated_at": now.strftime("%d %b %Y %H:%M IST"),
        "assets": collected,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)

    print(f"[DONE] Updated {DATA_FILE} ({len(collected)} assets, pulse keys: {list(pulse.keys())}).")

if __name__ == "__main__":
    main()
