"""阶段 1：冻结契约。

shard worker 只能实现契约里声明的东西。冻结一次、写死：

- ``contract/stubs/*.java``：接口与 DTO 的桩，worker 实现它们；
- ``contract/contract.json``：符号表、线程模型、事件优先级、API 白名单指纹；
- ``contract/api-allowlist.json``：worker 允许 import 的类，取自随程序附带的
  离线 API 索引；索引缺失时记录警告并退化为“平台包前缀”检查。

同样的输入必须产生同样的字节，因为契约哈希用于判断“有没有变”。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from .. import apiindex
from ..mcdev import lines
from .paths import (
    ArbitrationPaths,
    arbitration_paths,
    ensure_arbitration_layout,
    ensure_dir,
    resolve_inside,
    write_text,
)

CONTRACT_VERSION = 1
CONTRACT_MISSING = "E_CONTRACT_MISSING"

#: 平台 → 随程序附带的 API 索引目录名。
INDEX_LOADER = {
    "fabric": "fabric",
    "forge": "forge",
    "neoforge": "neoforge",
}

_HEADING_RE = re.compile(r"^## ([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)$", re.MULTILINE)
_MODULE_ID_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_PACKAGE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_INTERFACE_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")
_FIELD_RE = re.compile(r"^(.+?)\s+([A-Za-z_$][\w$]*)$")
_CLASSES_RATIO_RE = re.compile(r"classes=(\d+)/(\d+)")


class ContractError(ValueError):
    """契约相关的可读错误。"""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def canonical_json(value: Any) -> str:
    """键排序、两空格缩进、结尾换行。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def hash_of(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def pascal_case(text: str) -> str:
    return "".join(
        part[:1].upper() + part[1:]
        for part in re.split(r"[^A-Za-z0-9]+", str(text))
        if part
    )


def parse_api_index(text: str) -> list[str]:
    """从 API 索引 markdown 的 ``## 全限定类名`` 标题里取类名。"""
    return sorted({match.group(1) for match in _HEADING_RE.finditer(str(text))})


def load_api_allowlist(
    platform: str,
    minecraft_version: str,
    *,
    extra_allowlist: Iterable[str] = (),
    index_path: str | Path | None = None,
) -> dict[str, Any]:
    """加载某个平台版本线的允许导入类清单。

    没有索引时返回空清单 + 警告：审计规则退化为包前缀检查，不会卡住流水线。
    """
    extra = sorted({str(item) for item in extra_allowlist or ()})
    loader = INDEX_LOADER.get(platform)
    if loader is None:
        return {
            "source": None,
            "sha1": None,
            "classes": extra,
            "count": len(extra),
            "partial": True,
            "warning": f"不支持的平台 {platform}",
        }
    if index_path is not None:
        absolute = Path(index_path).expanduser()
        source_text = str(absolute)
    else:
        version = apiindex.bundled_mc_version(loader, minecraft_version)
        if version is None:
            absolute = None
            source_text = ""
        else:
            absolute = apiindex.bundled_root() / loader / f"{version}.md"
            source_text = str(absolute)
    if absolute is None or not Path(absolute).is_file():
        return {
            "source": None,
            "sha1": None,
            "classes": extra,
            "count": len(extra),
            "partial": True,
            "warning": (
                f"{platform} {minecraft_version} 没有随程序附带的 API 索引；"
                "白名单审计退化为平台包前缀检查"
            ),
        }
    text = Path(absolute).read_text(encoding="utf-8", errors="replace")
    classes = parse_api_index(text)
    ratio = _CLASSES_RATIO_RE.search(text)
    partial = bool(ratio and int(ratio.group(1)) < int(ratio.group(2))) or "TRUNCATED" in text
    merged = sorted(set(classes) | set(extra))
    return {
        "source": source_text,
        "sha1": hashlib.sha1(text.encode("utf-8")).hexdigest(),
        "classes": merged,
        "count": len(merged),
        "partial": partial,
    }


def normalize_module(raw: Any) -> dict[str, Any]:
    """接受短形式 ``"storage"`` 或显式 ``{id, methods, dto, ...}``。"""
    module = {"id": raw} if isinstance(raw, str) else dict(raw or {})
    module_id = module.get("id")
    if not isinstance(module_id, str) or not _MODULE_ID_RE.match(module_id):
        raise ContractError(
            f"module id 必须是 kebab-case（收到 {module_id!r}）"
        )

    def as_list(value: Any) -> list[str]:
        return [str(item) for item in value] if isinstance(value, list) else []

    dto: list[dict[str, Any]] = []
    raw_dto = module.get("dto")
    if isinstance(raw_dto, list):
        for entry in raw_dto:
            if isinstance(entry, str):
                dto.append({"name": entry, "fields": []})
            elif isinstance(entry, dict):
                dto.append({"name": str(entry.get("name") or ""), "fields": as_list(entry.get("fields"))})
    interface_name = module.get("interfaceName")
    return {
        "id": module_id,
        "interfaceName": interface_name
        if isinstance(interface_name, str) and _INTERFACE_RE.match(interface_name)
        else None,
        "threadModel": "async" if module.get("threadModel") == "async" else "sync",
        "doc": module.get("doc") if isinstance(module.get("doc"), str) else None,
        "methods": as_list(module.get("methods")),
        "dto": dto,
        "configKeys": as_list(module.get("configKeys")),
        "permissions": as_list(module.get("permissions")),
    }


def render_interface_stub(
    *,
    package_name: str,
    type_name: str,
    module_id: str,
    methods: list[str],
    thread_model: str = "sync",
    doc: str | None = None,
) -> str:
    body = (
        ["    // No methods frozen for this module yet."]
        if not methods
        else [f"    {method if method.endswith(';') else method + ';'}" for method in methods]
    )
    if isinstance(doc, str) and doc.strip():
        doc_lines = [f" * {line}" for line in doc.strip().splitlines()]
    else:
        doc_lines = [f" * Frozen contract for the {{@code {module_id}}} shard (minecraft-dev v0.12.0)."]
    return "\n".join(
        [
            f"package {package_name};",
            "",
            "/**",
            *doc_lines,
            " * Shards implement this interface; they must not change it.",
            f" * Thread model: {thread_model} (frozen by the contract).",
            " */",
            f"public interface {type_name} {{",
            *body,
            "}",
            "",
        ]
    )


def render_dto_stub(
    *,
    package_name: str,
    type_name: str,
    fields: list[str],
    java_version: int,
) -> str:
    parsed: list[tuple[str, str]] = []
    for field in fields:
        match = _FIELD_RE.match(str(field).strip())
        if not match:
            raise ContractError(f'DTO 字段必须写成 "Type name"（收到 {field!r}）')
        parsed.append((match.group(1).strip(), match.group(2)))
    header = [
        f"package {package_name};",
        "",
        "/**",
        " * Frozen data transfer object for the contract (minecraft-dev v0.12.0).",
        " */",
    ]
    if java_version >= 16:
        args = ", ".join(f"{field_type} {name}" for field_type, name in parsed)
        return "\n".join([*header, f"public record {type_name}({args}) {{}}", ""])
    lines_out = [*header, f"public final class {type_name} {{"]
    lines_out.extend(f"    private final {field_type} {name};" for field_type, name in parsed)
    lines_out.append("")
    ctor_args = ", ".join(f"{field_type} {name}" for field_type, name in parsed)
    lines_out.append(f"    public {type_name}({ctor_args}) {{")
    lines_out.extend(f"        this.{name} = {name};" for _field_type, name in parsed)
    lines_out.append("    }")
    lines_out.append("")
    for field_type, name in parsed:
        lines_out.extend(
            [
                f"    public {field_type} {name}() {{",
                f"        return this.{name};",
                "    }",
                "",
            ]
        )
    lines_out.append("}")
    lines_out.append("")
    return "\n".join(lines_out)


def build_contract_model(
    *,
    platform: str,
    minecraft_version: str,
    package_name: str = "mcdev.contract",
    modules: list[Any],
    allowlist: dict[str, Any] | None = None,
    java_version: int | None = None,
    event_priority: dict[str, str] | None = None,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """构造契约模型与 stub 源码，不碰文件系统。"""
    if platform not in lines.PLATFORM_LINES:
        raise ContractError(f"未知平台：{platform}")
    supported = [str(entry["default_mc_version"]) for entry in lines.PLATFORM_LINES[platform]]
    if minecraft_version not in supported:
        raise ContractError(
            f"{platform} 不支持 {minecraft_version}；支持的完整版本：{', '.join(supported)}"
        )
    level = (
        int(java_version)
        if java_version is not None
        else lines.default_java_version(platform, minecraft_version)
    )
    normalized = [normalize_module(item) for item in (modules or [])]
    if not normalized:
        raise ContractError("至少需要一个 module")
    seen: set[str] = set()
    for module in normalized:
        if module["id"] in seen:
            raise ContractError(f"module id 重复：{module['id']}")
        seen.add(module["id"])
    if not _PACKAGE_RE.match(package_name or ""):
        raise ContractError(f"无效的契约包名：{package_name}")

    allow = allowlist or {"source": None, "sha1": None, "classes": [], "count": 0}
    warnings: list[str] = []
    if allow.get("warning"):
        warnings.append(str(allow["warning"]))

    symbols: list[dict[str, Any]] = []
    stubs: list[dict[str, str]] = []
    package_path = package_name.replace(".", "/")

    for module in normalized:
        type_name = module["interfaceName"] or f"{pascal_case(module['id'])}Service"
        content = render_interface_stub(
            package_name=package_name,
            type_name=type_name,
            module_id=module["id"],
            methods=module["methods"],
            thread_model=module["threadModel"],
            doc=module["doc"],
        )
        fqn = f"{package_name}.{type_name}"
        stubs.append({"file": f"{package_path}/{type_name}.java", "content": content, "fqn": fqn})
        symbols.append(
            {
                "kind": "interface",
                "fqn": fqn,
                "module": module["id"],
                "threadModel": module["threadModel"],
                "methods": module["methods"],
            }
        )
        for dto in module["dto"]:
            dto_name = pascal_case(dto["name"])
            dto_content = render_dto_stub(
                package_name=package_name,
                type_name=dto_name,
                fields=dto["fields"],
                java_version=level,
            )
            dto_fqn = f"{package_name}.{dto_name}"
            stubs.append(
                {"file": f"{package_path}/{dto_name}.java", "content": dto_content, "fqn": dto_fqn}
            )
            symbols.append(
                {"kind": "record", "fqn": dto_fqn, "module": module["id"], "fields": dto["fields"]}
            )

    config_keys = sorted({key for module in normalized for key in module["configKeys"]})
    permission_nodes = sorted({node for module in normalized for node in module["permissions"]})
    model = {
        "version": CONTRACT_VERSION,
        "platform": platform,
        "minecraftVersion": minecraft_version,
        "javaVersion": level,
        "packageName": package_name,
        "generatedAt": generated_at or datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "modules": [
            {
                "id": module["id"],
                "interface": f"{package_name}.{module['interfaceName'] or pascal_case(module['id']) + 'Service'}",
                "methods": module["methods"],
                "dto": [f"{package_name}.{pascal_case(dto['name'])}" for dto in module["dto"]],
            }
            for module in normalized
        ],
        "symbols": symbols,
        "constants": {"configKeys": config_keys, "permissionNodes": permission_nodes},
        "eventPriority": dict(event_priority or {}),
        "apiAllowlist": {
            "source": allow.get("source"),
            "sha1": allow.get("sha1"),
            "count": allow.get("count", 0),
        },
    }
    return {"model": model, "stubs": stubs, "warnings": warnings}


def cleanup_stubs(project_dir: str | Path, previous: dict[str, Any]) -> list[str]:
    """删除上一次冻结生成的 stub，避免重新冻结后留下孤儿接口。"""
    package_name = str(previous.get("packageName") or "")
    if not package_name:
        return []
    package_path = package_name.replace(".", "/")
    removed: list[str] = []
    for symbol in previous.get("symbols") or []:
        simple = str(symbol.get("fqn") or "").split(".")[-1]
        for target in (
            Path(project_dir) / ".mcdev" / "contract" / package_path / f"{simple}.java",
            Path(project_dir) / "src" / "main" / "java" / package_path / f"{simple}.java",
        ):
            if target.is_file():
                try:
                    target.unlink()
                    removed.append(str(target))
                except OSError:
                    pass
    return removed


def freeze_contract(
    project_dir: str | Path,
    *,
    platform: str,
    minecraft_version: str,
    package_name: str = "mcdev.contract",
    modules: list[Any],
    extra_allowlist: Iterable[str] = (),
    allowlist_note: str = "",
    force: bool = False,
    index_path: str | Path | None = None,
    java_version: int | None = None,
    event_priority: dict[str, str] | None = None,
) -> dict[str, Any]:
    """把契约冻结到 ``<project>/.mcdev/contract/``。"""
    paths = arbitration_paths(project_dir)
    if paths.contract_file.is_file() and not force:
        raise ContractError(
            f"契约已冻结在 {paths.contract_file}；需要替换时传 force=true",
            code="E_CONTRACT_EXISTS",
        )
    previous = None
    if paths.contract_file.is_file():
        try:
            previous = json.loads(paths.contract_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous = None
    if previous and force:
        cleanup_stubs(project_dir, previous)

    allowlist = load_api_allowlist(
        platform,
        minecraft_version,
        extra_allowlist=extra_allowlist,
        index_path=index_path,
    )
    built = build_contract_model(
        platform=platform,
        minecraft_version=minecraft_version,
        package_name=package_name,
        modules=modules,
        allowlist=allowlist,
        java_version=java_version,
        event_priority=event_priority,
    )
    model = built["model"]
    model["apiAllowlist"]["partial"] = allowlist.get("partial") is True
    if allowlist_note:
        model["apiAllowlist"]["note"] = str(allowlist_note)

    ensure_arbitration_layout(project_dir)
    ensure_dir(paths.contract_dir.joinpath(*model["packageName"].split(".")))
    mirrored: list[str] = []
    for stub in built["stubs"]:
        target = resolve_inside(project_dir, ".mcdev", "contract", stub["file"])
        write_text(target, stub["content"])
        mirror = resolve_inside(project_dir, "src", "main", "java", stub["file"])
        ensure_dir(mirror.parent)
        if not mirror.is_file() or mirror.read_text(encoding="utf-8", errors="replace") != stub["content"]:
            write_text(mirror, stub["content"])
        mirrored.append(mirror.relative_to(Path(project_dir).resolve()).as_posix())

    write_text(paths.contract_file, json.dumps(model, ensure_ascii=False, indent=2) + "\n")
    allowlist_payload = {
        "source": model["apiAllowlist"].get("source"),
        "sha1": model["apiAllowlist"].get("sha1"),
        "count": model["apiAllowlist"].get("count"),
        "partial": model["apiAllowlist"].get("partial"),
        "note": model["apiAllowlist"].get("note"),
        "classes": allowlist["classes"],
    }
    write_text(paths.allowlist_file, json.dumps(allowlist_payload, ensure_ascii=False, indent=2) + "\n")
    return {
        "contractFile": str(paths.contract_file),
        "stubCount": len(built["stubs"]),
        "mirrored": mirrored,
        "allowlistCount": allowlist["count"],
        "contractHash": hash_of(model),
        "warnings": built["warnings"],
    }


def read_contract(project_dir: str | Path) -> dict[str, Any]:
    paths = arbitration_paths(project_dir)
    if not paths.contract_file.is_file():
        raise ContractError(
            f"{paths.root} 下没有冻结的契约；先执行 action=freeze", code=CONTRACT_MISSING
        )
    return json.loads(paths.contract_file.read_text(encoding="utf-8"))


def read_allowlist(project_dir: str | Path) -> set[str]:
    paths = arbitration_paths(project_dir)
    if not paths.allowlist_file.is_file():
        return set()
    try:
        parsed = json.loads(paths.allowlist_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    classes = parsed.get("classes")
    return {str(item) for item in classes} if isinstance(classes, list) else set()


def contract_paths(project_dir: str | Path) -> ArbitrationPaths:
    return arbitration_paths(project_dir)
