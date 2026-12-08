from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import waitctl


class WaitctlTest(unittest.TestCase):
    def test_version_mismatch_does_not_stop_active_service(self) -> None:
        previous = {"protocol_version": waitctl.PROTOCOL_VERSION, "service_fingerprint": "previous"}
        with (
            patch.object(waitctl, "request", return_value=previous),
            patch.object(waitctl, "stop_daemon") as stop,
            patch.object(waitctl.subprocess, "Popen") as spawn,
            self.assertRaisesRegex(RuntimeError, "version mismatch"),
        ):
            waitctl.start_daemon()
        stop.assert_not_called()
        spawn.assert_not_called()

    def test_show_can_read_pending_recovery_notes_after_an_upgrade(self) -> None:
        previous = {"protocol_version": waitctl.PROTOCOL_VERSION, "service_fingerprint": "previous"}
        reply = {"ok": True, "resume": {"event_id": "watch-1", "event_note": "Read the deployment log"}}
        with (
            patch.object(waitctl, "request", side_effect=[previous, reply]) as request,
            patch.object(waitctl.subprocess, "Popen") as spawn,
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(waitctl.main(["show", "watch-1"]), 0)
        request.assert_called_with({"operation": "show", "watch_id": "watch-1"})
        self.assertEqual(json.loads(output.getvalue()), reply)
        spawn.assert_not_called()

    def test_waitctl_rejects_legacy_query_flags_before_starting_service(self) -> None:
        with self.assertRaisesRegex(ValueError, "legacy status-matching CLI was removed"):
            waitctl.validate_start_argv(["--", "--label", "x", "--ready", "Ready", "--", "true"])

    def test_waitctl_requires_a_program_boundary(self) -> None:
        with self.assertRaisesRegex(ValueError, "must be followed by '--'"):
            waitctl.validate_start_argv(["--", "--label", "x", "true"])

    def test_waitctl_verifies_active_startup(self) -> None:
        response = {
            "ok": True,
            "watch_id": "watch-1",
            "notification_channel": {"status": "ready"},
        }
        record = {
            "ok": True,
            "state": "active",
            "query_status": "verified",
            "lock_status": "held",
        }
        with patch.object(waitctl, "request", return_value=record):
            verified = waitctl.verify_start(response)
        self.assertEqual(verified["watcher"], "active")
        self.assertEqual(verified["query"], "verified")
        self.assertEqual(verified["delivery"], "ready")

    def test_waitctl_rejects_program_start_failure(self) -> None:
        record = {
            "ok": True,
            "state": "failed",
            "result": {"event": "start_failed", "error": "missing executable"},
        }
        with (
            patch.object(waitctl, "request", return_value=record),
            self.assertRaisesRegex(RuntimeError, "missing executable"),
        ):
            waitctl.verify_start({"ok": True, "watch_id": "watch-1"})

    def test_forwarded_url_preserves_scope_without_changing_daemon_address(self) -> None:
        original = "http://127.0.0.1:35857/?session=session-a&mode=goal&focus=%2Ftmp%2Fa.json&node=first"
        for base in (None, "http://localhost:63671/", "http://127.0.0.1:63671", "http://[::1]:63671", "http://localhost"):
            with self.subTest(base=base):
                response = {"ok": True, "url": original}
                output = io.StringIO()
                with (
                    patch.object(waitctl, "start_daemon"),
                    patch.object(waitctl, "request", return_value=response) as request,
                    patch("sys.stdout", output),
                ):
                    args = ["dashboard", "--session", "session-a"]
                    if base:
                        args += ["--base-url", base]
                    self.assertEqual(waitctl.main(args), 0)
                url = urlsplit(json.loads(output.getvalue())["url"])
                expected = "localhost:80" if base == "http://localhost" else urlsplit(base or original).netloc
                self.assertEqual(url.netloc, expected)
                self.assertEqual((url.path, url.query), (urlsplit(original).path, urlsplit(original).query))
                self.assertNotIn("base_url", request.call_args.args[0])

        for base in (
            "https://localhost:63671",
            "http://example.com",
            "http://localhost:0",
            "http://localhost:63671/?all=1",
            "http://localhoſt:63671",
            "http://user@localhost:63671",
        ):
            with self.subTest(base=base), patch.object(waitctl, "start_daemon") as start, patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit):
                    waitctl.main(["dashboard", "--session", "session-a", "--base-url", base])
                start.assert_not_called()
