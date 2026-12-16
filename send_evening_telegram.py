#!/usr/bin/env python3
"""Send the committed evening chat report to Telegram.

The evening process (the local job that commits tracker.json on weekdays)
also commits this file at the repository root:

    evening_report.md

Format, exactly:

    ---
    date: YYYY-MM-DD
    ---
    <report body>

`date` is the trading date the report covers (America/Vancouver), the same
date as the `tracker: update picks YYYY-MM-DD` commit. The front matter is
three lines and nothing else. The body is the report as written for chat,
starting on the line after the closing `---`. That body is what Telegram
receives, unchanged.

This script is run by .github/workflows/evening_telegram.yml when that file
is pushed to main. It does not run on a manual click.

A date already recorded in .github/evening_report_sent.json is not sent
again. The workflow commits that file after a successful send. The check
reads the state on origin/main, so a rerun of an older commit still sees
dates that were sent later.

Messages longer than Telegram's 4096-character limit (UTF-16 code units,
which is what the Bot API counts) are split on line boundaries. A single
line longer than the limit is split by character. Markdown is attempted
first; if Telegram rejects the parse, the same text is sent as plain text.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

TELEGRAM_LIMIT = 4096
STATE_KEEP = 180


def report_path() -> Path:
    return Path(os.environ.get("EVENING_REPORT_PATH", "evening_report.md"))


def state_path() -> Path:
    return Path(
        os.environ.get(
            "EVENING_REPORT_STATE_PATH", ".github/evening_report_sent.json"
        )
    )


_HEADER = re.compile(
    r"\A\ufeff?---[ \t]*\r?\n"
    r"date:[ \t]*(\d{4}-\d{2}-\d{2})[ \t]*\r?\n"
    r"---[ \t]*\r?\n",
    re.IGNORECASE,
)


class ReportFormatError(ValueError):
    pass


class TelegramSendError(RuntimeError):
    pass


def telegram_units(text: str) -> int:
    """Length the way the Bot API counts it: UTF-16 code units."""
    return len(text.encode("utf-16-le")) // 2


def parse_report(text: str) -> tuple[str, str]:
    """Return (YYYY-MM-DD, body). Body is the exact text after the header."""
    match = _HEADER.match(text)
    if not match:
        raise ReportFormatError(
            "evening_report.md must start with exactly:\n"
            "---\n"
            "date: YYYY-MM-DD\n"
            "---\n"
            "<report body, sent to Telegram unchanged>"
        )
    date = match.group(1)
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError as exc:
        raise ReportFormatError(
            f"report date {date!r} is not a real calendar date"
        ) from exc
    body = text[match.end():]
    if body.strip() == "":
        raise ReportFormatError("evening_report.md body is empty")
    return date, body


def split_for_telegram(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split text into pieces of at most `limit` UTF-16 code units.

    Pieces are cut on line boundaries. A line that is itself over the limit
    is cut by character, without splitting a surrogate pair. Joining the
    pieces reproduces `text`.
    """
    if limit < 2:
        raise ValueError("limit must be at least 2")
    if text == "":
        return []
    if telegram_units(text) <= limit:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    current_units = 0

    def flush() -> None:
        nonlocal current, current_units
        if current:
            chunks.append("".join(current))
            current = []
            current_units = 0

    for line in text.splitlines(keepends=True):
        line_units = telegram_units(line)
        if line_units > limit:
            flush()
            chunks.extend(_split_long_line(line, limit))
            continue
        if current and current_units + line_units > limit:
            flush()
        current.append(line)
        current_units += line_units
    flush()
    return chunks


def _split_long_line(line: str, limit: int) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    units = 0
    for ch in line:
        ch_units = telegram_units(ch)
        if ch_units > limit:
            raise ValueError("a single character exceeds the Telegram limit")
        if units + ch_units > limit:
            parts.append("".join(buf))
            buf = [ch]
            units = ch_units
        else:
            buf.append(ch)
            units += ch_units
    if buf:
        parts.append("".join(buf))
    return parts


