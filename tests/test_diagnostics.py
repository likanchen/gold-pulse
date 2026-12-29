from __future__ import annotations

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse.diagnostics import (  # noqa: E402
    export_diagnostics_bundle,
    sanitize_diagnostic_text,
)


class DiagnosticsTests(unittest.TestCase):
    def test_sanitize_replaces_paths_and_proxy_credentials(self):
        home = Path(r"C:\Users\alice\AppData\Roaming\GoldPulse")
        text = (
            f"home={home}\\updates\\apply_update.log\n"
            r"profile=C:\Users\alice\Documents\secret.txt" "\n"
            "proxy=http://alice:supersecret@127.0.0.1:7890\n"
            "proxy2=socks5://bob:token@proxy.local:1080\n"
            "proxy3=http://onlyuser@proxy.local:1080\n"
        )
        with patch.dict(os.environ, {"USERPROFILE": r"C:\Users\alice"}):
            result = sanitize_diagnostic_text(text, home=home)
        self.assertNotIn("alice", result)
        self.assertNotIn("supersecret", result)
        self.assertNotIn("token", result)
        self.assertNotIn("onlyuser", result)
        self.assertIn("<GOLDPULSE_HOME>", result)
        self.assertIn("http://***@127.0.0.1:7890", result)
        self.assertIn("socks5://***@proxy.local:1080", result)

    def test_export_bundle_contains_sanitized_diagnostics_and_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            home.mkdir()
            log = home / "goldpulse.log"
            log.write_text(
                f"info path={home} proxy=http://u:p@host:1\n", encoding="utf-8"
            )
            target = root / "diagnostics.zip"
            export_diagnostics_bundle(
                target,
                f"home={home}",
                log,
                home,
            )
            with zipfile.ZipFile(target) as archive:
                self.assertEqual(
                    set(archive.namelist()),
                    {"diagnostics.txt", "goldpulse.log", "README.txt"},
                )
                diag = archive.read("diagnostics.txt").decode("utf-8")
                log_text = archive.read("goldpulse.log").decode("utf-8")
            self.assertNotIn(str(home), diag)
            self.assertNotIn(str(home), log_text)
            self.assertNotIn("u:p", log_text)
            self.assertIn("<GOLDPULSE_HOME>", log_text)


if __name__ == "__main__":
    unittest.main()
