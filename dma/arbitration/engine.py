"""``mc_arbitrate`` 的动作面：一个工具，七个动作。

七个动作共享同一个心智模型（工程里的 ``.mcdev/`` 目录），合并成一个入口可以
把模型的工具预算留小一点。这里全部是确定性模块的薄分发：没有任何动作调用
模型，每个动作返回同样的结果形状，卡片和后续调用都可预测。

移植自 minecraft-dev 0.15.1 的 ``lib/arbitration/tool.js``（Apache-2.0,
Copyright 2026 sikadi233）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .audit import audit_project, read_attempts
from .brief import build_brief, prefix_fingerprints
from .contract import ContractError, freeze_contract, read_contract
from .manifest import MANIFEST_NAME
from .merge import merge_project
from .paths import arbitration_paths, write_text
from .route import route_compile_log
from .status import build_escalation, collect_status, record_memory, render_status
from .timing import read_timings, record_timing, render_timings, summarize_timings

#: 工具暴露的七个动作。
ACTIONS = ["freeze", "brief", "audit", "merge", "route", "escalate", "status"]

#: 需要已冻结契约的动作。
NEEDS_CONTRACT = {"brief", "audit", "merge", "route", "escalate", "status"}


def _result(
    *,
    action: str,
    ok: bool,
    summary: str,
    findings: list[dict[str, Any]] | None = None,
    paths: list[str] | None = None,
    counts: dict[str, Any] | None = None,
    extra: str = "",
) -> dict[str, Any]:
    return {
        "action": action,
        "ok": ok,
        "summary": summary,
        "findings": findings or [],
        "paths": [str(path) for path in paths or [] if path],
        "counts": counts or {},
        "extra": extra,
    }


def _project_dir_of(args: dict[str, Any]) -> str:
    return str(args.get("projectDir") or args.get("project_dir") or "").strip()


def arbitrate(args: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行一个仲裁动作，并在返回前记一条计时。"""
    started = time.perf_counter()
    result = _arbitrate_inner(args, config or {})
    try:
        record_timing(
            _project_dir_of(args),
            action=result.get("action") or str(args.get("action")),
            duration_ms=(time.perf_counter() - started) * 1000,
            shard=str(args.get("shard")) if args.get("shard") else None,
        )
    except Exception:  # noqa: BLE001 - 计时永远不能影响动作本身
        pass
    return result


