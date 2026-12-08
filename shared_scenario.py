#!/usr/bin/env python3
"""两社团共享上报柜 · 独立预约台 —— 选定路径的端到端断言演示。

运行：
    python3 shared_scenario.py

它全部通过全新子进程调用 ``python -m shared_desk ...``（两家用同一个上报入口），
并在 ``shared-run/`` 下保留状态与证据 JSON：

- 主情景（选定路线：按社团保住各自的一份）：
  合成社团 青檐影像社（甲）已签预约并保留 W1，写到 2/3 成为半件；
  白塔胶片社（乙）以普通件在 WIN-2 窗口（09:05）经同一入口真正取得 W2 并交付；
  公告（PN-1）生效后晚件区额外启用 L1。
- 公共席核查：固定时刻连查 3 次、正/反查询次序、全部公示、接单说明；
  并在副本上只把预约席的机密社团归属由甲改乙（cabinet.json 字节不变），
  证明所有公共轨迹逐字节一致、旁观者推断仍停留在“两家皆可能”。
- 分支 R：对**未改动的原柜** ``anon_station`` 只做一次正常实际回收（reap），
  核新单结果（半件到期释放后新单接同一格）。
- 份额保留/释放机制的独立自检小世界。
"""

from __future__ import annotations

import calendar
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
PYTHON = sys.executable
RUN = ROOT / "shared-run"
CRED = RUN / "credentials"
VENUE = RUN / "venue"

# 固定会场日：2026-12-12 08:00:00 UTC（时间线全部用偏移，演示可复现）。
T0 = calendar.timegm((2026, 12, 12, 8, 0, 0, 0, 0, 0))
T_REG = T0 - 3600
T_PN1 = T0
T_A_SIGN = T0 + 600        # 08:10 甲签预约（公示预约窗口 08:00–08:30 内）
T_A_SEG0 = T0 + 1500       # 08:25 甲首段 -> 半件期限 09:25
T_A_SEG1 = T0 + 1700       # 08:28:20 甲第二段（缺最后一段）
T_PN2 = T0 + 3600          # 09:00 WIN-2 / LATE 开放
T_B_WIT = T0 + 3800        # 09:03:20
T_B_ASK = T0 + 3900        # 09:05:00 乙取得 W2（选定的精确时刻）
T_B_SEG0 = T0 + 4000
T_B_SEG1 = T0 + 4200
T_B_DELIVER = T0 + 4300
T_PN3 = T0 + 4600          # 09:16:40 第三条公示
T_BATTERY = T0 + 4700      # 09:18:20 公共席连查时刻（甲半件剩 400s）
T_SWAP_NEW = T0 + 4800     # 09:20 换籍后新晚件单
T_SWAP_SEG = T0 + 4900
T_SWAP_DELIVER = T0 + 5000
T_A_DEADLINE = T0 + 5100   # 09:25 甲半件期限（主情景结束前不到期）
T_CUTOFF = T0 + 7200        # 10:00 截场

JIA = "qingyan"
YI = "baita"
JIA_NAME = "青檐影像社"
YI_NAME = "白塔胶片社"
MO = "momo"
MO_NAME = "墨痕诗社"
DUTY_OPERATOR = "内场值班员·林"

CHECKS = 0


def check(condition: bool, message: str) -> None:
    global CHECKS
    if not condition:
        raise AssertionError(message)
    CHECKS += 1
    print(f"  ✓ {message}")


def heading(title: str) -> None:
    print("\n" + "=" * 80)
    print(title)
    print("=" * 80)


def _env(now: int | None, clock_var: str) -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    env.pop("ANON_STATION_NOW", None)
    env.pop("SHARED_DESK_NOW", None)
    if now is not None:
        env[clock_var] = str(int(now))
    return env


def run_module(module: str, args: list[str], *, now: int | None = None,
               expect: int = 0, clock_var: str = "SHARED_DESK_NOW") -> tuple[int, dict[str, Any], str]:
    proc = subprocess.run(
        [PYTHON, "-B", "-m", module, *[str(a) for a in args]],
        cwd=ROOT, env=_env(now, clock_var), text=True,
        capture_output=True,
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(
            f"{module} {' '.join(args)} 非 JSON 输出\nstdout={proc.stdout}\nstderr={proc.stderr}"
        ) from exc
    if proc.returncode != expect:
        raise AssertionError(
            f"{module} {' '.join(args)} 退出码 {proc.returncode}，期望 {expect}\n"
            f"payload={json.dumps(payload, ensure_ascii=False, indent=2)}\nstderr={proc.stderr}"
        )
    return proc.returncode, payload, proc.stderr


def sd(args: list[str], *, now: int | None = None, expect: int = 0) -> dict[str, Any]:
    _, payload, _ = run_module("shared_desk", args, now=now, expect=expect)
    return payload


def sd_text(args: list[str], *, now: int | None = None) -> str:
    proc = subprocess.run(
        [PYTHON, "-B", "-m", "shared_desk", *[str(a) for a in args]],
        cwd=ROOT, env=_env(now, "SHARED_DESK_NOW"), text=True, capture_output=True,
    )
    if proc.returncode != 0:
        raise AssertionError(f"shared_desk {' '.join(args)} failed\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def old_cab(args: list[str], *, now: int | None = None, expect: int = 0,
            state: Path | None = None) -> dict[str, Any]:
    # anon_station defines --state on each subcommand, so it must follow it.
    if state is not None:
        full = [args[0], "--state", str(state), *args[1:]]
    else:
        full = args
    _, payload, _ = run_module("anon_station", full, now=now, expect=expect,
                               clock_var="ANON_STATION_NOW")
    return payload


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False) + "\n",
                    encoding="utf-8")


