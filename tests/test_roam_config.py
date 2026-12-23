"""the roaming settings live in the backend config, like the break interval.

The overlay reads them from the same payload as every other setting (GET /reminders),
so they must round-trip through ``patch_config`` and the file, and a bad value must
never reach the overlay.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
APP_ROOT = TESTS.parent
for entry in (str(APP_ROOT), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from backend.store import (  # noqa: E402
    DEFAULT_ROAM_SECS,
    ROAM_MAX_SECS,
    ROAM_MIN_SECS,
    CompanionStore,
    clamp_roam_secs,
)


def make(tmp: str) -> CompanionStore:
    store = CompanionStore(Path(tmp))
    store.load()
    return store


class TestRoamConfig(unittest.TestCase):
    def test_off_and_120_seconds_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            snap = make(tmp).snapshot()
            self.assertIs(snap["roamEnabled"], False)
            self.assertEqual(snap["roamEverySec"], DEFAULT_ROAM_SECS)

    def test_patch_sets_and_persists_both_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = make(tmp)
            store.patch_config({"roamEnabled": True, "roamEverySec": 45})
            again = make(tmp).snapshot()
            self.assertIs(again["roamEnabled"], True)
            self.assertEqual(again["roamEverySec"], 45)

    def test_seconds_are_clamped_to_the_range(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = make(tmp)
            store.patch_config({"roamEverySec": 3})
            self.assertEqual(store.snapshot()["roamEverySec"], ROAM_MIN_SECS)
            store.patch_config({"roamEverySec": 99999})
            self.assertEqual(store.snapshot()["roamEverySec"], ROAM_MAX_SECS)

    def test_an_unusable_value_leaves_the_current_setting_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = make(tmp)
            store.patch_config({"roamEnabled": True, "roamEverySec": 77})
            for bad in ("abc", None, True, float("nan"), [], {}):
                store.patch_config({"roamEverySec": bad})
            store.patch_config({"roamEnabled": "yes"})
            snap = store.snapshot()
            self.assertEqual(snap["roamEverySec"], 77)
            self.assertIs(snap["roamEnabled"], True)

    def test_clamp_helper(self) -> None:
        self.assertEqual(clamp_roam_secs(45.6), 46)
        self.assertIsNone(clamp_roam_secs("45"))
        self.assertIsNone(clamp_roam_secs(True))

    def test_a_patch_without_roam_keys_does_not_touch_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = make(tmp)
            store.patch_config({"roamEnabled": True, "roamEverySec": 60})
            store.patch_config({"breakReminderMins": 30})
            snap = store.snapshot()
            self.assertEqual((snap["roamEnabled"], snap["roamEverySec"]), (True, 60))


if __name__ == "__main__":
    unittest.main()
