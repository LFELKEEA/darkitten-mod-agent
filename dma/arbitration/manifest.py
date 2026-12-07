"""阶段 2：注册清单（RegistrationManifest.json）。

shard worker 只写自己的代码，不碰入口类、构建脚本或元数据；它需要的依赖、
生命周期语句、监听器、命令、权限、配置默认值全部写在清单里，由合并步骤
一次性、确定性地应用。这就是并行 shard 不会互相踩文件的根本原因。

模块是纯函数：不读写文件系统，便于单测。
"""

from __future__ import annotations

import re
from typing import Any

MANIFEST_NAME = "RegistrationManifest.json"
MANIFEST_VERSION = 1

DEPENDENCY_SCOPES = ("compile", "runtime", "compileOnly", "test")
PERMISSION_DEFAULTS = ("true", "false", "op", "not op")

_DENIED_BASENAMES = (
    re.compile(r"^plugin\.yml$", re.IGNORECASE),
    re.compile(r"^build\.gradle(\.kts)?$", re.IGNORECASE),
    re.compile(r"^settings\.gradle(\.kts)?$", re.IGNORECASE),
    re.compile(r"^gradle\.properties$", re.IGNORECASE),
    re.compile(r"^fabric\.mod\.json$", re.IGNORECASE),
    re.compile(r"^mods\.toml$", re.IGNORECASE),
    re.compile(r"^neoforge\.mods\.toml$", re.IGNORECASE),
    re.compile(r"^mcmod\.info$", re.IGNORECASE),
    re.compile(r"^pack\.mcmeta$", re.IGNORECASE),
)

_KEBAB = re.compile(r"^[a-z][a-z0-9-]*$")
_PACKAGE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
_FQCN = re.compile(r"^[a-z][a-z0-9_]*(\.[A-Za-z_$][\w$]*)+$")
_COMMAND_NAME = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_PERMISSION_NODE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_RELATIVE_PATH = re.compile(
    r"^(?!/)(?!.*(?:^|/)\.\.(?:/|$))(?!.*://)[A-Za-z0-9._\-/]+\.[A-Za-z0-9]+$"
)
_FIELD_TYPE = re.compile(r"^[A-Za-z_$][\w$.<>\[\], ?]*$")
_FIELD_NAME = re.compile(r"^[a-z][A-Za-z0-9_]*$")

KNOWN_KEYS = {
    "version",
    "shardId",
    "packageScope",
    "ownedFiles",
    "mavenDependencies",
    "lifecycleHooks",
    "bukkitRegistrations",
    "configDefaults",
    "modMetadata",
    "mainClassFields",
}


def empty_manifest(shard_id: str) -> dict[str, Any]:
    return {
        "version": MANIFEST_VERSION,
        "shardId": shard_id,
        "packageScope": "",
        "ownedFiles": [],
        "mavenDependencies": [],
        "lifecycleHooks": {"onEnablePriority": 50, "initStatements": [], "onDisableStatements": []},
        "bukkitRegistrations": {"listeners": [], "commands": [], "permissions": []},
        "configDefaults": {},
        "modMetadata": {},
        "mainClassFields": [],
    }


def is_denied_file(relative_path: str) -> bool:
    base = str(relative_path).replace("\\", "/").split("/")[-1]
    return any(pattern.match(base) for pattern in _DENIED_BASENAMES)


