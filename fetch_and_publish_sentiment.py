#!/usr/bin/env python3
"""
Upgraded Multi-Asset Sentiment & OHLC Collector for GitHub Actions (Global-Eye)
Updates sentiment_data.json for all 13 markets:
  - Indices: Nifty 50, Sensex, Bank Nifty, Gift-Nifty, US30 (Dow Jones), NASDAQ
  - Metals:  Gold (XAU/USD & MCX), Silver (XAG/USD & MCX)
  - Energy:  Crude Oil (WTI / MCX), Natural Gas (NG / MCX)
  - Crypto:  Bitcoin (BTC/USD), Ethereum (ETH/USD), Solana (SOL/USD)
Includes OHLC (Open, High, Low, Close), India VIX + % Chg, and FII/DII Cash flows.
"""
import argparse
import datetime
import json
import os
import time
import requests

DATA_FILE = "sentiment_data.json"
UA_HEADER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36"}

def clamp10(val):
    return round(max(-10.0, min(10.0, float(val))), 1)

# =============================================================================
# 1. YAHOO FINANCE FREE CHART API (OHLC + Daily % Change for Indices & Commodities)
# =============================================================================
YAHOO_MAP = {
    "Nifty 50": "^NSEI",
    "Sensex": "^BSESN",
    "Bank Nifty": "^NSEBANK",
    "Gift-Nifty": "^NSEI",          # Fallback OHLC proxy if GIFT Nifty feed unavailable
    "US30 (Dow Jones)": "^DJI",
    "NASDAQ": "^IXIC",
    "Gold (XAU/USD & MCX)": "GC=F",
    "Silver (XAG/USD & MCX)": "SI=F",
    "Crude Oil (WTI / MCX)": "CL=F",
    "Natural Gas (NG / MCX)": "NG=F",
}

def fetch_yahoo_ohlc(symbol):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=2d&interval=1d"
    resp = requests.get(url, headers=UA_HEADER, timeout=15)
    resp.raise_for_status()
    result = resp.json()["chart"]["result"][0]
    meta = result.get("meta", {})
    quote = result["indicators"]["quote"][0]

    # Pick the latest non-null candle
    opens = [v for v in quote.get("open", []) if v is not None]
    highs = [v for v in quote.get("high", []) if v is not None]
    lows = [v for v in quote.get("low", []) if v is not None]
    closes = [v for v in quote.get("close", []) if v is not None]

    o = round(opens[-1], 2) if opens else round(float(meta.get("regularMarketPrice", 0)), 2)
    h = round(highs[-1], 2) if highs else o
    l = round(lows[-1], 2) if lows else o
    c = round(float(meta.get("regularMarketPrice", closes[-1] if closes else o)), 2)
    prev_c = float(meta.get("chartPreviousClose", o) or o)
    pct = ((c - prev_c) / prev_c) * 100.0 if prev_c else 0.0
    return {"o": o, "h": h, "l": l, "c": c}, round(pct, 2)

# =============================================================================
# 2. CRYPTO: Alternative.me (BTC F&G) + Binance Public API (BTC, ETH, SOL OHLC)
# =============================================================================
def fetch_bitcoin_fng():
    resp = requests.get("https://api.alternative.me/fng/?limit=1", timeout=15)
    resp.raise_for_status()
    item = resp.json()["data"][0]
    val = int(item["value"])
    classification = item["value_classification"]
    return clamp10((val - 50.0) / 5.0), f"Alternative.me F&G: {val}/100 ({classification})"

def fetch_binance_ohlc(symbol):
    resp = requests.get(f"https://api.binance.com/api/v3/ticker/24hr?symbol={symbol}", timeout=15)
    resp.raise_for_status()
    d = resp.json()
    ohlc = {
        "o": round(float(d.get("openPrice", 0)), 2),
        "h": round(float(d.get("highPrice", 0)), 2),
        "l": round(float(d.get("lowPrice", 0)), 2),
        "c": round(float(d.get("lastPrice", 0)), 2),
    }
    pct = round(float(d.get("priceChangePercent", 0)), 2)
    return ohlc, pct

