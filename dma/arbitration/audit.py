"""阶段 4：分片审计（micro-auditor）。

合并动共享文件之前，每个 shard 先过一遍确定性规则。规则只读 shard 自己声明
的文件，所以同一份代码永远得到同一份结论；命中时给出文件、行号和原文，方便
定点返工。

移植自 minecraft-dev 0.15.1 的 ``lib/arbitration/audit.js``（Apache-2.0,
Copyright 2026 sikadi233）。相对上游的差异只有一处：事件处理器同时识别
Bukkit 的 ``@EventHandler`` 与 Forge/NeoForge 的 ``@SubscribeEvent``，
因为 DMA 只面向模组工程。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .contract import read_allowlist, read_contract
from .manifest import MANIFEST_NAME, validate_manifest
from .merge import find_entry_file
from .paths import arbitration_paths, ensure_dir, write_text

#: 审计器可能报出的全部规则。
RULES = [
    {"id": "async-io-in-listener", "severity": "error", "summary": "事件处理器里做阻塞 I/O，会卡住主线程"},
    {"id": "missing-event-cancel", "severity": "error", "summary": "MONITOR 优先级上的取消会被忽略"},
    {"id": "event-priority-mismatch", "severity": "error", "summary": "处理器优先级与冻结契约不一致"},
    {"id": "import-outside-allowlist", "severity": "error", "summary": "import 不在冻结的 API 白名单内"},
    {"id": "write-outside-scope", "severity": "error", "summary": "shard 写了声明归属之外的文件"},
    {"id": "main-class-touched", "severity": "error", "summary": "shard 不允许拥有入口类"},
    {"id": "scheduler-sync-blocking", "severity": "warning", "summary": "异步任务里调用了主线程 API"},
    {"id": "missing-registration", "severity": "error", "summary": "声明的监听器/命令在 shard 里没有对应类"},
    {"id": "listener-not-a-listener", "severity": "error", "summary": "注册为监听器的类没有实现 Listener"},
    {"id": "public-class-name-mismatch", "severity": "error", "summary": "public 类型名与文件名不一致（javac 会失败）"},
    {"id": "inventory-click-not-cancelled", "severity": "warning", "summary": "背包点击处理器从不取消（物品会移动）"},
    {"id": "command-executor-not-registered", "severity": "warning", "summary": "声明的命令没有接到执行器"},
    {"id": "repeating-task-not-cancelled", "severity": "warning", "summary": "重复任务没有在关闭时取消"},
    {"id": "config-key-undeclared", "severity": "warning", "summary": "读取的配置键不在 config.yml 也不在任何清单里"},
    {"id": "legacy-color-code-not-translated", "severity": "warning", "summary": "使用了 & 颜色码但没有翻译调用"},
    {"id": "unfinished-todo", "severity": "warning", "summary": "shard 在自己拥有的代码里留下了 TODO/FIXME"},
    {"id": "listener-declared-twice", "severity": "error", "summary": "两个 shard 注册了同一个监听器（会触发两次）"},
    {"id": "duplicate-enable-priority", "severity": "warning", "summary": "两个 shard 共用 onEnablePriority，顺序只能靠 shard id 决胜"},
    {"id": "init-order-violation", "severity": "warning", "summary": "shard 初始化了更晚运行的分片所拥有的类"},
    {"id": "command-permission-unregistered", "severity": "warning", "summary": "命令要求的权限节点没有 shard 声明"},
    {"id": "field-type-unresolved", "severity": "warning", "summary": "主类字段类型既不是契约类型也不是全限定名"},
]

_RULE_SEVERITY = {rule["id"]: rule["severity"] for rule in RULES}

#: 常见会取消的事件处理器标记，只用于 MONITOR 检查。
_CANCELLABLE_MARKERS = re.compile(
    r"setCancel(?:l)?ed\s*\(\s*true\s*\)|setCancel(?:l)?ed\s*\(\s*event\."
)

#: 不允许出现在事件处理器里的阻塞调用。
_BLOCKING_CALL = re.compile(
    r"\b(?:executeQuery|executeUpdate|executeBatch|getConnection|DriverManager"
    r"|FileInputStream|FileOutputStream|Files\.(?:read|write|copy|lines)"
    r"|Thread\.sleep|new\s+URL\s*\(|HttpClient)\b"
)

#: 永远不需要进白名单的 JDK 前缀。
_ALWAYS_ALLOWED = re.compile(r"^(?:java\.|javax\.|jdk\.|sun\.)")

#: 白名单缺失时的平台包前缀（降级模式）。
_PLATFORM_PREFIX = {
    "paper": re.compile(r"^(?:org\.bukkit\.|io\.papermc\.|net\.kyori\.|com\.google\.gson\.)"),
    "spigot": re.compile(r"^(?:org\.bukkit\.|net\.md_5\.|com\.google\.gson\.)"),
    "fabric": re.compile(r"^(?:net\.fabricmc\.|net\.minecraft\.|com\.mojang\.|org\.slf4j\.)"),
    "forge": re.compile(
        r"^(?:net\.minecraftforge\.|net\.minecraft\.|com\.mojang\.|org\.slf4j\.|cpw\.mods\.)"
    ),
    "neoforge": re.compile(r"^(?:net\.neoforged\.|net\.minecraft\.|com\.mojang\.|org\.slf4j\.)"),
}

_HANDLER_RE = re.compile(
    r"@(?:EventHandler|SubscribeEvent)\b([^\n]*)\n?[\s\S]{0,200}?"
    r"\bvoid\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*\{"
)
_IMPORT_RE = re.compile(r"^import\s+(?:static\s+)?([A-Za-z_$][\w$.]*)\s*;", re.MULTILINE)
_EVENT_TYPE_RE = re.compile(r"([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\s+[A-Za-z_$][\w$]*\s*$")
_PRIORITY_RE = re.compile(r"priority\s*=\s*(?:EventPriority\.)?([A-Z]+)")
_PUBLIC_TYPE_RE = re.compile(r"\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|enum|record)\s+([A-Za-z_$][\w$]*)")
_CONFIG_READ_RE = re.compile(
    r"getConfig\(\)\.get(?:String|Int|Boolean|Double|Long|List|StringList|ConfigurationSection)"
    r'\s*\(\s*"([^"]+)"\s*\)'
)
_TODO_RE = re.compile(r"//\s*(TODO|FIXME)")
_LEGACY_COLOR_RE = re.compile(r"""["']&[0-9a-fk-orA-FK-OR]""")
_LEGACY_TRANSLATOR_RE = re.compile(r"translateAlternateColorCodes|legacyAmpersand|LegacyComponentSerializer")