def validate_manifest(raw: Any, *, contract: dict[str, Any] | None = None, strict: bool = True) -> dict[str, Any]:
    """校验一份清单；一次收集全部问题，而不是遇到第一个就抛。"""
    errors: list[dict[str, str]] = []

    def fail(path: str, message: str) -> None:
        errors.append({"path": path, "message": message})

    if not isinstance(raw, dict):
        return {"ok": False, "errors": [{"path": "", "message": "清单必须是 JSON 对象"}], "value": None}

    if strict:
        for key in raw:
            if key not in KNOWN_KEYS:
                fail(str(key), f"未知清单字段 {key!r}")

    shard_id = raw.get("shardId")
    if not isinstance(shard_id, str) or not _KEBAB.match(shard_id):
        fail("shardId", "shardId 必须是 kebab-case，例如 storage-shard")
    elif contract and not any(
        module.get("id") == shard_id for module in (contract.get("modules") or [])
    ):
        fail("shardId", f"shard {shard_id} 不在冻结契约内")

    package_scope = raw.get("packageScope")
    if not isinstance(package_scope, str) or not _PACKAGE.match(package_scope):
        fail(
            "packageScope",
            "packageScope 必须是点分 Java 包名，例如 com.example.mod.shard.storage",
        )

    owned_files = raw.get("ownedFiles")
    if not isinstance(owned_files, list):
        fail("ownedFiles", "ownedFiles 必须是项目相对路径数组")
    else:
        if not owned_files:
            fail("ownedFiles", "shard 至少要拥有一个文件")
        scope_path = (
            package_scope.replace(".", "/")
            if isinstance(package_scope, str) and _PACKAGE.match(package_scope)
            else None
        )
        seen_files: set[str] = set()
        for index, file in enumerate(owned_files):
            at = f"ownedFiles[{index}]"
            if not isinstance(file, str) or not _RELATIVE_PATH.match(file):
                fail(at, "必须是项目相对路径（不要前导斜杠、不要 ..、不要 URL）")
                continue
            if file in seen_files:
                fail(at, f"重复的 owned file {file}")
            seen_files.add(file)
            if is_denied_file(file):
                fail(at, f"shard 不能拥有共享文件 {file}；请在清单中声明注册")
            if scope_path and scope_path not in file:
                fail(at, f"owned file {file} 不在 packageScope {package_scope} 内")

    deps = raw.get("mavenDependencies")
    if not isinstance(deps, list):
        fail("mavenDependencies", "mavenDependencies 必须是数组（没有就写 []）")
    else:
        for index, dep in enumerate(deps):
            at = f"mavenDependencies[{index}]"
            if not isinstance(dep, dict):
                fail(at, "依赖必须是对象")
                continue
            for key in ("group", "name", "version"):
                if not isinstance(dep.get(key), str) or not str(dep.get(key)).strip():
                    fail(f"{at}.{key}", f"{key} 必须是非空字符串")
            if "scope" in dep and dep.get("scope") not in DEPENDENCY_SCOPES:
                fail(f"{at}.scope", f"scope 必须是 {', '.join(DEPENDENCY_SCOPES)} 之一")
            for key in dep:
                if key not in ("group", "name", "version", "scope"):
                    fail(f"{at}.{key}", "未知依赖字段")

    hooks = raw.get("lifecycleHooks")
    if not isinstance(hooks, dict):
        fail("lifecycleHooks", "lifecycleHooks 必须是对象")
    else:
        priority = hooks.get("onEnablePriority")
        if priority is not None and (
            not isinstance(priority, int) or isinstance(priority, bool) or priority < 0 or priority > 100
        ):
            fail("lifecycleHooks.onEnablePriority", "onEnablePriority 必须是 0..100 的整数")
        for key in ("initStatements", "onDisableStatements"):
            items = hooks.get(key)
            if items is None:
                continue
            if not isinstance(items, list):
                fail(f"lifecycleHooks.{key}", "必须是单行语句数组")
                continue
            for index, statement in enumerate(items):
                at = f"lifecycleHooks.{key}[{index}]"
                if not isinstance(statement, str) or not statement.strip():
                    fail(at, "语句必须是非空字符串")
                elif "\r" in statement or "\n" in statement:
                    fail(at, "语句必须保持单行；合并步骤会把它缩进到入口类")

    registrations = raw.get("bukkitRegistrations")
    if not isinstance(registrations, dict):
        fail("bukkitRegistrations", "bukkitRegistrations 必须是对象")
    else:
        listeners = registrations.get("listeners", [])
        if not isinstance(listeners, list):
            fail("bukkitRegistrations.listeners", "必须是类名数组")
        else:
            for index, listener in enumerate(listeners):
                if not isinstance(listener, str) or not _FQCN.match(listener):
                    fail(f"bukkitRegistrations.listeners[{index}]", "listener 必须是全限定类名")
        commands = registrations.get("commands", [])
        if not isinstance(commands, list):
            fail("bukkitRegistrations.commands", "必须是数组")
        else:
            for index, command in enumerate(commands):
                at = f"bukkitRegistrations.commands[{index}]"
                if not isinstance(command, dict):
                    fail(at, "command 必须是对象")
                    continue
                if not isinstance(command.get("name"), str) or not _COMMAND_NAME.match(command.get("name") or ""):
                    fail(f"{at}.name", "命令名必须是小写 kebab-case")
                if not isinstance(command.get("class"), str) or not _FQCN.match(command.get("class") or ""):
                    fail(f"{at}.class", "命令类必须是全限定类名")
                if "permission" in command and (
                    not isinstance(command.get("permission"), str)
                    or not _PERMISSION_NODE.match(command.get("permission") or "")
                ):
                    fail(f"{at}.permission", "权限必须是小写点分节点")
        permissions = registrations.get("permissions", [])
        if not isinstance(permissions, list):
            fail("bukkitRegistrations.permissions", "必须是数组")
        else:
            for index, permission in enumerate(permissions):
                at = f"bukkitRegistrations.permissions[{index}]"
                if not isinstance(permission, dict):
                    fail(at, "permission 必须是对象")
                    continue
                if not isinstance(permission.get("node"), str) or not _PERMISSION_NODE.match(permission.get("node") or ""):
                    fail(f"{at}.node", "权限节点必须是小写点分")
                default = permission.get("default")
                if default is not None and str(default).lower() not in PERMISSION_DEFAULTS:
                    fail(f"{at}.default", f"default 必须是 {', '.join(PERMISSION_DEFAULTS)} 之一")

    fields = raw.get("mainClassFields")
    if fields is not None:
        if not isinstance(fields, list):
            fail("mainClassFields", "必须是 { type, name } 数组")
        else:
            seen_fields: set[str] = set()
            for index, field in enumerate(fields):
                at = f"mainClassFields[{index}]"
                if not isinstance(field, dict):
                    fail(at, "field 必须是对象")
                    continue
                if not isinstance(field.get("type"), str) or not _FIELD_TYPE.match(field.get("type") or ""):
                    fail(f"{at}.type", "type 必须是 Java 类型")
                if not isinstance(field.get("name"), str) or not _FIELD_NAME.match(field.get("name") or ""):
                    fail(f"{at}.name", "name 必须是小写开头的驼峰标识符")
                elif field.get("name") in seen_fields:
                    fail(f"{at}.name", f"字段 {field.get('name')} 重复")
                else:
                    seen_fields.add(str(field.get("name")))

    mod_metadata = raw.get("modMetadata")
    if mod_metadata is not None and not isinstance(mod_metadata, dict):
        fail("modMetadata", "必须是并入 fabric.mod.json / mcmod.info 的对象")

    config_defaults = raw.get("configDefaults")
    if config_defaults is not None:
        if not isinstance(config_defaults, dict):
            fail("configDefaults", "必须是对象")
        else:
            for key, value in config_defaults.items():
                if not isinstance(value, (str, int, float, bool)) or value is None:
                    fail(f"configDefaults.{key}", "值必须是字符串、数字或布尔")

    errors_list = errors
    return {
        "ok": not errors_list,
        "errors": errors_list,
        "value": normalize_manifest(raw) if not errors_list else None,
    }


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def normalize_manifest(raw: dict[str, Any]) -> dict[str, Any]:
    hooks = raw.get("lifecycleHooks") or {}
    registrations = raw.get("bukkitRegistrations") or {}
    return {
        "version": MANIFEST_VERSION,
        "shardId": raw.get("shardId"),
        "packageScope": raw.get("packageScope"),
        "ownedFiles": _as_list(raw.get("ownedFiles")),
        "mavenDependencies": [
            {
                "group": str(dep.get("group", "")).strip(),
                "name": str(dep.get("name", "")).strip(),
                "version": str(dep.get("version", "")).strip(),
                "scope": dep.get("scope") or "compile",
            }
            for dep in _as_list(raw.get("mavenDependencies"))
            if isinstance(dep, dict)
        ],
        "lifecycleHooks": {
            "onEnablePriority": hooks.get("onEnablePriority", 50)
            if isinstance(hooks.get("onEnablePriority", 50), int)
            else 50,
            "initStatements": _as_list(hooks.get("initStatements")),
            "onDisableStatements": _as_list(hooks.get("onDisableStatements")),
        },
        "bukkitRegistrations": {
            "listeners": _as_list(registrations.get("listeners")),
            "commands": [dict(item) for item in _as_list(registrations.get("commands")) if isinstance(item, dict)],
            "permissions": [
                dict(item) for item in _as_list(registrations.get("permissions")) if isinstance(item, dict)
            ],
        },
        "configDefaults": dict(raw.get("configDefaults") or {}),
        "modMetadata": dict(raw.get("modMetadata") or {}),
        "mainClassFields": [
            {"type": str(field.get("type", "")).strip(), "name": field.get("name")}
            for field in _as_list(raw.get("mainClassFields"))
            if isinstance(field, dict)
        ],
    }


