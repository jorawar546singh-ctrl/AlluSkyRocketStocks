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
   runner_counts:{total,running,basing,rolling_over,new_leader},
   excluded:[...]}
buy_zone = names that pass every playbook rule on the as_of close. Reddit / YouTube never add to it.
runners  = every tracked name (latest winners_daily, plus anyone seen in the last ~60 days)
           with gain since signal >= +10% or a 5-day change >= +10%. FADING and under-$10
           names stay on the list. A name leaves only when gain since signal drops below +10%
           (logged to runners_log.json). Not buy signals; buying is the Buy zone.
Also writes /workspace/stock-tracker/runners.json (persistent registry) and runners_log.json.
`leaders` is kept as an alias of `runners` so older readers still work.
"""
import datetime as dt, json, os, re, sys, zoneinfo

def arg(name, default):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default

SRC = arg("--src", "/workspace/stock-tracker")
OUT = arg("--out", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tracker.json"))
PIPE = arg("--pipeline", "/home/box/shared/pipeline.json")
DATA = arg("--data", "")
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
        return [], {"total": 0, "running": 0, "basing": 0, "rolling_over": 0, "new_leader": 0}

    cut = (dt.date.fromisoformat(asof) - dt.timedelta(days=LOOKBACK_DAYS)).isoformat()
    window = [d for d in dates if d >= cut]
    tickers = set()
    for d in window:
        tickers |= set(daily[d])
    tickers |= set(prev_reg)

    prev_dates = [d for d in dates if d < asof]
    prev_asof = prev_dates[-1] if prev_dates else None

    kept, removals = [], []
    for t in tickers:
        last_d, v = last_row(daily, window or dates, t)
        v = dict(v or {})
        m = meta_map.get(t) or {}
        close = v.get("close")
        last_bar = last_d
        # now_price is the scanner's latest quote. Do not use meta.price / meta.close:
        # those are often the original signal-day close and would silently drop a runner.
        fresh = m.get("now_price")
        if fresh is not None and last_d != asof:
            close = fresh
            bar = m.get("last_bar") or m.get("close_date")
            if bar and bar >= (last_d or ""):
                last_bar = bar
        elif close is None and fresh is not None:
            close = fresh

        sig_date, sig_px, gain = recover_signal(v, daily, dates, t, m, v.get("close") if last_d else close)
        if sig_px and close is not None:
            try: gain = (close / sig_px - 1) * 100
            except Exception: pass

        # 5d/20d from the last daily bar we have (not a mixed scanner close)
        chg5 = chg_n(daily, dates, t, last_d, 5) if last_d else None
        chg20 = chg_n(daily, dates, t, last_d, 20) if last_d else None
        if chg5 is None and (m.get("spark") or []):
            sp = m["spark"]
            if close is not None and len(sp) > 5 and sp[-6]:
                try: chg5 = r2((close / float(sp[-6]) - 1) * 100)
                except Exception: pass

        prev_v = ((daily.get(prev_asof) or {}).get(t) if prev_asof else None) or {}
        prev_gain = prev_v.get("gain_pct")
        if prev_gain is None and t in prev_reg:
            prev_gain = (prev_reg[t] or {}).get("current_gain")
        prev_chg5 = chg_n(daily, dates, t, prev_asof, 5) if prev_asof and t in (daily.get(prev_asof) or {}) else None
        new = False
        if gain is not None and gain >= 25 and (prev_gain is None or prev_gain < 25):
            # only "new" if the cross is today, not a first-ever backfill from months ago
            if last_d == asof or (prev_gain is not None and prev_gain < 25):
                new = True
        if chg5 is not None and chg5 >= 10 and (prev_chg5 is None or prev_chg5 < 10):
            if last_d == asof or (prev_chg5 is not None):
                new = True
        # first registry build: a name whose first_qualified_date is before today is not new
        first_hist = first_qualified_date(daily, dates, t)
        if new and first_hist and first_hist < asof and t not in prev_reg and prev_gain is None and not (prev_chg5 is not None):
            # crossed the +25 / +10 5d bar on a prior daily session; don't flag on the first export
            if not (gain is not None and prev_gain is not None):
                new = False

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

        top, bot = v.get("box_top"), v.get("box_bottom")
        pos = box_pos_of(close, top, bot, v.get("box_pos"))
        vol = v.get("vol_x50") if v.get("vol_x50") is not None else v.get("vol_x")
        off = None
        high = m.get("high_52w")
        if high and close is not None:
            off = r2((high - close) / high * 100)
        elif m.get("dist_52w_high") is not None:
            off = r2(m.get("dist_52w_high"))
        state = runner_state(close, v, m, pos, off)
        spark = spark_closes(daily, dates, t, last_d or asof, extra=m.get("spark"))
        age = v.get("age")
        if age is None and sig_date and asof:
            try: age = (dt.date.fromisoformat(asof) - dt.date.fromisoformat(sig_date)).days
            except Exception: age = None

        first = (prev_reg.get(t) or {}).get("first_date") or first_hist or last_d or asof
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
            first_date=old.get("first_date") or first_qualified_date(daily, dates, t) or r.get("last_bar") or asof,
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
                  new_leader=sum(1 for r in kept if r.get("new_leader")))
    for r in kept:
        k = {"running": "running", "basing": "basing", "rolling over": "rolling_over"}.get(r.get("state"))
        if k: counts[k] += 1
    return kept, counts, removals

runners, runner_counts, runner_removals = build_and_store_runners(winners, data, hist, as_of)

out = dict(generated_at=dt.datetime.now(PT).isoformat(timespec="seconds"), as_of=as_of,
           account=dict(cash_usd=acct.get("cash_usd")), source_ok=bool(nsw),
           holdings=holdings, buy_zone=buy, watch=watch,
           runners=runners, runner_counts=runner_counts,
           leaders=runners,  # alias: older readers still work
           excluded=excluded)
with open(OUT, "w") as f: json.dump(out, f, indent=1)
print(f"tracker.json: as_of={as_of} holdings={len(holdings)} buy_zone={len(buy)} watch={len(watch)} "
      f"runners={runner_counts.get('total', 0)} running={runner_counts.get('running', 0)} "
      f"basing={runner_counts.get('basing', 0)} rolling_over={runner_counts.get('rolling_over', 0)} "
      f"new_leader={runner_counts.get('new_leader', 0)} removed={len(runner_removals)} excluded={len(excluded)}")