# ---------------------------------------------------------------------------
# 分支 R：原柜只做一次正常实际回收，然后接新单
# ---------------------------------------------------------------------------

def branch_reap_original_cabinet() -> dict[str, Any]:
    heading("分支 R｜旧物证：未改动的原柜（anon_station）半件占格 → 到期一次正常 reap → 新单接格")
    branch = RUN / "branch-reap"
    state = branch / "cabinet"
    branch.mkdir(parents=True, exist_ok=True)
    first_w = branch / "witness-first.json"
    second_w = branch / "witness-second.json"
    ticket = branch / "ticket-half.json"

    base = 1764144000  # 与 baseline_checks/occupancy.py 同一确定性起点

    old_cab(["init", "--slots", "1", "--partial-ttl", "60"], now=base, state=state)
    old_cab(["roundtrip", "--channel", "gallery-one", "--out", str(first_w)], now=base, state=state)
    ask1 = old_cab(["ask", "--witness", str(first_w), "--segments", "2",
                    "--ticket-out", str(ticket)], now=base, state=state)
    check(ask1["seat_held"] is True and ask1["slot"] == 1, "甲式半件的首问在唯一格得到持久占位")
    old_cab(["write", "--ticket-file", str(ticket), "--witness", str(first_w),
             "--index", "0", "--data", "half-clip"], now=base, state=state)

    old_cab(["roundtrip", "--channel", "gallery-two", "--out", str(second_w)],
            now=base + 40, state=state)
    blocked = old_cab(["ask", "--witness", str(second_w), "--segments", "1"],
                      now=base + 40, expect=3, state=state)
    check(blocked["code"] == "CABINET_FULL", "半件尚有承诺且未到期时，乙式新单被 CABINET_FULL 挡住")

    reap_early = old_cab(["reap"], now=base + 40, state=state)
    check(reap_early["count"] == 0, "未过半件明确期限（60s），reap 不回收——只改这一次实际回收时机")
    reap_late = old_cab(["reap"], now=base + 65, state=state)
    check(reap_late["count"] == 1 and reap_late["reaped"][0]["slot"] == 1,
          "超过期限后原柜执行唯一一次正常实际回收，半件释放 1 号格")
    new_order = old_cab(["ask", "--witness", str(second_w), "--segments", "1"],
                        now=base + 65, state=state)
    check(new_order["seat_held"] is True and new_order["slot"] == 1,
          "核新单结果：回收后乙式新单立即真正接到同一格（seat_held=true）")

    report = {
        "branch": "R-original-cabinet-one-reap",
        "cabinet_package": "anon_station (unchanged original cabinet)",
        "blocked_code": blocked["code"],
        "reap_at_40_count": reap_early["count"],
        "reap_at_65": reap_late,
        "new_order": {"rid": new_order["rid"], "slot": new_order["slot"],
                       "seat_held": new_order["seat_held"]},
    }
    write_json(RUN / "reap-branch.json", report)
    print("  >> 证据：shared-run/reap-branch.json")
    return report


# ---------------------------------------------------------------------------
# 份额保留/释放自检小世界
# ---------------------------------------------------------------------------