def _arbitrate_inner(args: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action") or "").strip().lower()
    project_dir = _project_dir_of(args)
    if action not in ACTIONS:
        raise ValueError(f"未知 action {action!r}；可用：{', '.join(ACTIONS)}")
    if not project_dir:
        raise ValueError("projectDir 是必填项")
    if not Path(project_dir).expanduser().is_dir():
        raise ValueError(f"projectDir 不存在：{project_dir}")

    sharded = str(config.get("shardedArbitration") or config.get("sharded_arbitration") or "auto")
    max_audit_retries = int(config.get("maxAuditRetries") or config.get("max_audit_retries") or 3)
    max_compile_rounds = int(config.get("maxCompileRounds") or config.get("max_compile_rounds") or 3)

    if action == "freeze":
        if sharded == "off" and not args.get("force"):
            raise ValueError('shardedArbitration 配置为 "off"；改为 auto/on 或显式传 force=true')
        platform = str(args.get("platform") or "").strip().lower()
        minecraft_version = str(args.get("minecraftVersion") or args.get("minecraft_version") or "").strip()
        modules = args.get("modules")
        if not platform:
            raise ValueError("freeze 需要 platform")
        if not minecraft_version:
            raise ValueError("freeze 需要 minecraftVersion")
        if not isinstance(modules, list) or not modules:
            raise ValueError("freeze 需要 modules[]（kebab-case 的 shard id）")
        java_version = args.get("javaVersion") or args.get("java_version")
        summary = freeze_contract(
            project_dir,
            platform=platform,
            minecraft_version=minecraft_version,
            package_name=str(args.get("packageName") or args.get("package_name") or "mcdev.contract"),
            modules=modules,
            extra_allowlist=args.get("extraAllowlist") or args.get("extra_allowlist") or (),
            allowlist_note=str(args.get("allowlistNote") or args.get("allowlist_note") or ""),
            force=bool(args.get("force")),
            index_path=args.get("indexPath") or args.get("index_path"),
            java_version=int(java_version) if java_version else None,
            event_priority=args.get("eventPriority") or args.get("event_priority"),
        )
        extras = args.get("extraAllowlist") or args.get("extra_allowlist") or []
        return _result(
            action=action,
            ok=True,
            summary=(
                f"已冻结 {platform} {minecraft_version} 契约：{summary['stubCount']} 个 stub，"
                f"{summary['allowlistCount']} 个白名单类"
                + (f"（另有 {len(extras)} 个宿主补充）" if extras else "")
                + "。"
            ),
            paths=[summary["contractFile"]],
            counts={
                "stubs": summary["stubCount"],
                "allowlist": summary["allowlistCount"],
                "modules": len(modules),
            },
            extra="\n".join(summary["warnings"]) if summary["warnings"] else f"contract hash {summary['contractHash'][:16]}…",
        )

    if action in NEEDS_CONTRACT and not arbitration_paths(project_dir).contract_file.is_file():
        raise ContractError(f"{project_dir} 下没有冻结契约；先执行 action=freeze", code="E_CONTRACT_MISSING")

    if action == "brief":
        contract = read_contract(project_dir)
        shard = args.get("shard")
        shards = [str(shard)] if shard else [str(module.get("id")) for module in contract.get("modules") or []]
        briefs = [build_brief(project_dir=project_dir, shard=name, contract=contract) for name in shards]
        fingerprints = prefix_fingerprints(project_dir=project_dir, contract=contract)
        same = len({brief["prefixHash"] for brief in briefs}) == 1
        return _result(
            action=action,
            ok=True,
            summary=(
                f"已写 {len(briefs)} 份任务书；共享前缀"
                f"{'完全一致' if same else '不一致'}（{briefs[0]['prefixHash'][:16]}…）。"
            ),
            paths=[brief.get("path") for brief in briefs],
            counts={"shards": len(briefs)},
            extra=f"prefix-shared-across-all-shards={fingerprints['sharedPrefix']}",
        )

    if action == "audit":
        audit = audit_project(project_dir=project_dir, shard=args.get("shard"), max_retries=max_audit_retries)
        paths: list[str] = []
        for shard_result in audit["shards"]:
            directory = arbitration_paths(project_dir).shards_dir / str(shard_result["shard"])
            if not directory.is_dir():
                continue
            target = directory / "audit-findings.json"
            write_text(target, json.dumps(shard_result["findings"], ensure_ascii=False, indent=2) + "\n")
            paths.append(str(target))
        if audit["findings"]:
            record_memory(project_dir, audit["findings"])
        errors = sum(1 for finding in audit["findings"] if finding["severity"] == "error")
        warnings = sum(1 for finding in audit["findings"] if finding["severity"] == "warning")
        retries = ", ".join(
            f"{shard['shard']}={audit['attempts'].get(shard['shard'], 0)}/{max_audit_retries}"
            for shard in audit["shards"]
        )
        extra = ""
        if audit["circuitOpen"]:
            extra = (
                f"熔断器在 {max_audit_retries} 轮 reject 后打开："
                "用 action=escalate 交给上游，或放宽非致命警告，不要再盲目重试 shard。"
            )
        return _result(
            action=action,
            ok=audit["verdict"] != "reject",
            summary=(
                f"审计结论：{audit['verdict']}（{errors} 个错误，{warnings} 个警告）"
                + (" — 熔断已打开" if audit["circuitOpen"] else "")
                + (f"；重试 {retries}" if retries else "")
                + "。"
            ),
            findings=[
                {
                    "ruleId": finding["ruleId"],
                    "severity": finding["severity"],
                    "shard": finding["shard"],
                    "file": finding["file"],
                    "line": finding["line"],
                    "message": finding["message"],
                }
                for finding in audit["findings"]
            ],
            paths=paths,
            counts={"shards": len(audit["shards"]), "errors": errors, "warnings": warnings},
            extra=extra,
        )

    if action == "merge":
        merged = merge_project(project_dir=project_dir, dry_run=bool(args.get("dryRun") or args.get("dry_run")))
        lines: list[str] = []
        if merged.get("aborted"):
            lines.append(f"aborted: {merged['aborted']}（未写入任何文件）")
        for item in merged["written"]:
            lines.append(f"wrote {item['file']}（{item['action']}，{item['count']}）")
        for item in merged["skipped"]:
            lines.append(f"skipped {item['file']}: {item['reason']}")
        for error in merged["errors"]:
            lines.append(f"error {error.get('shard')}: {error.get('error')}")
        dry_run = bool(args.get("dryRun") or args.get("dry_run"))
        return _result(
            action=action,
            ok=bool(merged.get("ok")),
            summary=(
                f"合并中止：{merged['aborted']}，没有写共享文件。"
                if merged.get("aborted")
                else f"{'试运行：' if dry_run else ''}已合并 {len(merged['written'])} 个文件"
                f"（{len(merged.get('unchanged') or [])} 个已是最新，只计真实写入），"
                f"跳过 {len(merged['skipped'])} 个，{len(merged['errors'])} 个错误。"
            ),
            paths=[merged.get("reportPath")],
            counts={
                "filesWritten": len(merged["written"]),
                "skipped": len(merged["skipped"]),
                "errors": len(merged["errors"]),
                "commands": len((merged.get("conflicts") or {}).get("commands") or []),
                "unowned": len((merged.get("conflicts") or {}).get("ownedFiles") or []),
            },
            extra="\n".join(lines[:24]),
        )

    if action == "route":
        compile_log = args.get("compileLog") if "compileLog" in args else args.get("compile_log")
        if not isinstance(compile_log, str) or compile_log.strip() == "":
            raise ValueError("route 需要 compileLog（mc_gradle build 的输出）")
        routing = route_compile_log(project_dir=project_dir, compile_log=compile_log, write=True)
        lines = []
        for route in routing["routes"]:
            preview = ", ".join(
                f"{error.get('file')}:{error.get('line')}" for error in route["errors"][:3]
            )
            lines.append(f"{route['shard']}: {route['count']} 个错误 — {preview}")
        for error in routing["unowned"][:5]:
            lines.append(f"unowned: {error.get('file')}:{error.get('line')} {error.get('message')}")
        collapse = routing.get("contractCollapse")
        return _result(
            action=action,
            ok=bool(routing["routes"]) or routing["totalErrors"] == 0,
            summary=(
                f"{routing['totalErrors']} 个编译错误 → {len(routing['routes'])} 个 shard，"
                f"{len(routing['unowned'])} 个无归属（这是本次路由，不是累计）。"
                + (
                    f"；契约崩塌：{collapse['symbol']}（{round(float(collapse['ratio']) * 100)}% 的 shard）"
                    if collapse
                    else ""
                )
            ),
            paths=[
                str(arbitration_paths(project_dir).shards_dir / str(route["shard"]) / "compile-routes.json")
                for route in routing["routes"]
            ],
            counts={
                "errors": routing["totalErrors"],
                "shards": len(routing["routes"]),
                "unowned": len(routing["unowned"]),
            },
            extra="\n".join(lines),
        )

    if action == "escalate":
        findings: list[dict[str, Any]] = []
        paths = arbitration_paths(project_dir)
        if paths.shards_dir.is_dir():
            for shard_dir in sorted(item for item in paths.shards_dir.iterdir() if item.is_dir()):
                target = shard_dir / "audit-findings.json"
                if not target.is_file():
                    continue
                try:
                    for finding in json.loads(target.read_text(encoding="utf-8")):
                        findings.append({**finding, "shard": shard_dir.name})
                except (OSError, json.JSONDecodeError, TypeError):
                    continue
        unowned: list[dict[str, Any]] = list(args.get("unowned") or [])
        if paths.shards_dir.is_dir():
            for shard_dir in sorted(item for item in paths.shards_dir.iterdir() if item.is_dir()):
                target = shard_dir / "compile-routes.json"
                if not target.is_file():
                    continue
                try:
                    routes = json.loads(target.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                for error in routes.get("errors") or []:
                    if not routes.get("shard"):
                        unowned.append(error)
        escalation = build_escalation(
            project_dir=project_dir,
            reason=str(args.get("reason") or "pipeline cannot continue"),
            findings=findings,
            unowned=unowned,
            contract_collapse=args.get("contractCollapse") or args.get("contract_collapse"),
            attempts=read_attempts(project_dir),
        )
        return _result(
            action=action,
            ok=True,
            summary=f"已为上游生成升级材料（{len(findings)} 条发现）。",
            paths=[escalation["path"]],
            counts={"findings": len(findings), "unowned": len(unowned)},
            extra="把这个文件交给宿主 agent：修改契约 → 重新 freeze → 只重跑受影响的 shard。",
        )

    # status
    status = collect_status(project_dir=project_dir, orchestrator=config.get("orchestrator") or "host")
    timings = read_timings(project_dir)
    status["timings"] = summarize_timings(timings)
    status["timingLine"] = render_timings(timings)
    return _result(
        action=action,
        ok=True,
        summary=render_status(status) + "\n\n" + status["timingLine"],
        paths=[status["reportPath"]],
        counts={
            "shards": len(status["shards"]),
            "manifests": sum(1 for shard in status["shards"] if shard["hasManifest"]),
            "filesWritten": sum(shard["ownedFiles"] for shard in status["shards"] if shard["ownedFiles"] > 0),
            "errors": sum(shard["findings"] or 0 for shard in status["shards"]),
            "retries": sum(shard["attempts"] for shard in status["shards"]),
        },
        extra=f"orchestrator={status['orchestrator']}; compile rounds allowed={max_compile_rounds}",
    )


def render_result(result: dict[str, Any]) -> str:
    """把仲裁结果渲染成工具卡片文本。"""
    action = result.get("action", "")
    header = f"【分片仲裁 · {action}】{'完成' if result.get('ok') else '有阻塞'}"
    lines = [header, result.get("summary", "")]
    findings = result.get("findings") or []
    if findings:
        lines.extend(["", "| shard | 规则 | 位置 | 说明 |", "|---|---|---|---|"])
        for finding in findings[:30]:
            location = f"{finding.get('file')}:{finding.get('line')}"
            lines.append(
                f"| {finding.get('shard')} | {finding.get('ruleId')} | {location} | {finding.get('message')} |"
            )
        if len(findings) > 30:
            lines.append(f"| … | | | 另有 {len(findings) - 30} 条 |")
    extra = str(result.get("extra") or "")
    if extra:
        lines.extend(["", extra])
    paths = result.get("paths") or []
    if paths:
        lines.extend(["", "产物："] + [f"- {path}" for path in paths[:10]])
        if len(paths) > 10:
            lines.append(f"- … 另有 {len(paths) - 10} 个")
    return "\n".join(lines)


__all__ = ["ACTIONS", "NEEDS_CONTRACT", "MANIFEST_NAME", "arbitrate", "render_result"]
