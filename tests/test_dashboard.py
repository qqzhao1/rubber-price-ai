from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from backend.dashboard import safe_artifact


class DashboardMountTest(unittest.TestCase):
    def test_selected_mount_does_not_expose_workspace_or_database(self):
        with TemporaryDirectory() as temp:
            parent = Path(temp)
            root = parent / "results"
            root.mkdir()
            allowed = root / "forecast.csv"
            private = parent / "company.csv"
            disallowed = root / "secrets.sqlite3"
            for item in (allowed, private, disallowed):
                item.touch()
            self.assertEqual(safe_artifact(root, "forecast.csv"), allowed.resolve())
            self.assertIsNone(safe_artifact(root, "../company.csv"))
            self.assertIsNone(safe_artifact(root, "secrets.sqlite3"))
            self.assertIsNone(safe_artifact(None, "forecast.csv"))