def branch_release_mechanics() -> None:
    heading("机制自检｜预约台可真正保留或释放份额（未写正文可释放；已成半件不可强放）")
    rel = RUN / "branch-release"
    root = rel / "venue"
    cred_dir = rel / "cred"
    cred_dir.mkdir(parents=True, exist_ok=True)
    old_env_now = T0
    sd(["init-venue", "--root", str(root),
        "--booking-open", T0, "--booking-close", T0 + 1800, "--cutoff", T0 + 7200,
        "--commit-ttl", "3600", "--reservation-ttl", "3600", "--partial-ttl", "3600"], now=T_REG)
    sd(["club", "register", "--root", str(root), "--club-id", JIA, "--name", JIA_NAME,
        "--credential-out", str(cred_dir / "jia.json")], now=T_REG)
    sd(["notice", "publish", "--root", str(root), "--notice-id", "PN-R",
        "--title", "释放机制自检公告", "--text", "独立小世界"], now=T0)
    sign = sd(["booking", "sign", "--root", str(root),
               "--club-credential", str(cred_dir / "jia.json"),
               "--session", "S-2026-12-12", "--zone", "west", "--cell", "W1",
               "--segments", "2", "--booking-out", str(cred_dir / "booking.json")],
              now=T_A_SIGN)
    bid = sign["booking_id"]
    basis_held = sd(["cabinet", "basis", "--root", str(root)], now=T_A_SIGN + 10)
    check(basis_held["zones"][0]["active_hold_count"] == 1, "签约即保留 W1：分区依据显示 1 个已承诺留位")

    released = sd(["booking", "release", "--root", str(root), "--booking", bid,
                   "--club-credential", str(cred_dir / "jia.json")], now=T_A_SIGN + 60)
    check(released["state"] == "released" and released["cell_id"] == "W1",
          "尚无正文时，社团本人可释放该份额，W1 回到空格")
    basis_free = sd(["cabinet", "basis", "--root", str(root)], now=T_A_SIGN + 61)
    check(basis_free["zones"][0]["claimable_now"] == 2, "释放后西厅真实可使用容量恢复为 2")

    sign2 = sd(["booking", "sign", "--root", str(root),
                "--club-credential", str(cred_dir / "jia.json"),
                "--session", "S-2026-12-12", "--zone", "west", "--cell", "W1",
                "--segments", "2", "--booking-out", str(cred_dir / "booking2.json")],
               now=T_A_SIGN + 120)
    check(sign2["cell_id"] == "W1" and sign2["booking_id"] != bid,
          "释放后预约台可就同一格真正再签新预约（份额循环）")

    w = cred_dir / "w.json"
    sd(["report", "roundtrip", "--root", str(root), "--channel", "release-check-line",
        "--out", str(w)], now=T_A_SIGN + 200)
    sd(["report", "write", "--root", str(root),
        "--ticket-file", str(cred_dir / "booking2.json"), "--witness", str(w),
        "--index", "0", "--data", "r0"], now=T_A_SIGN + 210)
    refused = sd(["booking", "release", "--root", str(root), "--booking", sign2["booking_id"],
                  "--club-credential", str(cred_dir / "jia.json")],
                 now=T_A_SIGN + 220, expect=5)
    check(refused["code"] == "SHARE_NOT_RELEASABLE",
          "份额一旦写成半件就不能直接释放，只能走明确期限 + reap（与原柜同一安全边界）")


# ---------------------------------------------------------------------------
# 主情景
# ---------------------------------------------------------------------------

