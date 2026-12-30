#!/usr/bin/env python3
import argparse
import datetime
import json
import os
import time
import requests

DATA_FILE = "sentiment_data.json"
HTML_FILE = "sentiment_dashboard.html"

ASSETS = [
    ("Nifty 50", "Indian Equities"),
    ("Sensex", "Indian Equities"),
    ("Bank Nifty", "Indian Equities"),
    ("Gold (XAU/USD & MCX)", "Precious Metals"),
    ("Silver (XAG/USD & MCX)", "Precious Metals"),
    ("Crude Oil (WTI / MCX)", "Energy Commodities"),
    ("Natural Gas (NG / MCX)", "Energy Commodities"),
    ("Bitcoin (BTC/USD)", "Cryptocurrency"),
    ("US30 (Dow Jones)", "US Equities"),
]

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
        "reading": f"Alt.me F&G: {val}/100 ({classification})",
        "source": "Alternative.me",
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
                "score": clamp10((net_pct_oi / 40.0) * 10.0),
                "reading": f"COT ({dt}): Net {net:+,.0f} ({net_pct_oi:+.1f}% OI)",
                "source": "CFTC COT",
            }
        except Exception as exc:
            print(f"  [WARN] CFTC fetch failed for {asset}: {exc}")
    return out

def fetch_nse_sentiment():
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://www.nseindia.com/",
    })
    session.get("https://www.nseindia.com", timeout=15).raise_for_status()
    time.sleep(1.0)
    resp = session.get("https://www.nseindia.com/api/allIndices", timeout=15)
    resp.raise_for_status()
    by_name = {item.get("index"): item for item in resp.json().get("data", [])}
    vix = float(by_name.get("INDIA VIX", {}).get("last", 15.0) or 15.0)

    def _score_idx(row):
        pct = float(row.get("percentChange", 0) or 0)
        adv = int(row.get("advances", 0) or 0)
        dec = int(row.get("declines", 0) or 0)
        tot = adv + dec
        breadth_component = (((adv / tot) - 0.5) * 12.0) if tot else 0.0
        price_component = max(-4.0, min(4.0, pct * 2.5))
        vix_penalty = -1.5 if vix >= 22 else (0.5 if vix <= 13 else 0.0)
        return {
            "score": clamp10(breadth_component + price_component + vix_penalty),
            "reading": f"Chg {pct:+.2f}% | A/D {adv}/{dec} | VIX {vix:.2f}",
            "source": "NSE India",
        }

    out = {}
    if "NIFTY 50" in by_name:
        nifty = _score_idx(by_name["NIFTY 50"])
        out["Nifty 50"] = nifty
        out["Sensex"] = {
            "score": nifty["score"],
            "reading": f"NSE Proxy | {nifty['reading']}",
            "source": "NSE / BSE Proxy",
        }
    if "NIFTY BANK" in by_name:
        out["Bank Nifty"] = _score_idx(by_name["NIFTY BANK"])
    return out

def load_state():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {
        "sessions": {
            "4:00 PM IST": {"updated_at": None, "assets": {}},
            "10:30 PM IST": {"updated_at": None, "assets": {}},
        }
    }

def render_html(state):
    payload_json = json.dumps(state, indent=2)
    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Market Sentiment Monitor (-10 to +10 Scale)</title>
