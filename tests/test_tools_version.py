from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from goldpulse import __version__  # noqa: E402
from tools import sync_version  # noqa: E402


class VersionSyncTests(unittest.TestCase):
    def test_version_is_single_source_and_metadata_synced(self):
        self.assertEqual(sync_version.current_version(), __version__)
        info = (ROOT / "version_info.txt").read_text(encoding="utf-8")
        parts = __version__.split(".")
        self.assertIn(
            f"filevers=({parts[0]}, {parts[1]}, {parts[2]}, 0)", info
        )
        self.assertIn(f'StringStruct("FileVersion", "{__version__}")', info)
        self.assertIn(f'StringStruct("ProductVersion", "{__version__}")', info)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"dist-portable-v{__version__}", readme)
        self.assertIn(f"GoldPulse-portable-v{__version__}.zip", readme)
        self.assertNotRegex(
            readme, r"dist-portable-v(?!%s)\d+\.\d+\.\d+" % re.escape(__version__)
        )
