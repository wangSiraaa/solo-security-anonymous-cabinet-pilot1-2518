"""Review-desk behavior tests, spawned as fresh CLI processes against temp files.

The intake cabinet is built with the existing ``anon_station`` CLI; every desk
command below is likewise a separate process, so nothing relies on in-memory
state between commands.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, List, Optional

ROOT = Path(__file__).resolve().parents[1]


class ReviewDeskTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.cabinet = self.root / "cabinet"
        self.desk = self.root / "desk"
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(ROOT)
        self.env.pop("ANON_STATION_NOW", None)

    def tearDown(self) -> None:
        self._temp.cleanup()

    # ------------------------------------------------------------- plumbing
    def intake(self, command: str, *args: Any, expect: int = 0) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, "-m", "anon_station", command, "--state", str(self.cabinet),
             *[str(a) for a in args]],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(proc.returncode, expect, payload)
        return payload

    def desk_cli(self, command: str, *args: Any, expect: int = 0) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, "-m", "review_desk", command, "--desk", str(self.desk),
             *[str(a) for a in args]],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
        )
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            self.fail(f"non-JSON output: {proc.stdout}\n{proc.stderr}")
        self.assertEqual(proc.returncode, expect, payload)
        return payload

    def _path(self, name: str) -> Path:
        return self.root / name

    def deliver_item(
        self, tag: str, channel: str, segments: List[str], *, migrate_to: Optional[str] = None
    ) -> str:
        witness = self._path(f"w-{tag}.json")
        ticket = self._path(f"t-{tag}.json")
        self.intake("roundtrip", "--channel", channel, "--out", witness)
        self.intake("ask", "--witness", witness, "--segments", len(segments), "--ticket-out", ticket)
        if migrate_to:
            # Half item crosses a scheduled line change and continues on the new line.
            self.intake("write", "--ticket-file", ticket, "--witness", witness,
                        "--index", 0, "--data", segments[0])
            witness2 = self._path(f"w-{tag}-2.json")
            self.intake("roundtrip", "--channel", migrate_to, "--out", witness2)
            self.intake("migrate", "--ticket-file", ticket, "--witness", witness2)
            for index, data in enumerate(segments[1:], start=1):
                self.intake("write", "--ticket-file", ticket, "--witness", witness2,
                            "--index", index, "--data", data)
        else:
            for index, data in enumerate(segments):
                self.intake("write", "--ticket-file", ticket, "--witness", witness,
                            "--index", index, "--data", data)
        delivered = self.intake("deliver", "--ticket-file", ticket, "--signoff", f"签收-{tag}")
        return delivered["artifact"]["rid"]

    def build_cabinet(self) -> tuple[List[str], str]:
        self.intake("init", "--slots", "4")
        rid_a = self.deliver_item("A", "line-a", ["A0;", "A1"])
        rid_b = self.deliver_item("B", "line-b", ["B0;", "B1;", "B2"])
        rid_c = self.deliver_item("C", "line-c", ["C0;"], migrate_to="line-c-new")
        built = [rid_a, rid_b, rid_c]
        # Catalog order is the desk's deterministic (delivered_at, rid) order.
        deliveries = sorted(
            (json.loads(p.read_text()) for p in self.cabinet.joinpath("deliveries").glob("*.json")),
            key=lambda art: (art["delivered_at"], art["rid"]),
        )
        ordered = [art["rid"] for art in deliveries]
        self.assertEqual(set(ordered), set(built))
        return ordered, rid_c

    def init_desk(self, page_size: int = 2) -> None:
        self.desk_cli("desk-init", "--cabinet", self.cabinet, "--page-size", page_size)

    def register(self, officer: str, name: str) -> Path:
        token_file = self._path(f"tok-{officer}.json")
        self.desk_cli("register", "--officer", officer, "--name", name, "--token-out", token_file)
        return token_file

    def commission(self, token_file: Path, rids: List[str], ttl: int = 3600) -> str:
        return self.desk_cli(
            "open-commission", "--token-file", token_file,
            "--rids", ",".join(rids), "--ttl", ttl,
        )["commission_id"]

    def search(self, token_file: Path, commission: str, query: Optional[str] = None,
               page_size: Optional[int] = None, expect: int = 0) -> dict[str, Any]:
        args = ["search", "--token-file", token_file, "--commission", commission]
        if query is not None:
            args += ["--query", query]
        if page_size is not None:
            args += ["--page-size", page_size]
        return self.desk_cli(*args, expect=expect)

    def turn_page(self, token_file: Path, cursor: str, expect: int = 0) -> dict[str, Any]:
        return self.desk_cli(
            "next-page", "--token-file", token_file, "--cursor", cursor, expect=expect
        )

    # ------------------------------------------------------------- tests
    def test_officer_reads_a_normal_item_to_the_end(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk(page_size=2)
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids)

        page1 = self.search(token, commission, page_size=2)
        self.assertEqual([h["rid"] for h in page1["hits"]], rids[:2])
        self.assertTrue(page1["has_next_page"])
        self.assertEqual(page1["end_of_results_hint"], "后续仍有可阅页")
        # Every hit keeps its单号, legal line-change chain, hash-backed fragments and captions.
        hit = page1["hits"][0]
        self.assertIn("package_sha256", hit)
        self.assertTrue(all("segment_sha256" in f and "caption" in f for f in hit["fragments"]))
        self.assertTrue(all("data" not in f for f in hit["fragments"]))  # 短说明代替原始影像

        page2 = self.turn_page(token, page1["cursor_id"])
        self.assertEqual([h["rid"] for h in page2["hits"]], [rids[2]])
        self.assertFalse(page2["has_next_page"])
        self.assertEqual(page2["end_of_results_hint"], "已到本次委托可阅范围的页尾")
        self.assertIsNone(page2["next_offset"])

        page3 = self.turn_page(token, page1["cursor_id"])
        self.assertEqual(page3["hits"], [])
        self.assertFalse(page3["has_next_page"])

    def test_migrated_half_item_keeps_a_verified_lineage_chain(self) -> None:
        rids, migrated_rid = self.build_cabinet()
        self.init_desk()
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids)
        page = self.search(token, commission, page_size=5)
        migrated = next(h for h in page["hits"] if h["rid"] == migrated_rid)
        events = [(item["event"], item.get("from_channel"), item.get("to_channel"))
                  for item in migrated["lineage"]]
        self.assertIn(("migrated", "line-c", "line-c-new"), events)

    def test_scope_narrows_between_two_page_turns(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk(page_size=1)
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids)

        page1 = self.search(token, commission, page_size=1)
        self.assertEqual([h["rid"] for h in page1["hits"]], [rids[0]])
        cursor = page1["cursor_id"]

        # 缩权落在两次翻页之间：收走第一件，保留后两件。
        self.desk_cli("narrow", "--token-file", token, "--commission", commission,
                      "--keep-rids", ",".join(rids[1:]))
        page2 = self.turn_page(token, cursor)
        self.assertEqual([h["rid"] for h in page2["hits"]], [rids[1]])
        self.assertEqual(page2["revoked_loans"], [rids[0]])
        self.assertIn(rids[0], page2["revoked_notice"])
        self.assertTrue(page2["has_next_page"])

        page3 = self.turn_page(token, cursor)
        self.assertEqual([h["rid"] for h in page3["hits"]], [rids[2]])
        self.assertFalse(page3["has_next_page"])
        # The revoked loan cannot be found again through a brand-new search.
        again = self.search(token, commission, query=rids[0])
        self.assertEqual(again["total_hits"], 0)

    def test_narrowing_can_only_remove_never_widen(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk()
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids[1:])
        rejected = self.desk_cli(
            "narrow", "--token-file", token, "--commission", commission,
            "--keep-rids", ",".join(rids), expect=2,
        )
        self.assertEqual(rejected["code"], "DESK_VALIDATION_ERROR")

    def test_replacing_officer_keeps_scope_but_retires_old_cursor(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk(page_size=1)
        token_a = self.register("OF-A", "甲")
        token_b = self.register("OF-B", "乙")
        commission = self.commission(token_a, rids)

        page1 = self.search(token_a, commission, page_size=1)
        cursor = page1["cursor_id"]
        self.desk_cli("replace-officer", "--token-file", token_a,
                      "--commission", commission, "--new-officer", "OF-B")

        # Existing cursor: old duty is refused; new duty continues the same promise.
        old = self.turn_page(token_a, cursor, expect=4)
        self.assertEqual(old["code"], "DESK_UNAUTHORIZED")
        continued = self.turn_page(token_b, cursor)
        self.assertEqual([h["rid"] for h in continued["hits"]], [rids[1]])
        # A brand-new search under the new duty sees the unchanged full scope.
        fresh = self.search(token_b, commission)
        self.assertEqual(fresh["scope_rids"], rids)
        self.assertEqual(fresh["total_hits"], 3)

    def test_existing_cursor_and_new_search_both_follow_narrowing(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk(page_size=1)
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids)
        page1 = self.search(token, commission, page_size=1)
        cursor = page1["cursor_id"]

        self.desk_cli("narrow", "--token-file", token, "--commission", commission,
                      "--keep-rids", ",".join(rids[1:]))
        via_cursor = self.turn_page(token, cursor)
        via_new_search = self.search(token, commission, page_size=5)
        self.assertEqual([h["rid"] for h in via_cursor["hits"]], [rids[1]])
        self.assertEqual(
            [h["rid"] for h in via_new_search["hits"]],
            [rids[1], rids[2]],
        )

    def test_unlicensed_word_change_keeps_hits_order_and_footer_hint_stable(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk(page_size=5)
        clerk = self.register("CLERK", "柜台")
        officer = self.register("OF-A", "外勤甲")
        # The officer only holds the last two items; the first is unlicensed.
        commission = self.commission(officer, rids[1:])

        def snapshot(word: str) -> Any:
            page = self.search(officer, commission, query=word, page_size=5)
            return (
                [h["rid"] for h in page["hits"]],
                page["total_hits"],
                page["end_of_results_hint"],
            )

        before = snapshot("影像")
        # Rename the *unlicensed* item to a brand-new word.
        self.desk_cli("register-alias", "--token-file", clerk,
                      "--rid", rids[0], "--alias", "夜莺代号")
        self.assertEqual(snapshot("夜莺代号"), ([], 0, "已到本次委托可阅范围的页尾"))
        self.assertEqual(snapshot("影像"), before)
        self.assertEqual(snapshot("任意其他词"), ([], 0, "已到本次委托可阅范围的页尾"))

    def test_only_one_reindex_is_allowed_tonight(self) -> None:
        _rids, _migrated = self.build_cabinet()
        self.init_desk()
        token = self.register("OF-A", "甲")
        first = self.desk_cli("reindex", "--token-file", token)
        self.assertEqual(first["generation"], 1)
        second = self.desk_cli("reindex", "--token-file", token, expect=5)
        self.assertEqual(second["code"], "REINDEX_BUDGET_EXHAUSTED")

    def test_index_pins_deterministic_order_across_query_wordings(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk(page_size=5)
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids)
        self.desk_cli("reindex", "--token-file", token)
        orders = []
        for word in ("RSV", "影像", "签收", None):
            orders.append([h["rid"] for h in self.search(token, commission, word, 5)["hits"]])
        self.assertTrue(all(order == orders[0] for order in orders))
        self.assertEqual(orders[0], rids)

    def test_older_readable_request_still_served_after_reindex_budget_spent(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk(page_size=1)
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids)
        page1 = self.search(token, commission, page_size=1)
        cursor = page1["cursor_id"]
        self.desk_cli("reindex", "--token-file", token)
        # The index rebuild happened under an open cursor: a page turn must fail
        # loudly rather than mix two orderings.
        drifted = self.turn_page(token, cursor, expect=5)
        self.assertEqual(drifted["code"], "CURSOR_INDEX_DRIFT")
        # But another genuinely readable request is still served by a fresh search.
        fresh = self.search(token, commission, page_size=1)
        self.assertEqual(fresh["index_generation"], 1)
        self.assertEqual([h["rid"] for h in fresh["hits"]], [rids[0]])
        second_page = self.turn_page(token, fresh["cursor_id"])
        self.assertEqual([h["rid"] for h in second_page["hits"]], [rids[1]])

    def test_foreign_officer_and_forged_token_are_rejected(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk()
        token_a = self.register("OF-A", "甲")
        token_b = self.register("OF-B", "乙")
        commission = self.commission(token_a, rids)
        denied = self.search(token_b, commission, expect=4)
        self.assertEqual(denied["code"], "DESK_UNAUTHORIZED")
        forged = self._path("forged.json")
        forged.write_text(json.dumps({"officer_token": "not-a-real-token"}))
        bogus = self.desk_cli(
            "search", "--token-file", forged, "--commission", commission, expect=4
        )
        self.assertEqual(bogus["code"], "DESK_UNAUTHORIZED")

    def test_expired_commission_revokes_its_loans(self) -> None:
        rids, _migrated = self.build_cabinet()
        self.init_desk()
        token = self.register("OF-A", "甲")
        commission = self.commission(token, rids, ttl=10)
        self.env["ANON_STATION_NOW"] = "9999999999"
        expired = self.search(token, commission, expect=5)
        self.assertEqual(expired["code"], "COMMISSION_EXPIRED")

    def test_half_written_and_undelivered_items_are_not_readable(self) -> None:
        self.intake("init", "--slots", "2")
        witness = self._path("w.json")
        ticket = self._path("t.json")
        self.intake("roundtrip", "--channel", "line-x", "--out", witness)
        self.intake("ask", "--witness", witness, "--segments", "2", "--ticket-out", ticket)
        self.intake("write", "--ticket-file", ticket, "--witness", witness,
                    "--index", "0", "--data", "only-half;")
        self.init_desk()
        token = self.register("OF-A", "甲")
        # No delivered rids exist, so a commission cannot name a readable item.
        rejected = self.desk_cli(
            "open-commission", "--token-file", token, "--rids", "RSV-DOESNOTEXIST",
            "--ttl", "60", expect=2,
        )
        self.assertEqual(rejected["code"], "DESK_VALIDATION_ERROR")

    def test_review_demo_script_passes(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "review_demo.py")],
            cwd=ROOT, env=self.env, text=True, capture_output=True, timeout=120,
        )
        if proc.returncode != 0:
            self.fail(f"review demo failed\nstdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("REVIEW DEMO PASSED", proc.stdout)


if __name__ == "__main__":
    unittest.main()
