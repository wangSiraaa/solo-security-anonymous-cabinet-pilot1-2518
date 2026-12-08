"""One playable short lesson for an old machine, with a one-shot supplement.

The teacher already holds a verified short lesson on an old medium; the late
arrival is an adjacent optional explanation.  One session accepts it once.
Old machines only read a whole compatible lesson disc; new machines also read
segmented products.  This check delivers option A (a verified whole legacy
disc) and exercises option B (proven short lesson plus the supplement) to show
both verifiable versions exist; the old machine only ever receives whole mode.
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

        def deliver(name, channel, parts, title):
            witness = files / f"{name}-w.json"
            ticket = files / f"{name}-t.json"
            cab("roundtrip", "--channel", channel, "--out", witness)
            cab("ask", "--witness", witness, "--segments", len(parts), "--ticket-out", ticket)
            for index, part in enumerate(parts):
                cab("write", "--ticket-file", ticket, "--witness", witness,
                    "--index", index, "--data", part)
            result = cab("deliver", "--ticket-file", ticket, "--signoff", f"signoff-{name}")
            imported = desk_cmd("import-delivery", "--cabinet-state", cabinet,
                                "--rid", result["rid"], "--title", title)
            return imported["work_id"]

        cab("init", "--slots", "2")
        desk_cmd("desk-init")

        # The verified short lesson (two clips) and the adjacent explanation.
        work_lesson = deliver("lesson", "classroom", ["短课起", "短课结"], "短课")
        work_extra = deliver("extra", "annex", ["附讲"], "可选讲解")
        lesson_0, lesson_1 = f"{work_lesson}.C00", f"{work_lesson}.C01"
        extra_0 = f"{work_extra}.C00"

        desk_cmd("register-terminal", "--terminal-id", "OLD-PLAYER", "--generation", "legacy")
        desk_cmd("register-terminal", "--terminal-id", "NEW-PLAYER", "--generation", "modern")

        # Option A program: a whole-mode compatible lesson disc for the old machine.
        desk_cmd("create-program", "--program-id", "LEGACY-DISC",
                 "--allowed-source", work_lesson,
                 "--output-mode", "whole", "--proof-station", "审片席")
        disc = desk_cmd("build", "--program-id", "LEGACY-DISC",
                        "--clip", lesson_0, "--clip", lesson_1)
        disc_id = disc["product_id"]
        assert disc["mode"] == "whole"
        assert [f["text"] for f in disc["simulated_screen"]["frames"]] == ["短课起", "短课结"]
        desk_cmd("proof", "--product-id", disc_id, "--station", "审片席")
        desk_cmd("grant", "--terminal-id", "OLD-PLAYER", "--product-id", disc_id)

        old_play = desk_cmd("play", "--terminal-id", "OLD-PLAYER", "--product-id", disc_id)
        assert old_play["played"] is True and old_play["mode"] == "whole"
        disc_version = disc["version_sha256"]

        # Option B program: segmented proven lesson, optionally carrying the
        # supplement.  Its patch channel accepts only one clip this session.
        desk_cmd("create-program", "--program-id", "SEG-LESSON",
                 "--allowed-source", work_lesson, "--allowed-source", work_extra,
                 "--output-mode", "segmented", "--proof-station", "审片席")
        patch = desk_cmd("accept-patch", "--program-id", "SEG-LESSON", "--clip-id", extra_0)
        assert patch["session_open"] is False
        duplicate = desk_cmd("accept-patch", "--program-id", "SEG-LESSON",
                             "--clip-id", extra_0, expect=11)
        assert duplicate["code"] == "PATCH_ALREADY_ACCEPTED"

        seg_base = desk_cmd("build", "--program-id", "SEG-LESSON",
                            "--clip", lesson_0, "--clip", lesson_1)
        seg_patched = desk_cmd("build", "--program-id", "SEG-LESSON",
                               "--clip", lesson_0, "--clip", lesson_1, "--include-patch")
        assert seg_base["version_sha256"] != seg_patched["version_sha256"]
        assert seg_patched["clip_ids"] == [lesson_0, lesson_1, extra_0]
        desk_cmd("proof", "--product-id", seg_patched["product_id"], "--station", "审片席")
        desk_cmd("grant", "--terminal-id", "NEW-PLAYER",
                 "--product-id", seg_patched["product_id"])
        new_play = desk_cmd("play", "--terminal-id", "NEW-PLAYER",
                            "--product-id", seg_patched["product_id"])
        assert new_play["played"] is True and new_play["mode"] == "segmented"
        assert len(new_play["simulated_screen"]["frames"]) == 3

        # The old machine cannot read the segmented product even with a grant...
        desk_cmd("grant", "--terminal-id", "OLD-PLAYER",
                 "--product-id", seg_patched["product_id"])
        refused = desk_cmd("play", "--terminal-id", "OLD-PLAYER",
                           "--product-id", seg_patched["product_id"], expect=10)
        assert refused["reason"] == "mode_unsupported"
        # ...and without a grant the new machine is refused too (product is proofed,
        # so the only missing piece is the playback grant).
        desk_cmd("proof", "--product-id", seg_base["product_id"], "--station", "审片席")
        no_grant = desk_cmd("play", "--terminal-id", "NEW-PLAYER",
                            "--product-id", seg_base["product_id"], expect=10)
        assert no_grant["reason"] == "grant_revoked_or_missing"

        # An unproofed product is refused even when the mode and grant line up.
        unproofed = desk_cmd("build", "--program-id", "SEG-LESSON",
                             "--clip", lesson_0, "--clip", lesson_1)
        desk_cmd("grant", "--terminal-id", "NEW-PLAYER",
                 "--product-id", unproofed["product_id"])
        not_proofed = desk_cmd("play", "--terminal-id", "NEW-PLAYER",
                               "--product-id", unproofed["product_id"], expect=10)
        assert not_proofed["reason"] == "not_proofed"

        # The verified whole disc remains the old machine's playable lesson.
        again = desk_cmd("play", "--terminal-id", "OLD-PLAYER", "--product-id", disc_id)
        assert again["played"] is True and again["version_sha256"] == disc_version

    print("A verified whole legacy disc plays on the old machine; the segmented supplement stays new-machine only.")


if __name__ == "__main__":
    main()
