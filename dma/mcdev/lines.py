"""固定版本矩阵：平台 × Minecraft 版本 → 模板目录、Java 级别与坐标。

移植自 minecraft-dev 0.15.1 的 ``lib/versions.js``（Apache-2.0,
Copyright 2026 sikadi233）。只保留桌面工坊需要的模组平台
（Fabric / Forge / NeoForge）；Paper / Spigot 插件不在本工坊范围内。

关键语义与上游一致：

* 先按完整版本精确命中，再按 ``major.minor`` 命中年份线；
* 模组平台的坐标与 MC 版本锁死，请求一个没有固定模板的完整版本时
  **直接报错**，绝不静默换成另一个 MC 版本的模板；
* ``1.21`` 与 ``1.21.1`` 这种前缀重叠的版本，先精确匹配再按线匹配。
"""

from __future__ import annotations

import re

#: 平台 → 固定版本条目。``default_mc_version`` 是该行模板锁定的完整版本；
#: ``java_version`` 是源码目标级别；``template_dir`` 是
#: ``dma/resources/mcdev-templates`` 下的目录名；``coords`` 是模板占位符坐标。
PLATFORM_LINES: dict[str, list[dict]] = {
    "fabric": [
        {
            "line": "1.20",
            "java_version": 17,
            "default_mc_version": "1.20.1",
            "template_dir": "fabric",
            "coords": {
                "gradleVersion": "9.5.1",
                "loomVersion": "1.17.19",
                "loaderVersion": "0.19.3",
                "fabricApiVersion": "0.92.11+1.20.1",
            },
        },
        {
            "line": "1.21",
            "java_version": 21,
            "default_mc_version": "1.21.11",
            "template_dir": "fabric",
            "coords": {
                "gradleVersion": "9.5.1",
                "loomVersion": "1.17.19",
                "loaderVersion": "0.19.3",
                "fabricApiVersion": "0.141.6+1.21.11",
            },
        },
        {
            "line": "26",
            "java_version": 25,
            "default_mc_version": "26.2",
            "template_dir": "fabric-26",
            "coords": {
                "gradleVersion": "9.5.1",
                "loomVersion": "1.17.19",
                "loaderVersion": "0.19.3",
                "fabricApiVersion": "0.157.0+26.2",
            },
        },
        {
            "line": "26.3",
            "java_version": 25,
            "default_mc_version": "26.3",
            "template_dir": "fabric-26",
            # loom 故意停在 1.17 线：1.18.2 要求 Gradle 自身跑在 Java 25，
            # 1.17.21 在较旧的 JVM 上也能构建 26.3（上游实测通过）。
            "coords": {
                "gradleVersion": "9.5.1",
                "loomVersion": "1.17.21",
                "loaderVersion": "0.19.5",
                "fabricApiVersion": "0.161.0+26.3",
            },
        },
    ],
    "forge": [
        {
            "line": "1.7",
            "java_version": 8,
            "default_mc_version": "1.7.10",
            "template_dir": "forge-1.7.10",
            "coords": {
                "gradleVersion": "7.4.2",
                "forgeGradle": "com.anatawa12.forge:ForgeGradle:1.2-1.1.+",
                "forgeVersion": "10.13.4.1614-1.7.10",
            },
        },
        {
            "line": "1.12",
            "java_version": 8,
            "default_mc_version": "1.12.2",
            "template_dir": "forge-1.12.2",
            "coords": {
                "gradleVersion": "4.9",
                "forgeGradle": "net.minecraftforge.gradle:ForgeGradle:3.0.197",
                "forgeVersion": "14.23.5.2860",
                "mappingsChannel": "snapshot",
                "mappingsVersion": "20171003-1.12",
            },
        },
        {
            "line": "1.16",
            "java_version": 8,
            "default_mc_version": "1.16.5",
            "template_dir": "forge-1.16.5",
            "coords": {
                "gradleVersion": "7.3.3",
                "forgeGradle": "net.minecraftforge.gradle:ForgeGradle:5.1.77",
                "forgeVersion": "36.2.39",
                "mappingsChannel": "official",
                "mappingsVersion": "1.16.5",
            },
        },
        {
            "line": "1.20",
            "java_version": 17,
            "default_mc_version": "1.20.1",
            "template_dir": "forge-1.20.1",
            "coords": {
                "gradleVersion": "8.8",
                "forgeGradle": "net.minecraftforge.gradle:ForgeGradle:6.0.54",
                "forgeGradlePluginVersion": "6.0.54",
                "forgeVersion": "47.3.0",
                "mappingsChannel": "official",
                "mappingsVersion": "1.20.1",
            },
        },
    ],
    "neoforge": [
        {
            "line": "1.20",
            "java_version": 17,
            "default_mc_version": "1.20.1",
            "template_dir": "neoforge-1.20.1",
            "coords": {
                "gradleVersion": "8.14.5",
                "moddevPlugin": "net.neoforged.moddev.legacyforge",
                "moddevVersion": "2.0.91",
                "forgeVersion": "47.1.3",
            },
        },
        {
            "line": "1.21",
            "java_version": 21,
            "default_mc_version": "1.21.11",
            "template_dir": "neoforge",
            "coords": {
                "gradleVersion": "9.2.1",
                "moddevPlugin": "net.neoforged.moddev",
                "moddevVersion": "2.0.144",
                "neoVersion": "21.11.45",
            },
        },
        {
            "line": "1.21.1",
            "java_version": 21,
            "default_mc_version": "1.21.1",
            "template_dir": "neoforge-1.21.1",
            # 1.21.1 的 FML 还没有默认 javafml，必须带上 modLoader。
            "coords": {
                "gradleVersion": "9.2.1",
                "moddevPlugin": "net.neoforged.moddev",
                "moddevVersion": "2.0.144",
                "neoVersion": "21.1.249",
            },
        },
        {
            "line": "26",
            "java_version": 25,
            "default_mc_version": "26.2",
            "template_dir": "neoforge-26",
            "coords": {
                "gradleVersion": "9.2.1",
                "moddevPlugin": "net.neoforged.moddev",
                "moddevVersion": "2.0.144",
                "neoVersion": "26.2.0.59",
            },
        },
        {
            "line": "26.3",
            "java_version": 25,
            "default_mc_version": "26.3",
            "template_dir": "neoforge-26",
            "coords": {
                "gradleVersion": "9.2.1",
                "moddevPlugin": "net.neoforged.moddev",
                "moddevVersion": "2.0.147",
                "neoVersion": "26.3.0.12-beta",
            },
        },
    ],
}