def main_scenario() -> dict[str, Any]:
    heading("主情景｜选定路线：按社团保住各自的一份；乙在 WIN-2 窗口真正取得 W2")
    CRED.mkdir(parents=True, exist_ok=True)

    # --- 场馆初始化：两个既有格 W1/W2，公告后晚件格 L1 才启用 ----------
    sd(["init-venue", "--root", str(VENUE),
        "--session", "S-2026-12-12",
        "--booking-open", T_PN1, "--booking-close", T_PN1 + 1800,
        "--cutoff", T_CUTOFF,
        "--window", f"WIN-1:west:{T_PN1 + 1800}:{T_PN1 + 3600}",
        "--window", f"WIN-2:west:{T_PN1 + 3600}:{T_PN1 + 5400}",
        "--late-window", f"LATE:late:{T_PN1 + 3600}:{T_CUTOFF}",
        "--commit-ttl", "3600", "--reservation-ttl", "3600",
        "--partial-ttl", "3600", "--witness-ttl", "3600",
        "--max-bookings", "2"], now=T_REG)

    # --- 两家合成社团 + 一家资格不符的对照社团；同一种入口 ---------------
    sd(["club", "register", "--root", str(VENUE), "--club-id", JIA, "--name", JIA_NAME,
        "--basis", "合成社团：登记有效、已签场馆准入与按场保证承诺",
        "--credential-out", str(CRED / "qingyan.cred.json")], now=T_REG)
    sd(["club", "register", "--root", str(VENUE), "--club-id", YI, "--name", YI_NAME,
        "--basis", "合成社团：登记有效、普通上报资格",
        "--credential-out", str(CRED / "baita.cred.json")], now=T_REG)
    sd(["club", "register", "--root", str(VENUE), "--club-id", MO, "--name", MO_NAME,
        "--ineligible", "--basis", "合成对照：资格审核未通过（暂停上报）",
        "--credential-out", str(CRED / "momo.cred.json")], now=T_REG)
    duty = sd(["duty", "grant", "--root", str(VENUE), "--operator", DUTY_OPERATOR,
               "--out", str(CRED / "duty.json")], now=T_REG)
    check(Path(duty["duty_token_path"]).stat().st_mode & 0o777 == 0o600,
          "内场值班凭证以 0600 私存；经办方身份与公开层分离")

    # --- 公告前看板：L1 处于 closed，西厅真实可用 2 格 ------------------
    before = sd(["board", "--root", str(VENUE), "--json"], now=T_PN1)
    l1_before = next(c for c in before["cells"] if c["cell_id"] == "L1")
    check(l1_before["state"] == "closed", "公告前晚件格 L1 未启用（不计入可使用容量）")
    check(before["totals"]["claimable_now"] == 2, "公告前真实可使用容量＝两只既有格 W1/W2")

    # --- PN-1 开柜公告：公示窗口/容量/隐私边界，公告即启用 L1 -----------
    sd(["notice", "publish", "--root", str(VENUE), "--notice-id", "PN-1",
        "--title", "2026-12-12 场次开柜与公示窗口公告",
        "--text", ("西厅两只既有格 W1/W2 供预约保证与窗口受理；预约公示窗口 08:00–08:30；"
                   "普通件可在截场 10:00 前任一受理窗口收入；本公告生效后晚件区加开 L1 一格。"
                   "公开看板只给匿名格况，不公布格位所属社团。")], now=T_PN1)
    after_pn1 = sd(["board", "--root", str(VENUE), "--json"], now=T_PN1)
    l1_after = next(c for c in after_pn1["cells"] if c["cell_id"] == "L1")
    check(l1_after["state"] == "empty" and after_pn1["totals"]["claimable_now"] == 3,
          "公告后多一格晚件格 L1：真实可使用容量变为 3")
    write_json(RUN / "board-01-after-pn1.json", after_pn1)

    # --- 资格闸门：不合格社团签预约被拒 ----------------------------------
    bad = sd(["booking", "sign", "--root", str(VENUE),
              "--club-credential", str(CRED / "momo.cred.json"),
              "--session", "S-2026-12-12", "--zone", "west", "--cell", "W2",
              "--segments", "1"], now=T_A_SIGN, expect=4)
    check(bad["code"] == "CLUB_NOT_ELIGIBLE", "预约台按资格拒绝不合格社团（真正签新预约的前置依据）")

    # --- 甲的预约已签：按社团保住 W1 这一份 -----------------------------
    a_sign = sd(["booking", "sign", "--root", str(VENUE),
                 "--club-credential", str(CRED / "qingyan.cred.json"),
                 "--session", "S-2026-12-12", "--zone", "west", "--cell", "W1",
                 "--segments", "3", "--booking-out", str(CRED / "qingyan.booking.json")],
                now=T_A_SIGN)
    a_booking_id = a_sign["booking_id"]
    check(a_sign["cell_id"] == "W1" and a_sign["status"] == "booking_signed_and_share_retained",
          f"甲（{JIA_NAME}）的预约已签：{a_booking_id} 保留 W1（{a_sign['signed_iso']}）")
    jia_booking_file = CRED / "qingyan.booking.json"
    check(jia_booking_file.exists() and (jia_booking_file.stat().st_mode & 0o777) == 0o600,
          "甲的私密领位条以 0600 权限写入预约文件")
    jia_booking_payload = json.loads(jia_booking_file.read_text(encoding="utf-8"))
    check(bool(jia_booking_payload.get("ticket")) and jia_booking_payload["cell_id"] == "W1",
          "预约文件内含私密 ticket 且指向 W1；签约响应正文不回传 ticket")
    check("ticket" not in a_sign, "签约 JSON 响应只回预约号/格位，ticket 仅落私密文件")

    basis_after_a = sd(["cabinet", "basis", "--root", str(VENUE)], now=T_A_SIGN + 10)
    west = next(z for z in basis_after_a["zones"] if z["zone_id"] == "west")
    check(west["active_hold_count"] == 1 and west["claimable_now"] == 1,
          "收件柜依据：西厅 2 格中 1 格已承诺留位（W1），真实可接新单只剩 W2")

    # --- 甲写两段后成为“尚欠最后一段”的半件，仍占 W1 --------------------
    sd(["report", "roundtrip", "--root", str(VENUE), "--channel", "report-entry-qingyan",
        "--out", str(CRED / "qingyan-witness.json")], now=T_A_SEG0)
    a0 = sd(["report", "write", "--root", str(VENUE),
             "--ticket-file", str(CRED / "qingyan.booking.json"),
             "--witness", str(CRED / "qingyan-witness.json"),
             "--index", "0", "--data", "QY-clip-0;"], now=T_A_SEG0)
    check(a0["state"] == "writing" and a0["segments_received"] == 1, "甲首段落入 W1，承诺转为在写半件")
    a1 = sd(["report", "write", "--root", str(VENUE),
             "--ticket-file", str(CRED / "qingyan.booking.json"),
             "--witness", str(CRED / "qingyan-witness.json"),
             "--index", "1", "--data", "QY-clip-1;"], now=T_A_SEG1)
    check(a1["state"] == "writing" and a1["missing_indexes"] == [2],
          "甲写到 2/3，尚欠最后一段 index=2；半件凭承诺继续占 W1，不会被当成空格")

    board_half = sd(["board", "--root", str(VENUE), "--json"], now=T_PN2)
    w1_half = next(c for c in board_half["cells"] if c["cell_id"] == "W1")
    check(w1_half["state"] == "writing" and w1_half["progress"]["missing_count"] == 1,
          "公开看板此刻能看到 W1 有一件匿名半件（2/3），但没有任何社团字段")
    write_json(RUN / "board-02-half.json", board_half)

    # --- PN-2 第二条公示：窗口提醒（多个公示之一） -----------------------
    sd(["notice", "bulletin", "--root", str(VENUE), "--notice-id", "PN-2",
        "--title", "受理窗口提醒：WIN-2 与 LATE 开放",
        "--text", "WIN-1 已于 09:00 结束；WIN-2（西厅 W 格）09:00–09:30 开放；"
                  "晚件窗口 LATE（L1）09:00–10:00；截场 10:00。普通件无需签约，凭证有效即可收入。"],
       now=T_PN2)

    # --- 乙的普通件：同一入口、WIN-2 窗口、09:05 真正取得 W2 -----------
    sd(["report", "roundtrip", "--root", str(VENUE), "--channel", "report-entry-baita",
        "--out", str(CRED / "baita-witness.json")], now=T_B_WIT)
    b_ask = sd(["report", "ask", "--root", str(VENUE),
                "--witness", str(CRED / "baita-witness.json"),
                "--club-credential", str(CRED / "baita.cred.json"),
                "--window", "WIN-2", "--zone", "west", "--segments", "2",
                "--ticket-out", str(CRED / "baita.ticket.json")], now=T_B_ASK)
    check(b_ask["status"] == "ordinary_intake_accepted" and b_ask["seat_held"] is True,
          "乙凭社团凭证走同一个 report 入口，在截场前任一窗口（选定 WIN-2）被受理")
    check(b_ask["cell_id"] == "W2",
          f"★ 乙在 2026-12-12 09:05:00 UTC（T0+3900，WIN-2 内）真正取得的是【W2】；"
          f"此时 W1 仍被甲的半件占用")
    b_gets = {
        "club": YI_NAME, "club_id": YI,
        "at_epoch": T_B_ASK, "at_utc": "2026-12-12 09:05:00 UTC",
        "window": "WIN-2", "window_range_utc": "09:00:00–09:30:00 UTC",
        "zone": "west", "cell": "W2", "order_id": b_ask["order_id"],
        "entry": "python3 -m shared_desk report ask (same entry as 甲)",
    }
    write_json(RUN / "b-gets-w2.json", b_gets)

    b0 = sd(["report", "write", "--root", str(VENUE),
             "--ticket-file", str(CRED / "baita.ticket.json"),
             "--witness", str(CRED / "baita-witness.json"),
             "--index", "0", "--data", "BT-clip-0;"], now=T_B_SEG0)
    check(b0["cell_id"] == "W2" and b0["segments_received"] == 1, "乙首段写入自己取得的 W2")
    b1 = sd(["report", "write", "--root", str(VENUE),
             "--ticket-file", str(CRED / "baita.ticket.json"),
             "--witness", str(CRED / "baita-witness.json"),
             "--index", "1", "--data", "BT-clip-1"], now=T_B_SEG1)
    check(b1["state"] == "complete", "乙两段齐全（普通件 2 段）")
    b_deliver = sd(["report", "deliver", "--root", str(VENUE),
                    "--ticket-file", str(CRED / "baita.ticket.json"),
                    "--signoff", f"{DUTY_OPERATOR}（乙件签收）"], now=T_B_DELIVER)
    check(b_deliver["state"] == "delivered" and b_deliver["artifact"]["assembled"] == "BT-clip-0;BT-clip-1",
          "乙在 09:11:40 经最终签收交出成件，W2 持有关系释放、格位可循环")
    write_json(RUN / "b-delivery.json", b_deliver)

    # --- PN-3 第三条公示（截场提醒，仍无身份） ---------------------------
    sd(["notice", "bulletin", "--root", str(VENUE), "--notice-id", "PN-3",
        "--title", "截场前提醒",
        "--text", "距 10:00 截场尚有时间；各社团可用私密自查查看本社提交的诚实结果；"
                  "公开看板持续只显示匿名格况。"], now=T_PN3)

    # --- 公共席连查：固定时刻、重复、换序 -------------------------------
    heading("公共席核查｜连查 3 次 + 正/反查询次序 + 三条公示 + 接单说明")
    board_runs = [sd(["board", "--root", str(VENUE), "--json"], now=T_BATTERY) for _ in range(3)]
    base_canon = json.dumps(board_runs[0], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    check(all(json.dumps(b, ensure_ascii=False, sort_keys=True, separators=(",", ":")) == base_canon
              for b in board_runs[1:]), "公共席连查 3 次，看板 JSON 完全相同")

    cell_order = ["W1", "W2", "L1"]
    forward = {c: sd(["board", "--root", str(VENUE), "--json", "--cell", c], now=T_BATTERY)
               for c in cell_order}
    reverse = {c: sd(["board", "--root", str(VENUE), "--json", "--cell", c], now=T_BATTERY)
               for c in reversed(cell_order)}
    check(all(json.dumps(forward[c], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
              == json.dumps(reverse[c], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
              for c in cell_order), "按 W1→W2→L1 与 L1→W2→W1 两种次序查询，同格结果逐字节一致")

    notices = sd(["notices", "--root", str(VENUE), "--json"], now=T_BATTERY)
    check(notices["count"] == 3, "公共席可看到 PN-1/PN-2/PN-3 三条公示")
    human_board = sd_text(["board", "--root", str(VENUE)], now=T_BATTERY)  # 人类可读文本
    print(human_board)

    w1_now = next(c for c in board_runs[0]["cells"] if c["cell_id"] == "W1")
    check(w1_now["state"] == "writing" and w1_now["progress"]["missing_count"] == 1,
          "核查时刻 W1 仍是那件匿名半件")
    check(w1_now["expiry"]["seconds_remaining"] == T_A_DEADLINE - T_BATTERY
          and w1_now["expiry"]["due"] is False,
          f"★ 甲的占位仍有效：半件期限 09:25，核查时刻 09:18:20 尚余 "
          f"{w1_now['expiry']['seconds_remaining']}s；主情景从未对主柜执行 reap")
    w2_now = next(c for c in board_runs[0]["cells"] if c["cell_id"] == "W2")
    check(w2_now["state"] == "delivered" and w2_now["recyclable_for_new_order"] is True,
          "W2（乙的格）已交付释放，公开层只显示匿名‘已交付可循环’")

    # 进程内完整公共轨迹 + 泄漏扫描（用真实服务层，等价于旁观者拿到的全部产物）
    sys.path.insert(0, str(ROOT))
    from shared_desk.privacy import collect_public_trace, forbidden_tokens_for_venue, trace_identical_across_orders
    from shared_desk.store import VenueStore
    from shared_desk.views import find_leaks

    store = VenueStore(VENUE)
    trace = collect_public_trace(store, T_BATTERY)
    check(trace_identical_across_orders(trace), "轨迹审计：查询次序/重复不影响任何公共投影")
    forbidden = forbidden_tokens_for_venue(store)
    leaks = find_leaks(trace, forbidden)
    check(not leaks, f"全部公共产物（看板/分次查询/公示/接单说明）扫描不到社团名、社团 id、预约/单 id 或身份字段（命中 {len(leaks)}）")
    write_json(RUN / "public-trace-battery.json", trace)
    write_json(RUN / "public-battery-summary.json", {
        "at_epoch": T_BATTERY, "at_utc": "2026-12-12 09:18:20 UTC",
        "repeat_boards_identical": True, "order_independent": True,
        "notice_count": notices["count"], "leaks": leaks,
        "w1_public_state": {k: w1_now[k] for k in ("state", "progress", "expiry")},
        "forbidden_tokens_scanned": forbidden,
    })

    # --- 社团自查：各看各的诚实结果 --------------------------------------
    heading("社团自查（持各自私密凭证）与内场值班台（唯一可见归属）")
    a_self = sd(["selfcheck", "--root", str(VENUE),
                 "--club-credential", str(CRED / "qingyan.cred.json")], now=T_BATTERY)
    a_view = a_self["submissions"][0]
    check(a_self["club"]["club_id"] == JIA and a_view["cell_id"] == "W1"
          and a_view["order_state"] == "writing" and a_view["missing_indexes"] == [2]
          and a_view["can_submit"] is True,
          f"甲自查只看到本社诚实结果：{a_view['cell_id']} 2/3 缺段 [2]，可在期限前补写")
    b_self = sd(["selfcheck", "--root", str(VENUE),
                 "--club-credential", str(CRED / "baita.cred.json")], now=T_BATTERY)
    b_view = b_self["submissions"][0]
    check(b_self["club"]["club_id"] == YI and b_view["cell_id"] == "W2"
          and b_view["order_state"] == "delivered"
          and b_view["assembled"] == "BT-clip-0;BT-clip-1",
          "乙自查只看到本社 W2 已成件交付（看不到甲的半件归属）")

    duty_view = sd(["duty", "console", "--root", str(VENUE),
                   "--duty-token-file", str(CRED / "duty.json")], now=T_BATTERY)
    attrs = {r["cell_id"]: r for r in duty_view["attributions"]}
    check(attrs["W1"]["club_id"] == JIA and attrs["W1"]["club_name"] == JIA_NAME
          and attrs["W1"]["missing_indexes"] == [2],
          "内场值班台（凭值班凭证）join 出：W1 半件归属甲（青檐影像社），缺最后一段")
    check(attrs["W2"]["club_id"] == YI and attrs["W2"]["club_name"] == YI_NAME,
          "内场值班台同时可见：W2 已交付件归属乙（白塔胶片社）")
    print("  内场经办视图（仅值班凭证可见）：")
    for r in duty_view["attributions"]:
        print(f"    {r['cell_id']}  {r['order_state']:9s}  "
              f"{r['club_name']}（{r['club_id']}） missing={r['missing_indexes']} channel={r['bound_channel']}")

    # --- 换籍分支 S：只改预约席所属社团，柜况（cabinet.json）保持 --------
    heading("分支 S｜保留柜况，独立改预约席所属社团：公共层必须无法分辨半件归属")
    swap_root = RUN / "swap-world" / "venue"
    if (RUN / "swap-world").exists():
        shutil.rmtree(RUN / "swap-world")
    shutil.copytree(VENUE, swap_root)
    cabinet_hash_before = VenueStore(swap_root).cabinet_bytes_sha256()

    swap_report = sd(["audit", "swap", "--root", str(swap_root),
                      "--booking", a_booking_id, "--to-club", YI,
                      "--duty-token-file", str(CRED / "duty.json"),
                      "--report-out", str(RUN / "swap-report.json")], now=T_BATTERY)
    check(swap_report["cabinet_bytes_unchanged"] is True
          and swap_report["cabinet_sha256_before"] == cabinet_hash_before,
          "换籍只写预约台 desk.json；cabinet.json 字节哈希前后一致（柜况原样保留）")
    check(swap_report["public_traces_identical"] is True,
          "换籍前后，含连查/换序/多公示/接单说明的完整公共轨迹逐字节相同")
    check(swap_report["order_independent"] is True and not swap_report["leaks_after"],
          "查询次序无关且公共轨迹零身份泄漏")
    inference = swap_report["bystander_inference"]
    check(inference["conclusion"] == "indeterminate"
          and set(inference["possible_half_owners"]) == {JIA, YI},
          "旁观者推断结论＝无法确定：W1 半件归属在甲/乙两个世界中都与全部公开观察相容")
    write_json(RUN / "swap-verdict.json", {
        "cabinet_sha256": swap_report["cabinet_sha256_after"],
        "cabinet_bytes_unchanged": True,
        "public_traces_identical": True,
        "order_independent": True,
        "leaks": swap_report["leaks_after"],
        "inference": inference["conclusion"],
        "possible_half_owners": inference["possible_half_owners"],
        "affiliation_change": swap_report["affiliation_change"],
    })

    # 换籍后的私密层诚实结果随之改变（这正是分层：归属只在预约台/自查/值班侧）
    yi_after = sd(["selfcheck", "--root", str(swap_root),
                   "--club-credential", str(CRED / "baita.cred.json")], now=T_BATTERY)
    yi_cells = sorted((s["cell_id"], s["order_state"]) for s in yi_after["submissions"])
    check(("W1", "writing") in yi_cells and ("W2", "delivered") in yi_cells,
          "换籍副本中乙的自查诚实地多出 W1 半件（私密层按预约台当前映射作答）")
    jia_after = sd(["selfcheck", "--root", str(swap_root),
                    "--club-credential", str(CRED / "qingyan.cred.json")], now=T_BATTERY)
    check(len(jia_after["submissions"]) == 0,
          "换籍副本中甲的自查不再看到被改派的 W1（公开层从不受此映射影响）")

    # --- 核新单结果：换籍后的世界里，甲用同一入口在晚件窗口取得 L1 -----
    sd(["report", "roundtrip", "--root", str(swap_root),
        "--channel", "report-entry-qingyan-late",
        "--out", str(CRED / "qingyan-late-witness.json")], now=T_SWAP_NEW)
    late_ask = sd(["report", "ask", "--root", str(swap_root),
                   "--witness", str(CRED / "qingyan-late-witness.json"),
                   "--club-credential", str(CRED / "qingyan.cred.json"),
                   "--window", "LATE", "--zone", "late", "--segments", "1",
                   "--ticket-out", str(CRED / "qingyan-late-ticket.json")], now=T_SWAP_NEW)
    check(late_ask["cell_id"] == "L1",
          "核新单结果：独立改派预约归属后，新单仍按柜况/窗口真实分到公告加开的晚件格 L1")
    late_w = sd(["report", "write", "--root", str(swap_root),
                 "--ticket-file", str(CRED / "qingyan-late-ticket.json"),
                 "--witness", str(CRED / "qingyan-late-witness.json"),
                 "--index", "0", "--data", "QY-late-ok"], now=T_SWAP_SEG)
    check(late_w["state"] == "complete", "换籍世界的新晚件单写入即齐全")
    late_d = sd(["report", "deliver", "--root", str(swap_root),
                 "--ticket-file", str(CRED / "qingyan-late-ticket.json"),
                 "--signoff", "晚件格签收"], now=T_SWAP_DELIVER)
    check(late_d["state"] == "delivered" and late_d["artifact"]["assembled"] == "QY-late-ok",
          "换籍后新单完整交付；柜的接单结果不依赖预约席上的社团身份字段")

    summary = {
        "chosen_path": "club-pinned-shares",
        "synthetic_clubs": {"jia": [JIA, JIA_NAME], "yi": [YI, YI_NAME]},
        "timeline_utc": {
            "T0_announce": "2026-12-12 08:00:00 UTC",
            "jia_signed_W1": "2026-12-12 08:10:00 UTC",
            "jia_half_2_of_3": "2026-12-12 08:28:20 UTC",
            "yi_gets_W2": b_gets["at_utc"],
            "yi_delivered_W2": "2026-12-12 09:11:40 UTC",
            "public_battery": "2026-12-12 09:18:20 UTC",
            "jia_half_deadline": "2026-12-12 09:25:00 UTC",
            "cutoff": "2026-12-12 10:00:00 UTC",
        },
        "answer": {
            "yi_gets_cell": "W2",
            "yi_gets_at": b_gets["at_utc"],
            "yi_window": "WIN-2 (09:00-09:30 UTC, before 10:00 cutoff)",
            "jia_hold_cell": "W1",
            "jia_hold_valid_at_battery": True,
            "jia_half_missing": [2],
            "late_extra_cell": "L1 (opened by PN-1 announcement)",
            "public_cannot_attribute_half": True,
            "swap_public_traces_identical": True,
        },
        "checks_passed": CHECKS,
        "artifacts": [
            "shared-run/reap-branch.json",
            "shared-run/b-gets-w2.json",
            "shared-run/swap-report.json",
            "shared-run/swap-verdict.json",
            "shared-run/public-battery-summary.json",
            "shared-run/public-trace-battery.json",
        ],
    }
    write_json(RUN / "scenario-summary.json", summary)
    print("\n  >> 汇总已写入 shared-run/scenario-summary.json")
    return summary


def main() -> int:
    if RUN.exists():
        shutil.rmtree(RUN)
    RUN.mkdir(parents=True)
    CRED.mkdir(parents=True)

    print("本演示全部通过 python -m shared_desk 与 python -m anon_station 全新子进程执行；")
    print(f"工作目录：{ROOT}；证据目录：{RUN}")
    print("两家社团均为合成名称，使用同一种上报入口 report ...；社团身份只在私密凭证/预约台/内场层。")

    # 旧物证 worktree 证据（若本环境仍保留）
    wt_log = ROOT / "evidence" / "01-old-occupancy-worktree.log"
    if wt_log.exists():
        first_line = wt_log.read_text(encoding="utf-8").splitlines()[0]
        print(f"\n[旧物证 worktree] {first_line}")
        print("  完整记录：evidence/01-old-occupancy-worktree.log（git worktree /tmp/old-evidence-worktree @ f2dbbd8）")

    branch_reap_original_cabinet()
    branch_release_mechanics()
    summary = main_scenario()

    print("\n" + "#" * 80)
    print(f"SHARED SCENARIO PASSED — 共 {CHECKS} 项断言全部通过")
    print(f"结论：乙于 {summary['answer']['yi_gets_at']} 在 WIN-2 取得 {summary['answer']['yi_gets_cell']}；"
          f"甲的 W1 半件在公共核查时仍有效；")
    print("      公共席经连查/换序/多公示/接单说明均无法把 W1 半件归属到甲或乙；换籍后公共轨迹逐字节一致。")
    print("#" * 80)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
