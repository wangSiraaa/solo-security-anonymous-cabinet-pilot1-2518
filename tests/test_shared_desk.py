"""Tests for the shared receiving cabinet + independent booking desk.

Most checks drive the service layer with an explicit deterministic clock; one
test runs the whole ``shared_scenario.py`` subprocess narrative (which itself
exercises the CLI and the unchanged original cabinet branch).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shared_desk import operations as op  # noqa: E402
from shared_desk import privacy, views  # noqa: E402
from shared_desk.errors import (  # noqa: E402
    ClubNotEligibleError,
    ConflictError,
    FullError,
    WindowClosedError,
    CutoffPassedError,
)
from shared_desk.store import VenueStore  # noqa: E402

T0 = 1797062400  # 2026-12-12 08:00:00 UTC, same timeline as shared_scenario.py
JIA, JIA_NAME = "qingyan", "青檐影像社"
YI, YI_NAME = "baita", "白塔胶片社"


def standard_config(*, partial_ttl: int = 3600, witness_ttl: int = 3600,
                    cutoff: int = T0 + 7200, late_close: int | None = T0 + 7200,
                    zones: list[dict] | None = None) -> Dict[str, Any]:
    windows: Dict[str, Any] = {
        "booking": {"id": "BOOKING", "open": T0, "close": T0 + 1800},
        "intake": [
            {"id": "WIN-1", "zone": "west", "open": T0 + 1800, "close": T0 + 3600},
            {"id": "WIN-2", "zone": "west", "open": T0 + 3600, "close": T0 + 5400},
        ],
    }
    if late_close is not None:
        windows["late"] = {"id": "LATE", "zone": "late", "open": T0 + 3600, "close": late_close}
    return {
        "version": 1,
        "session_id": "S-2026-12-12",
        "cutoff_epoch": cutoff,
        "windows": windows,
        "ttl": {"commit": 3600, "reservation": 3600, "partial": partial_ttl, "witness": witness_ttl},
        "guarantee": {"per_club_per_session": 1, "max_signed_bookings": 2},
        "zones": zones or [
            {"zone_id": "west", "name": "西厅既有收件区", "kind": "existing",
             "cell_ids": ["W1", "W2"], "enabled_at_init": True},
            {"zone_id": "late", "name": "晚件加开格区", "kind": "late",
             "cell_ids": ["L1"], "enabled_at_init": False},
        ],
    }


class SharedDeskTest(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root_dir = Path(self._temp.name)
        self.venue = self.root_dir / "venue"
        self.cred = self.root_dir / "cred"
        self.cred.mkdir(parents=True)
        self.config = standard_config()
        op.initialize_venue(self.venue, self.config)
        self.jia_cred = self.cred / "jia.json"
        self.yi_cred = self.cred / "yi.json"
        op.register_club(self.venue, club_id=JIA, name=JIA_NAME, eligible=True,
                         basis="合成合格社团", credential_out=self.jia_cred, ts=T0 - 3600)
        op.register_club(self.venue, club_id=YI, name=YI_NAME, eligible=True,
                         basis="合成合格社团", credential_out=self.yi_cred, ts=T0 - 3600)
        self.duty_path = self.cred / "duty.json"
        op.grant_duty(self.venue, operator="内场值班员·林", out=self.duty_path, ts=T0 - 3600)
        op.publish_notice(self.venue, notice_id="PN-1", title="开柜公告",
                          text="两格既有，公告后晚件加开一格", ts=T0)

    def tearDown(self) -> None:
        self._temp.cleanup()

    # -- helpers -----------------------------------------------------------

    def witness(self, channel: str = "entry-line", name: str = "w.json", ts: int = T0):
        path = self.cred / name
        op.roundtrip(self.venue, channel=channel, out=path, ts=ts)
        return path

    def sign_jia_w1(self, *, ts: int = T0 + 600, segments: int = 3,
                    booking_name: str = "jia-booking.json") -> Dict[str, Any]:
        out = self.cred / booking_name
        return op.sign_booking(
            self.venue, credential_path=self.jia_cred, session_id="S-2026-12-12",
            zone_id="west", cell_id="W1", segments_total=segments,
            booking_out=out, ts=ts,
        )

    def jia_half(self) -> Dict[str, Any]:
        """A signed W1 booking with 2/3 segments written at the fixed timeline."""
        sign = self.sign_jia_w1()
        w = self.witness("report-entry-qingyan", "jia-w.json", ts=T0 + 1500)
        op.report_write(self.venue, ticket_file=self.cred / "jia-booking.json",
                        witness_path=w, index=0, data="QY-0;", ts=T0 + 1500)
        result = op.report_write(self.venue, ticket_file=self.cred / "jia-booking.json",
                                 witness_path=w, index=1, data="QY-1;", ts=T0 + 1700)
        self.assertEqual(result["state"], "writing")
        self.assertEqual(result["missing_indexes"], [2])
        return sign

    def yi_intake_w2(self, *, ts: int = T0 + 3900) -> Dict[str, Any]:
        w = self.witness("report-entry-baita", "yi-w.json", ts=ts - 100)
        return op.report_ask(
            self.venue, witness_path=w, credential_path=self.yi_cred,
            window_id="WIN-2", zone_id="west", segments_total=2,
            ticket_out=self.cred / "yi-ticket.json", ts=ts,
        )

    # -- announcement / public projection ----------------------------------

    def test_late_cell_opens_only_after_notice_and_board_is_anonymous(self) -> None:
        fresh = self.root_dir / "fresh-venue"
        op.initialize_venue(fresh, standard_config())
        before = op.board(fresh, ts=T0)
        l1 = next(c for c in before["cells"] if c["cell_id"] == "L1")
        self.assertEqual(l1["state"], "closed")
        self.assertEqual(before["totals"]["claimable_now"], 2)

        op.publish_notice(fresh, notice_id="PN-1", title="公告", text="x", ts=T0)
        after = op.board(fresh, ts=T0)
        l1_after = next(c for c in after["cells"] if c["cell_id"] == "L1")
        self.assertEqual(l1_after["state"], "empty")
        self.assertEqual(after["totals"]["claimable_now"], 3)

        forbidden = [JIA, YI, JIA_NAME, YI_NAME, "qingyan-booking"]
        leaks = views.find_leaks(after, forbidden)
        self.assertEqual(leaks, [])

    def test_public_board_repeats_and_query_order_are_stable(self) -> None:
        self.jia_half()
        self.yi_intake_w2()
        b1 = op.board(self.venue, ts=T0 + 4700)
        b2 = op.board(self.venue, ts=T0 + 4700)
        self.assertEqual(views.canonical_json(b1), views.canonical_json(b2))
        fwd = op.board(self.venue, ts=T0 + 4700, cell_id="W1")
        rev = op.board(self.venue, ts=T0 + 4700, cell_id="W1")
        self.assertEqual(views.canonical_json(fwd), views.canonical_json(rev))
        # The half row exposes progress/deadline but no identity fields.
        w1 = next(c for c in b1["cells"] if c["cell_id"] == "W1")
        self.assertEqual(w1["state"], "writing")
        self.assertEqual(w1["progress"], {"segments_received": 2, "segments_total": 3,
                                          "missing_count": 1})
        self.assertNotIn("club_id", w1)
        self.assertNotIn("order_id", w1)

    # -- eligibility / booking / quota ------------------------------------

    def test_ineligible_club_cannot_sign(self) -> None:
        momo_cred = self.cred / "momo.json"
        op.register_club(self.venue, club_id="momo", name="墨痕诗社", eligible=False,
                          basis="资格未过", credential_out=momo_cred, ts=T0 - 3600)
        with self.assertRaises(ClubNotEligibleError):
            op.sign_booking(
                self.venue, credential_path=momo_cred, session_id="S-2026-12-12",
                zone_id="west", cell_id="W2", segments_total=1, ts=T0 + 600,
            )

    def test_booking_sign_retains_share_and_quota_is_enforced(self) -> None:
        a = self.sign_jia_w1()
        self.assertEqual(a["cell_id"], "W1")
        basis = op.cabinet_basis(self.venue, ts=T0 + 610)
        west = next(z for z in basis["zones"] if z["zone_id"] == "west")
        self.assertEqual(west["active_hold_count"], 1)
        self.assertEqual(west["claimable_now"], 1)

        # B also signs a guaranteed share on W2: quota is 2 per session.
        b = op.sign_booking(
            self.venue, credential_path=self.yi_cred, session_id="S-2026-12-12",
            zone_id="west", cell_id="W2", segments_total=1,
            booking_out=self.cred / "yi-booking.json", ts=T0 + 700,
        )
        self.assertEqual(b["cell_id"], "W2")

        op.register_club(self.venue, club_id="charlie", name="第三社团", eligible=True,
                          basis="合成", credential_out=self.cred / "charlie.json", ts=T0 - 3600)
        with self.assertRaises(FullError):
            op.sign_booking(
                self.venue, credential_path=self.cred / "charlie.json",
                session_id="S-2026-12-12", zone_id="west", cell_id=None,
                segments_total=1, ts=T0 + 800,
            )
        # A club cannot hold two guaranteed shares in one session.
        with self.assertRaises(ConflictError):
            op.sign_booking(
                self.venue, credential_path=self.jia_cred, session_id="S-2026-12-12",
                zone_id="late", cell_id="L1", segments_total=1,
                booking_out=self.cred / "jia-second.json", ts=T0 + 900,
            )

    def test_booking_window_is_enforced(self) -> None:
        with self.assertRaises(WindowClosedError):
            self.sign_jia_w1(ts=T0 + 1900)  # booking window closed at T0+1800

    # -- ordinary intake windows / cutoff ----------------------------------

    def test_ordinary_intake_uses_window_and_claims_free_cell(self) -> None:
        self.jia_half()  # W1 held by the half
        ask = self.yi_intake_w2()
        self.assertTrue(ask["seat_held"])
        self.assertEqual(ask["cell_id"], "W2")

    def test_intake_window_and_cutoff_rejections(self) -> None:
        w = self.witness("ch", "w.json", ts=T0 + 100)
        with self.assertRaises(WindowClosedError):
            op.report_ask(self.venue, witness_path=w, credential_path=self.yi_cred,
                          window_id="WIN-2", zone_id="west", segments_total=1, ts=T0 + 100)

        # A window that stays open past the cutoff must still be blocked by cutoff.
        root = self.root_dir / "cutoff-venue"
        cfg = standard_config(cutoff=T0 + 7200, late_close=T0 + 9000)
        op.initialize_venue(root, cfg)
        op.register_club(root, club_id=YI, name=YI_NAME, eligible=True, basis="x",
                         credential_out=self.cred / "yi2.json", ts=T0 - 3600)
        op.publish_notice(root, notice_id="PN-1", title="t", text="t", ts=T0)
        w2 = self.cred / "w2.json"
        op.roundtrip(root, channel="ch", out=w2, ts=T0 + 8000)
        with self.assertRaises(CutoffPassedError):
            op.report_ask(root, witness_path=w2, credential_path=self.cred / "yi2.json",
                          window_id="LATE", zone_id="late", segments_total=1, ts=T0 + 8000)

    # -- self-check vs duty console ---------------------------------------

    def test_selfcheck_is_scoped_to_caller_and_duty_sees_attribution(self) -> None:
        sign = self.jia_half()
        self.yi_intake_w2()
        jia_view = op.selfcheck(self.venue, credential_path=self.jia_cred, ts=T0 + 4700)
        self.assertEqual(jia_view["club"]["club_id"], JIA)
        entry = jia_view["submissions"][0]
        self.assertEqual((entry["cell_id"], entry["order_state"], entry["missing_indexes"]),
                         ("W1", "writing", [2]))
        self.assertTrue(entry["can_submit"])

        yi_view = op.selfcheck(self.venue, credential_path=self.yi_cred, ts=T0 + 4700)
        self.assertEqual(yi_view["submissions"][0]["cell_id"], "W2")
        self.assertEqual(yi_view["submissions"][0]["order_state"], "reserved")

        duty = op.duty_console(self.venue, duty_token_path=self.duty_path, ts=T0 + 4700)
        attr = {r["cell_id"]: r for r in duty["attributions"]}
        self.assertEqual(attr["W1"]["club_id"], JIA)
        self.assertEqual(attr["W1"]["missing_indexes"], [2])
        self.assertEqual(attr["W2"]["club_id"], YI)
        self.assertIn("INNER FIELD DUTY ONLY", duty["classification"])

        # Without a duty token the joined console is unauthorized.
        with self.assertRaises(Exception):
            op.duty_console(self.venue, duty_token_path=self.jia_cred, ts=T0 + 4700)

    # -- release semantics --------------------------------------------------

    def test_share_release_before_body_and_refusal_after_half(self) -> None:
        sign = self.sign_jia_w1()
        released = op.release_booking(
            self.venue, booking_id=sign["booking_id"],
            club_credential_path=self.jia_cred, ts=T0 + 700,
        )
        self.assertEqual(released["state"], "released")
        basis = op.cabinet_basis(self.venue, ts=T0 + 701)
        west = next(z for z in basis["zones"] if z["zone_id"] == "west")
        self.assertEqual(west["claimable_now"], 2)

        # Re-sign the same cell after release.
        sign2 = self.sign_jia_w1(ts=T0 + 800, booking_name="jia-booking2.json")
        self.assertEqual(sign2["cell_id"], "W1")
        w = self.witness("ch", "w3.json", ts=T0 + 900)
        op.report_write(self.venue, ticket_file=self.cred / "jia-booking2.json",
                       witness_path=w, index=0, data="x", ts=T0 + 900)
        with self.assertRaises(ConflictError) as ctx:
            op.release_booking(
                self.venue, booking_id=sign2["booking_id"],
                club_credential_path=self.jia_cred, ts=T0 + 910,
            )
        self.assertEqual(ctx.exception.code, "SHARE_NOT_RELEASABLE")

    # -- reap on the new cabinet then new order -----------------------------

    def test_half_keeps_single_cell_until_reap_then_new_intake_wins(self) -> None:
        root = self.root_dir / "reap-venue"
        cfg = standard_config(
            partial_ttl=60, witness_ttl=3600, late_close=None,
            zones=[{"zone_id": "west", "name": "单格区", "kind": "existing",
                    "cell_ids": ["W1"], "enabled_at_init": True}],
        )
        # Widen windows so the compact clock stays inside them.
        cfg["windows"]["booking"] = {"id": "BOOKING", "open": T0, "close": T0 + 100000}
        cfg["windows"]["intake"] = [{"id": "WIN-1", "zone": "west",
                                     "open": T0, "close": T0 + 100000}]
        op.initialize_venue(root, cfg)
        jc = self.cred / "reap-jia.json"
        yc = self.cred / "reap-yi.json"
        op.register_club(root, club_id=JIA, name=JIA_NAME, eligible=True, basis="x",
                         credential_out=jc, ts=T0)
        op.register_club(root, club_id=YI, name=YI_NAME, eligible=True, basis="x",
                         credential_out=yc, ts=T0)
        op.publish_notice(root, notice_id="PN-1", title="t", text="t", ts=T0)

        sign = op.sign_booking(root, credential_path=jc, session_id="S-2026-12-12",
                              zone_id="west", cell_id="W1", segments_total=2,
                              booking_out=self.cred / "reap-jia-bk.json", ts=T0)
        w = self.cred / "reap-w.json"
        op.roundtrip(root, channel="ch", out=w, ts=T0)
        op.report_write(root, ticket_file=self.cred / "reap-jia-bk.json",
                        witness_path=w, index=0, data="half", ts=T0 + 10)

        # Second club's intake is blocked while the half holds the only cell.
        with self.assertRaises(FullError):
            op.report_ask(root, witness_path=w, credential_path=yc,
                          window_id="WIN-1", zone_id="west", segments_total=1, ts=T0 + 40)

        self.assertEqual(op.cabinet_reap(root, ts=T0 + 69)["count"], 0)
        reaped = op.cabinet_reap(root, ts=T0 + 70)
        self.assertEqual(reaped["count"], 1)
        self.assertEqual(reaped["reaped"][0]["cell_id"], "W1")

        new_order = op.report_ask(root, witness_path=w, credential_path=yc,
                                 window_id="WIN-1", zone_id="west", segments_total=1,
                                 ticket_out=self.cred / "reap-yi-t.json", ts=T0 + 71)
        self.assertTrue(new_order["seat_held"])
        self.assertEqual(new_order["cell_id"], "W1")
        self.assertNotEqual(new_order["order_id"], sign["order_id"])

    # -- the privacy mutation: affiliation swap ----------------------------

    def test_affiliation_swap_changes_only_desk_and_public_trace_is_identical(self) -> None:
        sign = self.jia_half()
        ask = self.yi_intake_w2()
        # Complete B's delivery so the world matches the scenario steady state.
        w = self.cred / "yi-w.json"
        op.report_write(self.venue, ticket_file=self.cred / "yi-ticket.json",
                        witness_path=w, index=0, data="BT-0;", ts=T0 + 4000)
        op.report_write(self.venue, ticket_file=self.cred / "yi-ticket.json",
                        witness_path=w, index=1, data="BT-1", ts=T0 + 4200)
        op.report_deliver(self.venue, ticket_file=self.cred / "yi-ticket.json",
                          signoff="值班", ts=T0 + 4300)

        swap_root = privacy.copy_venue(self.venue, self.root_dir / "swap-venue")
        duty_token = op.load_duty_token(self.duty_path)
        report = privacy.swap_equivalence(
            swap_root, booking_id=sign["booking_id"], to_club_id=YI,
            duty_token=duty_token, ts=T0 + 4700,
        )
        self.assertTrue(report["cabinet_bytes_unchanged"])
        self.assertTrue(report["public_traces_identical"])
        self.assertTrue(report["order_independent"])
        self.assertEqual(report["leaks_after"], [])
        self.assertEqual(report["bystander_inference"]["conclusion"], "indeterminate")
        self.assertEqual(set(report["bystander_inference"]["possible_half_owners"]), {JIA, YI})
        self.assertEqual(report["affiliation_change"],
                         {"from_club": JIA, "to_club": YI})

        # The private self-check layer follows the new mapping; public does not.
        yi_after = op.selfcheck(swap_root, credential_path=self.yi_cred, ts=T0 + 4700)
        cells = {(s["cell_id"], s["order_state"]) for s in yi_after["submissions"]}
        self.assertIn(("W1", "writing"), cells)
        jia_after = op.selfcheck(swap_root, credential_path=self.jia_cred, ts=T0 + 4700)
        self.assertEqual(jia_after["submissions"], [])

        # A brand-new order in the swapped world still lands by cabinet facts.
        wl = self.cred / "late-w.json"
        op.roundtrip(swap_root, channel="late-line", out=wl, ts=T0 + 4800)
        late = op.report_ask(swap_root, witness_path=wl, credential_path=self.jia_cred,
                             window_id="LATE", zone_id="late", segments_total=1,
                             ticket_out=self.cred / "late-ticket.json", ts=T0 + 4800)
        self.assertEqual(late["cell_id"], "L1")

    def test_public_trace_has_no_identity_material_across_full_battery(self) -> None:
        self.jia_half()
        self.yi_intake_w2()
        store = VenueStore(self.venue)
        trace = privacy.collect_public_trace(store, T0 + 4700)
        self.assertTrue(privacy.trace_identical_across_orders(trace))
        forbidden = privacy.forbidden_tokens_for_venue(store)
        self.assertEqual(views.find_leaks(trace, forbidden), [])
        # The trace genuinely contains the anonymous W1 half observation.
        cell_ids = [c["cell_id"] for c in trace["full_board"]["cells"]]
        self.assertIn("W1", cell_ids)
        w1 = next(c for c in trace["full_board"]["cells"] if c["cell_id"] == "W1")
        self.assertEqual(w1["state"], "writing")
        self.assertEqual(w1["progress"]["missing_count"], 1)

    # -- end-to-end narrative script ----------------------------------------

    def test_shared_scenario_script_passes(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "shared_scenario.py")],
            cwd=ROOT, text=True, capture_output=True, timeout=180,
        )
        if proc.returncode != 0:
            self.fail(f"shared_scenario failed\nstdout={proc.stdout}\nstderr={proc.stderr}")
        self.assertIn("SHARED SCENARIO PASSED", proc.stdout)
        summary = json.loads((ROOT / "shared-run" / "scenario-summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["answer"]["yi_gets_cell"], "W2")
        self.assertTrue(summary["answer"]["jia_hold_valid_at_battery"])
        self.assertTrue(summary["answer"]["swap_public_traces_identical"])


if __name__ == "__main__":
    unittest.main()
