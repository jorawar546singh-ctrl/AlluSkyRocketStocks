#!/usr/bin/env python3
"""Write tracker.json: the small, display-ready file the dashboard's top strip reads.

It is a *view* over the tracker files kept on the box (holdings, curated BUY ZONE,
signal watch, winners_daily). It changes no rules and no other output; if tracker.json
is missing the dashboard falls back to pipeline.json / data.json. If the leaders
list is missing, the Leaders section is hidden.

    python3 export_tracker.py [--src /workspace/stock-tracker] [--out tracker.json]

Shape:
  {generated_at, as_of, account:{cash_usd}, source_ok,
   holdings:[{ticker,shares,entry,stop,lock,close,box_top,box_bottom,note,as_of}],
   buy_zone:[{ticker,rank,top,close,box_top,max_buy,stop,lock,stop_basis,vol_x,earnings,catalyst}],
   watch:[{ticker,close,trigger,max_buy,vol_x,status,needs,note}],
   leaders:[{ticker,company,signal_date,signal_price,close,gain_pct,chg_5d,chg_20d,
             days_since_signal,pct_off_52w_high,box_top,box_bottom,box_pos,vol_x,
             setup,new_leader,spark}],
   excluded:[{ticker,date,reason}]}
buy_zone = names that pass every playbook rule on the as_of close. Reddit / YouTube never add to it.
leaders  = alive tracked names (TRENDING/WATCHING, not faded/closed/buyout) with
           gain since signal >= +15% or a 5-day change >= +10%, sorted by gain,
           top ~12, plus any name that newly crossed +25% or a +10% 5-day move
           today (new_leader: true). Not buy signals.
"""
import datetime as dt, json, os, re, sys, zoneinfo

def arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default

