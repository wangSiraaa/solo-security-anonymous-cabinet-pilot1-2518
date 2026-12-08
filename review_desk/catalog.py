"""Catalog construction from actually delivered intake artifacts.

Every readable fragment must trace to a real ``delivered`` order in the upload
cabinet.  The desk never trusts a display label it cannot cross-check: the
order's package hash must match the written delivery file, and every channel
change must be a ticket-authorized migration recorded in ``channel_history``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

from anon_station.security import sha256_hex
from anon_station.store import Store

from .errors import DeskConflictError, DeskValidationError

# 影像在本演示里仍是短字符串；这里把它换成可对外展示的短说明（caption），
# 正文片段本身只在校验哈希时读取，不进入检索结果。
SEGMENT_CAPTION = "合成影像短说明 #{index}:{rid}（内容以 package_sha256 为准）"


def _verify_lineage(order: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return only the legal channel chain: reservation plus signed migrations."""

    history = order.get("channel_history") or []
    if not history:
        raise DeskConflictError("order has no channel history", rid=order.get("rid"))
    chain: List[Dict[str, Any]] = []
    expected = history[0].get("channel")
    for event in history:
        kind = event.get("event")
        if kind == "reserved" or kind == "allocated-with-first-segment":
            chain.append(
                {
                    "event": "bound",
                    "channel": event.get("channel"),
                    "at": event.get("at"),
                    "time": event.get("time"),
                }
            )
            expected = event.get("channel")
        elif kind == "migrated":
            if event.get("from_channel") != expected:
                raise DeskConflictError(
                    "channel history is not a contiguous chain",
                    rid=order.get("rid"),
                    expected=expected,
                    got=event.get("from_channel"),
                )
            if event.get("authorization") != "private_ticket_plus_current_signed_witness":
                raise DeskConflictError(
                    "channel change lacks ticket-authorized migration proof",
                    rid=order.get("rid"),
                )
            chain.append(
                {
                    "event": "migrated",
                    "from_channel": event.get("from_channel"),
                    "to_channel": event.get("to_channel"),
                    "at": event.get("at"),
                    "time": event.get("time"),
                }
            )
            expected = event.get("to_channel")
        else:  # unknown history entries are ignored, never silently promoted
            continue
    if order.get("bound_channel") != expected:
        raise DeskConflictError(
            "bound channel disagrees with the verified history",
            rid=order.get("rid"),
            bound=order.get("bound_channel"),
            history_tip=expected,
        )
    return chain


def _read_delivery_artifact(store: Store, order: Dict[str, Any]) -> Dict[str, Any]:
    artifact_path = order.get("artifact_path")
    if not artifact_path or not Path(artifact_path).exists():
        raise DeskConflictError(
            "delivered order is missing its artifact file", rid=order.get("rid")
        )
    import json

    artifact = json.loads(Path(artifact_path).read_text(encoding="utf-8"))
    assembled = "".join(artifact.get("segments", []))
    if sha256_hex(assembled) != order.get("package_sha256"):
        raise DeskConflictError(
            "delivery file does not hash to the recorded package", rid=order.get("rid")
        )
    if artifact.get("sha256") != order.get("package_sha256"):
        raise DeskConflictError(
            "artifact manifest hash disagrees with the intake record", rid=order.get("rid")
        )
    return artifact


def build_catalog(store: Store, alias_register: Dict[str, List[str]] | None = None) -> List[Dict[str, Any]]:
    """One catalog entry per genuinely delivered order, oldest delivery first."""

    alias_register = alias_register or {}
    cabinet = store.read_cabinet()
    entries: List[Dict[str, Any]] = []
    for order in cabinet["orders"].values():
        if order.get("state") != "delivered":
            continue  # 半件/占位/逾期件都不是可阅影像
        artifact = _read_delivery_artifact(store, order)
        lineage = _verify_lineage(order)
        total = int(order["segments_total"])
        captions = [
            SEGMENT_CAPTION.format(index=index, rid=order["rid"])
            for index in range(total)
        ]
        # 片名由柜台登记在案（alias_register）；单号与签收人是天然可核名。
        # 任何检索词都只能命中这些已登记名，不能凭一个外部叫法翻出影像。
        aliases = [order["rid"], (order.get("signoff") or {}).get("text")]
        aliases.extend(alias_register.get(order["rid"], []))
        # 可核的可阅片段：保留单号、每段哈希与短说明；不回吐原始正文。
        fragments = [
            {
                "index": index,
                "caption": captions[index],
                "segment_sha256": order["segments"][str(index)]["sha256"],
            }
            for index in range(total)
        ]
        entries.append(
            {
                "rid": order["rid"],
                "title": f"影像 {order['rid']}",
                "aliases": [name for name in dict.fromkeys(aliases) if name],
                "delivered_at": order.get("delivered_at"),
                "delivered_iso": order.get("delivered_iso"),
                "package_sha256": order.get("package_sha256"),
                "slot": order.get("slot"),
                "lineage": lineage,
                "signoff": (order.get("signoff") or {}).get("text"),
                "fragments": fragments,
                "caption_blob": " ".join(captions),
            }
        )
    entries.sort(key=lambda item: (item["delivered_at"], item["rid"]))
    return entries


def require_entry(catalog: List[Dict[str, Any]], rid: str) -> Dict[str, Any]:
    for entry in catalog:
        if entry["rid"] == rid:
            return entry
    raise DeskValidationError("rid is not part of the readable catalog", rid=rid)
