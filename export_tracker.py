#!/usr/bin/env python3
"""Write tracker.json: the small, display-ready file the dashboard's top strip reads.

It is a *view* over the tracker files kept on the box (holdings, curated BUY ZONE,
signal watch). It changes no rules and no other output; if tracker.json is missing
the dashboard falls back to pipeline.json / data.json.

    python3 export_tracker.py [--src /workspace/stock-tracker] [--out tracker.json]

Shape:
  {generated_at, as_of, account:{cash_usd}, source_ok,
   holdings:[{ticker,shares,entry,stop,lock,close,box_top,box_bottom,note,as_of}],
   buy_zone:[{ticker,rank,top,close,box_top,max_buy,stop,lock,stop_basis,vol_x,earnings,catalyst}],
   watch:[{ticker,close,trigger,max_buy,vol_x,status,needs,note}],
   excluded:[{ticker,date,reason}]}
buy_zone = names that pass every playbook rule on the as_of close. Reddit / YouTube never add to it.
"""
import datetime as dt, json, os, re, sys, zoneinfo

def arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default

SRC = arg("--src", "/workspace/stock-tracker")
OUT = arg("--out", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker.json"))
PIPE = arg("--pipeline", "/home/box/shared/pipeline.json")
PT = zoneinfo.ZoneInfo("America/Vancouver")

def load(p, d=None):
    try:
        with open(p) as f: return json.load(f)
    except Exception: return d

def num(x):
    """First decimal number in x ('fill-10% (117.88 at 130.98)' -> 117.88)."""
    if isinstance(x, (int, float)): return float(x)
    m = re.search(r"(\d+(?:\.\d+)?)", str(x or "").replace("fill-10%", "").replace("x1.10", ""))
    return float(m.group(1)) if m else None

def r2(x): return None if x is None else round(float(x), 2)

nsw = load(f"{SRC}/new_signal_watch.json", {})
hold = load(f"{SRC}/holdings.json", {"holdings": []})
acct = load(f"{SRC}/account.json", {})
eo = load(f"{SRC}/earnings_overrides.json", {})
pipe = load(PIPE, {}) or {}

days = nsw.get("days", {}); bz_all = nsw.get("buy_zone", {})
as_of = max(days) if days else (max(bz_all) if bz_all else None)
bz = bz_all.get(as_of, [])
if isinstance(bz, dict): bz = [bz]
today_days = days.get(as_of, {})

def earn(t, e):
    v = e.get("earnings")
    if not v:
        o = eo.get(t); v = o.get("date") if isinstance(o, dict) else o
    return v or None

buy = []
for i, e in enumerate(bz):
    t = e["ticker"]
    stop_raw, lock_raw = e.get("stop"), e.get("lock")
    close, bt = e.get("close"), e.get("box_top")
    fill_based = isinstance(stop_raw, str) and "fill" in stop_raw
    buy.append(dict(
        ticker=t, rank=i + 1, top=(i == 0), close=r2(close), box_top=r2(bt),
        max_buy=r2(e.get("max_buy") or (bt * 1.03 if bt else None)),
        stop=r2(num(stop_raw)), lock=r2(num(lock_raw)),
        stop_basis="if filled at close" if fill_based else None,
        vol_x=r2(e.get("vol_x50") or e.get("vol_x")), earnings=earn(t, e),
        catalyst=e.get("catalyst")))

watch = []
for t, v in sorted(today_days.items()):
    if v.get("qualifies") or v.get("buyout") or v.get("status") not in ("WATCHING", "TRENDING"): continue
    bt = v.get("box_top")
    watch.append(dict(ticker=t, close=v.get("close"), trigger=bt, max_buy=r2(bt * 1.03) if bt else None,
                      vol_x=v.get("vol_x50"), status=v.get("status"),
                      needs=f"close above {bt:.2f} on \u22651.5\u00d7 volume" if bt else v.get("note"), note=v.get("note")))

excluded = []
cut = (dt.date.fromisoformat(as_of) - dt.timedelta(days=7)).isoformat() if as_of else ""
for t, why in (nsw.get("dropped") or {}).items():
    if isinstance(why, dict):
        d, reason = why.get("date", ""), why.get("reason", "")
    else:
        m = re.match(r"(\d{4}-\d{2}-\d{2})\s*:?\s*(.*)", why or "")
        d, reason = (m.group(1), m.group(2)) if m else ("", why)
    if d >= cut: excluded.append(dict(ticker=t, date=d, reason=reason))
excluded.sort(key=lambda x: x["date"], reverse=True)

closes = {}
for h in pipe.get("holding_notes", []):
    m = re.search(r"close\s+([\d.]+)", h.get("note", ""))
    if m: closes[h.get("ticker")] = float(m.group(1))
holdings = []
for h in hold.get("holdings", []):
    t = h["ticker"]; note = h.get("trail_note", "")
    bm = re.search(r"box\s+([\d.]+)\D{1,3}([\d.]+)", note)
    holdings.append(dict(ticker=t, shares=h.get("shares"), entry=h.get("entry") or h.get("avg_price"),
        stop=h.get("stop_loss"), lock=h.get("lock_level"), close=closes.get(t),
        box_bottom=float(bm.group(1)) if bm else None, box_top=float(bm.group(2)) if bm else None,
        note=note, as_of=as_of))

out = dict(generated_at=dt.datetime.now(PT).isoformat(timespec="seconds"), as_of=as_of,
           account=dict(cash_usd=acct.get("cash_usd")), source_ok=bool(nsw),
           holdings=holdings, buy_zone=buy, watch=watch, excluded=excluded)
with open(OUT, "w") as f: json.dump(out, f, indent=1)
print(f"tracker.json: as_of={as_of} holdings={len(holdings)} buy_zone={len(buy)} watch={len(watch)} excluded={len(excluded)}")