def cross_validate(entries: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """跨 shard 冲突：归属重叠是硬错误，其余报告给上游决定。"""
    owned_by: dict[str, str] = {}
    command_by: dict[str, str] = {}
    permission_by: dict[str, dict[str, Any]] = {}
    conflicts: dict[str, list[dict[str, Any]]] = {
        "ownedFiles": [],
        "commands": [],
        "permissions": [],
        "dependencies": [],
    }
    for entry in entries:
        shard = str(entry.get("shardId"))
        manifest = entry.get("manifest") or {}
        for file in manifest.get("ownedFiles") or []:
            if file in owned_by:
                conflicts["ownedFiles"].append({"file": file, "shards": [owned_by[file], shard]})
            else:
                owned_by[str(file)] = shard
        registrations = manifest.get("bukkitRegistrations") or {}
        for command in registrations.get("commands") or []:
            name = command.get("name")
            if name in command_by:
                conflicts["commands"].append(
                    {"name": name, "shards": [command_by[name], shard], "kept": command_by[name]}
                )
            else:
                command_by[str(name)] = shard
        for permission in registrations.get("permissions") or []:
            node = permission.get("node")
            previous = permission_by.get(node)
            if previous and str(previous.get("default") or "op").lower() != str(
                permission.get("default") or "op"
            ).lower():
                conflicts["permissions"].append(
                    {
                        "node": node,
                        "shards": [previous.get("shard"), shard],
                        "defaults": [previous.get("default"), permission.get("default")],
                    }
                )
            elif previous is None:
                permission_by[str(node)] = {"shard": shard, "default": permission.get("default")}
    return conflicts