#: 桌面工坊的加载器名 → 矩阵平台键。
LOADER_PLATFORM = {
    "fabric": "fabric",
    "forge": "forge",
    "neoforge": "neoforge",
    "neo": "neoforge",
}

#: 模组平台的坐标与完整 MC 版本锁死，不允许静默替换。
STRICT_PINNED_PLATFORMS = frozenset({"fabric", "forge", "neoforge"})

#: 允许的 Java 源码级别。
JAVA_LEVELS = (8, 17, 21, 25)


def platform_of(loader: str) -> str | None:
    """把 DMA 的加载器名转成矩阵平台键；Architectury 等返回 None。"""
    return LOADER_PLATFORM.get((loader or "").strip().lower())


def normalize_mc_line(version: str) -> str:
    """``1.21`` / ``1.21.8`` / ``1.21.x`` → ``1.21``；``26.x`` → ``26``。"""
    stripped = re.sub(r"\.x$", "", (version or "").strip(), flags=re.IGNORECASE)
    parts = stripped.split(".")
    if len(parts) < 2:
        return stripped
    return ".".join(parts[:2])


def resolve_line(platform: str, mc_version: str) -> dict:
    """解析平台 + 版本对应的固定条目，失败时抛出带支持列表的 ``ValueError``。"""
    entries = PLATFORM_LINES.get(platform)
    if not entries:
        raise ValueError(
            f"不支持的平台 {platform!r}；支持：{', '.join(sorted(PLATFORM_LINES))}"
        )
    requested = re.sub(r"\.x$", "", (mc_version or "").strip(), flags=re.IGNORECASE)
    if not requested:
        raise ValueError(f"{platform} 需要一个 Minecraft 版本")

    # 1) 完整版本精确命中优先：1.21 与 1.21.1 共享前缀。
    for entry in entries:
        if entry["default_mc_version"] == requested:
            return entry

    line = normalize_mc_line(requested)
    entry = next((item for item in entries if line == item["line"]), None)
    if entry is None:
        entry = next((item for item in entries if line.startswith(item["line"])), None)
    if entry is None:
        supported = ", ".join(item["line"] for item in entries)
        raise ValueError(
            f"{platform} 没有 {mc_version} 的模板；支持的 Minecraft 线：{supported}"
        )

    # 2) 完整版本但没有固定模板：模组平台绝不静默替换。
    if requested.count(".") >= 2 and platform in STRICT_PINNED_PLATFORMS:
        pinned = ", ".join(item["default_mc_version"] for item in entries)
        raise ValueError(
            f"{platform} 没有锁定 {mc_version} 的模板；支持的 Minecraft 版本：{pinned}"
        )

    # 3) 两段版本只前缀命中了别的线（例如有 26.2/26.3 时的 26.4）。
    if (
        platform in STRICT_PINNED_PLATFORMS
        and line != entry["line"]
        and entry["default_mc_version"] != requested
    ):
        pinned = ", ".join(item["default_mc_version"] for item in entries)
        raise ValueError(
            f"{platform} 没有 {mc_version} 的模板；支持的 Minecraft 版本：{pinned}"
        )
    return entry


def default_java_version(platform: str, mc_version: str) -> int:
    """解析该平台/版本线的默认 Java 源码级别。"""
    return int(resolve_line(platform, mc_version)["java_version"])


def line_coords(platform: str, mc_version: str) -> dict[str, str]:
    """该版本线的固定坐标（模板占位符值）。"""
    return dict(resolve_line(platform, mc_version).get("coords") or {})


def supported_versions(platform: str) -> list[str]:
    """该平台固定的完整 Minecraft 版本列表。"""
    return [item["default_mc_version"] for item in PLATFORM_LINES.get(platform, [])]


def validate_java_version(java_version: int) -> int:
    if int(java_version) not in JAVA_LEVELS:
        raise ValueError(
            f"不支持的 Java 版本 {java_version}；可选："
            + ", ".join(str(item) for item in JAVA_LEVELS)
        )
    return int(java_version)


def matrix_rows() -> list[dict]:
    """矩阵摘要，供 version_facts / scaffold 工具展示。"""
    rows = []
    for platform, entries in PLATFORM_LINES.items():
        for entry in entries:
            rows.append(
                {
                    "platform": platform,
                    "line": entry["line"],
                    "minecraft": entry["default_mc_version"],
                    "java": entry["java_version"],
                    "template": entry["template_dir"],
                    "coords": dict(entry.get("coords") or {}),
                }
            )
    return rows
