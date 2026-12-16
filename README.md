# AlluSkyRocketStocks v2

Serverless EOD breakout system. Trend-gated Darvas trigger, RS-ranked,
SQLite-backed, single-file dashboard. Both markets (US + NSE), one codebase.

## Pipeline (GitHub Actions, free tier)
universe -> bulk history -> trend gate (4 checks) -> Darvas trigger (14d box, 2x vol)
-> RS percentile rank -> SQLite -> analyzer backfills 7/14/30d outcomes
-> data.json -> dashboard (GitHub Pages)

## Evening Telegram report

The weekday scans do not send Telegram. The message is the evening chat
report, once a day, when the evening process commits it to `main`.

That process is the local job that already commits `tracker.json` around
5:50 PM PT on weekdays. It commits this file in the same commit:

`evening_report.md` at the repository root.

```
---
date: YYYY-MM-DD
---
<exact report text, Markdown or plain, as written for chat>
```

- `date` is the trading date the report covers, `YYYY-MM-DD` in Pacific
  time. It is the same date as the `tracker: update picks YYYY-MM-DD` commit.
- The front matter is those three lines and nothing else. The body starts
  on the next line and is sent to Telegram unchanged. The front matter is
  not sent. If the chat report itself shows a date, that line lives in the body.
- A body that is empty or missing the header fails the job and sends nothing.

`.github/workflows/evening_telegram.yml` runs on a push to `main` that
changes `evening_report.md`. It has no manual trigger. It reads the sent-date
list from the tip of `main` (`.github/evening_report_sent.json`), not from
the report commit, so a rerun still knows what already went out. After a
successful send it commits that file with message
`telegram: sent evening report YYYY-MM-DD`. A date already in the file is
not sent again, including when the text for that date changed. The file
keeps the newest 180 dates.

Text longer than Telegram's 4096-character limit is split on line
boundaries and sent in order. The limit is counted in UTF-16 code units,
which is what the Bot API counts. Markdown is tried first. If Telegram
rejects the parse, the same text is sent as plain text.

Until the evening process starts committing `evening_report.md`, no
Telegram message is sent. The workflow only runs from `main`, so it starts
doing this on the first report commit after this workflow is on `main`.

## Setup on the existing repo
1. Copy these files over the repo root (legacy CSVs can stay until migration is confirmed)
2. Run once locally or via Actions:
   pip install -r requirements.txt
   python migrate.py US .            # absorbs breakouts_*.csv + alerted_history.json
   python migrate.py IN /path/to/clueless-indian-bot
3. Commit data/asr.db, data.json, dashboard.html
4. GitHub Pages already enabled -> dashboard.html is live
5. After confirming counts, delete legacy breakouts_*.csv (git history keeps them anyway)

## Hard rules (unchanged from v1)
1. 2% account risk per trade. Non-negotiable.
2. One position at a time at current account size.
3. Journal entry in trades.md after every closed trade.
4. No sizing without running the formula. The detail panel runs it for you —
   the numbers must match the journal.

## The edge report
The dashboard's bottom section is the verdict. Positive 30-day expectancy
after 50+ measured signals = the strategy earns real size. Until then,
the system is collecting evidence, not bragging rights.

---

# Data files

| file | holds | grows |
|---|---|---|
| `data.json` | signals still **open** — what you decide from today | bounded |
| `history.json` | signals **closed** — what the system has actually produced | forever |

Both carry a top-level `generated` (UTC ISO-8601), rewritten on every run, and
both are committed by the workflow so they publish side by side at the same
Pages path. The dashboard fetches `history.json` separately and tolerates it
being absent, so the Today view works before the first export writes it.
All field names are `snake_case`.

Signals are **never deleted**. The old rule dropped a signal once it stopped
trending, so the record quietly rewrote itself down to survivors and any
win/loss count taken from it was wrong by construction. A signal now moves
from `data.json` to `history.json` with a reason attached, and stays there.
`history.json` is merged by signal `id`, so re-exporting can never duplicate
a row or lose one.

## Close lifecycle

