"""The console's STATE table must name exactly the controller's task states (docs/SPEC-dashboard-fixes.md D2, AC 6).
Run in its own process:
uv run -q --with fastapi --with uvicorn --with httpx --with 'mcp<2' python -m unittest tests/test_ui_states.py
"""
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "master" / "controller"))

import task_state  # noqa: E402

FORMAT_TS = ROOT / "master" / "controller" / "ui" / "src" / "lib" / "format.ts"
STATE_BLOCK = re.compile(r"export const STATE\b[^=]*=\s*\{(.*?)^\};", re.S | re.M)
STATE_KEY = re.compile(r"^\s{2}([a-z_]+):\s*\{", re.M)


def ui_states() -> set[str]:
    block = STATE_BLOCK.search(FORMAT_TS.read_text())
    if block is None:
        raise AssertionError("STATE table not found in format.ts")
    return set(STATE_KEY.findall(block.group(1)))


class UiStatesTests(unittest.TestCase):
    def test_state_keys_equal_controller_states(self):
        self.assertEqual(ui_states(), set(task_state.ACTIVE | task_state.SETTLED))

    def test_capped_is_a_known_state(self):
        self.assertIn("capped", ui_states())


if __name__ == "__main__":
    unittest.main()
