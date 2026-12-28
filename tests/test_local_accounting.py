"""Local routes are booked at zero, and the cache tool reads the same data folder as the server."""
import importlib.util
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aesop_studio import ledger
from aesop_studio.store import Store

ROOT = Path(__file__).resolve().parent.parent


def _load_cache_tool():
    spec = importlib.util.spec_from_file_location("cache_vs_source", ROOT / "tools" / "cache_vs_source.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class LocalAccounting(unittest.TestCase):
    def test_local_ledger_is_zero_only_and_provider_bound(self):
        with tempfile.TemporaryDirectory() as td:
            store = Store(Path(td))
            try:
                lid = ledger.reserve(store, "local", "local-brain", "local", None, task_ref="task")
                ledger.settle(store, lid, 0)
                row = store.one("SELECT * FROM ledger WHERE id=?", (lid,))
                self.assertEqual((row["reservation_usd"], row["settled_usd"], row["status"]), (0, 0, "settled"))
                with self.assertRaises(ledger.BudgetError):
                    ledger.reserve(store, "openai", "local-brain", "local", None)
                with self.assertRaises(ledger.BudgetError):
                    ledger.reserve(store, "local", "local-brain", "local", 0.01)
            finally:
                store.close()

    def test_cache_tool_uses_server_data_default_and_verify_projection(self):
        tool = _load_cache_tool()
        with mock.patch.dict(os.environ, {"AESOP_DATA": "C:/chosen", "LOCALAPPDATA": "C:/local"}, clear=True):
            self.assertEqual(tool.default_data_dir(), "C:/chosen")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": "C:/local"}, clear=True):
            self.assertEqual(Path(tool.default_data_dir()), Path("C:/local/AesopStudio"))
        now = time.time()
        expected = tool.expected_verify_fields({"at": now, "ok": True, "detail": "reply matched"}, now)
        self.assertEqual(expected["state"], "READY_INCLUDED")
        self.assertEqual(expected["last_verified_at"], now)
        self.assertIn("reply matched", expected["evidence"])


if __name__ == "__main__":
    unittest.main()
