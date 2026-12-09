import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from planner_service import load_environment
from planning_engine import engine_address


class EngineConfigTest(unittest.TestCase):
    def test_engine_listens_on_loopback_only(self):
        self.assertEqual(engine_address("http://127.0.0.1:8092"), ("127.0.0.1", 8092))
        self.assertEqual(engine_address("http://localhost:8092/"), ("127.0.0.1", 8092))
        for url in ("http://0.0.0.0:8092", "http://192.168.1.5:8092", "https://127.0.0.1:8092",
                    "http://127.0.0.1", "http://127.0.0.1:8092/api"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                engine_address(url)

    def test_env_file_fills_gaps_without_overriding_the_shell(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text("KENARI_TEST_FROM_FILE=file\nKENARI_TEST_SHELL_WINS=file\n", encoding="utf-8")
            with patch.dict(os.environ, {"KENARI_TEST_SHELL_WINS": "shell"}, clear=False):
                self.assertTrue(load_environment(path))
                self.assertEqual(os.environ["KENARI_TEST_FROM_FILE"], "file")
                self.assertEqual(os.environ["KENARI_TEST_SHELL_WINS"], "shell")
            os.environ.pop("KENARI_TEST_FROM_FILE", None)

    def test_missing_env_file_is_not_an_error(self):
        self.assertFalse(load_environment(Path(tempfile.gettempdir()) / "kenari-no-such-dir" / ".env"))


if __name__ == "__main__":
    unittest.main()