# =============================================================================
# 3. CFTC COMMITMENT OF TRADERS (US30, NASDAQ, Gold, Silver, Crude, Natural Gas)
# =============================================================================
CFTC_ENDPOINT = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
CFTC_MAP = {
    "US30 (Dow Jones)": ("DJIA Consolidated - CHICAGO BOARD OF TRADE", "DJIA"),
    "NASDAQ": ("NASDAQ-100 Consolidated - CHICAGO MERCANTILE EXCHANGE", "NASDAQ-100"),
    "Gold (XAU/USD & MCX)": ("GOLD - COMMODITY EXCHANGE INC.", "GOLD - COMMODITY"),
    "Silver (XAG/USD & MCX)": ("SILVER - COMMODITY EXCHANGE INC.", "SILVER - COMMODITY"),
    "Crude Oil (WTI / MCX)": ("WTI-PHYSICAL - NEW YORK MERCANTILE EXCHANGE", "CRUDE OIL, LIGHT SWEET"),
    "Natural Gas (NG / MCX)": ("NAT GAS NYME - NEW YORK MERCANTILE EXCHANGE", "HENRY HUB"),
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

# =============================================================================
# 4. NSE INDIA API (Nifty 50, Bank Nifty, India VIX, FII/DII Cash)
# =============================================================================
def fetch_nse_all():
    session = requests.Session()
    session.headers.update({
        **UA_HEADER,
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nseindia.com/",
    })
    session.get("https://www.nseindia.com", timeout=15).raise_for_status()
    time.sleep(1.0)

    assets_out = {}
    pulse_out = {}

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

    def _build_nse(row):
        pct = float(row.get("percentChange", 0) or 0)
        adv = int(row.get("advances", 0) or 0)
        dec = int(row.get("declines", 0) or 0)
        tot = adv + dec
        breadth_c = (((adv / tot) - 0.5) * 12.0) if tot else 0.0
        price_c = max(-4.0, min(4.0, pct * 2.5))
        vix_pen = -1.5 if vix_val >= 22 else (0.5 if 0 < vix_val <= 13 else 0.0)
        ohlc = {
            "o": round(float(row.get("open", 0) or 0), 2),
            "h": round(float(row.get("high", 0) or 0), 2),
            "l": round(float(row.get("low", 0) or 0), 2),
            "c": round(float(row.get("last", 0) or 0), 2),
        }
        return {
            "score": clamp10(breadth_c + price_c + vix_pen),
            "reading": f"Chg {pct:+.2f}% | A/D {adv}/{dec} | VIX {vix_val:.2f}",
            "ohlc": ohlc,
            "source": "NSE India",
        }

    if "NIFTY 50" in by_name:
        nifty = _build_nse(by_name["NIFTY 50"])
        assets_out["Nifty 50"] = nifty
        assets_out["Gift-Nifty"] = {
            "score": nifty["score"],
            "reading": f"Nifty Cue | {nifty['reading']}",
            "ohlc": nifty["ohlc"],
            "source": "NSE / GIFT Cue",
        }
        assets_out["Sensex"] = {
            "score": nifty["score"],
            "reading": f"NSE Proxy | {nifty['reading']}",
            "source": "NSE / BSE Proxy",
        }
    if "NIFTY BANK" in by_name:
        assets_out["Bank Nifty"] = _build_nse(by_name["NIFTY BANK"])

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

    # 1. CFTC COT sentiment for US indices & commodities
    collected.update(fetch_cftc_cot())

    # 2. NSE India (Indices, OHLC, VIX, FII/DII)
    try:
        nse_assets, nse_pulse = fetch_nse_all()
        collected.update(nse_assets)
        pulse.update(nse_pulse)
    except Exception as exc:
        print(f"[WARN] NSE failed: {exc}")

    # 3. Yahoo Finance OHLC enrichment (and score fallback if NSE/CFTC missed)
    for asset_name, y_sym in YAHOO_MAP.items():
        try:
            ohlc, pct = fetch_yahoo_ohlc(y_sym)
            if asset_name not in collected:
                collected[asset_name] = {
                    "score": clamp10(pct * 2.5),
                    "reading": f"Close {ohlc['c']:,.2f} ({pct:+.2f}%)",
                    "source": "Yahoo Finance",
                }
            if "ohlc" not in collected[asset_name] or collected[asset_name]["ohlc"].get("c", 0) == 0:
                collected[asset_name]["ohlc"] = ohlc
        except Exception as exc:
            print(f"[WARN] Yahoo OHLC failed for {asset_name} ({y_sym}): {exc}")

    # 4. Crypto (Bitcoin, Ethereum, Solana) via Alternative.me + Binance OHLC
    try:
        btc_score, btc_reading = fetch_bitcoin_fng()
    except Exception as exc:
        print(f"[WARN] Bitcoin F&G failed: {exc}")
        btc_score, btc_reading = None, None

    crypto_pairs = [
        ("Bitcoin (BTC/USD)", "BTCUSDT"),
        ("Ethereum (ETH/USD)", "ETHUSDT"),
        ("Solana (SOL/USD)", "SOLUSDT"),
    ]
    for label, sym in crypto_pairs:
        try:
            ohlc, pct = fetch_binance_ohlc(sym)
            if label == "Bitcoin (BTC/USD)" and btc_score is not None:
                collected[label] = {"score": btc_score, "reading": btc_reading, "ohlc": ohlc, "source": "Alternative.me + Binance"}
            else:
                collected[label] = {
                    "score": clamp10((pct / 8.0) * 10.0),
                    "reading": f"Binance 24h: ${ohlc['c']:,.2f} ({pct:+.2f}%)",
                    "ohlc": ohlc,
                    "source": "Binance",
                }
        except Exception as exc:
            print(f"[WARN] Binance failed for {label}: {exc}")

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
