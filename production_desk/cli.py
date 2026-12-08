"""Production desk command line. Each invocation is a fresh OS process."""

from __future__ import annotations

import json
import sys
from typing import Any, Dict

from . import __version__, production, registry
from .errors import DeskError
from .store import DeskStore


def _print_json(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="production_desk",
        description="Verifiable production desk over signed-off cabinet deliveries",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    desk_init = sub.add_parser("desk-init", help="initialize production desk state")
    desk_init.add_argument("--desk", required=True)
    desk_init.add_argument("--force", action="store_true")

    imp = sub.add_parser("import-delivery", help="register one delivered cabinet order as a work")
    imp.add_argument("--desk", required=True)
    imp.add_argument("--cabinet-state", required=True, dest="cabinet_state")
    imp.add_argument("--rid", required=True)
    imp.add_argument("--title")

    locate = sub.add_parser("locate", help="locate a (late) segment back to its original work")
    locate.add_argument("--desk", required=True)
    locate.add_argument("--data", required=True)

    terminal = sub.add_parser("register-terminal", help="register a legacy/modern playback machine")
    terminal.add_argument("--desk", required=True)
    terminal.add_argument("--terminal-id", required=True, dest="terminal_id")
    terminal.add_argument("--generation", required=True, choices=["legacy", "modern"])

    program = sub.add_parser("create-program", help="define allowed sources, output mode, proof stations")
    program.add_argument("--desk", required=True)
    program.add_argument("--program-id", required=True, dest="program_id")
    program.add_argument("--allowed-source", action="append", required=True, dest="allowed_sources")
    program.add_argument("--output-mode", required=True, choices=["segmented", "whole"], dest="output_mode")
    program.add_argument("--proof-station", action="append", required=True, dest="proof_stations")

    source = sub.add_parser("change-source", help="approve/revoke a cabinet-approved origin")
    source.add_argument("--desk", required=True)
    source.add_argument("--program-id", required=True, dest="program_id")
    source.add_argument("--work-id", required=True, dest="work_id")
    source.add_argument("--decision", required=True, choices=["approve", "revoke"])

    build = sub.add_parser("build", help="assemble an ordered, playable product")
    build.add_argument("--desk", required=True)
    build.add_argument("--program-id", required=True, dest="program_id")
    build.add_argument("--clip", action="append", required=True, dest="clips")
    build.add_argument("--include-patch", action="store_true", dest="include_patch")

    blend = sub.add_parser("blend", help="one ordered reading of exactly two approved clips")
    blend.add_argument("--desk", required=True)
    blend.add_argument("--program-id", required=True, dest="program_id")
    blend.add_argument("--first", required=True)
    blend.add_argument("--second", required=True)

    proof = sub.add_parser("proof", help="record one proofing station's approval")
    proof.add_argument("--desk", required=True)
    proof.add_argument("--product-id", required=True, dest="product_id")
    proof.add_argument("--station", required=True)
    proof.add_argument("--operator", default="proof-reader")

    grant = sub.add_parser("grant", help="grant a terminal playback permission for a product")
    grant.add_argument("--desk", required=True)
    grant.add_argument("--terminal-id", required=True, dest="terminal_id")
    grant.add_argument("--product-id", required=True, dest="product_id")
    grant.add_argument("--operator", default="operator")

    revoke = sub.add_parser("revoke-playback", help="revoke one terminal's playback permission")
    revoke.add_argument("--desk", required=True)
    revoke.add_argument("--terminal-id", required=True, dest="terminal_id")
    revoke.add_argument("--product-id", required=True, dest="product_id")
    revoke.add_argument("--operator", default="operator")

    play = sub.add_parser("play", help="the real playback entry (re-checks every rule)")
    play.add_argument("--desk", required=True)
    play.add_argument("--terminal-id", required=True, dest="terminal_id")
    play.add_argument("--product-id", required=True, dest="product_id")

    patch = sub.add_parser("accept-patch", help="accept the one supplementary clip for this session")
    patch.add_argument("--desk", required=True)
    patch.add_argument("--program-id", required=True, dest="program_id")
    patch.add_argument("--clip-id", required=True, dest="clip_id")

    inspect = sub.add_parser("inspect", help="inspect desk state")
    inspect.add_argument("--desk", required=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "desk-init":
            DeskStore.initialize(args.desk, force=args.force)
            result: Dict[str, Any] = {"ok": True, "command": "desk-init", "desk": args.desk}
        else:
            store = DeskStore(args.desk)
            if args.command == "import-delivery":
                result = registry.import_delivery(
                    store, args.cabinet_state, args.rid, title=args.title
                )
            elif args.command == "locate":
                result = registry.locate_original(store, args.data)
            elif args.command == "register-terminal":
                result = registry.register_terminal(
                    store, args.terminal_id, generation=args.generation
                )
            elif args.command == "create-program":
                result = production.create_program(
                    store,
                    args.program_id,
                    allowed_sources=args.allowed_sources,
                    output_mode=args.output_mode,
                    proof_stations=args.proof_stations,
                )
            elif args.command == "change-source":
                result = production.change_source(
                    store, args.program_id, args.work_id, args.decision
                )
            elif args.command == "build":
                result = production.build_product(
                    store,
                    args.program_id,
                    args.clips,
                    include_patch=args.include_patch,
                )
            elif args.command == "blend":
                result = production.blend_two_clips(
                    store, args.program_id, args.first, args.second
                )
            elif args.command == "proof":
                result = production.proof_product(
                    store, args.product_id, args.station, args.operator
                )
            elif args.command == "grant":
                result = production.grant_playback(
                    store, args.terminal_id, args.product_id, args.operator
                )
            elif args.command == "revoke-playback":
                result = production.revoke_playback(
                    store, args.terminal_id, args.product_id, args.operator
                )
            elif args.command == "play":
                result = production.play(store, args.terminal_id, args.product_id)
            elif args.command == "accept-patch":
                result = production.accept_patch(store, args.program_id, args.clip_id)
            elif args.command == "inspect":
                result = {"ok": True, **store.read()}
            else:  # pragma: no cover
                raise DeskError(f"unknown command {args.command}")

        _print_json(result)
        return 0
    except DeskError as exc:
        _print_json(exc.to_dict())
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - CLI boundary emits JSON
        _print_json({"ok": False, "code": "DESK_INTERNAL_ERROR", "error": str(exc)})
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
