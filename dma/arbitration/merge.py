"""阶段 3：确定性合并（L1）。

shard 从不改共享文件，所以总得有人把它们的清单应用上去：依赖进构建脚本，
命令/权限进 ``plugin.yml``，生命周期语句进入口类，模组元数据进
``fabric.mod.json`` / ``mcmod.info``。这个模块只在这些锚点插入，不改写别的。

冲突只报告、不强改：
- 两个 shard 拥有同一个文件 → 整个合并中止（协议唯一的硬规则）；
- 两个 shard 声明同一个命令 → 保留第一个并报告；
- 同一个权限节点默认值不同 → 报告。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .contract import read_contract
from .manifest import MANIFEST_NAME, cross_validate, validate_manifest
from .parse_gradle import dialect_of, inject_dependencies
from .parse_plugin_yml import has_plugin_yml_anchors, merge_plugin_yml
from .paths import arbitration_paths, ensure_dir, resolve_relative, write_text

INIT_ANCHOR = "// [mc:init]"
SHUTDOWN_ANCHOR = "// [mc:shutdown]"
FIELDS_ANCHOR = "// [mc:fields]"

PLUGIN_YML_PLATFORMS = {"paper", "spigot"}

ENTRY_PATTERNS = {
    "paper": re.compile(r"extends\s+JavaPlugin\b"),
    "spigot": re.compile(r"extends\s+JavaPlugin\b"),
    "fabric": re.compile(r"implements\s+[^{]*\b(?:ModInitializer|DedicatedServerModInitializer)\b"),
    "forge": re.compile(r"@Mod\s*\("),
    "neoforge": re.compile(r"@Mod\s*\("),
}

_JAVA_FIELD_RE = re.compile(
    r"\b(?:private|protected|public)\s+(?:static\s+)?(?:final\s+)?[\w$.<>\[\]]+\s+([a-z][A-Za-z0-9_]*)\s*;"
)
_IMPORT_RE = re.compile(r"^import\s+([\w$.]+)\s*;", re.MULTILINE)
_PACKAGE_RE = re.compile(r"^\s*package\s", re.MULTILINE)


def find_entry_file(project_dir: str | Path, platform: str) -> str | None:
    """按平台惯用法找入口类，返回项目相对 POSIX 路径。"""
    pattern = ENTRY_PATTERNS.get(platform)
    if pattern is None:
        return None
    root = Path(project_dir) / "src" / "main" / "java"
    if not root.is_dir():
        return None
    found: list[Path] = []
    for item in sorted(root.rglob("*.java")):
        try:
            text = item.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if pattern.search(text):
            found.append(item)
    if not found:
        return None
    return found[0].relative_to(Path(project_dir)).as_posix()


def _normalize_statement(text: str) -> str:
    return re.sub(r";$", "", re.sub(r"\s+", " ", str(text)).strip())


def inject_statements(*, content: str, anchor: str, statements: list[str]) -> dict[str, Any]:
    """在锚点注释后插入单行语句；已存在的不重复插入。"""
    lines = str(content).splitlines()
    index = next((at for at, line in enumerate(lines) if line.strip() == anchor), -1)
    if index < 0:
        return {"content": str(content), "inserted": 0, "found": False}
    match = re.match(r"^(\s*)", lines[index])
    indent = f"{match.group(1) if match else ''}    "
    present = {_normalize_statement(line) for line in lines}
    additions = [
        f"{indent}{statement}"
        for statement in statements
        if _normalize_statement(statement) not in present
    ]
    lines[index + 1 : index + 1] = additions
    return {"content": "\n".join(lines), "inserted": len(additions), "found": True}


def merge_json_metadata(base: Any, patch: Any) -> Any:
    """对象递归合并，数组去重拼接，标量由 shard 覆盖。"""
    if isinstance(base, list) and isinstance(patch, list):
        out: list[Any] = []
        for item in [*base, *patch]:
            if item not in out:
                out.append(item)
        return out
    if isinstance(base, dict) and isinstance(patch, dict):
        merged = dict(base)
        for key, value in patch.items():
            merged[key] = merge_json_metadata(merged[key], value) if key in merged else value
        return merged
    return patch


def find_build_script(project_dir: str | Path) -> str | None:
    for name in ("build.gradle.kts", "build.gradle"):
        if (Path(project_dir) / name).is_file():
            return name
    return None


def find_metadata_file(project_dir: str | Path, platform: str) -> dict[str, Any] | None:
    resources = Path(project_dir) / "src" / "main" / "resources"
    if platform == "fabric":
        candidates = ["fabric.mod.json"]
    elif platform == "forge":
        candidates = ["mcmod.info", "META-INF/mods.toml", "META-INF/neoforge.mods.toml"]
    elif platform == "neoforge":
        candidates = ["META-INF/neoforge.mods.toml", "META-INF/mods.toml"]
    else:
        candidates = []
    for name in candidates:
        path = resources.joinpath(*name.split("/"))
        if path.is_file():
            return {"path": path, "kind": "json" if name.endswith(".json") else "toml"}
    return None


def render_report(
    *,
    contract: dict[str, Any] | None = None,
    aborted: str = "",
    written: list[dict[str, Any]] | None = None,
    unchanged: list[str] | None = None,
    skipped: list[dict[str, Any]] | None = None,
    conflicts: dict[str, list[dict[str, Any]]] | None = None,
    errors: list[dict[str, Any]] | None = None,
    notes: list[str] | None = None,
    shards: list[str] | None = None,
) -> str:
    written = written or []
    unchanged = unchanged or []
    skipped = skipped or []
    conflicts = conflicts or {"ownedFiles": [], "commands": [], "permissions": []}
    errors = errors or []
    notes = notes or []
    shards = shards or []
    lines = ["# Merge report", ""]
    if contract:
        lines.append(
            f"- contract: {contract.get('platform')} {contract.get('minecraftVersion')} "
            f"(java {contract.get('javaVersion')})"
        )
        lines.append("")
    if aborted:
        lines.extend([f"**ABORTED: {aborted}** — no files were written.", ""])
    lines.append(f"- shards merged: {', '.join(shards) if shards else '(none)'}")
    lines.append(f"- files written: {len(written)}")
    lines.append(f"- unchanged: {len(unchanged)}")
    lines.append(f"- skipped: {len(skipped)}")
    lines.append(f"- errors: {len(errors)}")
    lines.append("")

    if written:
        lines.extend(["## Written", "", "| file | action | count |", "|---|---|---|"])
        lines.extend(f"| {item.get('file')} | {item.get('action')} | {item.get('count')} |" for item in written)
        lines.append("")
    if conflicts.get("ownedFiles"):
        lines.extend(["## Conflicts: ownership", "", "| file | shards |", "|---|---|"])
        lines.extend(
            f"| {item.get('file')} | {', '.join(item.get('shards') or [])} |"
            for item in conflicts["ownedFiles"]
        )
        lines.append("")
    if conflicts.get("commands"):
        lines.extend(["## Conflicts: commands (first shard kept)", "", "| command | shards |", "|---|---|"])
        lines.extend(
            f"| {item.get('name')} | {', '.join(item.get('shards') or [])} |"
            for item in conflicts["commands"]
        )
        lines.append("")
    if conflicts.get("permissions"):
        lines.extend(
            ["## Conflicts: permissions", "", "| node | shards | defaults |", "|---|---|---|"]
        )
        lines.extend(
            f"| {item.get('node')} | {', '.join(item.get('shards') or [])} | "
            f"{' vs '.join(str(value) for value in item.get('defaults') or [])} |"
            for item in conflicts["permissions"]
        )
        lines.append("")
    if errors:
        lines.extend(["## Errors", ""])
        for error in errors:
            detail = f" — {json.dumps(error.get('details'), ensure_ascii=False)}" if error.get("details") else ""
            lines.append(f"- {error.get('shard')}: {error.get('error')}{detail}")
        lines.append("")
    if skipped:
        lines.extend(["## Skipped", "", "| file | reason | anchor |", "|---|---|---|"])
        lines.extend(
            f"| {item.get('file')} | {item.get('reason')} | {item.get('anchor') or ''} |"
            for item in skipped
        )
        lines.append("")
    if notes:
        lines.extend(["## Notes", ""])
        lines.extend(f"- {note}" for note in notes)
        lines.append("")
    return "\n".join(lines)


def merge_project(*, project_dir: str | Path, dry_run: bool = False) -> dict[str, Any]:
    contract = read_contract(project_dir)
    paths = arbitration_paths(project_dir)
    root = Path(project_dir).resolve()
    errors: list[dict[str, Any]] = []
    shard_entries: list[dict[str, Any]] = []

    if paths.shards_dir.is_dir():
        for shard_id in sorted(item.name for item in paths.shards_dir.iterdir() if item.is_dir()):
            manifest_path = paths.shards_dir / shard_id / MANIFEST_NAME
            if not manifest_path.is_file():
                errors.append({"shard": shard_id, "error": "missing-manifest"})
                continue
            try:
                raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append({"shard": shard_id, "error": f"invalid-json: {exc}"})
                continue
            verdict = validate_manifest(raw, contract=contract)
            if not verdict["ok"]:
                errors.append({"shard": shard_id, "error": "invalid-manifest", "details": verdict["errors"]})
                continue
            shard_entries.append(
                {"shardId": verdict["value"]["shardId"], "manifest": verdict["value"], "dir": shard_id}
            )

    conflicts = cross_validate(
        [{"shardId": entry["shardId"], "manifest": entry["manifest"]} for entry in shard_entries]
    )
    if conflicts["ownedFiles"]:
        report = render_report(
            aborted="ownership-conflict", conflicts=conflicts, errors=errors
        )
        return {
            "ok": False,
            "aborted": "ownership-conflict",
            "written": [],
            "unchanged": [],
            "skipped": [],
            "conflicts": conflicts,
            "errors": errors,
            "report": report,
        }

    command_by_name: dict[str, dict[str, Any]] = {}
    permission_by_node: dict[str, dict[str, Any]] = {}
    dependencies: list[dict[str, Any]] = []
    dependency_keys: set[str] = set()
    init: list[dict[str, Any]] = []
    shutdown: list[dict[str, Any]] = []
    mod_metadata: dict[str, Any] = {}

    for entry in shard_entries:
        manifest = entry["manifest"]
        registrations = manifest.get("bukkitRegistrations") or {}
        for command in registrations.get("commands") or []:
            command_by_name.setdefault(str(command.get("name")), command)
        for permission in registrations.get("permissions") or []:
            permission_by_node.setdefault(str(permission.get("node")), permission)
        for dep in manifest.get("mavenDependencies") or []:
            key = f"{dep.get('group')}:{dep.get('name')}:{dep.get('version')}:{dep.get('scope')}"
            if key in dependency_keys:
                continue
            dependency_keys.add(key)
            dependencies.append(dep)
        hooks = manifest.get("lifecycleHooks") or {}
        priority = hooks.get("onEnablePriority", 50)
        for statement in hooks.get("initStatements") or []:
            init.append({"shardId": entry["shardId"], "priority": priority, "statement": statement})
        for statement in hooks.get("onDisableStatements") or []:
            shutdown.append({"shardId": entry["shardId"], "priority": priority, "statement": statement})
        mod_metadata = merge_json_metadata(mod_metadata, manifest.get("modMetadata") or {})

    init.sort(key=lambda item: (item["priority"], item["shardId"]))
    shutdown.sort(key=lambda item: (-item["priority"], item["shardId"]))

    written: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    notes: list[str] = []
    pending: list[dict[str, Any]] = []

    build_script = find_build_script(project_dir)
    if build_script:
        build_path = Path(project_dir) / build_script
        content = build_path.read_text(encoding="utf-8", errors="replace")
        if dependencies:
            result = inject_dependencies(
                content=content, dialect=dialect_of(build_script), dependencies=dependencies
            )
            if not result["anchor"]:
                skipped.append(
                    {"file": build_script, "reason": "missing-anchor", "anchor": "// [mc:dependencies]"}
                )
            else:
                pending.append({"path": build_path, "content": result["content"]})
                if result["inserted"]:
                    written.append(
                        {"file": build_script, "action": "dependencies", "count": len(result["inserted"])}
                    )
    else:
        notes.append("项目根目录没有构建脚本，跳过依赖合并")

    if contract.get("platform") in PLUGIN_YML_PLATFORMS:
        yml_path = Path(project_dir) / "src" / "main" / "resources" / "plugin.yml"
        if yml_path.is_file():
            content = yml_path.read_text(encoding="utf-8", errors="replace")
            if not has_plugin_yml_anchors(content):
                skipped.append(
                    {
                        "file": "src/main/resources/plugin.yml",
                        "reason": "missing-anchor",
                        "anchor": "# [mc:commands] / # [mc:permissions]",
                    }
                )
            else:
                result = merge_plugin_yml(
                    content=content,
                    commands=list(command_by_name.values()),
                    permissions=list(permission_by_node.values()),
                )
                pending.append({"path": yml_path, "content": result["content"]})
                if result["commands"] or result["permissions"]:
                    written.append(
                        {
                            "file": "src/main/resources/plugin.yml",
                            "action": "commands/permissions",
                            "count": result["commands"] + result["permissions"],
                        }
                    )
        else:
            skipped.append({"file": "src/main/resources/plugin.yml", "reason": "file-missing"})

    entry = find_entry_file(project_dir, str(contract.get("platform") or ""))
    if not entry:
        errors.append(
            {"shard": "-", "error": "entry-class-not-found", "platform": contract.get("platform")}
        )
    else:
        entry_path = resolve_relative(project_dir, entry)
        content = entry_path.read_text(encoding="utf-8", errors="replace")
        init_result = inject_statements(
            content=content, anchor=INIT_ANCHOR, statements=[item["statement"] for item in init]
        )
        if not init_result["found"]:
            skipped.append({"file": entry, "reason": "missing-anchor", "anchor": INIT_ANCHOR})
        content = init_result["content"]
        shutdown_result = inject_statements(
            content=content,
            anchor=SHUTDOWN_ANCHOR,
            statements=[item["statement"] for item in shutdown],
        )
        if not shutdown_result["found"]:
            skipped.append({"file": entry, "reason": "missing-anchor", "anchor": SHUTDOWN_ANCHOR})
        content = shutdown_result["content"]
        pending.append({"path": entry_path, "content": content})
        if init_result["inserted"] + shutdown_result["inserted"] > 0:
            written.append(
                {
                    "file": entry,
                    "action": "lifecycle",
                    "count": init_result["inserted"] + shutdown_result["inserted"],
                }
            )

    fields: list[dict[str, Any]] = []
    for shard_entry in shard_entries:
        for field in shard_entry["manifest"].get("mainClassFields") or []:
            if not any(existing.get("name") == field.get("name") for existing in fields):
                fields.append(field)
    if fields and entry:
        entry_path = resolve_relative(project_dir, entry)
        pending_entry = next((item for item in pending if item["path"] == entry_path), None)
        content = (
            pending_entry["content"]
            if pending_entry
            else entry_path.read_text(encoding="utf-8", errors="replace")
        )
        existing = {match.group(1) for match in _JAVA_FIELD_RE.finditer(content)}
        missing = [field for field in fields if field.get("name") not in existing]
        lines = content.splitlines()
        index = next((at for at, line in enumerate(lines) if line.strip() == FIELDS_ANCHOR), -1)
        if index < 0:
            skipped.append({"file": entry, "reason": "missing-anchor", "anchor": FIELDS_ANCHOR})
        elif missing:
            match = re.match(r"^(\s*)", lines[index])
            indent = match.group(1) if match else ""
            lines[index + 1 : index + 1] = [
                f"{indent}private {field.get('type')} {field.get('name')};" for field in missing
            ]
            imports = {match.group(1) for match in _IMPORT_RE.finditer(content)}
            contract_types = {str(symbol.get("fqn")) for symbol in contract.get("symbols") or []}

            def resolve_type(raw_type: Any) -> str | None:
                base = re.sub(r"<.*$", "", str(raw_type)).strip()
                if "." in base:
                    return base
                candidate = f"{contract.get('packageName')}.{base}"
                return candidate if candidate in contract_types else None

            needed = sorted(
                {
                    resolved
                    for field in missing
                    if (resolved := resolve_type(field.get("type"))) and resolved not in imports
                }
            )
            if needed:
                package_line = next(
                    (at for at, line in enumerate(lines) if _PACKAGE_RE.match(line)), -1
                )
                last_import = -1
                for at, line in enumerate(lines):
                    if re.match(r"^\s*import\s", line):
                        last_import = at
                insert_at = last_import + 1 if last_import >= 0 else package_line + 1
                lines[insert_at:insert_at] = [f"import {name};" for name in needed]
            next_pending = {"path": entry_path, "content": "\n".join(lines)}
            if pending_entry:
                pending[pending.index(pending_entry)] = next_pending
            else:
                pending.append(next_pending)
            written.append({"file": entry, "action": "fields", "count": len(missing)})

    metadata = find_metadata_file(project_dir, str(contract.get("platform") or ""))
    if metadata and mod_metadata:
        if metadata["kind"] == "json":
            try:
                base = json.loads(Path(metadata["path"]).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append({"shard": "-", "error": f"metadata-parse-failed: {exc}"})
            else:
                merged = merge_json_metadata(base, mod_metadata)
                pending.append(
                    {
                        "path": Path(metadata["path"]),
                        "content": json.dumps(merged, ensure_ascii=False, indent=2) + "\n",
                    }
                )
                written.append(
                    {
                        "file": Path(metadata["path"]).relative_to(root).as_posix(),
                        "action": "metadata",
                        "count": len(mod_metadata),
                    }
                )
        else:
            skipped.append(
                {
                    "file": Path(metadata["path"]).relative_to(root).as_posix(),
                    "reason": "toml-merge-not-supported",
                }
            )

    changed: list[dict[str, Any]] = []
    unchanged: list[str] = []
    for file in pending:
        existing = (
            Path(file["path"]).read_text(encoding="utf-8", errors="replace")
            if Path(file["path"]).is_file()
            else None
        )
        if existing == file["content"]:
            unchanged.append(Path(file["path"]).relative_to(root).as_posix())
        else:
            changed.append(file)
    changed_paths = {Path(file["path"]).relative_to(root).as_posix() for file in changed}
    written_final = [item for item in written if item["file"] in changed_paths]

    report_path = None
    if not dry_run:
        for file in changed:
            write_text(file["path"], file["content"])
        report_path = str(paths.merge_report)
        write_text(
            paths.merge_report,
            render_report(
                contract=contract,
                written=written_final,
                skipped=skipped,
                conflicts=conflicts,
                errors=errors,
                notes=notes,
                unchanged=unchanged,
                shards=[entry["shardId"] for entry in shard_entries],
            ),
        )

    return {
        "ok": not errors,
        "dryRun": dry_run,
        "written": written_final,
        "unchanged": unchanged,
        "skipped": skipped,
        "conflicts": conflicts,
        "errors": errors,
        "notes": notes,
        "planned": [Path(file["path"]).relative_to(root).as_posix() for file in pending]
        if dry_run
        else None,
        "reportPath": report_path,
        "report": render_report(
            contract=contract,
            written=written_final,
            skipped=skipped,
            conflicts=conflicts,
            errors=errors,
            notes=notes,
            unchanged=unchanged,
            shards=[entry["shardId"] for entry in shard_entries],
        ),
    }