| field | type | meaning |
|---|---|---|
| `close_date` | `YYYY-MM-DD` \| null | null while open |
| `close_reason` | enum \| null | `stopped_out` · `expired` · `faded` · `hit_target_10` |
| `exit_price` | float \| null | the stop for `stopped_out`, else last close |
| `final_return_pct` | float \| null | `exit_price` vs signal price |
| `hit10_before_stop` | bool \| null | did +10% arrive **before** the stop was touched |
| `hit10_date` | `YYYY-MM-DD` \| null | when +10% was reached |

Reasons are checked in order, most specific first: `stopped_out` →
`expired` (age ≥ 180d) → `faded` (age > 30d and still `FADING`).

**`hit_target_10` does not close a signal by default.** Reaching +10% is
recorded as a milestone and tracking continues. The measured reason:

> 58% of signals touch +10% within 180 days. Of those, the average move went
> on to offer **+38%**, and 15 reached +100% or more — HCWB +759%,
> MRNA +337%, WFF +312%.

Closing at the target files every one of those as a +10% win and stops
watching, which is the exact failure this lifecycle exists to end. Flip
`CLOSE_ON_TARGET = True` in `core/lifecycle.py` to restore target closes; the
enum value is kept for that reason and for rows already closed that way.

### Two pairs of extremes, and why both

| field | window | answers |
|---|---|---|
| `max_gain_pct` / `max_dd_pct` | signal → **exit bar** | what the *trade* would have been |
| `peak_gain_pct` / `trough_dd_pct` | whole tracking window, exit ignored | what the *scanner* identified |

Conflating these is how a 312% move gets filed as a 7% loss. WFF stopped out
early and then ran: `max_gain_pct` says the trade lost, `peak_gain_pct` says
the signal was right and the stop was too tight. Only both together tell you
which one to fix. All four are intraday highs/lows, not closes.

Once a signal closes, these freeze. For the signal-identified peak over a full
180 days regardless of close state, use `outcomes.max_gain_d180`, which
`analyzer.py` backfills independently.

A close reason that asserts event *order* requires `walk_complete` — that the
price frame actually reached back to the signal date. Price history is fetched
over a fixed window, so an old signal can arrive with its first months
missing, and without them a stop touched in week three is invisible while a
later recovery through the target reads as a clean win. Those signals fall
through to `expired` rather than being credited a win or a loss the data
cannot place in time.

## Daily statistics
Computed from bars the scan already holds — no extra requests.

| field | notes |
|---|---|
| `prev_close`, `close` | last two closes |
| `day_change_pct` | close vs prev_close |
| `volume` | last session |
| `avg_volume_50d` | **excludes today**, so a huge session can't inflate its own baseline |
| `vol_ratio_50d` | `volume / avg_volume_50d`. Steadier than the existing 20-day `vol_ratio`, which one busy week moves; both are kept |
| `high_52w` | 252 sessions, excluding today |
| `dist_52w_high_pct` | close vs `high_52w`, negative = below |
| `new_52w_high` | today's high ≥ `high_52w` |

## Company info

| field | source |
|---|---|
| `company_name` | Finviz quote page |
| `sector`, `industry` | universe page where it carries them, Finviz quote page otherwise |
| `next_earnings_date` | Finviz. Year is inferred: the date is always the *next* report, so a month earlier than today resolves to next year |
| `days_to_earnings` | derived, negative once passed |

Looked up **per signal**, not per universe ticker: the universe runs to 400
names a day and signals to a handful, so doing this per ticker would mean 400
extra requests per run for data that only matters once a breakout fires. All
fields fail soft to null — company metadata is context, never a reason to drop
a signal or fail a run. US only; Finviz does not meaningfully cover NSE or TSX.

Historical US rows from before 2026-10-13 have null `sector`/`industry`.

## Buyout flag

| field | meaning |
|---|---|
| `pinned_buyout` | bool, the chart shape of a pending cash acquisition |
| `buyout_price` | always null — see below |

Matched when all three hold: a session gapped up ≥20% within the last 60
sessions, every session since has held inside a 2% band, and that band sits
at ≥98% of the 52-week high.

