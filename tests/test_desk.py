"""Behavior tests for the production desk, driven through fresh CLI processes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


class ProductionDeskTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.cabinet = self.root / "cabinet"
        self.desk_dir = self.root / "desk"
        self.files = self.root / "files"
        self.files.mkdir()
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(ROOT)
        self.env.pop("ANON_STATION_NOW", None)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _run(self, module: str, command: str, state_flag: str, state: Path,
             *args: Any, expect: int = 0) -> dict:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", module, command, state_flag, str(state),
             *[str(a) for a in args]],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, expect, payload)
        return payload

    def cab(self, command: str, *args: Any, expect: int = 0) -> dict:
        return self._run("anon_station", command, "--state", self.cabinet,
                         *args, expect=expect)

    def desk(self, command: str, *args: Any, expect: int = 0) -> dict:
        return self._run("production_desk", command, "--desk", self.desk_dir,
                         *args, expect=expect)

    def deliver(self, name: str, channel: str, parts: list[str], title: str) -> str:
        witness = self.files / f"{name}.w.json"
        ticket = self.files / f"{name}.t.json"
        self.cab("roundtrip", "--channel", channel, "--out", witness)
        self.cab("ask", "--witness", witness, "--segments", len(parts),
                 "--ticket-out", ticket)
        for index, part in enumerate(parts):
            self.cab("write", "--ticket-file", ticket, "--witness", witness,
                     "--index", index, "--data", part)
        result = self.cab("deliver", "--ticket-file", ticket, "--signoff", name)
        imported = self.desk("import-delivery", "--cabinet-state", self.cabinet,
                             "--rid", result["rid"], "--title", title)
        return imported["work_id"]

    def test_locate_keeps_identical_text_from_two_orders_apart(self) -> None:
        self.cab("init", "--slots", "2")
        self.desk("desk-init")
        work_a = self.deliver("a", "ch-a", ["shared", "tail-a"], "题")
        work_b = self.deliver("b", "ch-b", ["shared", "tail-b"], "题")
        located = self.desk("locate", "--data", "shared")
        self.assertTrue(located["located"])
        self.assertEqual(len(located["matches"]), 2)
        self.assertEqual({m["work_id"] for m in located["matches"]}, {work_a, work_b})
        # Entrusted ranges are cumulative byte offsets inside the assembled work.
        ranges = {(m["work_id"], m["entrusted_range"]["start"], m["entrusted_range"]["end"])
                  for m in located["matches"]}
        self.assertIn((work_a, 0, len("shared".encode())), ranges)

    def test_same_name_different_origin_is_blocked_but_pure_origin_builds(self) -> None:
        self.cab("init", "--slots", "2")
        self.desk("desk-init")
        work_a = self.deliver("a", "ch-a", ["shared", "a"], "题")
        work_b = self.deliver("b", "ch-b", ["shared", "b"], "题")
        self.desk("create-program", "--program-id", "P", "--allowed-source", work_a,
                  "--output-mode", "segmented", "--proof-station", "s1")
        blocked = self.desk("build", "--program-id", "P",
                            "--clip", f"{work_a}.C00", "--clip", f"{work_b}.C00",
                            expect=9)
        self.assertEqual(blocked["code"], "PROVENANCE_BLOCKED")
        # A single-origin product with the same opening name builds normally.
        product = self.desk("build", "--program-id", "P",
                            "--clip", f"{work_a}.C00", "--clip", f"{work_a}.C01")
        self.assertEqual(product["clip_ids"], [f"{work_a}.C00", f"{work_a}.C01"])

    def test_playback_requires_proof_mode_and_grant(self) -> None:
        self.cab("init", "--slots", "1")
        self.desk("desk-init")
        work = self.deliver("w", "ch", ["x", "y"], "课")
        self.desk("create-program", "--program-id", "W", "--allowed-source", work,
                  "--output-mode", "whole", "--proof-station", "s1")
        product = self.desk("build", "--program-id", "W",
                            "--clip", f"{work}.C00", "--clip", f"{work}.C01")
        pid = product["product_id"]
        self.desk("register-terminal", "--terminal-id", "OLD", "--generation", "legacy")

        # No grant yet.
        denied = self.desk("play", "--terminal-id", "OLD", "--product-id", pid, expect=10)
        self.assertEqual(denied["reason"], "not_proofed")
        self.desk("proof", "--product-id", pid, "--station", "s1")
        denied = self.desk("play", "--terminal-id", "OLD", "--product-id", pid, expect=10)
        self.assertEqual(denied["reason"], "grant_revoked_or_missing")
        self.desk("grant", "--terminal-id", "OLD", "--product-id", pid)
        played = self.desk("play", "--terminal-id", "OLD", "--product-id", pid)
        self.assertTrue(played["played"])
        self.assertEqual([f["text"] for f in played["simulated_screen"]["frames"]], ["x", "y"])

        self.desk("revoke-playback", "--terminal-id", "OLD", "--product-id", pid)
        again = self.desk("play", "--terminal-id", "OLD", "--product-id", pid, expect=10)
        self.assertEqual(again["reason"], "grant_revoked_or_missing")

    def test_origin_revocation_is_enforced_by_the_playback_entry(self) -> None:
        self.cab("init", "--slots", "1")
        self.desk("desk-init")
        work = self.deliver("w", "ch", ["x"], "课")
        self.desk("create-program", "--program-id", "P", "--allowed-source", work,
                  "--output-mode", "segmented", "--proof-station", "s1")
        product = self.desk("build", "--program-id", "P", "--clip", f"{work}.C00")
        pid = product["product_id"]
        self.desk("proof", "--product-id", pid, "--station", "s1")
        self.desk("register-terminal", "--terminal-id", "T", "--generation", "modern")
        self.desk("grant", "--terminal-id", "T", "--product-id", pid)
        self.assertTrue(self.desk("play", "--terminal-id", "T", "--product-id", pid)["played"])

        self.desk("change-source", "--program-id", "P",
                  "--work-id", work, "--decision", "revoke")
        denied = self.desk("play", "--terminal-id", "T", "--product-id", pid, expect=10)
        self.assertEqual(denied["reason"], "origin_revoked")

        self.desk("change-source", "--program-id", "P",
                  "--work-id", work, "--decision", "approve")
        self.assertTrue(self.desk("play", "--terminal-id", "T", "--product-id", pid)["played"])

    def test_patch_channel_accepts_only_one_clip_and_moves_the_version(self) -> None:
        self.cab("init", "--slots", "2")
        self.desk("desk-init")
        lesson = self.deliver("lesson", "ch", ["l0", "l1"], "课")
        extra = self.deliver("extra", "ch2", ["e0", "e1"], "附")
        self.desk("create-program", "--program-id", "P",
                  "--allowed-source", lesson, "--allowed-source", extra,
                  "--output-mode", "segmented", "--proof-station", "s1")
        self.desk("accept-patch", "--program-id", "P", "--clip-id", f"{extra}.C00")
        closed = self.desk("accept-patch", "--program-id", "P",
                           "--clip-id", f"{extra}.C01", expect=11)
        self.assertEqual(closed["code"], "PATCH_ALREADY_ACCEPTED")

        base = self.desk("build", "--program-id", "P",
                         "--clip", f"{lesson}.C00", "--clip", f"{lesson}.C01")
        patched = self.desk("build", "--program-id", "P",
                            "--clip", f"{lesson}.C00", "--clip", f"{lesson}.C01",
                            "--include-patch")
        self.assertNotEqual(base["version_sha256"], patched["version_sha256"])
        self.assertEqual(patched["clip_ids"],
                         [f"{lesson}.C00", f"{lesson}.C01", f"{extra}.C00"])

    def test_legacy_terminal_cannot_read_segmented_product(self) -> None:
        self.cab("init", "--slots", "1")
        self.desk("desk-init")
        work = self.deliver("w", "ch", ["x"], "课")
        self.desk("create-program", "--program-id", "P", "--allowed-source", work,
                  "--output-mode", "segmented", "--proof-station", "s1")
        product = self.desk("build", "--program-id", "P", "--clip", f"{work}.C00")
        pid = product["product_id"]
        self.desk("proof", "--product-id", pid, "--station", "s1")
        self.desk("register-terminal", "--terminal-id", "OLD", "--generation", "legacy")
        self.desk("grant", "--terminal-id", "OLD", "--product-id", pid)
        denied = self.desk("play", "--terminal-id", "OLD", "--product-id", pid, expect=10)
        self.assertEqual(denied["reason"], "mode_unsupported")

    def test_import_is_idempotent_and_rejects_unknown_delivery(self) -> None:
        self.cab("init", "--slots", "1")
        self.desk("desk-init")
        missing = self.desk("import-delivery", "--cabinet-state", self.cabinet,
                            "--rid", "RSV-NOPE", "--title", "x", expect=6)
        self.assertEqual(missing["code"], "DESK_NOT_FOUND")
        work = self.deliver("w", "ch", ["x"], "课")
        again = self.desk("import-delivery", "--cabinet-state", self.cabinet,
                          "--rid", work.replace("WORK-", ""), "--title", "课")
        self.assertTrue(again["idempotent"])


if __name__ == "__main__":
    unittest.main()
