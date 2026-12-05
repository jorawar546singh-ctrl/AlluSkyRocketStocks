#!/usr/bin/env python3
"""Write tracker.json: the small, display-ready file the dashboard's top strip reads.

It is a *view* over the tracker files kept on the box (holdings, curated BUY ZONE,
signal watch, winners_daily). It changes no rules and no other output; if tracker.json
is missing the dashboard falls back to pipeline.json / data.json. If the runners
list is missing, the Runners section is hidden.

    python3 export_tracker.py [--src /workspace/stock-tracker] [--out tracker.json]

Shape:
  {generated_at, as_of, account:{cash_usd}, source_ok,
   holdings:[...], buy_zone:[...], watch:[...],
   runners:[{ticker,company,signal_date,signal_price,close,gain_pct,chg_5d,chg_20d,
             days_since_signal,days_as_runner,pct_off_52w_high,box_top,box_bottom,
             box_pos,vol_x,setup,state,under_10,new_leader,last_bar,spark}],
   runner_counts:{total,running,basing,rolling_over,new_leader,coverage_missing,sweep},
   sweep_runners:[{ticker,company,close,chg_1m,chg_5d,at_52w_high,pct_off_high,market_cap,sector,
                   vol_x,box_top,box_bottom,state,setup,reason,first_seen,first_price,since_seen_pct,
                   days_tracked,new,last_bar,spark}],
   sweep_meta:{date,stale,flagged,excluded,checked,skipped_scanner_covered},
   excluded:[...]}
sweep_runners = strong US stocks the scanner never flagged (runner_sweep.py -> /home/box/shared/runner_sweep.json).
           Tracking only, never buy signals. A ticker already in runners is dropped from this list.
buy_zone = names that pass every playbook rule on the as_of close. Reddit / YouTube never add to it.
runners  = every US ticker in data.json (any age) union winners_daily and runners.json,
           if ANY of its dashboard signals still shows gain since signal >= +10% (or a
           5-day change >= +10%). The strongest (highest-gain) signal is the primary row;
           other signal dates are in other_signals / also_signaled. FADING and under-$10
           names stay. A name leaves only when gain since the primary signal drops below +10%
           (logged to runners_log.json). Not buy signals; buying is the Buy zone.
           runner_counts.coverage_missing must be 0 (US data.json tickers >= +10% not in runners,
           after explaining closed/unpriced rows).
Also writes /workspace/stock-tracker/runners.json (persistent registry) and runners_log.json.
`leaders` is kept as an alias of `runners` so older readers still work.
"""
import datetime as dt, json, os, re, sys, urllib.request, zoneinfo
from concurrent.futures import ThreadPoolExecutor, as_completed

def arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default

