"""合并步骤的构建脚本手术。

模板的 ``dependencies`` 块里有一行 ``// [mc:dependencies]``；合并只在锚点后
逐行追加，不改写脚本的其余部分——用正则重写 Gradle 脚本正是构建文件坏掉的
常见原因，所以规则是“锚点进，行追加，锚点保留”。

Paper 模板是 Kotlin DSL（``build.gradle.kts``），其余模板是 Groovy；同一个
``implementation`` / ``compileOnly`` 的写法不同（``'x:y:z'`` vs ``("x:y:z")``）。
"""

from __future__ import annotations

import re
from typing import Any

DEPENDENCY_ANCHOR = "// [mc:dependencies]"

CONFIGURATIONS = {
    "groovy": {
        "compile": "implementation",
        "runtime": "runtimeOnly",
        "compileOnly": "compileOnly",
        "test": "testImplementation",
    },
    "kotlin": {
        "compile": "implementation",
        "runtime": "runtimeOnly",
        "compileOnly": "compileOnly",
        "test": "testImplementation",
    },
}

SUPPORTED_SCOPES = tuple(CONFIGURATIONS["groovy"])


def dialect_of(path: str) -> str:
    return "kotlin" if str(path).lower().endswith(".kts") else "groovy"


def has_dependency_anchor(content: str) -> bool:
    return any(line.strip() == DEPENDENCY_ANCHOR for line in str(content).splitlines())


def render_dependency_line(dialect: str, dep: dict[str, Any]) -> str:
    configuration = CONFIGURATIONS.get(dialect, {}).get(str(dep.get("scope") or "compile"))
    if not configuration:
        raise ValueError(f"不支持的依赖 scope：{dep.get('scope')}")
    coordinate = f"{dep.get('group')}:{dep.get('name')}:{dep.get('version')}"
    return f'{configuration}("{coordinate}")' if dialect == "kotlin" else f"{configuration} '{coordinate}'"


def inject_dependencies(
    *, content: str, dialect: str, dependencies: list[dict[str, Any]]
) -> dict[str, Any]:
    """在锚点后插入依赖行；脚本里已有的坐标跳过，重复合并不会翻倍。"""
    text = str(content)
    lines = text.splitlines()
    anchor_index = next(
        (index for index, line in enumerate(lines) if line.strip() == DEPENDENCY_ANCHOR), -1
    )
    if anchor_index < 0:
        return {
            "content": text,
            "inserted": [],
            "skipped": [
                f"{dep.get('group')}:{dep.get('name')}:{dep.get('version')}" for dep in dependencies
            ],
            "anchor": False,
        }

    match = re.match(r"^(\s*)", lines[anchor_index])
    anchor_indent = match.group(1) if match else ""
    member_indent = f"{anchor_indent}    "
    inserted: list[str] = []
    skipped: list[str] = []
    additions: list[str] = []
    for dep in dependencies:
        coordinate = f"{dep.get('group')}:{dep.get('name')}:{dep.get('version')}"
        already = re.search(
            r"(?:^|[\s'\"(:])" + re.escape(coordinate) + r"(?:['\")]|$)", text
        )
        if already:
            skipped.append(coordinate)
            continue
        additions.append(f"{member_indent}{render_dependency_line(dialect, dep)}")
        inserted.append(coordinate)
    if not additions:
        return {"content": text, "inserted": inserted, "skipped": skipped, "anchor": True}
    lines[anchor_index + 1 : anchor_index + 1] = additions
    return {"content": "\n".join(lines), "inserted": inserted, "skipped": skipped, "anchor": True}