This is a **pattern match, not a fact**. A real acquisition flag needs a
corporate-actions feed, which this project does not have, and no free source
carries the offer price — hence `buyout_price` stays null rather than carrying
a guess. A stock can print this shape with no deal behind it.

## Box history
`boxes` table, one row per Darvas box per ticker:
`market`, `ticker`, `box_top`, `box_bottom`, `formed_date`,
`broken_date` (null while intact), unique on `(market, ticker, formed_date)`.
A box is marked broken when a close exceeds `box_top`.

## The Closed tab
Third view on the dashboard, and the only panel on the page that **cannot be
survivor-biased**. Every other number is computed over signals still in
`data.json`, and until the close lifecycle shipped the retention rule dropped a
signal once it stopped trending — so the set grading the strategy was the set
that had survived it.

Shows, for the selected market (US by default, since the page opens there):
`hit10_before_stop` rate, average and median `final_return_pct`, average
`peak_gain_pct` against average `max_dd_pct`, a breakdown by `close_reason`,
and the most recent closes.

**Found vs kept** is the panel worth reading first: average `peak_gain_pct`
(what the method found) next to average `final_return_pct` (what the exit
kept), and the gap between them in percentage points. It also counts signals
whose peak cleared +10% and which still closed negative — an exit problem
stated as plainly as the data allows.

Read that gap honestly: the peak often lands *after* the exit, so closing it
would have required a different stop rather than better timing, and a wider
stop pays for that upside with deeper losses on everything that never
recovers. The stop study prices that trade-off.

The verdict line applies the same test as the tip-source table —
`t = avg/(sd/√n)`, below 2 means the average is inside the noise whatever its
sign — because a positive average over few closes is not an edge.

## Stop study
`run_stop_study.py` → `studies` table → `data.json` → Performance tab.

Replays every closed signal's actual bars against five stop levels: 5%, 7% and
10% below entry, just under the box bottom (the live rule), and the stop as
actually signalled. For each it reports the share that reached +10% **before**
the stop was touched, the share stopped out, and the average and median return.

Exit rule used for the return matches how the system now behaves: exit at the
stop if touched, otherwise hold to the end of the window. Reaching +10% does
not exit.

The hit rate is reported **with** the average return and never alone, because
on its own it argues for an ever-wider stop: more room means more signals reach
+10% before being taken out, while every trade that never recovers loses more.
In testing a 10% stop beat a 7% stop on hit rate and lost to it on average
return. The dashboard marks a best row only when that row's average return is
actually positive — the least-bad of five losing variants is not a
recommendation.

Only signals whose price history reaches back to their signal date are
included; an order-of-events question cannot be answered without the bars that
hold the events. The panel reports how many of the closed signals qualified.

Separate from the export because it needs price history for closed signals,
which the export deliberately stopped downloading once signals began being kept
forever. Runs weekly via the maintenance workflow.

## Backfilling company data
`backfill_company.py` fills `sector` / `industry` / `company_name` for signals
fired before the per-signal lookup existed (~498 distinct US tickers covering
572 rows).

```
python3 backfill_company.py --dry-run          # what it would fetch
python3 backfill_company.py --market US        # ~12 min at 1.5s/request
python3 backfill_company.py --limit 100
```

De-duplicates tickers first (a symbol's sector does not change between its
signals), commits per ticker so an interrupt loses nothing and a re-run
resumes, and writes with `COALESCE` so it can never overwrite what the scan
already captured. Stops itself after 12 consecutive empty results rather than
sending another 500 requests that will also come back empty.

## Maintenance workflow
`.github/workflows/maintenance.yml` — weekly (Saturday 22:40 UTC) for the stop
study, plus `workflow_dispatch` to run the backfill or either job on demand.
Shares the `scanner` concurrency group, because both it and the scan commit the
database and push; overlapping them would be a push race.

## Run records
`runs` table gains `run_type`: `intraday` (19:00 UTC) or `close`
(21:30 UTC ≈ 16:30 ET). This is what the dashboard's staleness badge reads —
not `MAX(scan_date)`, which is when something last *fired*, not when the
scanner last *ran*. A healthy market with no breakouts looked broken before
this existed.
