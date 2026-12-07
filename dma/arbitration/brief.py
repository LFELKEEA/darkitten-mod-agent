"""阶段 2 细节：shard 任务书（BRIEF.md）。

每个 worker 都拿到同样的前两块和自己的第三块：

1. 全局规则（Minecraft worker 能做什么、不能做什么）；
2. 冻结契约的规范化 JSON；
3. 本 shard 的任务。

前两块逐字节相同，是 prefix-cache 友好的唯一可控部分；``prefix_hash`` 用来证明。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .contract import canonical_json, hash_of
from .paths import arbitration_paths, write_text

GLOBAL_RULES = """You are a shard worker on a Minecraft project. Work only inside the files listed for your shard.

Rules (non-negotiable):
1. Never edit the main class, plugin.yml / fabric.mod.json / mods.toml, build.gradle(.kts) or any file another shard owns. Declare what you need in RegistrationManifest.json instead.
2. Implement the frozen interfaces; do not change their signatures, package names or DTO shapes. If the contract is wrong, stop and report it — do not patch around it.
3. Signatures must come from the bundled API index for this exact line (references/api-index/<version>.md) or the official documentation. Never write an API signature from memory.
4. Keep the event-handler thread rules: no blocking I/O in handlers, no Bukkit API inside async tasks, do not cancel at MONITOR.
5. Stay on the platform's Java level; do not use syntax newer than the project's toolchain.
6. At the end, write RegistrationManifest.json with every dependency, listener, command, permission, lifecycle statement and config default your code needs."""


def contract_block(contract: dict[str, Any]) -> str:
    """只放契约自己的数据，不放 shard 数据：两个 shard 必须哈希同一个值。"""
    return canonical_json(
        {
            "version": contract.get("version"),
            "platform": contract.get("platform"),
            "minecraftVersion": contract.get("minecraftVersion"),
            "javaVersion": contract.get("javaVersion"),
            "packageName": contract.get("packageName"),
            "modules": contract.get("modules"),
            "symbols": contract.get("symbols"),
            "constants": contract.get("constants"),
            "eventPriority": contract.get("eventPriority"),
            "apiAllowlist": contract.get("apiAllowlist"),
        }
    )


def prefix_hash(block1: str, block2: str) -> str:
    return hash_of(f"{block1}\n\n{block2}")


def _pascal(text: str) -> str:
    return "".join(
        part[:1].upper() + part[1:]
        for part in str(text).replace("_", "-").split("-")
        if part
    )


def shard_task_block(*, contract: dict[str, Any], shard: str, module: dict[str, Any]) -> str:
    short = shard[:-6] if shard.endswith("-shard") else shard
    scope = f"{contract.get('packageName')}.shard.{short.replace('-', '')}"
    type_name = f"{_pascal(short)}Service"
    lines = [
        f"## Your shard: {shard}",
        "",
        f"Package scope: `{scope}` — put every file under `src/main/java/{scope.replace('.', '/')}/`.",
        "",
        "Implement the frozen interface:",
    ]
    if module.get("interface"):
        lines.append(f"- `{module['interface']}` ({type_name})")
    methods = module.get("methods") or []
    if methods:
        lines.extend(["", "Frozen methods:", ""])
        lines.extend(f"- `{method}`" for method in methods)
    dto = module.get("dto") or []
    if dto:
        lines.extend(["", "DTOs already frozen for this module:", ""])
        lines.extend(f"- `{item}`" for item in dto)
    lines.extend(
        [
            "",
            "Deliverables:",
            f"1. The implementation class(es) in `{scope}`.",
            "2. RegistrationManifest.json in this shard directory, with every registration your code needs.",
            "3. Nothing under any shared path (main class, metadata, build script, other shards' packages).",
            "",
            "Acceptance: the merge applies your manifest without conflicts, the audited rules pass, and the project compiles.",
        ]
    )
    return "\n".join(lines)


def build_brief(
    *,
    project_dir: str | Path,
    shard: str,
    contract: dict[str, Any],
    write: bool = True,
) -> dict[str, Any]:
    module = next(
        (item for item in (contract.get("modules") or []) if item.get("id") == shard), None
    )
    if module is None:
        raise ValueError(f"shard {shard} 不在冻结契约内")
    block1 = GLOBAL_RULES
    block2 = contract_block(contract)
    block3 = shard_task_block(contract=contract, shard=shard, module=module)
    prompt = f"{block1}\n\n{block2}\n\n{block3}\n"
    brief = {
        "shard": shard,
        "prompt": prompt,
        "block1Hash": hash_of(block1),
        "block2Hash": hash_of(block2),
        "prefixHash": prefix_hash(block1, block2),
        "block3Hash": hash_of(block3),
    }
    if not write:
        return brief
    path = arbitration_paths(project_dir).shard_dir(shard) / "BRIEF.md"
    write_text(
        path,
        f"<!-- block1={brief['block1Hash']} block2={brief['block2Hash']} prefix={brief['prefixHash']} -->\n\n{prompt}",
    )
    return {**brief, "path": str(path)}


def prefix_fingerprints(*, project_dir: str | Path, contract: dict[str, Any]) -> dict[str, Any]:
    shards: list[dict[str, Any]] = []
    for module in contract.get("modules") or []:
        shard = str(module.get("id"))
        brief = build_brief(project_dir=project_dir, shard=shard, contract=contract, write=False)
        shards.append(
            {
                "shard": shard,
                "prefixHash": brief["prefixHash"],
                "block3Hash": brief["block3Hash"],
            }
        )
    prefixes = {item["prefixHash"] for item in shards}
    return {"shards": shards, "sharedPrefix": len(prefixes) == 1}
