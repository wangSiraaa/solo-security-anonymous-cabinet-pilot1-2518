"""Receipts say 'all signed', but provenance is verified on the production desk.

Two independent cabinet orders may carry identical text.  The cabinet receipt
only proves each order was delivered; it never proves two clips share an
origin.  The desk keeps them apart by content hash + work id, blocks same-name
different-origin material from a program's product, and only the real playback
entry confirms source-change and permission-revocation effects.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile

CAB = [sys.executable, "-B", "-m", "anon_station"]
DESK = [sys.executable, "-B", "-m", "production_desk"]


def main() -> None:
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        cabinet = root / "cabinet"
        desk = root / "desk"
        files = root / "files"
        files.mkdir()

        def cab(command, *args, expect=0):
            proc = subprocess.run(
                CAB + [command, "--state", str(cabinet), *map(str, args)],
                capture_output=True, text=True,
            )
            payload = json.loads(proc.stdout)
            assert proc.returncode == expect, payload
            return payload

        def desk_cmd(command, *args, expect=0):
            proc = subprocess.run(
                DESK + [command, "--desk", str(desk), *map(str, args)],
                capture_output=True, text=True,
            )
            payload = json.loads(proc.stdout)
            assert proc.returncode == expect, payload
            return payload

        def deliver_order(name, channel, parts, title):
            witness = files / f"{name}-w.json"
            ticket = files / f"{name}-t.json"
            cab("roundtrip", "--channel", channel, "--out", witness)
            cab("ask", "--witness", witness, "--segments", len(parts), "--ticket-out", ticket)
            for index, part in enumerate(parts):
                cab("write", "--ticket-file", ticket, "--witness", witness,
                    "--index", index, "--data", part)
            delivered = cab("deliver", "--ticket-file", ticket, "--signoff", f"signoff-{name}")
            rid = delivered["rid"]
            assert delivered["artifact"]["assembled"] == "".join(parts)
            imported = desk_cmd("import-delivery", "--cabinet-state", cabinet,
                                "--rid", rid, "--title", title)
            assert imported["idempotent"] is False
            # Re-import is an idempotent confirmation, not a second work.
            again = desk_cmd("import-delivery", "--cabinet-state", cabinet,
                             "--rid", rid, "--title", title)
            assert again["idempotent"] is True and again["clips_created"] == []
            return rid, imported["work_id"]

        cab("init", "--slots", "3")
        desk_cmd("desk-init")

        # Two independent orders.  Their opening segments are byte-identical.
        rid_a, work_a = deliver_order("a", "line-alpha", ["same-open", "alpha-tail"], "同题短课")
        rid_b, work_b = deliver_order("b", "line-beta", ["same-open", "beta-tail"], "同题短课")
        assert work_a != work_b
        rid_c, work_c = deliver_order("c", "line-gamma", ["extra-1", "extra-2"], "邻讲素材")

        # A late-arriving true segment is located back to the original work(s),
        # and identical text in two orders stays two independent entries.
        located = desk_cmd("locate", "--data", "same-open")
        assert located["located"] is True and len(located["matches"]) == 2
        assert {m["work_id"] for m in located["matches"]} == {work_a, work_b}
        unknown = desk_cmd("locate", "--data", "never-sent")
        assert unknown["located"] is False and unknown["matches"] == []

        # Program P only admits work A and work C as origins.
        desk_cmd("create-program", "--program-id", "P",
                 "--allowed-source", work_a, "--allowed-source", work_c,
                 "--output-mode", "segmented",
                 "--proof-station", "校对甲", "--proof-station", "校对乙")

        clip_a0, clip_a1 = f"{work_a}.C00", f"{work_a}.C01"
        clip_b0 = f"{work_b}.C00"
        clip_c0, clip_c1 = f"{work_c}.C00", f"{work_c}.C01"

        # The same-name, different-origin clip from work B is blocked, even
        # though its text is identical to A's opening clip.
        blocked = desk_cmd("build", "--program-id", "P",
                           "--clip", clip_a0, "--clip", clip_b0, expect=9)
        assert blocked["code"] == "PROVENANCE_BLOCKED"
        # Mixing same-name clips from two origins is refused; neither slips in.
        assert {item["work_id"] for item in blocked["blocked"]} == {work_a, work_b}
        assert {item["clip_id"] for item in blocked["blocked"]} == {clip_a0, clip_b0}

        # Two approved clips become one ordered reading (blend).
        blend = desk_cmd("blend", "--program-id", "P",
                         "--first", clip_a0, "--second", clip_a1)
        product_id = blend["product_id"]
        assert blend["clip_ids"] == [clip_a0, clip_a1]
        assert [f["text"] for f in blend["simulated_screen"]["frames"]] == ["same-open", "alpha-tail"]
        grid = blend["simulated_screen"]["frames"][0]["grid"]
        assert all(len(row) == 4 for row in grid) and len(grid) <= 4  # small grid, never larger than 4x4
        version = blend["version_sha256"]

        # Both configured proofing stations must clear it before playback.
        half = desk_cmd("proof", "--product-id", product_id, "--station", "校对甲")
        assert half["proofed"] is False
        desk_cmd("proof", "--product-id", product_id, "--station", "校对乙")

        desk_cmd("register-terminal", "--terminal-id", "OLD", "--generation", "modern")
        desk_cmd("register-terminal", "--terminal-id", "NEW", "--generation", "modern")
        desk_cmd("grant", "--terminal-id", "OLD", "--product-id", product_id)
        desk_cmd("grant", "--terminal-id", "NEW", "--product-id", product_id)

        old_play = desk_cmd("play", "--terminal-id", "OLD", "--product-id", product_id)
        assert old_play["played"] is True and old_play["version_sha256"] == version
        new_play = desk_cmd("play", "--terminal-id", "NEW", "--product-id", product_id)
        assert new_play["played"] is True

        # Only the cabinet-side approved origin changes; products keep blocks,
        # but the real playback entry re-checks origins and now refuses.
        change = desk_cmd("change-source", "--program-id", "P",
                          "--work-id", work_a, "--decision", "revoke")
        assert change["changed"] is True and work_a not in change["allowed_sources"]
        denied = desk_cmd("play", "--terminal-id", "NEW", "--product-id", product_id, expect=10)
        assert denied["code"] == "PLAYBACK_DENIED" and denied["reason"] == "origin_revoked"

        # Restore the origin; playback works again without rebuilding the product.
        desk_cmd("change-source", "--program-id", "P",
                 "--work-id", work_a, "--decision", "approve")
        assert desk_cmd("play", "--terminal-id", "NEW", "--product-id", product_id)["played"] is True

        # Reclaiming only the old terminal's grant is verified through the same
        # real playback entry; the new terminal is unaffected.
        desk_cmd("revoke-playback", "--terminal-id", "OLD", "--product-id", product_id)
        old_denied = desk_cmd("play", "--terminal-id", "OLD", "--product-id", product_id, expect=10)
        assert old_denied["reason"] == "grant_revoked_or_missing"
        assert desk_cmd("play", "--terminal-id", "NEW", "--product-id", product_id)["played"] is True
        desk_cmd("grant", "--terminal-id", "OLD", "--product-id", product_id)
        assert desk_cmd("play", "--terminal-id", "OLD", "--product-id", product_id)["played"] is True

        # A session accepts exactly one supplementary clip; the second is refused.
        first_patch = desk_cmd("accept-patch", "--program-id", "P", "--clip-id", clip_c0)
        assert first_patch["session_open"] is False
        second_patch = desk_cmd("accept-patch", "--program-id", "P", "--clip-id", clip_c1, expect=11)
        assert second_patch["code"] == "PATCH_ALREADY_ACCEPTED"
        assert second_patch["existing_patch"] == clip_c0

        # A patched segmented product is a new verifiable version; the old one
        # keeps its version and still plays.
        patched = desk_cmd("build", "--program-id", "P",
                           "--clip", clip_a0, "--clip", clip_a1, "--include-patch")
        assert patched["includes_patch"] == clip_c0
        assert patched["version_sha256"] != version
        assert patched["clip_ids"] == [clip_a0, clip_a1, clip_c0]

    print("Provenance, ordered blends, source/grant changes and the one-shot patch channel all verified.")


if __name__ == "__main__":
    main()
