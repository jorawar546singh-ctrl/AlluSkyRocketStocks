"""Sending logic for the evening report. The network call is always a fake.

Nothing in this module contacts api.telegram.org. `run()` takes a `post`
callable and the tests pass one that records its arguments.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import send_evening_telegram as evening
import telegram_digest

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-token"
CHAT = "test-chat"


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self.text = body

    def json(self):
        return json.loads(self.text)


def _ok():
    return FakeResponse(200, '{"ok": true, "result": {}}')


def _parse_error():
    return FakeResponse(
        400,
        '{"ok": false, "error_code": 400, '
        '"description": "Bad Request: can\'t parse entities: '
        'Can\'t find end of the entity starting at byte offset 3"}',
    )


class RecordingPost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, json, timeout):  # noqa: A002 - requests.post shape
        self.calls.append({"url": url, "json": json, "timeout": timeout})
        if not self.responses:
            raise AssertionError("post called more times than scripted")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _report(date="2026-12-15", body="Hold MGNI.\nStop 27.53.\n"):
    return f"---\ndate: {date}\n---\n{body}"


class ParseTests(unittest.TestCase):
    def test_body_is_exact_text_after_header(self):
        body = "Hold *MGNI*.\nline two  \n"
        date, parsed = evening.parse_report(_report(body=body))
        self.assertEqual(date, "2026-12-15")
        self.assertEqual(parsed, body)

    def test_body_keeps_crlf_and_a_fence_inside_the_report(self):
        text = "---\r\ndate: 2026-12-15\r\n---\r\nA\r\n---\r\nB\r\n"
        date, body = evening.parse_report(text)
        self.assertEqual(date, "2026-12-15")
        self.assertEqual(body, "A\r\n---\r\nB\r\n")

    def test_bom_and_date_key_case_are_accepted(self):
        text = "\ufeff---\nDate: 2026-12-15\n---\nHello\n"
        date, body = evening.parse_report(text)
        self.assertEqual(date, "2026-12-15")
        self.assertEqual(body, "Hello\n")

    def test_missing_header_is_an_error(self):
        with self.assertRaises(evening.ReportFormatError):
            evening.parse_report("Hold MGNI.\n")

    def test_extra_front_matter_is_an_error(self):
        text = "---\ndate: 2026-12-15\nsource: chat\n---\nHello\n"
        with self.assertRaises(evening.ReportFormatError):
            evening.parse_report(text)

    def test_impossible_date_is_an_error(self):
        with self.assertRaises(evening.ReportFormatError):
            evening.parse_report(_report(date="2026-02-31", body="Hello\n"))

    def test_empty_body_is_an_error(self):
        with self.assertRaises(evening.ReportFormatError):
            evening.parse_report(_report(body="  \n\t\n"))


class SplitTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        text = "Hold MGNI.\n"
        self.assertEqual(evening.split_for_telegram(text), [text])

    def test_splits_on_line_boundaries_and_rejoins(self):
        lines = [f"line {i} " + ("x" * 40) + "\n" for i in range(200)]
        text = "".join(lines)
        chunks = evening.split_for_telegram(text, limit=100)
        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(chunks), text)
        for chunk in chunks:
            self.assertLessEqual(evening.telegram_units(chunk), 100)
            self.assertTrue(chunk.endswith("\n"))

    def test_exact_limit_stays_one_chunk(self):
        text = "a" * 50
        self.assertEqual(evening.split_for_telegram(text, limit=50), [text])

    def test_long_line_is_split_by_character_and_rejoins(self):
        text = "a" * 80 + "\n" + "b" * 10
        chunks = evening.split_for_telegram(text, limit=30)
        self.assertEqual("".join(chunks), text)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(evening.telegram_units(chunk), 30)

    def test_emoji_counts_as_two_utf16_units(self):
        self.assertEqual(evening.telegram_units("😀"), 2)
        text = "😀" * 10
        chunks = evening.split_for_telegram(text, limit=6)
        self.assertEqual("".join(chunks), text)
        for chunk in chunks:
            self.assertLessEqual(evening.telegram_units(chunk), 6)
            self.assertGreater(len(chunk), 0)

    def test_default_limit_is_4096(self):
        text = "x" * 4096
        self.assertEqual(evening.split_for_telegram(text), [text])
        over = evening.split_for_telegram(text + "y")
        self.assertEqual("".join(over), text + "y")
        self.assertTrue(all(evening.telegram_units(c) <= 4096 for c in over))


class DeliverTests(unittest.TestCase):
    def test_markdown_success_sends_once_with_exact_text(self):
        post = RecordingPost([_ok()])
        mode = evening.deliver(
            "Hold *MGNI*.\n", token=TOKEN, chat_id=CHAT, post=post,
        )
        self.assertEqual(mode, "markdown")
        self.assertEqual(len(post.calls), 1)
        payload = post.calls[0]["json"]
        self.assertEqual(payload["text"], "Hold *MGNI*.\n")
        self.assertEqual(payload["chat_id"], CHAT)
        self.assertEqual(payload["parse_mode"], "Markdown")
        self.assertIs(payload["disable_web_page_preview"], True)
        self.assertTrue(post.calls[0]["url"].endswith("/sendMessage"))
        self.assertIn(TOKEN, post.calls[0]["url"])

    def test_markdown_rejection_falls_back_to_the_same_plain_text(self):
        post = RecordingPost([_parse_error(), _ok()])
        mode = evening.deliver(
            "Hold _MGNI.\n", token=TOKEN, chat_id=CHAT, post=post,
        )
        self.assertEqual(mode, "plain")
        self.assertEqual(len(post.calls), 2)
        self.assertEqual(post.calls[0]["json"]["text"], "Hold _MGNI.\n")
        self.assertNotIn("parse_mode", post.calls[1]["json"])
        self.assertEqual(post.calls[1]["json"]["text"], "Hold _MGNI.\n")

    def test_http_200_with_ok_false_parse_error_also_falls_back(self):
        bad = FakeResponse(
            200,
            '{"ok": false, "error_code": 400, '
            '"description": "Bad Request: can\'t parse entities"}',
        )
        post = RecordingPost([bad, _ok()])
        mode = evening.deliver("x * y", token=TOKEN, chat_id=CHAT, post=post)
        self.assertEqual(mode, "plain")
        self.assertNotIn("parse_mode", post.calls[1]["json"])

    def test_non_parse_400_does_not_fall_back(self):
        bad = FakeResponse(
            400,
            '{"ok": false, "error_code": 400, "description": "Bad Request: chat not found"}',
        )
        post = RecordingPost([bad, _ok()])
        with self.assertRaises(evening.TelegramSendError) as caught:
            evening.deliver("hello", token=TOKEN, chat_id=CHAT, post=post)
        self.assertIn("chat not found", str(caught.exception))
        self.assertEqual(len(post.calls), 1)

    def test_server_error_does_not_fall_back(self):
        bad = FakeResponse(500, "unavailable")
        post = RecordingPost([bad, _ok()])
        with self.assertRaises(evening.TelegramSendError):
            evening.deliver("hello", token=TOKEN, chat_id=CHAT, post=post)
        self.assertEqual(len(post.calls), 1)

    def test_message_too_long_does_not_fall_back(self):
        bad = FakeResponse(
            400,
            '{"ok": false, "error_code": 400, "description": "Bad Request: message is too long"}',
        )
        post = RecordingPost([bad, _ok()])
        with self.assertRaises(evening.TelegramSendError):
            evening.deliver("hello", token=TOKEN, chat_id=CHAT, post=post)
        self.assertEqual(len(post.calls), 1)

    def test_transport_error_hides_the_token(self):
        def boom(url, json, timeout):  # noqa: A002
            raise RuntimeError(f"failed calling {url}")

        with self.assertRaises(evening.TelegramSendError) as caught:
            evening.deliver("hello", token="SUPERSECRET", chat_id=CHAT, post=boom)
        self.assertNotIn("SUPERSECRET", str(caught.exception))
        self.assertNotIn("api.telegram.org", str(caught.exception))

    def test_second_chunk_parse_failure_does_not_resend_the_first(self):
        post = RecordingPost([_ok(), _parse_error(), _ok()])
        modes = evening.send_chunks(
            ["one\n", "two *\n"], token=TOKEN, chat_id=CHAT, post=post, pause=0,
        )
        self.assertEqual(modes, ["markdown", "plain"])
        self.assertEqual([c["json"]["text"] for c in post.calls], ["one\n", "two *\n", "two *\n"])
        self.assertEqual(post.calls[0]["json"]["parse_mode"], "Markdown")
        self.assertNotIn("parse_mode", post.calls[2]["json"])


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self._tmpdir())
        self.report = self.tmp / "evening_report.md"
        self.state = self.tmp / "evening_report_sent.json"
        self.report.write_text(_report(), encoding="utf-8")

    def _tmpdir(self):
        import tempfile
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        return self._dir.name

    def _run(self, post, **kwargs):
        return evening.run(
            report_path=self.report,
            state_path=self.state,
            token=TOKEN,
            chat_id=CHAT,
            post=post,
            now=datetime(2026, 12, 16, 1, 50, tzinfo=timezone.utc),
            pause=0,
            **kwargs,
        )

    def test_sends_exact_body_and_records_the_date(self):
        body = "Hold *MGNI*.\nStop 27.53.\n"
        self.report.write_text(_report(body=body), encoding="utf-8")
        post = RecordingPost([_ok()])
        result = self._run(post)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["date"], "2026-12-15")
        self.assertEqual(post.calls[0]["json"]["text"], body)
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(saved["last_sent_date"], "2026-12-15")
        self.assertIn("2026-12-15", saved["sent"])
        self.assertEqual(
            saved["sent"]["2026-12-15"]["sha256"],
            hashlib.sha256(body.encode("utf-8")).hexdigest(),
        )
        self.assertEqual(saved["sent"]["2026-12-15"]["chunks"], 1)
        self.assertEqual(saved["sent"]["2026-12-15"]["at"], "2026-12-16T01:50:00Z")

    def test_same_date_is_not_sent_again(self):
        post = RecordingPost([_ok()])
        self._run(post)
        again = RecordingPost([_ok()])
        result = self._run(again)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(again.calls, [])
        self.assertIn("already sent", result["reason"])

    def test_changed_text_for_a_sent_date_is_still_skipped(self):
        post = RecordingPost([_ok()])
        self._run(post)
        self.report.write_text(_report(body="Corrected holding.\n"), encoding="utf-8")
        again = RecordingPost([_ok()])
        result = self._run(again)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(again.calls, [])
        self.assertIn("differs", result["reason"])

    def test_a_new_date_is_sent(self):
        post = RecordingPost([_ok()])
        self._run(post)
        self.report.write_text(_report(date="2026-12-16", body="Next day.\n"), encoding="utf-8")
        again = RecordingPost([_ok()])
        result = self._run(again)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(again.calls[0]["json"]["text"], "Next day.\n")
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(sorted(saved["sent"]), ["2026-12-15", "2026-12-16"])
        self.assertEqual(saved["last_sent_date"], "2026-12-16")

    def test_older_date_still_sends_when_a_later_date_was_recorded(self):
        state = {
            "version": 1,
            "last_sent_date": "2026-12-16",
            "sent": {"2026-12-16": {"at": "2026-12-17T01:50:00Z", "sha256": "abc", "chunks": 1}},
        }
        self.state.write_text(json.dumps(state), encoding="utf-8")
        post = RecordingPost([_ok()])
        result = self._run(post)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(len(post.calls), 1)
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn("2026-12-15", saved["sent"])
        self.assertIn("2026-12-16", saved["sent"])

    def test_failure_does_not_record_the_date(self):
        post = RecordingPost([FakeResponse(500, "nope")])
        with self.assertRaises(evening.TelegramSendError):
            self._run(post)
        self.assertFalse(self.state.exists())

    def test_partial_chunk_failure_does_not_record_the_date(self):
        self.report.write_text(_report(body="aaa\nbbb\n"), encoding="utf-8")
        post = RecordingPost([_ok(), FakeResponse(500, "nope")])
        with patch.object(evening, "split_for_telegram", return_value=["aaa\n", "bbb\n"]):
            with self.assertRaises(evening.TelegramSendError):
                self._run(post)
        self.assertFalse(self.state.exists())
        self.assertEqual([c["json"]["text"] for c in post.calls], ["aaa\n", "bbb\n"])

    def test_markdown_fallback_still_records_one_send(self):
        post = RecordingPost([_parse_error(), _ok()])
        result = self._run(post)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["chunks"], 1)
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(saved["sent"]["2026-12-15"]["chunks"], 1)

    def test_real_split_sends_the_body_unchanged(self):
        line = "Hold MGNI stop 27.53.\n"
        body = line * 300
        self.assertGreater(evening.telegram_units(body), evening.TELEGRAM_LIMIT)
        self.report.write_text(_report(body=body), encoding="utf-8")
        post = RecordingPost([_ok() for _ in range(10)])
        result = self._run(post)
        sent = "".join(call["json"]["text"] for call in post.calls)
        self.assertEqual(sent, body)
        self.assertGreater(result["chunks"], 1)
        self.assertEqual(result["chunks"], len(post.calls))
        for call in post.calls:
            self.assertLessEqual(
                evening.telegram_units(call["json"]["text"]), evening.TELEGRAM_LIMIT
            )
            self.assertEqual(call["json"]["parse_mode"], "Markdown")

    def test_multi_chunk_report_sends_every_piece_in_order(self):
        body = "one\ntwo\n"
        self.report.write_text(_report(body=body), encoding="utf-8")
        pieces = ["one\n", "two\n"]
        post = RecordingPost([_ok() for _ in pieces])
        with patch.object(evening, "split_for_telegram", return_value=pieces):
            result = self._run(post)
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["chunks"], 2)
        self.assertEqual([c["json"]["text"] for c in post.calls], pieces)
        saved = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertEqual(saved["sent"]["2026-12-15"]["chunks"], 2)

    def test_corrupt_state_refuses_to_send(self):
        self.state.write_text("{", encoding="utf-8")
        post = RecordingPost([_ok()])
        with self.assertRaises(evening.TelegramSendError):
            self._run(post)
        self.assertEqual(post.calls, [])

    def test_sent_field_of_the_wrong_type_refuses_to_send(self):
        self.state.write_text('{"sent": []}', encoding="utf-8")
        post = RecordingPost([_ok()])
        with self.assertRaises(evening.TelegramSendError):
            self._run(post)
        self.assertEqual(post.calls, [])

    def test_legacy_last_sent_date_only_still_blocks_that_date(self):
        self.state.write_text('{"last_sent_date": "2026-12-15"}', encoding="utf-8")
        post = RecordingPost([_ok()])
        result = self._run(post)
        self.assertEqual(result["status"], "skipped")
        self.assertEqual(post.calls, [])

    def test_state_history_is_capped(self):
        state = {"version": 1, "last_sent_date": "2020-01-31", "sent": {}}
        for i in range(evening.STATE_KEEP + 5):
            state["sent"][f"{2000 + i // 12:04d}-{(i % 12) + 1:02d}-01"] = {
                "at": "2020-01-01T00:00:00Z", "sha256": "a", "chunks": 1,
            }
        updated = evening.record_sent(state, "2026-12-15", "body\n", 1)
        self.assertLessEqual(len(updated["sent"]), evening.STATE_KEEP)
        self.assertIn("2026-12-15", updated["sent"])
        self.assertNotIn(min(state["sent"]), updated["sent"])

    def test_just_sent_date_survives_a_full_history(self):
        from datetime import date, timedelta
        start = date(2024, 6, 1)
        state = {"version": 1, "last_sent_date": None, "sent": {}}
        for i in range(evening.STATE_KEEP):
            day = (start + timedelta(days=i)).isoformat()
            state["sent"][day] = {"at": "2024-06-01T00:00:00Z", "sha256": "a", "chunks": 1}
        updated = evening.record_sent(state, "2020-01-02", "old report\n", 1)
        self.assertIn("2020-01-02", updated["sent"])
        self.assertEqual(len(updated["sent"]), evening.STATE_KEEP)
        self.assertNotIn(start.isoformat(), updated["sent"])

    def test_missing_token_does_not_post(self):
        post = RecordingPost([_ok()])
        with self.assertRaises(evening.TelegramSendError):
            evening.run(
                report_path=self.report,
                state_path=self.state,
                token="",
                chat_id="",
                post=post,
                pause=0,
            )
        self.assertEqual(post.calls, [])


class MainTests(unittest.TestCase):
    def test_main_without_secrets_does_not_post(self):
        env = {
            k: v for k, v in os.environ.items()
            if k not in {"TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"}
        }
        with patch.dict(os.environ, env, clear=True):
            with patch.object(evening, "_default_post") as post:
                err = io.StringIO()
                with redirect_stderr(err):
                    code = evening.main([])
        self.assertEqual(code, 1)
        post.assert_not_called()
        self.assertIn("TELEGRAM_BOT_TOKEN", err.getvalue())

    def test_main_skips_without_calling_the_network(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "evening_report.md"
            state = root / "state.json"
            report.write_text(_report(), encoding="utf-8")
            state.write_text(
                json.dumps({"version": 1, "last_sent_date": "2026-12-15",
                            "sent": {"2026-12-15": {"sha256": "x", "chunks": 1}}}),
                encoding="utf-8",
            )
            env = {
                "TELEGRAM_BOT_TOKEN": TOKEN,
                "TELEGRAM_CHAT_ID": CHAT,
                "EVENING_REPORT_PATH": str(report),
                "EVENING_REPORT_STATE_PATH": str(state),
                "EVENING_TELEGRAM_PAUSE": "0",
            }
            with patch.dict(os.environ, env, clear=False):
                with patch.object(evening, "_default_post") as post:
                    out = io.StringIO()
                    with redirect_stdout(out):
                        code = evening.main([])
        self.assertEqual(code, 0)
        post.assert_not_called()
        text = out.getvalue()
        self.assertIn("RESULT=skipped", text)
        self.assertTrue(text.strip().endswith("RESULT=skipped"))

    def test_main_sends_only_through_the_fake_poster(self):
        import tempfile
        body = "Hold *MGNI*.\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            report = root / "evening_report.md"
            state = root / "state.json"
            report.write_text(_report(body=body), encoding="utf-8")
            env = {
                "TELEGRAM_BOT_TOKEN": TOKEN,
                "TELEGRAM_CHAT_ID": CHAT,
                "EVENING_REPORT_PATH": str(report),
                "EVENING_REPORT_STATE_PATH": str(state),
                "EVENING_TELEGRAM_PAUSE": "0",
            }
            post = RecordingPost([_ok()])
            with patch.dict(os.environ, env, clear=False):
                with patch.object(evening, "_default_post", post):
                    out = io.StringIO()
                    with redirect_stdout(out):
                        code = evening.main([])
            saved = json.loads(state.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(post.calls[0]["json"]["text"], body)
        self.assertNotIn("api.telegram.org", out.getvalue())
        self.assertTrue(out.getvalue().strip().endswith("RESULT=sent"))
        self.assertEqual(saved["last_sent_date"], "2026-12-15")


class LegacyDigestTests(unittest.TestCase):
    def test_scanner_digest_main_does_not_send(self):
        import sys
        fake_requests = unittest.mock.MagicMock()
        source = Path(telegram_digest.__file__).read_text(encoding="utf-8")
        self.assertNotIn("api.telegram.org", source)
        self.assertNotIn("import requests", source)
        with patch.dict(sys.modules, {"requests": fake_requests}):
            out = io.StringIO()
            with redirect_stdout(out):
                code = telegram_digest.main()
        fake_requests.post.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn("not sent", out.getvalue().lower())

    def test_scanner_workflow_does_not_call_the_digest(self):
        text = (ROOT / ".github/workflows/scanner.yml").read_text(encoding="utf-8")
        self.assertNotIn("python telegram_digest.py", text)
        self.assertNotIn("TELEGRAM_BOT_TOKEN", text)
        self.assertNotIn("TELEGRAM_CHAT_ID", text)

    def test_evening_workflow_is_push_to_main_only(self):
        text = (ROOT / ".github/workflows/evening_telegram.yml").read_text(encoding="utf-8")
        self.assertIn("evening_report.md", text)
        self.assertIn("send_evening_telegram.py", text)
        self.assertNotIn("workflow_dispatch", text)
        self.assertIn("branches: [main]", text)
        self.assertIn("TELEGRAM_BOT_TOKEN", text)


if __name__ == "__main__":
    unittest.main()