SRC = arg("--src", "/workspace/stock-tracker")
OUT = arg("--out", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker.json"))
PIPE = arg("--pipeline", "/home/box/shared/pipeline.json")
DATA = arg("--data", "")
PT = zoneinfo.ZoneInfo("America/Vancouver")

def load(p, d=None):
    try:
        with open(p) as f: return json.load(f)
    except Exception: return d

def first_file(*paths):
    for p in paths:
        if p and os.path.isfile(p): return p
    return None

def num(x):
    """First decimal number in x ('fill-10% (117.88 at 130.98)' -> 117.88)."""
    if isinstance(x, (int, float)): return float(x)
    m = re.search(r"(\d+(?:\.\d+)?)", str(x or "").replace("fill-10%", "").replace("x1.10", ""))
    return float(m.group(1)) if m else None

def r2(x): return None if x is None else round(float(x), 2)

DEAD = {"FADING", "CLOSED", "DROPPED", "EXITED"}
ALIVE = {"TRENDING", "WATCHING"}

nsw = load(f"{SRC}/new_signal_watch.json", {})
hold = load(f"{SRC}/holdings.json", {"holdings": []})
acct = load(f"{SRC}/account.json", {})
eo = load(f"{SRC}/earnings_overrides.json", {})
pipe = load(PIPE, {}) or {}
winners = load(f"{SRC}/winners_daily.json", {}) or {}
data_path = DATA or first_file(
    os.path.join(os.path.dirname(os.path.abspath(OUT)), "data.json"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json"),
    "/home/box/shared/pipeline/repo/data.json",
    f"{SRC}/live_data.json",
)
data = load(data_path, {}) or {}

days = nsw.get("days", {}); bz_all = nsw.get("buy_zone", {})
as_of = max(days) if days else (max(bz_all) if bz_all else None)
if winners and (not as_of or max(winners) > (as_of or "")):
    # keep buy_zone/watch on the signal-watch as_of; leaders use winners' own dates
    pass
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

# ---------- leaders (display only; does not change buy rules) ----------
def scanner_meta(data):
    """Latest US scanner row per ticker, for company name, 52w, and fade/close status."""
    best = {}
    for s in ((data.get("markets") or {}).get("US") or {}).get("signals") or []:
        t = s.get("ticker")
        if not t: continue
        if t not in best or (s.get("scan_date") or "") >= (best[t].get("scan_date") or ""):
            best[t] = s
    return best

def chg_n(daily, dates, ticker, asof, n):
    """Percent change vs the close n trading sessions earlier on the winners_daily calendar."""
    if asof not in dates: return None
    i = dates.index(asof)
    if i < 1: return None
    cur = (daily.get(asof) or {}).get(ticker) or {}
    c1 = cur.get("close")
    if not c1: return None
    target = dates[i - n] if i >= n else None
    c0 = None
    if target:
        for j in range(dates.index(target), -1, -1):
            row = (daily.get(dates[j]) or {}).get(ticker)
            if row and row.get("close"):
                c0 = row["close"]; break
    if not c0:
        last5 = cur.get("last5") or []
        if n <= 5 and len(last5) >= 2:
            c0 = last5[0]
    if not c0: return None
    return r2((c1 / c0 - 1) * 100)

def spark_closes(daily, dates, ticker, asof, limit=30):
    pts = []
    if asof not in dates: return pts
    i = dates.index(asof)
    for d in dates[max(0, i - (limit - 1)): i + 1]:
        row = (daily.get(d) or {}).get(ticker)
        if row and row.get("close") is not None:
            pts.append(r2(row["close"]))
    if len(pts) < 2:
        last5 = ((daily.get(asof) or {}).get(ticker) or {}).get("last5") or []
        pts = [r2(x) for x in last5 if x is not None]
    return pts

def box_pos_of(close, top, bottom, stated=None):
    if stated in ("inside", "above", "below"): return stated
    if close is None or top is None: return stated or None
    if close > top: return "above"
    if bottom is not None and close < bottom: return "below"
    return "inside"

def setup_note(close, top, bottom, pos, vol, hi15=None, chg5=None):
    if close is None or top is None:
        return ""
    if pos == "below" or (bottom is not None and close < bottom):
        lo = f"{bottom:.2f}–{top:.2f}" if bottom is not None else f"{top:.2f}"
        return f"below box {lo}"
    if pos == "above" or close > top:
        ext = (close / top - 1) * 100
        if ext >= 3:
            return f"extended {ext:.1f}% over box {top:.2f}"
        if vol is not None and vol < 1.5:
            return f"above box {top:.2f} on {vol:.2f}\u00d7 volume (needs \u22651.5\u00d7)"
        if vol is not None:
            return f"above box {top:.2f} on {vol:.2f}\u00d7 volume"
        return f"above box {top:.2f}"
    pulling = False
    if hi15 and hi15 > 0 and (hi15 - close) / hi15 >= 0.03:
        pulling = True
    if chg5 is not None and chg5 < 0:
        pulling = True
    core = f"inside new box {top:.2f}, a close above on \u22651.5\u00d7 = entry"
    return ("pulling back; " + core) if pulling else core

def is_dead(v, meta):
    st = (v.get("status") or "").upper()
    if st in DEAD or v.get("buyout"): return True
    if meta:
        ms = (meta.get("status") or "").upper()
        if ms in DEAD: return True
        if meta.get("buyout") or meta.get("pinned_buyout"): return True
    if st and st not in ALIVE and st not in DEAD:
        # unknown status: keep only if not clearly dead
        return False
    return False

def build_leaders(daily, data, prefer_as_of=None):
    if not daily: return []
    dates = sorted(daily)
    asof = prefer_as_of if prefer_as_of in daily else dates[-1]
    prev = dates[dates.index(asof) - 1] if dates.index(asof) > 0 else None
    meta = scanner_meta(data)
    today = daily.get(asof) or {}
    rows = []
    for t, v in today.items():
        m = meta.get(t) or {}
        if is_dead(v, m): continue
        close = v.get("close")
        gain = v.get("gain_pct")
        if gain is None and close and v.get("signal_price"):
            try: gain = (close / float(v["signal_price"]) - 1) * 100
            except Exception: gain = None
        chg5 = chg_n(daily, dates, t, asof, 5)
        chg20 = chg_n(daily, dates, t, asof, 20)
        sig_px = None
        if close and gain is not None and gain > -100:
            try: sig_px = r2(close / (1 + gain / 100))
            except Exception: sig_px = None
        top, bot = v.get("box_top"), v.get("box_bottom")
        pos = box_pos_of(close, top, bot, v.get("box_pos"))
        vol = v.get("vol_x50") if v.get("vol_x50") is not None else v.get("vol_x")
        # new_leader vs previous session
        prev_row = (daily.get(prev) or {}).get(t) if prev else None
        prev_gain = (prev_row or {}).get("gain_pct") if prev_row else None
        prev_chg5 = chg_n(daily, dates, t, prev, 5) if prev and prev_row else None
        new = False
        if gain is not None and gain >= 25 and (prev_gain is None or prev_gain < 25):
            new = True
        if chg5 is not None and chg5 >= 10 and (prev_chg5 is None or prev_chg5 < 10):
            new = True
        if not ((gain is not None and gain >= 15) or (chg5 is not None and chg5 >= 10) or new):
            continue
        off = None
        high = m.get("high_52w")
        if high:
            off = r2((high - close) / high * 100) if close else None
        elif m.get("dist_52w_high") is not None:
            # data.json: 0 at the high, positive = percent below
            off = r2(m.get("dist_52w_high"))
        spark = spark_closes(daily, dates, t, asof)
        age = v.get("age")
        if age is None and v.get("signal_date") and asof:
            try:
                age = (dt.date.fromisoformat(asof) - dt.date.fromisoformat(v["signal_date"])).days
            except Exception:
                age = None
        rows.append(dict(
            ticker=t,
            company=m.get("company_name") or None,
            signal_date=v.get("signal_date"),
            signal_price=sig_px,
            close=r2(close),
            gain_pct=r2(gain),
            chg_5d=r2(chg5),
            chg_20d=r2(chg20),
            days_since_signal=age,
            pct_off_52w_high=off,
            box_top=r2(top),
            box_bottom=r2(bot),
            box_pos=pos,
            vol_x=r2(vol),
            setup=setup_note(close, top, bot, pos, vol, v.get("hi15"), chg5),
            new_leader=bool(new),
            spark=spark if len(spark) >= 2 else None,
        ))
    rows.sort(key=lambda r: (r.get("gain_pct") is not None, r.get("gain_pct") or -999), reverse=True)
    top = rows[:12]
    seen = {r["ticker"] for r in top}
    extra = [r for r in rows[12:] if r.get("new_leader") and r["ticker"] not in seen]
    return top + extra

leaders = build_leaders(winners, data, as_of)

out = dict(generated_at=dt.datetime.now(PT).isoformat(timespec="seconds"), as_of=as_of,
           account=dict(cash_usd=acct.get("cash_usd")), source_ok=bool(nsw),
           holdings=holdings, buy_zone=buy, watch=watch, leaders=leaders, excluded=excluded)
with open(OUT, "w") as f: json.dump(out, f, indent=1)
n_new = sum(1 for r in leaders if r.get("new_leader"))
print(f"tracker.json: as_of={as_of} holdings={len(holdings)} buy_zone={len(buy)} watch={len(watch)} "
      f"leaders={len(leaders)} new_leader={n_new} excluded={len(excluded)}")
