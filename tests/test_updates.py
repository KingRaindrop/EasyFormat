"""No external traffic, accounts, or real user settings in these tests."""
import json
import unittest
from unittest.mock import patch

from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from desktop_ui import updates


class Reply:
    def __init__(self, code, raw):
        self.code, self.raw = code, raw

    def attribute(self, attr):
        return self.code

    def error(self):
        return QNetworkReply.NetworkError.NoError

    def read(self, size):
        return self.raw[:size]

    def deleteLater(self):
        pass


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.timer = self.enterContext(patch.object(updates, "QTimer"))
        self.network = self.enterContext(patch.object(updates, "QNetworkAccessManager"))
        self.checker = updates.ReleaseCheck()

    def payload(self, version, **kw):
        data = dict(tag_name=version, draft=False, prerelease=False, html_url="file:///ignore")
        return json.dumps({**data, **kw}).encode()

    def test_startup_does_not_schedule_or_send_update_requests(self):
        self.assertEqual(self.checker.state, "idle")
        self.timer.assert_not_called()
        self.timer.singleShot.assert_not_called()
        self.network.assert_not_called()

    def test_numeric_stable_releases_only(self):
        self.assertEqual(updates.parse_release(self.payload("v1.10.0")), "1.10.0")
        self.assertEqual(updates.parse_release(self.payload(updates.VERSION)), "")
        self.assertEqual(updates.parse_release(self.payload("0.9.9")), "")
        for raw in (self.payload("https://example.test/1.2.3"), self.payload("v1.8.0-rc1"),
                    self.payload("1.8.0", prerelease=True), self.payload("1.9.0", draft=True),
                    b"null", b"x" * (updates._MAX+1), b"invalid", self.payload(None)):
            with self.assertRaises(ValueError):
                updates.parse_release(raw)

    def test_upstream_errors_do_not_claim_current_or_open_links(self):
        with patch.object(updates.QDesktopServices, "openUrl") as open_url:
            for code, raw, expected in [(404, b"", "missing"), (403, b"", "limit"), (429, b"", "limit"),
                                        (301, b"", "error"), (200, b"{}", "error"),
                                        (200, self.payload("v1.10.0"), "new"),
                                        (200, self.payload(updates.VERSION), "current")]:
                self.checker.reply = Reply(code, raw)
                self.checker._finish()
                self.assertEqual(self.checker.state, expected)
            open_url.assert_not_called()

    def test_check_has_fixed_https_destination_and_no_user_data(self):
        self.checker.check()
        self.checker.check()
        get = self.network.return_value.get
        get.assert_called_once()
        reply = get.return_value
        self.timer.singleShot.assert_called_once_with(15000, reply, reply.abort)
        req, = get.call_args.args
        self.assertEqual(req.url().toString(), "https://api.github.com/repos/KingRaindrop/EasyFormat/releases/latest")
        self.assertEqual({bytes(h).lower() for h in req.rawHeaderList()}, {b"user-agent", b"accept"})
        self.assertEqual(req.attribute(QNetworkRequest.Attribute.RedirectPolicyAttribute),
                         QNetworkRequest.RedirectPolicy.ManualRedirectPolicy)
        self.assertGreater(req.transferTimeout(), 0)
        self.assertEqual(self.checker.state, "checking")

    def test_local_changelog_both_languages(self):
        for code, expected, absent in (("en", "Long encodes", "长视频"), ("zh_CN", "长视频", "Long encodes")):
            with patch.object(updates, "language", return_value=code):
                self.assertIn(updates.VERSION, updates.notes())
                self.assertIn(expected, updates.notes())
                self.assertNotIn(absent, updates.notes())