SRC = arg("--src", "/workspace/stock-tracker")
OUT = arg("--out", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker.json"))
PIPE = arg("--pipeline", "/home/box/shared/pipeline.json")
DATA = arg("--data", "")
SWEEP = arg("--sweep", "/home/box/shared/runner_sweep.json")
SWEEP_MAX_AGE_DAYS = 5
PT = zoneinfo.ZoneInfo("America/Vancouver")
LOOKBACK_DAYS = 60
RUNNERS_PATH = os.path.join(SRC, "runners.json")
RUNNERS_LOG = os.path.join(SRC, "runners_log.json")
STATE_ORDER = {"running": 0, "basing": 1, "rolling over": 2}

def load(p, d=None):
    try:
        with open(p) as f: return json.load(f)
    except Exception: return d

def first_file(*paths):
    for p in paths:
        if p and os.path.isfile(p): return p
    return None

def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f: json.dump(obj, f, indent=1)
    os.replace(tmp, path)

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
winners = load(f"{SRC}/winners_daily.json", {}) or {}
data_path = DATA or first_file(
    os.path.join(os.path.dirname(os.path.abspath(OUT)), "data.json"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.json"),
    os.path.join(os.getcwd(), "data.json"),
    "/home/box/shared/pipeline/repo/data.json",
    f"{SRC}/live_data.json",
)
data = load(data_path, {}) or {}
hist_path = first_file(
    os.path.join(os.path.dirname(data_path), "history.json") if data_path else None,
    os.path.join(os.path.dirname(os.path.abspath(OUT)), "history.json"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "history.json"),
    f"{SRC}/new_history.json",
    f"{SRC}/live_history.json",
)
hist = load(hist_path, {}) or {}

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

# ---------- runners (display only; does not change buy rules) ----------
def us_signals(blob):
    return ((blob.get("markets") or {}).get("US") or {}).get("signals") or []

def merge_meta(data, hist):
    """Per-ticker scanner fields, merged from data.json + history.json."""
    best = {}
    def consider(s):
        t = s.get("ticker")
        if not t: return
        cur = best.get(t)
        if cur is None:
            best[t] = dict(s); return
        sd, cd = s.get("scan_date") or "", cur.get("scan_date") or ""
        newer = sd >= cd
        for k in ("company_name", "industry", "sector", "high_52w", "trend_detail",
                  "dist_52w_high", "dist_52w_high_pct", "new_52w_high", "status",
                  "now_price", "close", "price", "pinned_buyout", "buyout"):
            if newer and s.get(k) is not None:
                cur[k] = s[k]
            elif cur.get(k) is None and s.get(k) is not None:
                cur[k] = s[k]
        sp, cp = s.get("spark") or [], cur.get("spark") or []
        if (newer and sp) or (len(sp) > len(cp)):
            cur["spark"] = sp
        if newer and sd:
            cur["scan_date"] = sd
        best[t] = cur
    for s in us_signals(hist): consider(s)
    for s in us_signals(data): consider(s)  # live data wins on same-or-newer fields
    return best

def chg_n(daily, dates, ticker, asof, n):
    """Percent change vs the close n trading sessions earlier on the winners_daily calendar."""
    if not asof or asof not in dates: return None
    i = dates.index(asof)
    cur = (daily.get(asof) or {}).get(ticker) or {}
    c1 = cur.get("close")
    if not c1: return None
    c0 = None
    if i >= n:
        for j in range(i - n, -1, -1):
            row = (daily.get(dates[j]) or {}).get(ticker)
            if row and row.get("close"):
                c0 = row["close"]; break
    if not c0:
        last5 = cur.get("last5") or []
        if n <= 5 and len(last5) >= 2:
            c0 = last5[0]
    if not c0: return None
    return r2((c1 / c0 - 1) * 100)

def spark_closes(daily, dates, ticker, asof, extra=None, limit=30):
    pts = []
    if asof in dates:
        i = dates.index(asof)
        for d in dates[max(0, i - (limit - 1)): i + 1]:
            row = (daily.get(d) or {}).get(ticker)
            if row and row.get("close") is not None:
                pts.append(r2(row["close"]))
    if len(pts) < 2:
        last5 = ((daily.get(asof) or {}).get(ticker) or {}).get("last5") or []
        pts = [r2(x) for x in last5 if x is not None]
    if len(pts) < 2 and extra:
        pts = [r2(x) for x in extra[-limit:] if x is not None]
    return pts

def box_pos_of(close, top, bottom, stated=None):
    if stated in ("inside", "above", "below"): return stated
    if close is None or top is None: return stated or None
    if close > top: return "above"
    if bottom is not None and close < bottom: return "below"
    return "inside"

def setup_note(close, top, bottom, pos, vol, hi15=None, chg5=None, state=None):
    if close is None or top is None:
        return {"rolling over": "rolling over", "running": "running", "basing": "basing"}.get(state, "")
    if state == "rolling over" and (pos == "below" or (bottom is not None and close < bottom)):
        lo = f"{bottom:.2f}–{top:.2f}" if bottom is not None else f"{top:.2f}"
        return f"rolling over; below box {lo}"
    if pos == "below" or (bottom is not None and close < bottom):
        lo = f"{bottom:.2f}–{top:.2f}" if bottom is not None else f"{top:.2f}"
        return f"below box {lo}"
    if pos == "above" or (top and close > top):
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
    if state == "rolling over":
        return "rolling over; " + core
    return ("pulling back; " + core) if pulling else core

def above_ma50(close, meta):
    spark = meta.get("spark") or []
    if close is not None and len(spark) >= 50:
        try:
            ma = sum(float(x) for x in spark[-50:]) / 50.0
            return close > ma, ma
        except (TypeError, ValueError):
            pass
    td = meta.get("trend_detail") or ""
    if "above_ma50" in td:
        return True, None
    if td and "ma50" in td and "above_ma50" not in td:
        return False, None
    return None, None

def is_new_high(close, v, meta, off):
    if meta.get("new_52w_high"): return True
    high = meta.get("high_52w")
    if high and close is not None and close >= float(high) * 0.995: return True
    hi15 = v.get("hi15")
    if hi15 and close is not None and close >= float(hi15) * 0.995: return True
    if off is not None and off <= 0: return True
    return False

def runner_state(close, v, meta, pos, off):
    """running = pushing (new highs or above the box, and not under the 50-day).
    basing = inside a box / pulling back, still a runner, not under the 50-day.
    rolling over = FADING, or the close is under the 50-day."""
    fading = ((v.get("status") or "").upper() == "FADING") or ((meta.get("status") or "").upper() == "FADING")
    above, _ = above_ma50(close, meta)
    if fading or above is False:
        return "rolling over"
    if is_new_high(close, v, meta, off) or pos == "above":
        return "running"
    return "basing"

def last_row(daily, dates, ticker):
    for d in reversed(dates):
        row = (daily.get(d) or {}).get(ticker)
        if row: return d, row
    return None, {}

def first_qualified_date(daily, dates, ticker):
    for d in dates:
        v = (daily.get(d) or {}).get(ticker)
        if not v: continue
        g = v.get("gain_pct")
        if g is not None and g >= 10: return d
        c5 = chg_n(daily, dates, ticker, d, 5)
        if c5 is not None and c5 >= 10: return d
    return None

def recover_signal(v, daily, dates, ticker, meta, close):
    sig_date = v.get("signal_date")
    if not sig_date:
        for d in reversed(dates):
            row = (daily.get(d) or {}).get(ticker) or {}
            if row.get("signal_date"):
                sig_date = row["signal_date"]; break
    gain = v.get("gain_pct")
    sig_px = None
    if close and gain is not None and gain > -100:
        try: sig_px = r2(close / (1 + gain / 100.0))
        except Exception: sig_px = None
    if sig_px is None:
        for d in reversed(dates):
            row = (daily.get(d) or {}).get(ticker) or {}
            c, g = row.get("close"), row.get("gain_pct")
            if c and g is not None and g > -100:
                try: sig_px = r2(c / (1 + g / 100.0)); break
                except Exception: pass
    if sig_px is None and meta.get("price"):
        try: sig_px = r2(meta["price"])
        except Exception: pass
    return sig_date, sig_px, gain

def signals_by_ticker(data):
    out = {}
    for s in us_signals(data):
        t = s.get("ticker")
        if t: out.setdefault(t, []).append(s)
    return out

def gain_from(sig_px, close):
    if not sig_px or close is None or sig_px <= 0: return None
    try: return (float(close) / float(sig_px) - 1) * 100
    except Exception: return None

def strongest_signal(rows, close):
    """Highest current gain among all dashboard signals for a ticker.

    A stopped-out or expired *trade* still counts: the stock may have kept running,
    and that original signal is the winner we do not want to skip. The current
    official close is used when we have one.
    """
    scored = []
    for s in rows or []:
        g = gain_from(s.get("price"), close)
        if g is None: g = s.get("gain_pct")
        scored.append((g if g is not None else -999, s.get("scan_date") or "", s, g))
    if not scored:
        return None, None, []
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    _, _, best, gain = scored[0]
    others = []
    for _, _, s, g in scored[1:]:
        others.append(dict(
            date=s.get("scan_date"),
            price=r2(s.get("price")),
            gain_pct=r2(g if g is not None else s.get("gain_pct")),
            closed=s.get("close_date") or None,
        ))
    return best, gain, others

def yahoo_close(ticker, asof):
    """Last daily close on or before asof, from Yahoo. None if the request fails."""
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=15d&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            d = json.load(resp)
        res = (d.get("chart") or {}).get("result") or []
        if not res: return None, None
        res = res[0]
        q = (res.get("indicators") or {}).get("quote") or [{}]
        ts, cs = res.get("timestamp") or [], (q[0] or {}).get("close") or []
        rows = []
        for tsv, c in zip(ts, cs):
            if c is None: continue
            day = dt.datetime.fromtimestamp(tsv, dt.timezone.utc).date().isoformat()
            rows.append((day, float(c)))
        if not rows: return None, None
        if asof:
            for day, c in reversed(rows):
                if day <= asof: return c, day
        return rows[-1][1], rows[-1][0]
    except Exception:
        return None, None

def official_close_map(tickers, daily, asof, meta_map):
    """winners_daily close for asof, else Yahoo, else data.json now_price."""
    out = {}
    need = []
    today = (daily or {}).get(asof) or {}
    for t in tickers:
        row = today.get(t) or {}
        if row.get("close") is not None:
            out[t] = (float(row["close"]), asof, "winners_daily")
        else:
            need.append(t)
    if need:
        with ThreadPoolExecutor(max_workers=10) as ex:
            futs = {ex.submit(yahoo_close, t, asof): t for t in need}
            for fut in as_completed(futs):
                t = futs[fut]
                try:
                    c, day = fut.result()
                except Exception:
                    c, day = None, None
                if c is not None:
                    out[t] = (c, day, "yahoo")
                else:
                    m = meta_map.get(t) or {}
                    p = m.get("now_price")
                    if p is not None:
                        bar = m.get("last_bar") or asof
                        if asof and (not bar or bar < asof):
                            bar = asof  # now_price is the current quote
                        out[t] = (float(p), bar, "now_price")
    return out

def also_signaled_text(others):
    if not others: return None
    parts = []
    for o in others:
        d = o.get("date") or ""
        try:
            label = dt.date.fromisoformat(d).strftime("%b %-d")
        except Exception:
            label = d
        if label: parts.append(label)
    return ", ".join(parts) if parts else None

def build_and_store_runners(daily, data, hist, prefer_as_of=None):
    meta_map = merge_meta(data, hist)
    prev_reg = load(RUNNERS_PATH, {}) or {}
    if not isinstance(prev_reg, dict): prev_reg = {}
    # allow either {ticker: {...}} or {"runners": {ticker: {...}}}
    if "runners" in prev_reg and isinstance(prev_reg["runners"], dict) and "first_date" not in str(list(prev_reg)[:3]):
        # only unwrap if values look like a container, not a ticker named runners with first_date
        sample = next(iter(prev_reg["runners"].values()), None) if prev_reg["runners"] else None
        if isinstance(sample, dict) and ("first_date" in sample or "peak_gain" in sample):
            prev_reg = prev_reg["runners"]

    dates = sorted(daily) if daily else []
    asof = prefer_as_of if prefer_as_of in daily else (dates[-1] if dates else prefer_as_of)
    if not asof:
        return [], {"total": 0, "running": 0, "basing": 0, "rolling_over": 0, "new_leader": 0, "coverage_missing": 0}

    cut = (dt.date.fromisoformat(asof) - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
    window = [d for d in dates if d >= cut]
    sig_map = signals_by_ticker(data)
    tickers = set(sig_map)
    for d in window:
        tickers |= set(daily[d])
    tickers |= set(prev_reg)

    prev_dates = [d for d in dates if d < asof]
    prev_asof = prev_dates[-1] if prev_dates else None

    closes = official_close_map(tickers, daily, asof, meta_map)

    kept, removals = [], []
    for t in tickers:
        last_d, v = last_row(daily, window or dates, t)
        v = dict(v or {})
        m = meta_map.get(t) or {}
        rows = sig_map.get(t) or []
        # Official close: winners_daily, else Yahoo, else now_price.
        oc = closes.get(t)
        close, last_bar, close_src = (oc[0], oc[1], oc[2]) if oc else (v.get("close"), last_d, None)
        if close is None and m.get("now_price") is not None:
            close, last_bar, close_src = m["now_price"], last_d or asof, "now_price"
        if last_bar is None:
            last_bar = last_d or asof

        best, gain, other_sigs = strongest_signal(rows, close)
        if best:
            sig_date, sig_px = best.get("scan_date"), r2(best.get("price"))
            if gain is None and sig_px and close is not None:
                gain = gain_from(sig_px, close)
            # fill gaps from winners_daily if this ticker has no data.json signal
            if not sig_date or sig_px is None:
                d2, p2, g2 = recover_signal(v, daily, dates, t, m, close)
                sig_date = sig_date or d2
                sig_px = sig_px if sig_px is not None else p2
                if gain is None: gain = g2
        else:
            sig_date, sig_px, gain = recover_signal(v, daily, dates, t, m, close)
            other_sigs = []
        if sig_px and close is not None:
            try: gain = (close / sig_px - 1) * 100
            except Exception: pass
        also = also_signaled_text(other_sigs)

        # 5d/20d from the last daily bar we have (not a mixed scanner close)
        chg5 = chg_n(daily, dates, t, last_d, 5) if last_d else None
        chg20 = chg_n(daily, dates, t, last_d, 20) if last_d else None
        if chg5 is None and (m.get("spark") or []):
            sp = m["spark"]
            if close is not None and len(sp) > 5 and sp[-6]:
                try: chg5 = r2((close / float(sp[-6]) - 1) * 100)
                except Exception: pass

        prev_v = ((daily.get(prev_asof) or {}).get(t) if prev_asof else None) or {}
        prev_close = (prev_v or {}).get("close")
        # Compare today's gain to yesterday's gain from the SAME primary signal price.
        prev_gain = gain_from(sig_px, prev_close) if (sig_px and prev_close) else None
        if prev_gain is None and t in prev_reg and (prev_reg[t] or {}).get("signal_date") == sig_date:
            prev_gain = (prev_reg[t] or {}).get("current_gain")
        prev_chg5 = chg_n(daily, dates, t, prev_asof, 5) if prev_asof and t in (daily.get(prev_asof) or {}) else None
        new = False
        if gain is not None and gain >= 25 and prev_gain is not None and prev_gain < 25:
            new = True
        if chg5 is not None and chg5 >= 10 and (prev_chg5 is None or prev_chg5 < 10) and last_d == asof:
            new = True
        first_hist = first_qualified_date(daily, dates, t)
        if first_hist is None and sig_date and gain is not None and gain >= 10:
            first_hist = sig_date

        # Qualify / stay / leave
        in_reg = t in prev_reg
        recent_dates = dates[-6:] if dates else []  # today + 5 prior sessions
        recent_5d = (chg5 is not None and chg5 >= 10 and last_d in recent_dates)
        qualifies_now = (gain is not None and gain >= 10) or recent_5d
        if in_reg and gain is not None and gain < 10 and not recent_5d:
            rec = prev_reg[t] or {}
            removals.append({
                "date": asof, "ticker": t,
                "reason": f"gain since signal fell to {r2(gain)}% (below +10%)",
                "last_gain": r2(gain), "peak_gain": rec.get("peak_gain"),
                "first_date": rec.get("first_date"), "last_state": rec.get("last_state"),
            })
            continue
        if not qualifies_now and not (in_reg and (gain is None or gain >= 10)):
            continue
        if not qualifies_now and in_reg and gain is None:
            # no current gain we can trust — keep rather than drop silently
            gain = (prev_reg[t] or {}).get("current_gain")

        top = v.get("box_top") if v.get("box_top") is not None else (m.get("box_top_now") or m.get("box_top"))
        bot = v.get("box_bottom") if v.get("box_bottom") is not None else (m.get("box_bottom_now") or m.get("box_bottom"))
        pos = box_pos_of(close, top, bot, v.get("box_pos") or m.get("box_pos"))
        vol = v.get("vol_x50") if v.get("vol_x50") is not None else v.get("vol_x")
        off = None
        high = m.get("high_52w")
        if high and close is not None:
            off = r2((high - close) / high * 100)
        elif m.get("dist_52w_high") is not None:
            off = r2(m.get("dist_52w_high"))
        state = runner_state(close, v, m, pos, off)
        spark = spark_closes(daily, dates, t, last_d or asof, extra=m.get("spark"))
        # Age is from the primary (strongest) signal, not winners_daily's youngest row.
        age = None
        if sig_date and asof:
            try: age = (dt.date.fromisoformat(asof) - dt.date.fromisoformat(sig_date)).days
            except Exception: age = v.get("age")
        else:
            age = v.get("age")

        first = (prev_reg.get(t) or {}).get("first_date") or first_hist or sig_date or last_d or asof
        # If we just uncovered an earlier, still-winning dashboard signal, date the runner from that.
        if sig_date and (not first or sig_date < first) and gain is not None and gain >= 10:
            first = sig_date
        try:
            days_as = (dt.date.fromisoformat(asof) - dt.date.fromisoformat(first)).days + 1
        except Exception:
            days_as = None
        peak = (prev_reg.get(t) or {}).get("peak_gain")
        if gain is not None:
            peak = gain if peak is None else max(float(peak), float(gain))

        kept.append(dict(
            ticker=t,
            company=m.get("company_name") or None,
            signal_date=sig_date,
            signal_price=r2(sig_px),
            close=r2(close),
            gain_pct=r2(gain),
            chg_5d=r2(chg5),
            chg_20d=r2(chg20),
            days_since_signal=age,
            days_as_runner=days_as,
            pct_off_52w_high=off,
            box_top=r2(top),
            box_bottom=r2(bot),
            box_pos=pos,
            vol_x=r2(vol),
            setup=setup_note(close, top, bot, pos, vol, v.get("hi15"), chg5, state),
            state=state,
            under_10=bool(close is not None and close < 10),
            new_leader=bool(new),
            last_bar=last_bar,
            spark=spark if len(spark) >= 2 else None,
            other_signals=other_sigs or None,
            also_signaled=also,
        ))

    kept.sort(key=lambda r: (STATE_ORDER.get(r.get("state"), 9),
                             -(r.get("gain_pct") if r.get("gain_pct") is not None else -999)))

    # persistent registry (active runners only)
    new_reg = {}
    for r in kept:
        t = r["ticker"]
        old = prev_reg.get(t) or {}
        new_reg[t] = dict(
            ticker=t,
            first_date=min(x for x in [old.get("first_date"), r.get("signal_date"), first_qualified_date(daily, dates, t), r.get("last_bar"), asof] if x),
            peak_gain=r2(r.get("gain_pct") if old.get("peak_gain") is None else max(float(old["peak_gain"]), float(r["gain_pct"] or old["peak_gain"] or 0))),
            current_gain=r.get("gain_pct"),
            last_state=r.get("state"),
            last_date=asof,
            signal_date=r.get("signal_date"),
            signal_price=r.get("signal_price"),
        )
        # days_as_runner should use the persisted first_date
        try:
            r["days_as_runner"] = (dt.date.fromisoformat(asof) - dt.date.fromisoformat(new_reg[t]["first_date"])).days + 1
        except Exception:
            pass
    try:
        save_json(RUNNERS_PATH, new_reg)
    except Exception as e:
        print(f"warning: could not write {RUNNERS_PATH}: {e}")
    if removals:
        log = load(RUNNERS_LOG, []) or []
        if not isinstance(log, list): log = []
        log.extend(removals)
        try:
            save_json(RUNNERS_LOG, log)
        except Exception as e:
            print(f"warning: could not write {RUNNERS_LOG}: {e}")

    counts = dict(total=len(kept), running=0, basing=0, rolling_over=0,
                  new_leader=sum(1 for r in kept if r.get("new_leader")),
                  coverage_missing=0)
    for r in kept:
        k = {"running": "running", "basing": "basing", "rolling over": "rolling_over"}.get(r.get("state"))
        if k: counts[k] += 1

    # Self-check: every US data.json ticker with any signal ≥ +10% must be in runners,
    # or be explained (no current price, or official close puts the gain under +10%).
    kept_set = {r["ticker"] for r in kept}
    missing = []
    explained = []
    for t, rows in sig_map.items():
        oc = closes.get(t)
        close_t = oc[0] if oc else ((meta_map.get(t) or {}).get("now_price"))
        best, g, _ = strongest_signal(rows, close_t)
        data_g = max((s.get("gain_pct") or -999) for s in rows) if rows else -999
        if data_g < 10 and (g is None or g < 10):
            continue
        if t in kept_set:
            continue
        # data.json says ≥ +10%, but this ticker is not a runner
        if close_t is None:
            explained.append((t, data_g, "no current price"))
            continue
        if g is not None and g < 10:
            explained.append((t, data_g, f"official close puts gain at {r2(g)}% (below +10%)"))
            continue
        missing.append((t, r2(g if g is not None else data_g), (best or {}).get("scan_date"),
                        (best or {}).get("close_date")))
    counts["coverage_missing"] = len(missing)
    if explained:
        print("coverage explained (not in runners):")
        for t, g, why in explained:
            print(f"  {t}  data.json {r2(g)}%  {why}")
    if missing:
        print("WARNING coverage_missing=" + str(len(missing)) + " (must be 0):")
        for t, g, sd, cd in missing:
            print(f"  {t}  {g}%  signal {sd}  closed {cd}")
    else:
        print(f"coverage_missing=0  (data.json US tickers with a signal ≥ +10% are all in runners; explained={len(explained)})")
    return kept, counts, removals

runners, runner_counts, runner_removals = build_and_store_runners(winners, data, hist, as_of)

# ---- market sweep (stocks the scanner never flagged) ----
sweep_rows, sweep_meta = [], dict(date=None, stale=True, flagged=0, excluded=0, checked=0, skipped_scanner_covered=0)
try:
    sw = load(SWEEP, None)
    if sw and sw.get("runners") is not None:
        age = (dt.date.fromisoformat(as_of) - dt.date.fromisoformat(sw["date"])).days if as_of and sw.get("date") else 99
        stale = age > SWEEP_MAX_AGE_DAYS
        in_runners = {r["ticker"] for r in runners}
        if not stale:
            sweep_rows = [r for r in sw["runners"] if r.get("ticker") not in in_runners]
        sweep_meta = dict(date=sw.get("date"), stale=stale, flagged=len(sw.get("flagged") or []),
                          excluded=len(sw.get("excluded") or []), checked=sw.get("candidates_checked"),
                          skipped_scanner_covered=sw.get("skipped_scanner_covered"))
        if stale: print(f"warning: sweep is stale (date {sw.get('date')} vs as_of {as_of}); sweep_runners left empty")
    else:
        print("warning: no sweep file; sweep_runners left empty")
except Exception as e:
    print(f"warning: sweep not loaded: {e}")
runner_counts["sweep"] = len(sweep_rows)

out = dict(generated_at=dt.datetime.now(PT).isoformat(timespec="seconds"), as_of=as_of,
           account=dict(cash_usd=acct.get("cash_usd")), source_ok=bool(nsw),
           holdings=holdings, buy_zone=buy, watch=watch,
           runners=runners, runner_counts=runner_counts,
           sweep_runners=sweep_rows, sweep_meta=sweep_meta,
           leaders=runners,  # alias: older readers still work
           excluded=excluded)
with open(OUT, "w") as f: json.dump(out, f, indent=1)
print(f"tracker.json: as_of={as_of} holdings={len(holdings)} buy_zone={len(buy)} watch={len(watch)} "
      f"runners={runner_counts.get('total', 0)} running={runner_counts.get('running', 0)} "
      f"basing={runner_counts.get('basing', 0)} rolling_over={runner_counts.get('rolling_over', 0)} "
      f"new_leader={runner_counts.get('new_leader', 0)} removed={len(runner_removals)} excluded={len(excluded)} "
      f"coverage_missing={runner_counts.get('coverage_missing')} sweep={len(sweep_rows)}")
