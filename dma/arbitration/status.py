"""流水线状态与升级材料。

``status`` 回答"跑到哪了"：哪些 shard 有清单、各有几条审计发现、熔断器是否
打开、哪些编译错误没人认领。``escalate`` 则整理出上游需要的东西：失败的
shard、重复缺失的符号、契约修改提示、以及要重跑的确切范围。

移植自 minecraft-dev 0.15.1 的 ``lib/arbitration/status.js``（Apache-2.0,
Copyright 2026 sikadi233）。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from .audit import read_attempts
from .contract import hash_of, read_contract
from .manifest import MANIFEST_NAME
from .paths import MCDEV_DIR, arbitration_paths, write_text


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def read_memory(project_dir: str) -> dict[str, Any]:
    """读 ``.mcdev/memory.json``（重复规则台账）。"""
    path = arbitration_paths(project_dir).memory_file
    if not path.is_file():
        return {"rules": {}, "updatedAt": None}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"rules": {}, "updatedAt": None}
    if not isinstance(parsed, dict):
        return {"rules": {}, "updatedAt": None}
    parsed.setdefault("rules", {})
    parsed.setdefault("updatedAt", None)
    return parsed


def record_memory(project_dir: str, findings: list[dict[str, Any]]) -> dict[str, Any]:
    """把审计发现记进台账；同一规则反复出现，下一份任务书就该警告它。"""
    memory = read_memory(project_dir)
    rules = memory.setdefault("rules", {})
    for finding in findings:
        rule_id = str(finding.get("ruleId"))
        rules[rule_id] = int(rules.get(rule_id, 0)) + 1
    memory["updatedAt"] = _now()
    write_text(arbitration_paths(project_dir).memory_file, json.dumps(memory, ensure_ascii=False, indent=2) + "\n")
    return memory


def detect_orchestrator(ctx: Any = None) -> str:
    """DMA 里没有 dsh-superagent 服务；保留探测接口，默认 host。"""
    try:
        return "dsh-superagent" if ctx is not None and getattr(ctx, "get", None) and ctx.get("orchestrator") else "host"
    except Exception:  # noqa: BLE001 - 探测永远不能抛
        return "host"


def collect_status(*, project_dir: str, orchestrator: str = "host") -> dict[str, Any]:
    """收集运行状态并写入 ``reports/run-status.json``。"""
    contract = read_contract(project_dir)
    paths = arbitration_paths(project_dir)
    attempts = read_attempts(project_dir)
    memory = read_memory(project_dir)
    shard_ids = (
        sorted(item.name for item in paths.shards_dir.iterdir() if item.is_dir())
        if paths.shards_dir.is_dir()
        else []
    )
    shards: list[dict[str, Any]] = []
    for module in contract.get("modules") or []:
        shard_id = str(module.get("id"))
        directory = paths.shards_dir / shard_id
        entry: dict[str, Any] = {
            "id": shard_id,
            "dir": str(directory) if directory.is_dir() else None,
            "hasManifest": False,
            "hasBrief": False,
            "ownedFiles": 0,
            "findings": None,
            "attempts": int(attempts.get(shard_id, 0)),
            "routes": 0,
        }
        if entry["dir"]:
            entry["hasManifest"] = (directory / MANIFEST_NAME).is_file()
            entry["hasBrief"] = (directory / "BRIEF.md").is_file()
            if entry["hasManifest"]:
                try:
                    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
                    entry["ownedFiles"] = len(manifest.get("ownedFiles") or [])
                except (OSError, json.JSONDecodeError):
                    entry["ownedFiles"] = -1
            findings_path = directory / "audit-findings.json"
            if findings_path.is_file():
                try:
                    findings = json.loads(findings_path.read_text(encoding="utf-8"))
                    entry["findings"] = len(findings) if isinstance(findings, list) else None
                except (OSError, json.JSONDecodeError):
                    entry["findings"] = None
            routes_path = directory / "compile-routes.json"
            if routes_path.is_file():
                try:
                    entry["routes"] = len(json.loads(routes_path.read_text(encoding="utf-8")).get("errors") or [])
                except (OSError, json.JSONDecodeError, AttributeError):
                    entry["routes"] = -1
        shards.append(entry)

    unknowns = [
        shard_id
        for shard_id in shard_ids
        if not any(str(module.get("id")) == shard_id for module in contract.get("modules") or [])
    ]
    status = {
        "project": str(paths.project_dir),
        "mdevDir": str(paths.project_dir / MCDEV_DIR),
        "platform": contract.get("platform"),
        "minecraftVersion": contract.get("minecraftVersion"),
        "javaVersion": contract.get("javaVersion"),
        "contractModules": len(contract.get("modules") or []),
        "orchestrator": orchestrator,
        "shards": shards,
        "extraShardDirectories": unknowns,
        "memory": memory,
        "generatedAt": _now(),
    }
    write_text(paths.status_file, json.dumps(status, ensure_ascii=False, indent=2) + "\n")
    return {**status, "reportPath": str(paths.status_file)}


def render_status(status: dict[str, Any]) -> str:
    """给工具卡片的状态表。"""
    lines = [
        f"{status.get('platform')} {status.get('minecraftVersion')} · java {status.get('javaVersion')}"
        f" · orchestrator: {status.get('orchestrator')}",
        "",
        "| shard | brief | manifest | files | findings | retries | routes (current) |",
        "|---|---|---|---|---|---|---|",
    ]
    for shard in status.get("shards") or []:
        lines.append(
            f"| {shard['id']} | {'yes' if shard['hasBrief'] else '-'} "
            f"| {'yes' if shard['hasManifest'] else '-'} "
            f"| {shard['ownedFiles']} | {shard['findings'] if shard['findings'] is not None else '-'} "
            f"| {shard['attempts']} | {shard['routes'] or '-'} |"
        )
    rules = sorted(
        (status.get("memory") or {}).get("rules", {}).items(),
        key=lambda item: (-int(item[1]), str(item[0])),
    )[:5]
    if rules:
        lines.extend(["", "Repeated rules: " + ", ".join(f"{rule_id}×{count}" for rule_id, count in rules)])
    return "\n".join(lines)


def build_escalation(
    *,
    project_dir: str,
    reason: str,
    findings: list[dict[str, Any]] | None = None,
    unowned: list[dict[str, Any]] | None = None,
    contract_collapse: dict[str, Any] | None = None,
    attempts: dict[str, int] | None = None,
) -> dict[str, str]:
    """生成给上游的升级文档。"""
    findings = findings or []
    unowned = unowned or []
    attempts = attempts or {}
    contract = read_contract(project_dir)
    lines = [
        "# Escalation: the contract needs a decision, not another shard retry",
        "",
        f"- project: {project_dir}",
        f"- platform: {contract.get('platform')} {contract.get('minecraftVersion')} "
        f"(java {contract.get('javaVersion')})",
        f"- reason: {reason}",
        f"- contract hash: {hash_of(contract)[:16]}…",
        "",
        "## What failed",
        "",
    ]
    if contract_collapse:
        lines.append(
            f"- repeated missing symbol `{contract_collapse.get('symbol')}` in "
            f"{len(contract_collapse.get('shards') or [])} shards "
            f"({round(float(contract_collapse.get('ratio') or 0) * 100)}% of the run)"
        )
        lines.append(
            "- interpretation: the frozen contract does not declare this symbol; "
            "fix the contract, then re-run only the affected shards"
        )
    if findings:
        lines.extend(["", "| shard | rule | file:line |", "|---|---|---|"])
        for finding in findings[:20]:
            lines.append(
                f"| {finding.get('shard')} | {finding.get('ruleId')} "
                f"| {finding.get('file')}:{finding.get('line')} |"
            )
    if unowned:
        lines.extend(
            [
                "",
                f"- {len(unowned)} compile error(s) belong to no shard; "
                "they are in shared files and need the host to assign an owner",
            ]
        )
    if attempts:
        lines.extend(
            [
                "",
                "- retry counters: " + ", ".join(f"{shard}={count}" for shard, count in attempts.items()),
            ]
        )
    lines.extend(
        [
            "",
            "## What the upstream should do",
            "",
            "1. Amend the frozen contract (add the missing type / change the thread model).",
            "2. Re-run `freeze` with `force: true` to write contract v1.1.",
            "3. Re-run `brief` + the affected shards only; untouched shards keep their code.",
            "4. Resume `merge` → `mc_gradle build` → `route`.",
        ]
    )
    markdown = "\n".join(lines) + "\n"
    path = arbitration_paths(project_dir).diff_report
    write_text(path, markdown)
    return {"path": str(path), "markdown": markdown}
