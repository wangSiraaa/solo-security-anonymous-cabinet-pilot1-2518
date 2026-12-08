"""Review-desk command line. Every invocation is a fresh process, like the intake CLI."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional

from . import __version__, service
from .errors import DeskError
from .store import ReviewStore


def _add_desk(sp: argparse.ArgumentParser) -> None:
    sp.add_argument("--desk", required=True, help="review desk state directory")


def _print_json(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


def _token(args: argparse.Namespace) -> Optional[str]:
    if getattr(args, "officer_token", None):
        return args.officer_token
    if getattr(args, "token_file", None):
        return service._token_from_file(args.token_file)
    return None


def _csv(raw: Optional[str]) -> List[str]:
    if not raw:
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="review_desk",
        description="Review desk: commissioned loans, one nightly reindex, scoped search pages",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("desk-init", help="bind a review desk to an intake cabinet")
    _add_desk(init)
    init.add_argument("--cabinet", required=True, help="upload-cabinet state directory")
    init.add_argument("--page-size", dest="page_size", type=int, default=3)
    init.add_argument("--force", action="store_true")

    register = sub.add_parser("register", help="put an officer on duty and issue a private token")
    _add_desk(register)
    register.add_argument("--officer", required=True)
    register.add_argument("--name", required=True)
    register.add_argument("--token-out", dest="token_out")

    retire = sub.add_parser("retire", help="take an officer off duty")
    _add_desk(retire)
    retire.add_argument("--officer", required=True)

    open_com = sub.add_parser("open-commission", help="open a per-officer loan with its own scope")
    _add_desk(open_com)
    open_com.add_argument("--token-file", dest="token_file")
    open_com.add_argument("--officer-token", dest="officer_token")
    open_com.add_argument("--rids", required=True, help="comma-separated loan scope")
    open_com.add_argument("--purpose", default="routine review")
    open_com.add_argument("--ttl", dest="ttl_seconds", type=int, default=3600)

    narrow = sub.add_parser("narrow", help="revoke part of a commission's loan (never widen)")
    _add_desk(narrow)
    narrow.add_argument("--token-file", dest="token_file")
    narrow.add_argument("--officer-token", dest="officer_token")
    narrow.add_argument("--commission", required=True)
    narrow.add_argument("--keep-rids", dest="keep_rids", required=True)

    replace = sub.add_parser("replace-officer", help="same scope, different duty officer")
    _add_desk(replace)
    replace.add_argument("--token-file", dest="token_file")
    replace.add_argument("--officer-token", dest="officer_token")
    replace.add_argument("--commission", required=True)
    replace.add_argument("--new-officer", dest="new_officer", required=True)

    close_com = sub.add_parser("close-commission", help="close a commission and revoke all loans")
    _add_desk(close_com)
    close_com.add_argument("--token-file", dest="token_file")
    close_com.add_argument("--officer-token", dest="officer_token")
    close_com.add_argument("--commission", required=True)

    reindex = sub.add_parser("reindex", help="the single nightly rebuild of the review index")
    _add_desk(reindex)
    reindex.add_argument("--token-file", dest="token_file")
    reindex.add_argument("--officer-token", dest="officer_token")

    alias = sub.add_parser("register-alias", help="record a clerk-controlled display name for a rid")
    _add_desk(alias)
    alias.add_argument("--token-file", dest="token_file")
    alias.add_argument("--officer-token", dest="officer_token")
    alias.add_argument("--rid", required=True)
    alias.add_argument("--alias", required=True)

    search = sub.add_parser("search", help="fresh scoped search; returns page one and a cursor")
    _add_desk(search)
    search.add_argument("--token-file", dest="token_file")
    search.add_argument("--officer-token", dest="officer_token")
    search.add_argument("--commission", required=True)
    search.add_argument("--query", default=None)
    search.add_argument("--page-size", dest="page_size", type=int, default=None)

    page = sub.add_parser("next-page", help="turn a page using a cursor from a prior search")
    _add_desk(page)
    page.add_argument("--token-file", dest="token_file")
    page.add_argument("--officer-token", dest="officer_token")
    page.add_argument("--cursor", required=True)

    audit = sub.add_parser("audit", help="show the desk audit trail")
    _add_desk(audit)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "desk-init":
            ReviewStore.initialize(
                args.desk, args.cabinet, page_size=args.page_size, force=args.force
            )
            result = {"ok": True, "command": "desk-init", "desk": args.desk, "cabinet": args.cabinet}
            _print_json(result)
            return 0

        store = ReviewStore(args.desk)

        if args.command == "register":
            result = service.register_officer(store, args.officer, args.name, args.token_out)
        elif args.command == "retire":
            result = service.retire_officer(store, args.officer)
        elif args.command == "open-commission":
            result = service.open_commission(
                store,
                _token(args),
                scope_rids=_csv(args.rids),
                purpose=args.purpose,
                ttl_seconds=args.ttl_seconds,
            )
        elif args.command == "narrow":
            result = service.narrow_commission(
                store, _token(args), args.commission, _csv(args.keep_rids)
            )
        elif args.command == "replace-officer":
            result = service.replace_officer_same_scope(
                store, _token(args), args.commission, args.new_officer
            )
        elif args.command == "close-commission":
            result = service.close_commission(store, _token(args), args.commission)
        elif args.command == "reindex":
            result = service.reindex(store, _token(args))
        elif args.command == "register-alias":
            result = service.register_title_alias(store, _token(args), args.rid, args.alias)
        elif args.command == "search":
            result = service.search(
                store, _token(args), args.commission, args.query, args.page_size
            )
        elif args.command == "next-page":
            result = service.next_page(store, _token(args), args.cursor)
        elif args.command == "audit":
            result = {"ok": True, "audit": store.read_desk()["audit"]}
        else:  # pragma: no cover - argparse enforces this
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