def _line_of(text: str, offset: int) -> int:
    """字符偏移对应的 1 起行号。"""
    return text.count("\n", 0, offset) + 1


def matching_brace(text: str, open_index: int) -> int:
    """返回 ``open_index`` 处 ``{`` 对应的 ``}`` 下标，找不到返回 -1。"""
    depth = 0
    for index in range(open_index, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index
    return -1


def event_handlers(text: str) -> list[dict[str, Any]]:
    """定位每个 ``@EventHandler`` / ``@SubscribeEvent`` 方法及其方法体。"""
    handlers: list[dict[str, Any]] = []
    for match in _HANDLER_RE.finditer(text):
        body_start = match.end() - 1
        body_end = matching_brace(text, body_start)
        if body_end < 0:
            continue
        handlers.append(
            {
                "start": match.start(),
                "bodyStart": body_start,
                "bodyEnd": body_end,
                "annotation": match.group(1) or "",
                "signature": match.group(3) or "",
            }
        )
    return handlers


def event_type_of(signature: str) -> str | None:
    """从参数列表取事件类型简单名（``PlayerJoinEvent event`` → ``PlayerJoinEvent``）。"""
    match = _EVENT_TYPE_RE.search(str(signature).strip())
    return match.group(1).split(".")[-1] if match else None


def priority_of(annotation: str) -> str | None:
    """注解体里声明的优先级。"""
    match = _PRIORITY_RE.search(annotation)
    return match.group(1) if match else None


def flatten_yaml_keys(text: str) -> list[str]:
    """把简单 YAML 展开成点分键路径（``a:`` / ``  b: 1`` → ``a.b``）。"""
    keys: set[str] = set()
    stack: list[tuple[int, str]] = []
    for raw in str(text).splitlines():
        stripped = raw.strip()
        if stripped == "" or stripped.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        match = re.match(r"^\s*([A-Za-z0-9_.-]+)\s*:", raw)
        if not match:
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        path = ".".join([entry[1] for entry in stack] + [match.group(1)])
        keys.add(path)
        parts = path.split(".")
        for index in range(1, len(parts)):
            keys.add(".".join(parts[:index]))
        stack.append((indent, match.group(1)))
    return list(keys)


def collect_declared_config_keys(project_dir: str | Path) -> set[str]:
    """工程实际声明的配置键：``config.yml`` 加上每个 shard 的 ``configDefaults``。"""
    keys: set[str] = set()
    config_path = Path(project_dir) / "src" / "main" / "resources" / "config.yml"
    if config_path.is_file():
        keys.update(flatten_yaml_keys(config_path.read_text(encoding="utf-8", errors="replace")))
    shards_dir = arbitration_paths(project_dir).shards_dir
    if shards_dir.is_dir():
        for shard_dir in sorted(item for item in shards_dir.iterdir() if item.is_dir()):
            manifest_path = shard_dir / MANIFEST_NAME
            if not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            for key in (manifest.get("configDefaults") or {}):
                keys.add(str(key))
    return keys


def _iter_java_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(item for item in root.rglob("*") if item.is_file())


def audit_shard(
    *,
    project_dir: str | Path,
    shard: str,
    contract: dict[str, Any],
    allowlist: set[str] | None = None,
) -> dict[str, Any]:
    """按规则审计单个 shard。"""
    paths = arbitration_paths(project_dir)
    manifest_path = paths.shards_dir / shard / MANIFEST_NAME
    findings: list[dict[str, Any]] = []

    def add(rule_id: str, file: str, line: int, message: str, evidence: Any = None) -> None:
        findings.append(
            {
                "ruleId": rule_id,
                "severity": _RULE_SEVERITY.get(rule_id, "error"),
                "shard": shard,
                "file": file,
                "line": line,
                "message": message,
                "evidence": evidence,
            }
        )

    if not manifest_path.is_file():
        add("missing-registration", f"{shard}/{MANIFEST_NAME}", 0, "shard 没有 RegistrationManifest.json")
        return {"findings": findings, "verdict": "reject", "counts": {"errors": 1, "warnings": 0}}
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        add("missing-registration", f"{shard}/{MANIFEST_NAME}", 0, f"清单不是合法 JSON：{error}")
        return {"findings": findings, "verdict": "reject", "counts": {"errors": 1, "warnings": 0}}
    verdict = validate_manifest(raw, contract=contract)
    if not verdict["ok"]:
        for error in verdict["errors"]:
            add(
                "missing-registration",
                f"{shard}/{MANIFEST_NAME}",
                0,
                f"清单不合法：{error['path']} {error['message']}",
            )
        return {"findings": findings, "verdict": "reject", "counts": {"errors": len(findings), "warnings": 0}}
    manifest = verdict["value"]
    project_root = Path(project_dir).expanduser().resolve()
    scope_path = str(manifest["packageScope"]).replace(".", "/")
    java_root = project_root / "src" / "main" / "java"

    # 磁盘事实：该 shard 包作用域下的全部文件。
    scope_dir = java_root.joinpath(*scope_path.split("/"))
    actual_files: list[str] = []
    for item in _iter_java_files(scope_dir):
        try:
            actual_files.append(item.relative_to(project_root).as_posix())
        except ValueError:
            continue
    declared = {str(file).replace("\\", "/") for file in manifest["ownedFiles"]}

    # write-outside-scope：包内没声明的文件；missing-registration：声明了但不存在。
    for relative_path in actual_files:
        if not relative_path.startswith("src/main/java/"):
            continue
        if relative_path not in declared:
            add("write-outside-scope", relative_path, 1, "文件位于 shard 包内但未列入 ownedFiles")
    for file in sorted(declared):
        if not project_root.joinpath(*file.split("/")).is_file():
            add("missing-registration", file, 1, "清单里声明的 ownedFile 不存在")

    # main-class-touched
    entry = find_entry_file(project_dir, contract.get("platform", ""))
    if entry and entry in declared:
        add("main-class-touched", entry, 1, "入口类属于共享文件；请在清单里声明注册项，不要直接改它")

    # 源码级规则：只看 shard 自己拥有的文件。
    allowed_imports = allowlist or set()
    platform_prefix = _PLATFORM_PREFIX.get(str(contract.get("platform", "")))
    sources: dict[str, str] = {}
    for file in sorted(declared):
        absolute = project_root.joinpath(*file.split("/"))
        if not absolute.is_file() or not file.endswith(".java"):
            continue
        text = absolute.read_text(encoding="utf-8", errors="replace")
        sources[file] = text

        # import-outside-allowlist
        for match in _IMPORT_RE.finditer(text):
            fqn = match.group(1)
            line = _line_of(text, match.start())
            if _ALWAYS_ALLOWED.match(fqn):
                continue
            if fqn.startswith(f"{manifest['packageScope']}.") or fqn.startswith(
                f"{contract.get('packageName')}."
            ):
                continue
            if allowed_imports:
                # 随程序附带的索引只覆盖加载器 API（Fabric API / Forge / NeoForge），
                # 不含 Minecraft 本体与加载器入口命名空间；这些前缀按平台惯例放行，
                # 否则每个模组 shard 都会因为 import ModInitializer 之类被警告。
                if platform_prefix and platform_prefix.match(fqn):
                    continue
                if fqn not in allowed_imports:
                    if (contract.get("apiAllowlist") or {}).get("partial"):
                        add(
                            "import-outside-allowlist",
                            file,
                            line,
                            f"import {fqn} 不在冻结白名单内（索引是截断子集，"
                            "请用 javap 或官方文档确认）",
                            match.group(0),
                        )
                        findings[-1]["severity"] = "warning"
                    else:
                        add(
                            "import-outside-allowlist",
                            file,
                            line,
                            f"import {fqn} 不在冻结的 API 白名单内",
                            match.group(0),
                        )
            elif platform_prefix and not platform_prefix.match(fqn):
                add(
                    "import-outside-allowlist",
                    file,
                    line,
                    f"import {fqn} 不在 {contract.get('platform')} 包白名单内（没有 API 索引）",
                    match.group(0),
                )

        # 事件处理器规则。
        for handler in event_handlers(text):
            body = text[handler["bodyStart"] : handler["bodyEnd"] + 1]
            line = _line_of(text, handler["start"])
            event_type = event_type_of(handler["signature"])
            priority = priority_of(handler["annotation"])

            blocking = _BLOCKING_CALL.search(body)
            if blocking:
                add(
                    "async-io-in-listener",
                    file,
                    line,
                    "事件处理器里的阻塞 I/O 会跑在主线程上",
                    blocking.group(0),
                )
            if priority == "MONITOR" and _CANCELLABLE_MARKERS.search(body):
                add(
                    "missing-event-cancel",
                    file,
                    line,
                    "MONITOR 上的取消会被忽略：请把取消逻辑放到更早的优先级",
                    "priority = MONITOR",
                )
            priorities = contract.get("eventPriority") or {}
            if event_type and event_type in priorities:
                expected = str(priorities[event_type]).upper()
                if priority and priority != expected:
                    add(
                        "event-priority-mismatch",
                        file,
                        line,
                        f"契约把 {event_type} 固定为 {expected}，处理器用的是 {priority}",
                        f"priority = {priority}",
                    )
            if re.search(r"runTaskAsynchronously", body) and re.search(
                r"\bBukkit\.|\bgetServer\s*\(|\bsendMessage\s*\(", body
            ):
                add(
                    "scheduler-sync-blocking",
                    file,
                    line,
                    "异步任务体里调用了 Bukkit API",
                    "runTaskAsynchronously",
                )

        if re.search(r"runTaskAsynchronously", text) and re.search(r"\bBukkit\.(?:get|broadcast)", text):
            index = text.find("runTaskAsynchronously")
            add(
                "scheduler-sync-blocking",
                file,
                _line_of(text, index),
                "该类调度了异步任务，却在使用 Bukkit API",
                "runTaskAsynchronously",
            )

    # 扩展规则：每条都是 shard 自己文件里的事实。
    declared_keys = collect_declared_config_keys(project_dir)
    for file, text in sources.items():
        # public-class-name-mismatch
        public_type = _PUBLIC_TYPE_RE.search(text)
        if public_type and public_type.group(1) != re.sub(r"\.java$", "", file.split("/")[-1]):
            add(
                "public-class-name-mismatch",
                file,
                _line_of(text, public_type.start()),
                f"public 类型 {public_type.group(1)} 必须放在 {public_type.group(1)}.java",
            )

        # inventory-click-not-cancelled
        for handler in event_handlers(text):
            event_type = event_type_of(handler["signature"]) or ""
            if not re.match(r"^(?:InventoryClickEvent|InventoryDragEvent)$", event_type):
                continue
            body = text[handler["bodyStart"] : handler["bodyEnd"] + 1]
            if not re.search(r"setCancel(?:l)?ed\s*\(", body):
                add(
                    "inventory-click-not-cancelled",
                    file,
                    _line_of(text, handler["start"]),
                    f"{event_type} 处理器从不 setCancelled：请用面板身份判断并无条件取消",
                )

        # repeating-task-not-cancelled
        if re.search(r"runTaskTimer\s*\(|scheduleSyncRepeatingTask\s*\(", text) and not re.search(
            r"\.cancel\s*\(|BukkitTask", text
        ):
            at = re.search(r"runTaskTimer\s*\(|scheduleSyncRepeatingTask\s*\(", text)
            add(
                "repeating-task-not-cancelled",
                file,
                _line_of(text, at.start()),
                "调度了重复任务，但 shard 从不取消它",
            )

        # config-key-undeclared
        for match in _CONFIG_READ_RE.finditer(text):
            if match.group(1) not in declared_keys:
                add(
                    "config-key-undeclared",
                    file,
                    _line_of(text, match.start()),
                    f'配置键 "{match.group(1)}" 不在 config.yml，也不在任何清单的 configDefaults 里',
                )

        # legacy-color-code-not-translated
        if _LEGACY_COLOR_RE.search(text) and not _LEGACY_TRANSLATOR_RE.search(text):
            at = _LEGACY_COLOR_RE.search(text)
            add(
                "legacy-color-code-not-translated",
                file,
                _line_of(text, at.start()),
                "& 颜色码没有翻译调用就不会渲染",
            )

        # unfinished-todo
        todo = _TODO_RE.search(text)
        if todo:
            add(
                "unfinished-todo",
                file,
                _line_of(text, todo.start()),
                f"shard 在自己拥有的代码里留下了 {todo.group(1)}",
            )

    # listener-not-a-listener：注册为监听器就必须 implements Listener。
    for listener in manifest["bukkitRegistrations"]["listeners"]:
        simple = str(listener).split(".")[-1]
        target = next((file for file in manifest["ownedFiles"] if str(file).endswith(f"/{simple}.java")), None)
        if target is None:
            continue
        source = sources.get(target)
        if source is None:
            continue
        if not re.search(r"\bclass\s+[A-Za-z_$][\w$]*[^{]*\bimplements\b[^{]*\bListener\b", source):
            add(
                "listener-not-a-listener",
                target,
                1,
                f"{simple} 注册为监听器，但没有实现 Listener",
            )

    # command-executor-not-registered：声明的命令必须有人 setExecutor。
    for command in manifest["bukkitRegistrations"]["commands"]:
        statements = "\n".join(
            [
                *manifest["lifecycleHooks"]["initStatements"],
                *manifest["lifecycleHooks"]["onDisableStatements"],
            ]
        )
        wired = re.search(r"setExecutor\s*\(", statements) or any(
            re.search(r"setExecutor\s*\(", text) for text in sources.values()
        )
        if not wired:
            add(
                "command-executor-not-registered",
                f"{shard}/{MANIFEST_NAME}",
                0,
                f'命令 "{command.get("name")}" 已声明，但 shard 与 init 语句里都没有 setExecutor 调用',
            )

    # missing-registration：声明的类必须在磁盘上存在。
    owned_bases = {str(file).split("/")[-1].removesuffix(".java") for file in manifest["ownedFiles"]}
    declared_classes = [
        *(
            {"kind": "监听器", "fqn": fqn}
            for fqn in manifest["bukkitRegistrations"]["listeners"]
        ),
        *(
            {"kind": "命令", "fqn": command.get("class")}
            for command in manifest["bukkitRegistrations"]["commands"]
        ),
    ]
    for item in declared_classes:
        simple = str(item["fqn"]).split(".")[-1]
        if simple not in owned_bases:
            add(
                "missing-registration",
                f"{shard}/{MANIFEST_NAME}",
                0,
                f"声明的{item['kind']} {item['fqn']} 没有对应的源文件",
            )

    errors = sum(1 for finding in findings if finding["severity"] == "error")
    warnings = len(findings) - errors
    return {
        "findings": findings,
        "verdict": "reject" if errors > 0 else "warn" if warnings > 0 else "pass",
        "counts": {"errors": errors, "warnings": warnings},
    }


def cross_shard_findings(*, project_dir: str | Path, contract: dict[str, Any]) -> list[dict[str, Any]]:
    """跨 shard 检查：只有所有清单都摆上桌才能看见的事实。"""
    paths = arbitration_paths(project_dir)
    findings: list[dict[str, Any]] = []

    def add(rule_id: str, shard: str, file: str, line: int, message: str, evidence: Any = None) -> None:
        findings.append(
            {
                "ruleId": rule_id,
                "severity": _RULE_SEVERITY.get(rule_id, "warning"),
                "shard": shard,
                "file": file,
                "line": line,
                "message": message,
                "evidence": evidence,
            }
        )

    if not paths.shards_dir.is_dir():
        return findings

    entries: list[dict[str, Any]] = []
    for shard_dir in sorted(item for item in paths.shards_dir.iterdir() if item.is_dir()):
        manifest_path = shard_dir / MANIFEST_NAME
        if not manifest_path.is_file():
            continue
        try:
            verdict = validate_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
        if verdict["ok"]:
            entries.append({"shard": shard_dir.name, "manifest": verdict["value"]})
    if not entries:
        return findings
    manifest_file = lambda shard: f"{shard}/{MANIFEST_NAME}"  # noqa: E731
    priority_of = lambda shard: next(  # noqa: E731
        (
            entry["manifest"]["lifecycleHooks"]["onEnablePriority"]
            for entry in entries
            if entry["shard"] == shard
        ),
        50,
    )
    package_owner = {entry["manifest"]["packageScope"]: entry["shard"] for entry in entries}
    contract_types = {str(symbol.get("fqn")) for symbol in contract.get("symbols") or []}

    # listener-declared-twice
    listener_owner: dict[str, str] = {}
    for entry in entries:
        shard = entry["shard"]
        for listener in entry["manifest"]["bukkitRegistrations"]["listeners"]:
            if listener in listener_owner:
                add(
                    "listener-declared-twice",
                    shard,
                    manifest_file(shard),
                    0,
                    f"监听器 {listener} 也被 {listener_owner[listener]} 声明，会触发两次",
                    listener,
                )
            else:
                listener_owner[listener] = shard

    # duplicate-enable-priority
    by_priority: dict[int, list[str]] = {}
    for entry in entries:
        priority = entry["manifest"]["lifecycleHooks"]["onEnablePriority"]
        by_priority.setdefault(priority, []).append(entry["shard"])
    for priority, shards in by_priority.items():
        if len(shards) > 1:
            add(
                "duplicate-enable-priority",
                shards[-1],
                manifest_file(shards[-1]),
                0,
                f"onEnablePriority {priority} 被 {', '.join(shards)} 共用，顺序只能按 shard id 决胜",
                f"priority = {priority}",
            )

    permissions = {
        permission.get("node")
        for entry in entries
        for permission in entry["manifest"]["bukkitRegistrations"]["permissions"]
    }

    for entry in entries:
        shard = entry["shard"]
        manifest = entry["manifest"]

        # init-order-violation：init 语句构造了更晚运行的 shard 的类。
        for statement in manifest["lifecycleHooks"]["initStatements"]:
            constructed = re.search(r"new\s+([A-Za-z_$][\w$.]*)\s*\(", statement)
            if not constructed:
                continue
            owner = package_owner.get(".".join(constructed.group(1).split(".")[:-1]))
            if owner and owner != shard and priority_of(owner) > manifest["lifecycleHooks"]["onEnablePriority"]:
                add(
                    "init-order-violation",
                    shard,
                    manifest_file(shard),
                    0,
                    f"初始化了 {constructed.group(1)}（属于 {owner}，优先级 "
                    f"{priority_of(owner)}），早于它运行（{manifest['lifecycleHooks']['onEnablePriority']}）",
                    statement,
                )

        # command-permission-unregistered
        for command in manifest["bukkitRegistrations"]["commands"]:
            permission = command.get("permission")
            if permission and permission not in permissions:
                add(
                    "command-permission-unregistered",
                    shard,
                    manifest_file(shard),
                    0,
                    f'命令 "{command.get("name")}" 要求 {permission}，但没有 shard 声明它',
                    command.get("name"),
                )

        # field-type-unresolved
        for field in manifest.get("mainClassFields") or []:
            base = re.sub(r"<.*$", "", str(field.get("type") or "")).strip()
            if "." in base:
                continue
            if f"{contract.get('packageName')}.{base}" not in contract_types:
                add(
                    "field-type-unresolved",
                    shard,
                    manifest_file(shard),
                    0,
                    f'字段 {field.get("name")} 使用 "{base}"，既不是契约类型也不是全限定名',
                    field.get("type"),
                )
    return findings


def attempts_path(project_dir: str | Path) -> Path:
    return arbitration_paths(project_dir).reports_dir / "audit-attempts.json"


def read_attempts(project_dir: str | Path) -> dict[str, int]:
    path = attempts_path(project_dir)
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def write_attempts(project_dir: str | Path, attempts: dict[str, int]) -> Path:
    path = attempts_path(project_dir)
    write_text(path, json.dumps(attempts, ensure_ascii=False, indent=2) + "\n")
    return path


def audit_project(
    *,
    project_dir: str | Path,
    shard: str | None = None,
    max_retries: int = 3,
) -> dict[str, Any]:
    """审计全部 shard，并维护熔断器的尝试计数。"""
    contract = read_contract(project_dir)
    allowlist = read_allowlist(project_dir)
    paths = arbitration_paths(project_dir)
    if shard:
        shards = [shard]
    elif paths.shards_dir.is_dir():
        shards = sorted(item.name for item in paths.shards_dir.iterdir() if item.is_dir())
    else:
        shards = []
    if not shards:
        return {
            "shards": [],
            "findings": [],
            "verdict": "pass",
            "circuitOpen": False,
            "attempts": {},
            "maxRetries": max_retries,
        }

    results: list[dict[str, Any]] = [
        {
            "shard": name,
            **audit_shard(project_dir=project_dir, shard=name, contract=contract, allowlist=allowlist),
        }
        for name in shards
    ]

    # 跨 shard 事实只有在全部清单可见时才出现；归到需要行动的 shard 上再重算判定。
    if not shard:
        for finding in cross_shard_findings(project_dir=project_dir, contract=contract):
            target = next((result for result in results if result["shard"] == finding["shard"]), None)
            if target is not None:
                target["findings"].append(finding)
        for result in results:
            errors = sum(1 for finding in result["findings"] if finding["severity"] == "error")
            warnings = len(result["findings"]) - errors
            result["counts"] = {"errors": errors, "warnings": warnings}
            result["verdict"] = "reject" if errors > 0 else "warn" if warnings > 0 else "pass"

    attempts = read_attempts(project_dir)
    all_findings = [finding for result in results for finding in result["findings"]]
    for result in results:
        attempts[result["shard"]] = 0 if result["verdict"] == "pass" else attempts.get(result["shard"], 0) + 1
    write_attempts(project_dir, attempts)

    circuit_open = any(
        result["verdict"] != "pass" and attempts.get(result["shard"], 0) >= max_retries
        for result in results
    )
    verdict = (
        "reject"
        if any(result["verdict"] == "reject" for result in results)
        else "warn"
        if any(result["verdict"] == "warn" for result in results)
        else "pass"
    )
    return {
        "shards": results,
        "findings": all_findings,
        "verdict": verdict,
        "circuitOpen": circuit_open,
        "attempts": attempts,
        "maxRetries": max_retries,
    }