<style>
  :root {{ --bg:#0b1120; --card:#111827; --border:#1f2937; --text:#f8fafc; --muted:#94a3b8; --bull:#22c55e; --bear:#ef4444; --neut:#f59e0b; }}
  body {{ margin:0; font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); padding:20px; }}
  .wrap {{ max-width:1200px; margin:0 auto; }}
  header {{ display:flex; flex-wrap:wrap; justify-content:space-between; align-items:center; gap:12px; border-bottom:1px solid var(--border); padding-bottom:16px; margin-bottom:20px; }}
  h1 {{ margin:0; font-size:1.4rem; }}
  .sub {{ color:var(--muted); font-size:0.88rem; margin-top:4px; }}
  .tabs {{ display:flex; gap:8px; }}
  .tab {{ background:#1e293b; color:#e2e8f0; border:1px solid #334155; padding:8px 14px; border-radius:8px; cursor:pointer; font-weight:600; }}
  .tab.active {{ background:#0f766e; border-color:#14b8a6; color:#fff; }}
  .grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr)); gap:16px; }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:12px; padding:16px; }}
  .top {{ display:flex; justify-content:space-between; align-items:flex-start; }}
  .asset {{ font-weight:700; font-size:1.05rem; }}
  .cls {{ font-size:0.75rem; color:var(--muted); }}
  .score {{ font-size:1.35rem; font-weight:800; }}
  .pos {{ color:var(--bull); }} .neg {{ color:var(--bear); }} .neu {{ color:var(--neut); }}
  .meter-wrap {{ position:relative; height:14px; background:#1e293b; border-radius:999px; margin:14px 0 6px; overflow:hidden; }}
  .center-line {{ position:absolute; left:50%; top:0; bottom:0; width:2px; background:#94a3b8; z-index:2; }}
  .bar {{ position:absolute; top:0; bottom:0; border-radius:999px; }}
  .scale-labels {{ display:flex; justify-content:space-between; font-size:0.72rem; color:var(--muted); }}
  .reading {{ font-size:0.82rem; color:#cbd5e1; margin-top:10px; }}
  .meta {{ font-size:0.75rem; color:var(--muted); margin-top:6px; display:flex; justify-content:space-between; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>Global &amp; Indian Market Sentiment Scale (-10 to +10)</h1>
      <div class="sub" id="statusLine">Scheduled Snapshots: 4:00 PM IST &amp; 10:30 PM IST</div>
    </div>
    <div class="tabs">
      <button class="tab active" onclick="setSession('4:00 PM IST', this)">4:00 PM IST</button>
      <button class="tab" onclick="setSession('10:30 PM IST', this)">10:30 PM IST</button>
    </div>
  </header>
  <div class="grid" id="grid"></div>
</div>
<script>
const STATE = {payload_json};
const ASSETS = {json.dumps(ASSETS)};
let currentSession = "4:00 PM IST";
function setSession(name, btn) {{
  currentSession = name;
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  render();
}}
function render() {{
  const sess = STATE.sessions[currentSession] || {{ updated_at: null, assets: {{}} }};
  document.getElementById('statusLine').textContent =
    `Viewing: ${{currentSession}} | Last Collected: ${{sess.updated_at || "Not yet collected"}}`;
  const grid = document.getElementById('grid');
  grid.innerHTML = "";
  ASSETS.forEach(([name, cls]) => {{
    const item = sess.assets[name] || {{ score: 0, reading: "Pending next scheduled run", source: "—" }};
    const sc = Number(item.score || 0);
    const pct = Math.min(50, Math.abs(sc) * 5);
    const colorClass = sc >= 2 ? "pos" : (sc <= -2 ? "neg" : "neu");
    const barColor = sc >= 2 ? "#22c55e" : (sc <= -2 ? "#ef4444" : "#f59e0b");
    const leftStyle = sc >= 0 ? `left:50%; width:${{pct}}%;` : `left:${{50 - pct}}%; width:${{pct}}%;`;
    const signStr = sc > 0 ? `+${{sc.toFixed(1)}}` : sc.toFixed(1);
    const card = document.createElement('div');
    card.className = 'card';
    card.innerHTML = `
      <div class="top">
        <div><div class="asset">${{name}}</div><div class="cls">${{cls}}</div></div>
        <div class="score ${{colorClass}}">${{signStr}} / 10</div>
      </div>
      <div class="meter-wrap"><div class="center-line"></div><div class="bar" style="${{leftStyle}} background:${{barColor}};"></div></div>
      <div class="scale-labels"><span>-10 Bearish</span><span>0 Neutral</span><span>+10 Bullish</span></div>
      <div class="reading">${{item.reading}}</div>
      <div class="meta"><span>Source: ${{item.source}}</span><span>Session: ${{currentSession}}</span></div>
    `;
    grid.appendChild(card);
  }});
}}
render();
</script>
</body>
</html>"""
    with open(HTML_FILE, "w", encoding="utf-8") as f:
        f.write(html)

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--session", choices=["4:00 PM IST", "10:30 PM IST"], default=None)
    args = parser.parse_args()
    now = datetime.datetime.now()
    session_name = args.session or ("10:30 PM IST" if (now.hour > 22 or (now.hour == 22 and now.minute >= 30)) else "4:00 PM IST")

    collected = {}
    try:
        collected["Bitcoin (BTC/USD)"] = fetch_bitcoin_fng()
    except Exception as exc:
        print(f"[WARN] Bitcoin failed: {exc}")

    collected.update(fetch_cftc_cot())

    try:
        collected.update(fetch_nse_sentiment())
    except Exception as exc:
        print(f"[WARN] NSE failed: {exc}")

    state = load_state()
    state["sessions"][session_name] = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M IST"),
        "assets": collected,
    }
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)

    render_html(state)
    print(f"[DONE] Saved {DATA_FILE} and {HTML_FILE} ({len(collected)} assets).")

if __name__ == "__main__":
    main()
