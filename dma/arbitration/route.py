"""阶段 5：把编译错误路由回它所属的 shard。

编译器是唯一不能讨价还价的裁判，而且它已经知道哪个文件错了。构建失败后最
贵的一步不是修，而是让模型重读整个工程再猜错误归谁。这个模块把
``javac`` / Gradle 输出解析成 文件/行号/消息，映射到拥有该文件的 shard，
并且对无法归属的错误直说，不猜。

第二个信号同样重要：同一个缺失符号出现在大多数 shard 里，说明契约错了，
不是 N 个 shard 各自犯错。这种情况报 ``contractCollapse``，让上层改契约，
而不是逐个补丁。

移植自 minecraft-dev 0.15.1 的 ``lib/arbitration/route.js``（Apache-2.0,
Copyright 2026 sikadi233）。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .contract import read_contract
from .manifest import MANIFEST_NAME, validate_manifest
from .paths import arbitration_paths, write_text

#: ``path:line: error: message``，以及 javac 偶尔带的列号变体。
_ERROR_LINE = re.compile(
    r"^(?P<file>.+?\.java):(?P<line>\d+):(?:(?P<column>\d+):)?\s*"
    r"(?:error|错误)\s*[:：]\s*(?P<message>.*)$",
    re.IGNORECASE,
)

#: ``cannot find symbol`` 错误下面 javac 打印的续行。
_SYMBOL_LINE = re.compile(
    r"^\s*symbol:\s*(?P<kind>class|variable|method|interface|enum)\s+(?P<symbol>[A-Za-z_$][\w$.]*)"
)

_SKIP_UNPARSED = re.compile(
    r"^\s*(?:\d+\s+errors?|FAILURE:|BUILD FAILED|> Task)", re.IGNORECASE
)


def normalize_path(file: str, project_dir: str | Path = "") -> str:
    """把编译器给出的路径规范成项目相对 POSIX 路径。"""
    posix = str(file).strip().replace("\\", "/")
    posix = re.sub(r"^file://", "", posix)
    root = str(project_dir).replace("\\", "/").rstrip("/")
    if root and f"{root}/" in posix:
        return posix[posix.index(f"{root}/") + len(root) + 1 :]
    marker = posix.find("src/main/")
    if marker >= 0:
        return posix[marker:]
    return posix.lstrip("/")


def parse_compile_errors(log: str, project_dir: str | Path = "") -> dict[str, Any]:
    """把编译输出解析成结构化错误，并收集看不懂但像错误的行。"""
    errors: list[dict[str, Any]] = []
    unparsed: list[str] = []
    pending: dict[str, Any] | None = None
    for line in str(log).splitlines():
        match = _ERROR_LINE.match(line.strip())
        if match:
            pending = {
                "file": normalize_path(match.group("file"), project_dir),
                "line": int(match.group("line")),
                "column": int(match.group("column")) if match.group("column") else None,
                "message": match.group("message").strip(),
                "symbol": None,
            }
            errors.append(pending)
            continue
        symbol = _SYMBOL_LINE.match(line)
        if symbol and pending is not None:
            pending["symbol"] = symbol.group("symbol")
            continue
        if re.search(r"\berror\b|错误", line, re.IGNORECASE) and not _SKIP_UNPARSED.match(line):
            if line.strip():
                unparsed.append(line.strip())
    return {"errors": errors, "unparsed": unparsed}


def _normalize_statement(text: Any) -> str:
    return re.sub(r";$", "", re.sub(r"\s+", " ", str(text)).strip())


def load_injected_statements(project_dir: str | Path) -> dict[str, str]:
    """shard 要求合并注入的语句（规范化文本 → shard）。

    注入语句位于共享文件（入口类）里，但编译错误归请求注入的 shard。
    """
    paths = arbitration_paths(project_dir)
    mapping: dict[str, str] = {}
    if not paths.shards_dir.is_dir():
        return mapping
    for shard_dir in sorted(item for item in paths.shards_dir.iterdir() if item.is_dir()):
        manifest_path = shard_dir / MANIFEST_NAME
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        hooks = manifest.get("lifecycleHooks") or {}
        for statement in [*(hooks.get("initStatements") or []), *(hooks.get("onDisableStatements") or [])]:
            mapping[_normalize_statement(statement)] = shard_dir.name
    return mapping


def load_ownership(project_dir: str | Path) -> dict[str, Any]:
    """加载 shard 归属表：文件 → shard，包作用域目录 → shard。"""
    paths = arbitration_paths(project_dir)
    by_file: dict[str, str] = {}
    by_scope: list[dict[str, str]] = []
    if not paths.shards_dir.is_dir():
        return {"byFile": by_file, "byScope": by_scope}
    for shard_dir in sorted(item for item in paths.shards_dir.iterdir() if item.is_dir()):
        manifest_path = shard_dir / MANIFEST_NAME
        if not manifest_path.is_file():
            continue
        try:
            verdict = validate_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
        if not verdict["ok"]:
            continue
        manifest = verdict["value"]
        for file in manifest["ownedFiles"]:
            by_file[str(file).replace("\\", "/")] = shard_dir.name
        scope = "src/main/java/" + str(manifest["packageScope"]).replace(".", "/") + "/"
        by_scope.append({"shard": shard_dir.name, "scope": scope})
    return {"byFile": by_file, "byScope": by_scope}


def route_errors(*, project_dir: str | Path, errors: list[dict[str, Any]]) -> dict[str, Any]:
    """把解析后的错误路由到 shard。"""
    ownership = load_ownership(project_dir)
    by_file: dict[str, str] = ownership["byFile"]
    by_scope: list[dict[str, str]] = ownership["byScope"]
    statements = load_injected_statements(project_dir)
    root = Path(project_dir).expanduser().resolve()

    def source_line(file: str, line: int) -> str | None:
        try:
            target = root.joinpath(*str(file).split("/"))
            if not target.is_file():
                return None
            lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
            return lines[line - 1] if 0 <= line - 1 < len(lines) else None
        except (OSError, IndexError):
            return None

    def injected_for(error: dict[str, Any]) -> str | None:
        text = source_line(str(error.get("file")), int(error.get("line") or 0))
        if not text:
            return None
        normalized = _normalize_statement(text)
        for statement, shard in statements.items():
            if normalized == statement or statement in normalized:
                return shard
        return None

    routes: dict[str, list[dict[str, Any]]] = {}
    unowned: list[dict[str, Any]] = []
    for error in errors:
        shard = by_file.get(str(error.get("file")))
        if not shard:
            shard = next(
                (entry["shard"] for entry in by_scope if str(error.get("file", "")).startswith(entry["scope"])),
                None,
            )
        if not shard:
            # 共享文件里的错误仍可能是某条注入语句造成的。
            injected = injected_for(error)
            if injected:
                shard = injected
                error["origin"] = "injected-statement"
        if not shard:
            unowned.append(error)
            continue
        routes.setdefault(shard, []).append(error)

    # 契约崩塌：一个大多数 shard 都看不见的符号，是契约问题，不是 N 个独立错误。
    symbol_shards: dict[str, set[str]] = {}
    for error in errors:
        symbol = error.get("symbol")
        if not symbol:
            continue
        shard = by_file.get(str(error.get("file"))) or next(
            (entry["shard"] for entry in by_scope if str(error.get("file", "")).startswith(entry["scope"])),
            None,
        )
        if shard:
            symbol_shards.setdefault(str(symbol), set()).add(shard)
    total_shards = len(set(by_file.values()) | {entry["shard"] for entry in by_scope})
    contract_collapse = None
    for symbol, shards in symbol_shards.items():
        if len(shards) >= 2 and total_shards > 0 and len(shards) / total_shards >= 0.5:
            contract_collapse = {
                "symbol": symbol,
                "shards": sorted(shards),
                "ratio": round(len(shards) / total_shards, 2),
            }
            break

    return {
        "routes": [
            {
                "shard": shard,
                "count": len(shard_errors),
                "errors": shard_errors,
                "fixBrief": render_fix_brief(shard, shard_errors),
            }
            for shard, shard_errors in routes.items()
        ],
        "unowned": unowned,
        "contractCollapse": contract_collapse,
        "totalErrors": len(errors),
    }


def render_fix_brief(shard: str, errors: list[dict[str, Any]]) -> str:
    """单个 shard 的返工任务书，只回给这个 shard。"""
    lines = [f"# Fix brief for {shard}", "", f"{len(errors)} compiler error(s) belong to this shard:", ""]
    for error in errors[:20]:
        symbol = f" (missing symbol {error['symbol']})" if error.get("symbol") else ""
        lines.append(f"- {error.get('file')}:{error.get('line')}{symbol}")
        lines.append(f"  - {error.get('message')}")
    if len(errors) > 20:
        lines.append(f"- … {len(errors) - 20} more")
    lines.extend(["", "Fix only these files; do not change the frozen contract or shared files."])
    return "\n".join(lines) + "\n"


def route_compile_log(
    *,
    project_dir: str | Path,
    compile_log: str,
    write: bool = False,
) -> dict[str, Any]:
    """一步完成解析与路由，并把每个 shard 的 ``compile-routes.json`` 落盘。"""
    contract = read_contract(project_dir)
    parsed = parse_compile_errors(compile_log, project_dir)
    outcome = route_errors(project_dir=project_dir, errors=parsed["errors"])
    output = {
        **outcome,
        "unparsed": parsed["unparsed"],
        "platform": contract.get("platform"),
        "minecraftVersion": contract.get("minecraftVersion"),
    }
    paths = arbitration_paths(project_dir)
    if write and paths.shards_dir.is_dir():
        for route in output["routes"]:
            target_dir = paths.shards_dir / str(route["shard"])
            if not target_dir.is_dir():
                continue
            write_text(
                target_dir / "compile-routes.json",
                json.dumps(route, ensure_ascii=False, indent=2) + "\n",
            )
    return output
