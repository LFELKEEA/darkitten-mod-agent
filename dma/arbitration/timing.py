"""仲裁流水线的阶段计时。

分片真正省掉的是返工，不是首轮时间；这个说法只有把各阶段量出来才可检验。
每次 ``mc_arbitrate`` 调用追加一条记录，``status`` 汇总，于是运行结束能说
"freeze 1.2s, brief 0.3s, audit 0.4s, merge 0.2s"，而不是凭感觉。

台账放在 ``.mcdev/reports/timing.json``：只属于工程、只追加、可随时删除。

移植自 minecraft-dev 0.15.1 的 ``lib/arbitration/timing.js``（Apache-2.0,
Copyright 2026 sikadi233）。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .paths import arbitration_paths, write_text


def timing_path(project_dir: str | Path) -> Path:
    return arbitration_paths(project_dir).reports_dir / "timing.json"


def read_timings(project_dir: str | Path) -> list[dict[str, Any]]:
    """读计时台账；缺失或损坏时返回空列表。"""
    path = timing_path(project_dir)
    if not path.is_file():
        return []
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return parsed if isinstance(parsed, list) else []


def record_timing(
    project_dir: str | Path,
    *,
    action: str,
    duration_ms: float,
    shard: str | None = None,
) -> dict[str, Any]:
    """追加一条计时记录。"""
    record: dict[str, Any] = {
        "action": str(action),
        "durationMs": max(0, round(float(duration_ms))),
        "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }
    if shard:
        record["shard"] = str(shard)
    entries = read_timings(project_dir)
    entries.append(record)
    write_text(timing_path(project_dir), json.dumps(entries, ensure_ascii=False, indent=2) + "\n")
    return record


def summarize_timings(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """按 action 汇总台账。"""
    by_action: dict[str, dict[str, float]] = {}
    total_ms = 0.0
    for entry in entries:
        action = str(entry.get("action") or "unknown")
        duration = float(entry.get("durationMs") or 0)
        bucket = by_action.setdefault(action, {"calls": 0, "totalMs": 0})
        bucket["calls"] += 1
        bucket["totalMs"] += duration
        total_ms += duration
    return {"totalMs": total_ms, "byAction": by_action}


def render_timings(entries: list[dict[str, Any]]) -> str:
    """状态卡片里的一行。"""
    summary = summarize_timings(entries)
    parts = [
        f"{action} {value['totalMs'] / 1000:.1f}s×{int(value['calls'])}"
        for action, value in sorted(summary["byAction"].items(), key=lambda item: -item[1]["totalMs"])
    ]
    if not parts:
        return "engine time: (no calls recorded yet)"
    return f"engine time {summary['totalMs'] / 1000:.1f}s: " + ", ".join(parts)
