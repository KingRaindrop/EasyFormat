"""No external traffic, accounts, or real user settings in these tests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import QSettings, QTimer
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
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.settings = QSettings(str(Path(folder) / "isolated.ini"), QSettings.Format.IniFormat)
        # The tests don't own an application event loop.
        self.enterContext(patch.object(QTimer, "start"))
        self.enterContext(patch.object(QTimer, "singleShot"))
        self.checker = updates.ReleaseCheck(self.settings)

    def payload(self, version, **kw):
        data = dict(tag_name=version, draft=False, prerelease=False, html_url="file:///ignore")
        return json.dumps({**data, **kw}).encode()

    def test_opt_in_and_throttle(self):
        self.assertFalse(updates.due(self.settings, 100000))
        with patch.object(self.checker, "check") as check:
            self.checker.automatic()
            check.assert_not_called()
            self.checker.enable(True)
            check.assert_called_once_with(background=True)
        self.settings.setValue(updates._LAST, 100000)
        self.assertFalse(updates.due(self.settings, 186399))
        self.assertTrue(updates.due(self.settings, 186400))
        self.settings.setValue(updates._LAST, "invalid")
        self.assertTrue(updates.due(self.settings, 100000))
        self.checker.enable(False)
        self.assertFalse(updates.due(self.settings, 100000))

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
        self.checker._background = False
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
        from unittest.mock import Mock
        self.checker.network = Mock()
        self.checker.check()
        self.checker.check()
        get = self.checker.network.get
        get.assert_called_once()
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