def load_state(path: Path) -> dict:
    if not path.exists():
        return {"version": 1, "last_sent_date": None, "sent": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TelegramSendError(
            f"state file {path} is not valid JSON ({exc})"
        ) from None
    if not isinstance(data, dict):
        raise TelegramSendError(f"state file {path} must be a JSON object")
    if "sent" in data and not isinstance(data["sent"], dict):
        raise TelegramSendError(
            f"state file {path} field 'sent' must be an object"
        )
    sent = data.get("sent")
    if not isinstance(sent, dict):
        sent = {}
        last = data.get("last_sent_date")
        if isinstance(last, str):
            sent = {last: {}}
    return {
        "version": 1,
        "last_sent_date": data.get("last_sent_date"),
        "sent": sent,
    }


def already_sent(state: dict, date: str) -> bool:
    sent = state.get("sent") or {}
    return isinstance(sent, dict) and date in sent


def record_sent(
    state: dict,
    date: str,
    body: str,
    chunks: int,
    now: datetime | None = None,
) -> dict:
    sent = dict(state.get("sent") or {})
    moment = now or datetime.now(timezone.utc)
    sent[date] = {
        "at": moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
        "chunks": chunks,
    }
    # Drop the oldest calendar dates, but never the date just sent. A rerun
    # of an old report must stay recorded or the next rerun would send it again.
    if len(sent) > STATE_KEEP:
        overflow = sorted(sent)[:-STATE_KEEP]
        for old in overflow:
            if old != date:
                del sent[old]
        while len(sent) > STATE_KEEP:
            oldest = min(day for day in sent if day != date)
            del sent[oldest]
    return {"version": 1, "last_sent_date": date, "sent": sent}


def state_json(state: dict) -> str:
    sent = state.get("sent") or {}
    ordered = {d: sent[d] for d in sorted(sent)}
    payload = {
        "version": 1,
        "last_sent_date": state.get("last_sent_date"),
        "sent": ordered,
    }
    return json.dumps(payload, indent=2) + "\n"


def write_state(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(state_json(state), encoding="utf-8")
    os.replace(tmp, path)


def is_markdown_rejection(status: int | None, body: str) -> bool:
    code = status
    desc = body or ""
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        data = None
    if isinstance(data, dict):
        if isinstance(data.get("error_code"), int):
            code = data["error_code"]
        if isinstance(data.get("description"), str):
            desc = data["description"]
    if code != 400:
        return False
    low = desc.lower()
    return (
        "parse entit" in low
        or "can't parse" in low
        or "cant parse" in low
    )


def _response_ok(resp, status: int | None, body: str) -> bool:
    if status is None or not (200 <= status < 300):
        return False
    parser = getattr(resp, "json", None)
    if not callable(parser):
        return True
    try:
        data = parser()
    except Exception:
        return True
    if isinstance(data, dict) and data.get("ok") is False:
        return False
    return True


def deliver(text: str, *, token: str, chat_id: str, post, timeout: float = 20) -> str:
    """Send one message. Returns 'markdown' or 'plain'.

    `post` is `requests.post` or a test double. Exceptions from `post` are
    re-raised without the request URL, because that URL contains the bot token.
    """
    mode = _post_message(
        text, token=token, chat_id=chat_id, post=post, timeout=timeout,
        parse_mode="Markdown",
    )
    if mode == "ok":
        return "markdown"
    # `mode` is the response body from a Markdown parse rejection.
    # A plain-text retry that also fails raises inside _post_message.
    plain = _post_message(
        text, token=token, chat_id=chat_id, post=post, timeout=timeout,
        parse_mode=None,
    )
    if plain != "ok":
        raise TelegramSendError("Telegram rejected the plain-text message")
    return "plain"


def _post_message(
    text: str, *, token: str, chat_id: str, post, timeout: float, parse_mode: str | None,
):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = post(url, json=payload, timeout=timeout)
    except TelegramSendError:
        raise
    except Exception as exc:
        raise TelegramSendError(
            f"Telegram request failed ({type(exc).__name__})"
        ) from None
    status = getattr(resp, "status_code", None)
    body = getattr(resp, "text", "") or ""
    if not isinstance(body, str):
        body = str(body)
    if _response_ok(resp, status, body):
        return "ok"
    if parse_mode and is_markdown_rejection(status, body):
        return body
    detail = body[:300]
    try:
        data = json.loads(body)
        if isinstance(data, dict) and isinstance(data.get("description"), str):
            detail = data["description"][:300]
            if isinstance(data.get("error_code"), int):
                status = data["error_code"]
    except (json.JSONDecodeError, TypeError):
        pass
    raise TelegramSendError(f"Telegram rejected the message ({status}): {detail}")


def send_chunks(
    chunks: list[str], *, token: str, chat_id: str, post, pause: float = 0,
) -> list[str]:
    modes: list[str] = []
    for i, chunk in enumerate(chunks):
        if i and pause:
            time.sleep(pause)
        modes.append(
            deliver(chunk, token=token, chat_id=chat_id, post=post)
        )
    return modes


def run(
    *,
    report_path: Path,
    state_path: Path,
    token: str,
    chat_id: str,
    post,
    now: datetime | None = None,
    pause: float = 0,
) -> dict:
    """Send the report unless its date was already sent.

    Returns {"status": "sent"|"skipped", "date", "chunks", "reason"}.
    Writes `state_path` only after every chunk is accepted.
    """
    if not token or not chat_id:
        raise TelegramSendError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required"
        )
    if not report_path.is_file():
        raise ReportFormatError(f"report file not found: {report_path}")
    date, body = parse_report(report_path.read_text(encoding="utf-8"))
    state = load_state(state_path)
    if already_sent(state, date):
        previous = (state.get("sent") or {}).get(date) or {}
        if not isinstance(previous, dict):
            previous = {}
        previous_hash = previous.get("sha256")
        current_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
        reason = "date already sent"
        if previous_hash and previous_hash != current_hash:
            reason = "date already sent; this text differs and was not sent again"
        return {
            "status": "skipped",
            "date": date,
            "chunks": 0,
            "reason": reason,
        }
    chunks = split_for_telegram(body)
    if not chunks or any(chunk == "" for chunk in chunks):
        raise TelegramSendError("report body produced no Telegram messages")
    if any(telegram_units(chunk) > TELEGRAM_LIMIT for chunk in chunks):
        raise TelegramSendError("a Telegram chunk exceeded 4096 characters")
    send_chunks(
        chunks, token=token, chat_id=chat_id, post=post, pause=pause,
    )
    updated = record_sent(state, date, body, len(chunks), now=now)
    write_state(state_path, updated)
    return {
        "status": "sent",
        "date": date,
        "chunks": len(chunks),
        "reason": "sent",
    }


def _default_post(url, json, timeout):  # noqa: A002 - matches requests.post
    import requests
    return requests.post(url, json=json, timeout=timeout)


def main(argv: list[str] | None = None) -> int:
    del argv  # reserved; configuration is the file contract plus the environment
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print(
            "ERROR: TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required",
            file=sys.stderr,
        )
        return 1
    try:
        pause = float(os.environ.get("EVENING_TELEGRAM_PAUSE", "0.4"))
    except ValueError:
        pause = 0.4
    try:
        result = run(
            report_path=report_path(),
            state_path=state_path(),
            token=token,
            chat_id=chat,
            post=_default_post,
            pause=pause,
        )
    except (ReportFormatError, TelegramSendError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    # RESULT= is the last line the workflow keys off, and only after the
    # state file has been written for a send.
    print(
        f"date={result['date']} chunks={result['chunks']} {result['reason']}"
    )
    print(f"RESULT={result['status']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
