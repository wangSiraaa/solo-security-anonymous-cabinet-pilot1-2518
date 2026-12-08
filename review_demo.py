#!/usr/bin/env python3
"""End-to-end review-desk demonstration over a genuinely delivered intake cabinet.

Run:  python3 review_demo.py

Every step is a fresh ``python -m ...`` process against local JSON state:
first the upload cabinet (anon_station) delivers real items, then the review
desk (review_desk) lends, narrows, indexes and pages them.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, List, Optional

ROOT = Path(__file__).resolve().parent
PYTHON = sys.executable

CHECKS = 0


def check(condition: bool, message: str) -> None:
    global CHECKS
    if not condition:
        raise AssertionError(message)
    CHECKS += 1
    print(f"  ✓ {message}")


def heading(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def run(module: str, state_flag: str, state: Path, command: str, *args: Any,
        expect: int = 0) -> dict[str, Any]:
    proc = subprocess.run(
        [PYTHON, "-m", module, command, state_flag, str(state),
         *[str(a) for a in args]],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)},
        text=True, capture_output=True,
    )
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise AssertionError(f"{command} non-JSON: {proc.stdout}\n{proc.stderr}") from exc
    if proc.returncode != expect:
        raise AssertionError(
            f"{module} {command} exit {proc.returncode}, expected {expect}\n"
            f"payload={json.dumps(payload, ensure_ascii=False, indent=2)}\nstderr={proc.stderr}"
        )
    return payload


def intake(command: str, *args: Any, expect: int = 0) -> dict[str, Any]:
    return run("anon_station", "--state", CABINET, command, *args, expect=expect)


def desk(command: str, *args: Any, expect: int = 0) -> dict[str, Any]:
    return run("review_desk", "--desk", DESK, command, *args, expect=expect)


def deliver(tag: str, first_channel: str, segments: List[str],
            migrate_to: Optional[str] = None) -> str:
    witness = WORK / f"w-{tag}.json"
    witness2 = WORK / f"w-{tag}-2.json"
    ticket = WORK / f"t-{tag}.json"
    intake("roundtrip", "--channel", first_channel, "--out", witness)
    intake("ask", "--witness", witness, "--segments", len(segments), "--ticket-out", ticket)
    if migrate_to:  # 半件从新线续传：同一领位条，合法换线关系留痕
        intake("write", "--ticket-file", ticket, "--witness", witness,
               "--index", 0, "--data", segments[0])
        intake("roundtrip", "--channel", migrate_to, "--out", witness2)
        intake("migrate", "--ticket-file", ticket, "--witness", witness2)
        for index, data in enumerate(segments[1:], start=1):
            intake("write", "--ticket-file", ticket, "--witness", witness2,
                   "--index", index, "--data", data)
    else:
        for index, data in enumerate(segments):
            intake("write", "--ticket-file", ticket, "--witness", witness,
                   "--index", index, "--data", data)
    return intake("deliver", "--ticket-file", ticket, "--signoff", f"签收-{tag}")["artifact"]["rid"]


def main() -> int:
    global WORK, CABINET, DESK
    demo_root = ROOT / "review-demo-run"
    if demo_root.exists():
        shutil.rmtree(demo_root)
    demo_root.mkdir(parents=True)
    WORK = demo_root / "private"
    WORK.mkdir()
    CABINET = demo_root / "cabinet"
    DESK = demo_root / "desk"

    heading("第 0 步：柜台实际投递三件影像（其中一件半件换线后续传）")
    intake("init", "--slots", "4")
    rid_a = deliver("A", "line-a", ["A0;", "A1"])
    rid_b = deliver("B", "line-b", ["B0;", "B1;", "B2"])
    rid_c = deliver("C", "line-c", ["C0;"], migrate_to="line-c-new")
    rids = sorted(
        (json.loads(p.read_text()) for p in CABINET.joinpath("deliveries").glob("*.json")),
        key=lambda art: (art["delivered_at"], art["rid"]),
    )
    ordered = [art["rid"] for art in rids]
    check({rid_a, rid_b, rid_c} == set(ordered), "三件均已实际投递，可阅片段只认 deliveries/ 成件")

    heading("第 1 步：检索台建台、两名在场职务上岗")
    desk("desk-init", "--cabinet", CABINET, "--page-size", 2)
    tok_a = WORK / "officer-a.json"
    tok_b = WORK / "officer-b.json"
    desk("register", "--officer", "OF-A", "--name", "外勤甲", "--token-out", tok_a)
    desk("register", "--officer", "OF-B", "--name", "外勤乙", "--token-out", tok_b)

    heading("第 2 步：一名外勤翻完正常件——命中、摘要、分面、页尾提示与后续页")
    com = desk("open-commission", "--token-file", tok_a, "--rids", ",".join(ordered),
               "--purpose", "例行校阅", "--ttl", "3600")["commission_id"]
    page1 = desk("search", "--token-file", tok_a, "--commission", com, "--page-size", 2)
    check([h["rid"] for h in page1["hits"]] == ordered[:2], "首页命中顺序固定（投递时间、单号）")
    check(page1["facets"]["count"] == 3 and page1["facets"]["fragment_count"] == 6,
          "分面给出真实命中数与片段数")
    check(all("data" not in f and "caption" in f and "segment_sha256" in f
              for h in page1["hits"] for f in h["fragments"]),
          "影像以短说明代替，同时保留单号与每段哈希可核")
    cursor = page1["cursor_id"]
    page2 = desk("next-page", "--token-file", tok_a, "--cursor", cursor)
    all_hits = page1["hits"] + page2["hits"]
    lineage = next(h for h in all_hits if h["rid"] == rid_c)["lineage"]
    check(any(e.get("event") == "migrated" and e.get("to_channel") == "line-c-new"
              for e in lineage), "合法换线关系随可阅片段一并呈现")
    check([h["rid"] for h in page2["hits"]] == [ordered[2]], "第二页给出此前承诺的后续页")
    check(page2["has_next_page"] is False and page2["end_of_results_hint"] == "已到本次委托可阅范围的页尾",
          "页尾提示明确，不再虚构下一页")

    heading("第 3 步：缩小柜台外借范围（缩权落在两次翻页之间）")
    fresh = desk("search", "--token-file", tok_a, "--commission", com, "--page-size", 1)
    cursor2 = fresh["cursor_id"]
    desk("narrow", "--token-file", tok_a, "--commission", com,
         "--keep-rids", ",".join(ordered[1:]))
    narrowed_page = desk("next-page", "--token-file", tok_a, "--cursor", cursor2)
    check(narrowed_page["revoked_loans"] == [ordered[0]], "离开的引句被明确吊销并在页内告知")
    check([h["rid"] for h in narrowed_page["hits"]] == [ordered[1]], "连续页位置不乱，只少了被收回的件")
    check(desk("search", "--token-file", tok_a, "--commission", com,
               "--query", ordered[0])["total_hits"] == 0, "新搜索同样翻不出已收窄掉的单号")

    heading("第 4 步：原范围不变，只替换阅卷职务；旧游标失效、新职务沿用承诺")
    desk("replace-officer", "--token-file", tok_a, "--commission", com, "--new-officer", "OF-B")
    denied = desk("next-page", "--token-file", tok_a, "--cursor", cursor2, expect=4)
    check(denied["code"] == "DESK_UNAUTHORIZED", "旧职务拿既有游标再翻页被拒")
    continued = desk("next-page", "--token-file", tok_b, "--cursor", cursor2)
    check([h["rid"] for h in continued["hits"]] == [ordered[2]], "新职务从同一游标继续，范围未变")

    heading("第 5 步：未获许可的片名换词，命中、顺序、页尾提示都不动")
    com_b = desk("open-commission", "--token-file", tok_b, "--rids", ",".join(ordered[1:]),
                 "--ttl", "3600")["commission_id"]

    def snapshot(word: str) -> Any:
        page = desk("search", "--token-file", tok_b, "--commission", com_b,
                    "--query", word, "--page-size", 5)
        return [h["rid"] for h in page["hits"]], page["total_hits"], page["end_of_results_hint"]

    before = snapshot("影像")
    desk("register-alias", "--token-file", tok_b, "--rid", ordered[0], "--alias", "夜莺代号")
    check(snapshot("夜莺代号") == ([], 0, "已到本次委托可阅范围的页尾"),
          "未外借件的新片名一个命中都带不出来")
    check(snapshot("影像") == before, "换词前后命中、顺序、页尾提示完全一致")

    heading("第 6 步：今夜只重排一次索引；额度用尽后旧请求仍确可阅读")
    # A reader is mid-browse on the old index generation when the desk reindexes.
    pre_reindex = desk("search", "--token-file", tok_b, "--commission", com_b, "--page-size", 1)
    first = desk("reindex", "--token-file", tok_b)
    check(first["generation"] == 1, "收窄后的阅卷索引重排一代")
    second = desk("reindex", "--token-file", tok_b, expect=5)
    check(second["code"] == "REINDEX_BUDGET_EXHAUSTED", "第二次重排被预算拒绝")
    drifted = desk("next-page", "--token-file", tok_b,
                   "--cursor", pre_reindex["cursor_id"], expect=5)
    check(drifted["code"] == "CURSOR_INDEX_DRIFT", "跨代游标不混用两套顺序，要求重开检索")
    readable = desk("search", "--token-file", tok_b, "--commission", com_b, "--page-size", 1)
    check([h["rid"] for h in readable["hits"]] == [ordered[1]] and readable["index_generation"] == 1,
          "另一份确可阅读的旧请求用新索引照常服务")

    print("\n" + "#" * 78)
    print(f"REVIEW DEMO PASSED — {CHECKS} 项行为断言全部通过；状态保留在 {demo_root}")
    print("#" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
