"""Command-line access layer for the shared cabinet and independent booking desk.

Every invocation is a fresh process.  Both synthetic clubs use the same
``report`` entry; identity comes only from private credentials/tickets.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from . import __version__, operations
from .clock import iso
from .errors import DeskError, ValidationError


def _print_json(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


def _add_root(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", required=True, help="venue state directory")


def _parse_window(spec: str) -> Dict[str, Any]:
    parts = spec.split(":")
    if len(parts) != 4:
        raise ValidationError("window must be ID:ZONE:OPEN_EPOCH:CLOSE_EPOCH", value=spec)
    wid, zone, open_s, close_s = parts
    try:
        return {"id": wid, "zone": zone, "open": int(open_s), "close": int(close_s)}
    except ValueError as exc:
        raise ValidationError("window epochs must be integers", value=spec) from exc


def build_config(args: argparse.Namespace) -> Dict[str, Any]:
    intake = [_parse_window(w) for w in args.window]
    late = _parse_window(args.late_window) if args.late_window else None
    windows: Dict[str, Any] = {
        "booking": {"id": "BOOKING", "open": args.booking_open, "close": args.booking_close},
        "intake": intake,
    }
    if late:
        windows["late"] = late
    return {
        "version": 1,
        "session_id": args.session,
        "cutoff_epoch": args.cutoff,
        "windows": windows,
        "ttl": {
            "commit": args.commit_ttl,
            "reservation": args.reservation_ttl,
            "partial": args.partial_ttl,
            "witness": args.witness_ttl,
        },
        "guarantee": {"per_club_per_session": 1, "max_signed_bookings": args.max_bookings},
        "zones": [
            {"zone_id": "west", "name": "西厅既有收件区", "kind": "existing",
             "cell_ids": ["W1", "W2"], "enabled_at_init": True},
            {"zone_id": "late", "name": "晚件加开格区", "kind": "late",
             "cell_ids": ["L1"], "enabled_at_init": False},
        ],
    }


def format_board(payload: Dict[str, Any]) -> str:
    lines = [
        f"公开看板（匿名可观察层） session={payload['session_id']} time={payload['now_iso']} "
        f"截场={iso(payload['cutoff_epoch'])}",
        f"总量：配置格 {payload['totals']['configured_cells']}，"
        f"当前可接单 {payload['totals']['claimable_now']}，活跃占用 {payload['totals']['active_holds']}",
        "",
    ]
    for zone in payload["zones"]:
        state_txt = "已开放" if zone["opened"] else "公告后启用"
        lines.append(
            f"分区 {zone['zone_id']}《{zone['name']}》[{zone['kind']}] {state_txt} "
            f"配置容量={zone['configured_capacity']} 可接单={zone['claimable_now']} "
            f"承诺/在写={zone['active_holds']}"
        )
    lines.append("")
    for cell in payload["cells"]:
        row = f"  [{cell['cell_id']}] {cell['state']:10s} {cell['label']}"
        lines.append(row)
        prog = cell.get("progress")
        if prog:
            exp = cell.get("expiry") or {}
            lines.append(
                f"      进度 {prog['segments_received']}/{prog['segments_total']} "
                f"缺段数={prog['missing_count']}；到期 {exp.get('deadline_iso')} "
                f"剩余 {exp.get('seconds_remaining')}s due={exp.get('due')}"
            )
        if cell.get("delivered"):
            lines.append(f"      已交付 {cell.get('delivered_iso')}；持有已释放、可循环={cell.get('recyclable_for_new_order')}")
    lines.append("")
    lines.append("公示：" + ", ".join(payload["published_notice_ids"]) or "公示：（暂无）")
    guide = payload["intake_guide"]
    lines.append(f"接单说明：{guide['privacy_boundary']}")
    return "\n".join(lines)


def format_notices(payload: Dict[str, Any]) -> str:
    lines = [f"公开公示（{payload['count']} 条，均不含社团身份）"]
    for n in payload["notices"]:
        lines.append(f"  #{n['seq']} {n['notice_id']} [{n['kind']}] {n['published_iso']} {n['title']}")
        lines.append(f"      {n['text']}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="shared_desk",
        description="共享上报柜 + 独立预约台（分区容量/承诺/到期；公开层与经办层分离）",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    # init-venue -----------------------------------------------------------
    p_init = sub.add_parser("init-venue", help="initialize a shared venue directory")
    _add_root(p_init)
    p_init.add_argument("--session", default="S-2026-12-12")
    p_init.add_argument("--booking-open", type=int, required=True)
    p_init.add_argument("--booking-close", type=int, required=True)
    p_init.add_argument("--cutoff", type=int, required=True)
    p_init.add_argument("--window", action="append", default=[],
                        help="intake window ID:ZONE:OPEN:Close (repeatable)")
    p_init.add_argument("--late-window", dest="late_window")
    p_init.add_argument("--commit-ttl", type=int, default=3600)
    p_init.add_argument("--reservation-ttl", type=int, default=3600)
    p_init.add_argument("--partial-ttl", type=int, default=3600)
    p_init.add_argument("--witness-ttl", type=int, default=3600)
    p_init.add_argument("--max-bookings", type=int, default=2)
    p_init.add_argument("--force", action="store_true")

    # club -----------------------------------------------------------------
    p_club = sub.add_parser("club", help="club registry / eligibility")
    club_sub = p_club.add_subparsers(dest="club_command", required=True)
    p_reg = club_sub.add_parser("register", help="register a synthetic club and issue a private credential")
    _add_root(p_reg)
    p_reg.add_argument("--club-id", required=True)
    p_reg.add_argument("--name", required=True)
    elig = p_reg.add_mutually_exclusive_group()
    elig.add_argument("--eligible", action="store_true", default=True)
    elig.add_argument("--ineligible", action="store_true")
    p_reg.add_argument("--basis", default="社团登记有效且签署场馆准入承诺（合成数据）")
    p_reg.add_argument("--credential-out", dest="credential_out")

    # duty -----------------------------------------------------------------
    p_duty = sub.add_parser("duty", help="inner field duty credentials/console")
    duty_sub = p_duty.add_subparsers(dest="duty_command", required=True)
    p_grant = duty_sub.add_parser("grant", help="grant a signed inner-duty token")
    _add_root(p_grant)
    p_grant.add_argument("--operator", required=True)
    p_grant.add_argument("--out", required=True)
    p_console = duty_sub.add_parser("console", help="joined operator view with confidential attribution")
    _add_root(p_console)
    p_console.add_argument("--duty-token-file", dest="duty_token_file", required=True)

    # notice ---------------------------------------------------------------
    p_notice = sub.add_parser("notice", help="public notices / announcement windows")
    notice_sub = p_notice.add_subparsers(dest="notice_command", required=True)
    p_pub = notice_sub.add_parser("publish", help="publish opening notice and open the late cell")
    _add_root(p_pub)
    p_pub.add_argument("--notice-id", required=True)
    p_pub.add_argument("--title", required=True)
    p_pub.add_argument("--text", required=True)
    p_pub.add_argument("--no-open-late-cell", dest="open_late", action="store_false")
    p_bul = notice_sub.add_parser("bulletin", help="append an identity-free public bulletin")
    _add_root(p_bul)
    p_bul.add_argument("--notice-id", required=True)
    p_bul.add_argument("--title", required=True)
    p_bul.add_argument("--text", required=True)

    # booking --------------------------------------------------------------
    p_book = sub.add_parser("booking", help="independent booking desk")
    book_sub = p_book.add_subparsers(dest="booking_command", required=True)
    p_sign = book_sub.add_parser("sign", help="verify eligibility/window/quota and sign a new booking")
    _add_root(p_sign)
    p_sign.add_argument("--club-credential", dest="club_credential", required=True)
    p_sign.add_argument("--session", required=True)
    p_sign.add_argument("--zone", required=True)
    p_sign.add_argument("--cell", default=None)
    p_sign.add_argument("--segments", type=int, required=True)
    p_sign.add_argument("--booking-out", dest="booking_out")
    p_rel = book_sub.add_parser("release", help="retain/release a not-yet-written guaranteed share")
    _add_root(p_rel)
    p_rel.add_argument("--booking", required=True)
    p_rel.add_argument("--duty-token-file", dest="duty_token_file")
    p_rel.add_argument("--club-credential", dest="club_credential")

    # desk (affiliation mutation) -----------------------------------------
    p_desk = sub.add_parser("desk", help="booking desk maintenance")
    desk_sub = p_desk.add_subparsers(dest="desk_command", required=True)
    p_reassign = desk_sub.add_parser("reassign", help="change only the confidential club affiliation of a seat")
    _add_root(p_reassign)
    p_reassign.add_argument("--booking", required=True)
    p_reassign.add_argument("--to-club", dest="to_club", required=True)
    p_reassign.add_argument("--duty-token-file", dest="duty_token_file", required=True)

    # audit ----------------------------------------------------------------
    p_audit = sub.add_parser("audit", help="privacy equivalence audits")
    audit_sub = p_audit.add_subparsers(dest="audit_command", required=True)
    p_swap = audit_sub.add_parser("swap", help="swap affiliation and prove public traces are identical")
    _add_root(p_swap)
    p_swap.add_argument("--booking", required=True)
    p_swap.add_argument("--to-club", dest="to_club", required=True)
    p_swap.add_argument("--duty-token-file", dest="duty_token_file", required=True)
    p_swap.add_argument("--report-out", dest="report_out")

    # report —— the ONE shared reporting entry for every club --------------
    p_report = sub.add_parser("report", help="the shared reporting entry (same command for all clubs)")
    report_sub = p_report.add_subparsers(dest="report_command", required=True)

    p_rt = report_sub.add_parser("roundtrip", help="simulate the local channel round trip")
    _add_root(p_rt)
    p_rt.add_argument("--channel", required=True)
    p_rt.add_argument("--out", required=True)

    p_ask = report_sub.add_parser("ask", help="ordinary window intake: verify club/window and claim a cell")
    _add_root(p_ask)
    p_ask.add_argument("--witness", required=True)
    p_ask.add_argument("--club-credential", dest="club_credential", required=True)
    p_ask.add_argument("--window", required=True)
    p_ask.add_argument("--zone", default=None)
    p_ask.add_argument("--segments", type=int, default=2)
    p_ask.add_argument("--ticket-out", dest="ticket_out")

    p_write = report_sub.add_parser("write", help="write one ordered segment with the private claim ticket")
    _add_root(p_write)
    p_write.add_argument("--ticket-file", dest="ticket_file", required=True)
    p_write.add_argument("--witness", required=True)
    p_write.add_argument("--index", required=True, type=int)
    data_group = p_write.add_mutually_exclusive_group(required=True)
    data_group.add_argument("--data")
    data_group.add_argument("--data-file", dest="data_file")
    p_write.add_argument("--idempotency-key", dest="idempotency_key")

    p_deliver = report_sub.add_parser("deliver", help="final sign-off and assembly")
    _add_root(p_deliver)
    p_deliver.add_argument("--ticket-file", dest="ticket_file", required=True)
    p_deliver.add_argument("--signoff", required=True)

    # cabinet operator commands -------------------------------------------
    p_cab = sub.add_parser("cabinet", help="receiving cabinet operator layer")
    cab_sub = p_cab.add_subparsers(dest="cabinet_command", required=True)
    p_reap = cab_sub.add_parser("reap", help="run one normal expiry reclamation")
    _add_root(p_reap)
    p_basis = cab_sub.add_parser("basis", help="zone capacity / committed holds / expiry basis")
    _add_root(p_basis)
    p_clear = cab_sub.add_parser("clear", help="clear a delivered/expired/abandoned cell")
    _add_root(p_clear)
    p_clear.add_argument("--cell", required=True)
    p_clear.add_argument("--operator", default="operator")

    # public / private views ----------------------------------------------
    p_board = sub.add_parser("board", help="identity-free public board")
    _add_root(p_board)
    p_board.add_argument("--cell")
    p_board.add_argument("--zone")
    p_board.add_argument("--json", action="store_true")

    p_notices = sub.add_parser("notices", help="all public notices")
    _add_root(p_notices)
    p_notices.add_argument("--json", action="store_true")

    p_self = sub.add_parser("selfcheck", help="authenticated honest view of one club's own submissions")
    _add_root(p_self)
    p_self.add_argument("--club-credential", dest="club_credential", required=True)

    return parser


def _resolve_data(args: argparse.Namespace) -> str:
    if args.data_file:
        return Path(args.data_file).read_text(encoding="utf-8")
    return args.data or ""


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "init-venue":
            config = build_config(args)
            result = operations.initialize_venue(args.root, config, force=args.force)
        elif args.command == "club" and args.club_command == "register":
            result = operations.register_club(
                args.root, club_id=args.club_id, name=args.name,
                eligible=not args.ineligible, basis=args.basis,
                credential_out=args.credential_out,
            )
        elif args.command == "duty" and args.duty_command == "grant":
            result = operations.grant_duty(args.root, operator=args.operator, out=args.out)
        elif args.command == "duty" and args.duty_command == "console":
            result = operations.duty_console(
                args.root, duty_token_path=args.duty_token_file)
        elif args.command == "notice" and args.notice_command == "publish":
            result = operations.publish_notice(
                args.root, notice_id=args.notice_id, title=args.title, text=args.text,
                open_late_cell=args.open_late)
        elif args.command == "notice" and args.notice_command == "bulletin":
            result = operations.add_bulletin(
                args.root, notice_id=args.notice_id, title=args.title, text=args.text)
        elif args.command == "booking" and args.booking_command == "sign":
            result = operations.sign_booking(
                args.root, credential_path=args.club_credential, session_id=args.session,
                zone_id=args.zone, cell_id=args.cell, segments_total=args.segments,
                booking_out=args.booking_out)
        elif args.command == "booking" and args.booking_command == "release":
            result = operations.release_booking(
                args.root, booking_id=args.booking,
                duty_token_path=args.duty_token_file,
                club_credential_path=args.club_credential)
        elif args.command == "desk" and args.desk_command == "reassign":
            result = operations.reassign_booking(
                args.root, booking_id=args.booking, to_club_id=args.to_club,
                duty_token_path=args.duty_token_file)
        elif args.command == "audit" and args.audit_command == "swap":
            result = operations.audit_swap(
                args.root, booking_id=args.booking, to_club_id=args.to_club,
                duty_token_path=args.duty_token_file, report_out=args.report_out)
        elif args.command == "report" and args.report_command == "roundtrip":
            result = operations.roundtrip(args.root, channel=args.channel, out=args.out)
        elif args.command == "report" and args.report_command == "ask":
            result = operations.report_ask(
                args.root, witness_path=args.witness, credential_path=args.club_credential,
                window_id=args.window, zone_id=args.zone, segments_total=args.segments,
                ticket_out=args.ticket_out)
        elif args.command == "report" and args.report_command == "write":
            result = operations.report_write(
                args.root, ticket_file=args.ticket_file, witness_path=args.witness,
                index=args.index, data=_resolve_data(args),
                idempotency_key=args.idempotency_key)
        elif args.command == "report" and args.report_command == "deliver":
            result = operations.report_deliver(
                args.root, ticket_file=args.ticket_file, signoff=args.signoff)
        elif args.command == "cabinet" and args.cabinet_command == "reap":
            result = operations.cabinet_reap(args.root)
        elif args.command == "cabinet" and args.cabinet_command == "basis":
            result = operations.cabinet_basis(args.root)
        elif args.command == "cabinet" and args.cabinet_command == "clear":
            result = operations.clear_cell(args.root, cell_id=args.cell, operator=args.operator)
        elif args.command == "board":
            if args.json:
                _print_json(operations.board(args.root, cell_id=args.cell, zone_id=args.zone))
            else:
                print(format_board(operations.board(args.root, cell_id=args.cell, zone_id=args.zone)))
            return 0
        elif args.command == "notices":
            if args.json:
                _print_json(operations.notices(args.root))
            else:
                print(format_notices(operations.notices(args.root)))
            return 0
        elif args.command == "selfcheck":
            _print_json(operations.selfcheck(args.root, credential_path=args.club_credential))
            return 0
        else:  # pragma: no cover - argparse enforces
            raise ValidationError(f"unknown command: {args.command}")

        _print_json(result)
        return 0

    except DeskError as exc:
        _print_json(exc.to_dict())
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - CLI boundary emits JSON
        _print_json({"ok": False, "code": "INTERNAL_ERROR", "error": str(exc)})
        return 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
