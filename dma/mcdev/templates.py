"""内置工程骨架与探针源码的本地模板。

1.20.1 / 1.21.1 的 Forge / Fabric / NeoForge 使用工坊自己的模板（探针只认
Forge 1.20.1）；其余版本走 minecraft-dev 0.15.1 的固定模板矩阵
（``dma/resources/mcdev-templates``，Apache-2.0），坐标与 MC 版本锁死。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import time
from pathlib import Path

from .. import paths
from . import gradle, lines

MC_VERSION = "1.20.1"
FORGE_VERSION = "47.4.28"
NEOFORGE_VERSION = "47.1.106"
PROBE_JAR_NAME = "mcdev-probe-dev.jar"

#: 工坊自带模板的 (加载器, MC 版本) → 资源目录。这些组合优先使用工坊模板，
#: 因为探针、JDK 探测和既有工程行为都建立在它们之上。
BUILTIN_TEMPLATES = {
    ("Forge", "1.20.1"): "forge-1.20.1",
    ("Fabric", "1.20.1"): "fabric-1.20.1",
    ("Fabric", "1.21.1"): "fabric-1.21.1",
    ("NeoForge", "1.20.1"): "neoforge-1.20.1",
    ("NeoForge", "1.21.1"): "neoforge-1.21.1",
}

#: 工坊模板的 Java 源码级别（上游矩阵里没有 Fabric 1.21.1）。
BUILTIN_JAVA = {
    ("Forge", "1.20.1"): 17,
    ("Fabric", "1.20.1"): 17,
    ("Fabric", "1.21.1"): 21,
    ("NeoForge", "1.20.1"): 17,
    ("NeoForge", "1.21.1"): 21,
}


def java_level_for(loader: str, mc_version: str) -> int:
    """该加载器/版本的 Java 源码级别；未知组合抛 ValueError。"""
    version = canonical_mc_version(loader, mc_version)
    if (loader, version) in BUILTIN_JAVA:
        return BUILTIN_JAVA[(loader, version)]
    platform = lines.platform_of(loader)
    if platform is None:
        raise ValueError(f"{loader} 不在固定版本矩阵内")
    return lines.default_java_version(platform, version)

#: 上游固定模板目录名（位于 ``dma/resources/mcdev-templates``）。
MCDEV_TEMPLATES_DIRNAME = "mcdev-templates"

#: 内置骨架覆盖的 MC 版本：工坊模板优先，其后是上游矩阵的完整版本。
SCAFFOLD_MC_VERSIONS = tuple(
    dict.fromkeys(
        [version for (_, version) in BUILTIN_TEMPLATES]
        + [
            entry["default_mc_version"]
            for entries in lines.PLATFORM_LINES.values()
            for entry in entries
        ]
    )
)
SCAFFOLD_LOADERS = ("Forge", "Fabric", "NeoForge")

TEXT_SUFFIXES = {
    ".java", ".gradle", ".properties", ".toml", ".mcmeta", ".json",
    ".info", ".md", ".txt", ".xml", ".yml", ".yaml", ".bat", ".sh",
}


def resources_dir() -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        return base / "dma" / "resources"
    return Path(__file__).resolve().parent.parent / "resources"


def _render(text: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def _values(
    *,
    mod_id: str,
    mod_name: str,
    package: str,
    mc_version: str,
    mod_version: str,
) -> dict[str, str]:
    package = (package or f"com.example.{mod_id}").strip()
    class_name = "".join(part.capitalize() for part in mod_id.split("_")) + "Mod"
    return {
        "mod_id": mod_id,
        "mod_name": mod_name,
        "package": package,
        "class_name": class_name,
        "mc_version": mc_version,
        "mod_version": mod_version,
        "year": time.strftime("%Y"),
        "java_homes": _java_homes_value(),
    }


def _java_homes_value() -> str:
    """列出本机 JDK，写给 Gradle 的 toolchain 自动探测。

    ModDevGradle 的 createMinecraftArtifacts 要求 Java 21。默认的自动探测
    只扫注册表和固定目录，装在 D 盘这类自定义位置的 JDK 找不到，Gradle 就
    会去 foojay 现场下载；下载失败后只报一句“找不到 Java 21”，很难排查。
    """
    from .. import envcheck

    seen: list[str] = []
    for home in envcheck.java_homes():
        # gradle.properties 是 Java properties 格式，反斜杠会被当成转义符，
        # Windows 路径必须写成正斜杠，否则 D:\developer 会变成 D:developer。
        text = str(home).replace("\\", "/")
        if text and text not in seen:
            seen.append(text)
    return ",".join(seen)


def _copy_template(source: Path, target: Path, values: dict[str, str]) -> None:
    package_path = values["package"].replace(".", "/")
    for item in source.rglob("*"):
        if item.is_dir():
            continue
        relative = item.relative_to(source).as_posix()
        relative = relative.replace("__package__", package_path)
        for key, value in values.items():
            relative = relative.replace("{{" + key + "}}", value)
        is_text = (
            item.suffix.lower() in TEXT_SUFFIXES
            or item.name in {"gradlew", "LICENSE"}
        )
        rendered = ""
        if is_text:
            text = item.read_text(encoding="utf-8", errors="replace")
            rendered = _render(text, values)
        # 模板文件都叫 ModMain.java，但 Fabric / NeoForge 骨架里的公开类
        # 是 <Mod>Mod；文件名不改，javac 会直接报“类 X 是公共的，应在
        # X.java 中声明”。Forge 1.20.1 的入口类确实叫 ModMain，保持原名。
        if item.name == "ModMain.java" and f"class {values['class_name']}" in rendered:
            relative = relative[: -len("ModMain.java")] + f"{values['class_name']}.java"
        dest = target / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        if is_text:
            dest.write_text(rendered, encoding="utf-8", newline="\n")
        else:
            shutil.copy2(item, dest)
    # 保留可执行位（Windows 上靠 .bat，Unix 上 gradlew 需要 +x）
    gradlew = target / "gradlew"
    if gradlew.is_file():
        try:
            gradlew.chmod(gradlew.stat().st_mode | 0o111)
        except OSError:
            pass


def canonical_mc_version(loader: str, mc_version: str = MC_VERSION) -> str:
    """把版本线请求（如 ``1.20``）规范成模板锁定的完整版本。"""
    requested = (mc_version or "").strip()
    if (loader, requested) in BUILTIN_TEMPLATES:
        return requested
    platform = lines.platform_of(loader)
    if platform is None:
        return requested
    try:
        entry = lines.resolve_line(platform, requested)
    except ValueError:
        return requested
    version = str(entry["default_mc_version"])
    if (loader, version) in BUILTIN_TEMPLATES:
        return version
    return version


def supports_scaffold(loader: str, mc_version: str = MC_VERSION) -> bool:
    """是否能用固定模板生成该加载器/版本组合。"""
    if loader not in SCAFFOLD_LOADERS:
        return False
    version = canonical_mc_version(loader, mc_version)
    if (loader, version) in BUILTIN_TEMPLATES:
        return True
    platform = lines.platform_of(loader)
    if platform is None:
        return False
    try:
        lines.resolve_line(platform, version)
    except ValueError:
        return False
    return True


def scaffold_versions() -> list[dict]:
    """可生成骨架的版本清单，供工具/提示词展示。"""
    rows: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for (loader, version), directory in BUILTIN_TEMPLATES.items():
        seen.add((loader, version))
        rows.append(
            {
                "loader": loader,
                "minecraft": version,
                "java": BUILTIN_JAVA.get((loader, version)),
                "template": directory,
                "source": "darkitten",
            }
        )
    for platform, entries in lines.PLATFORM_LINES.items():
        loader = {"fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge"}[platform]
        for entry in entries:
            key = (loader, str(entry["default_mc_version"]))
            if key in seen:
                continue
            seen.add(key)
            rows.append(
                {
                    "loader": loader,
                    "minecraft": entry["default_mc_version"],
                    "java": entry["java_version"],
                    "template": entry["template_dir"],
                    "source": "minecraft-dev",
                }
            )
    return rows


def _mcdev_templates_dir() -> Path:
    return resources_dir() / MCDEV_TEMPLATES_DIRNAME


_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_]+)\}\}")


def _render_pinned(text: str, values: dict[str, str], *, where: str) -> str:
    """严格渲染：留下未知占位符直接报错，避免生成半成品工程。"""

    def replace(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise ValueError(f"模板 {where} 使用了未知占位符 {{{{{key}}}}}")
        return str(values[key])

    rendered = _PLACEHOLDER_RE.sub(replace, text)
    leftover = _PLACEHOLDER_RE.search(rendered)
    if leftover:
        raise ValueError(f"模板 {where} 渲染后仍残留 {leftover.group(0)}")
    return rendered


def _pinned_values(
    *,
    mod_id: str,
    mod_name: str,
    package: str,
    mc_version: str,
    java_version: int,
    mod_version: str,
    coords: dict[str, str],
) -> dict[str, str]:
    package = (package or f"com.example.{mod_id}").strip()
    main_class = "".join(
        part[:1].upper() + part[1:]
        for part in re.split(r"[^A-Za-z0-9]+", mod_id)
        if part
    ) + "Mod"
    values = {
        "name": mod_id,
        "pkg": package,
        "pkgPath": package.replace(".", "/"),
        "MainClass": main_class,
        "mcVersion": mc_version,
        "javaVersion": str(int(java_version)),
        "modVersion": mod_version,
        "modName": mod_name or mod_id,
    }
    values.update({key: str(value) for key, value in coords.items()})
    return values


def _postprocess_pinned(
    target: Path,
    *,
    mod_id: str,
    mod_name: str,
    mod_version: str,
) -> None:
    """把上游模板里写死的 0.1.0 与展示名改成工程实际值。"""
    display = (mod_name or mod_id).strip()
    version = (mod_version or "0.1.0").strip()

    def rewrite(path: Path, pairs: tuple[tuple[str, str], ...]) -> None:
        if not path.is_file():
            return
        text = path.read_text(encoding="utf-8", errors="replace")
        original = text
        for old, new in pairs:
            if old and new and old != new:
                text = text.replace(old, new)
        if text != original:
            path.write_text(text, encoding="utf-8", newline="\n")

    props = target / "gradle.properties"
    rewrite(
        props,
        (
            ("version=0.1.0", f"version={version}"),
            ("mod_version=0.1.0", f"mod_version={version}"),
            (f"mod_name={mod_id}", f"mod_name={display}"),
            (f"mod_description={mod_id} ", f"mod_description={display} "),
        ),
    )
    rewrite(
        target / "build.gradle",
        (('version = "0.1.0"', f'version = "{version}"'),),
    )
    rewrite(
        target / "src" / "main" / "resources" / "fabric.mod.json",
        (
            (f'"name": "{mod_id}"', f'"name": "{display}"'),
            (f'"{mod_id} Fabric mod"', f'"{display} Fabric mod"'),
        ),
    )
    rewrite(
        target / "src" / "main" / "resources" / "mcmod.info",
        (
            (f'"name": "{mod_id}"', f'"name": "{display}"'),
            (f'"{mod_id} Forge mod', f'"{display} Forge mod'),
        ),
    )
    for entry in (
        target / "src" / "main" / "resources" / "META-INF" / "mods.toml",
        target / "src" / "main" / "resources" / "META-INF" / "neoforge.mods.toml",
    ):
        rewrite(entry, ((f'mod_name="{mod_id}"', f'mod_name="{display}"'),))


def create_pinned_project(
    platform: str,
    root: str | Path,
    *,
    mod_id: str,
    mod_name: str,
    package: str = "",
    mc_version: str,
    java_version: int | None = None,
    mod_version: str = "1.0.0",
) -> Path:
    """按 minecraft-dev 的固定矩阵生成一个模组工程。

    与上游 ``scaffoldProject`` 等价：固定模板目录 → 严格渲染占位符 →
    模板自带 wrapper 优先、公共 wrapper 兜底 → 写入目标目录。
    """
    entry = lines.resolve_line(platform, mc_version)
    actual_version = str(entry["default_mc_version"])
    level = lines.validate_java_version(
        int(java_version if java_version is not None else entry["java_version"])
    )
    templates_root = _mcdev_templates_dir()
    source = templates_root / str(entry["template_dir"])
    if not source.is_dir():
        raise FileNotFoundError(f"固定模板缺失：{source}")
    target = Path(str(root)).expanduser()
    values = _pinned_values(
        mod_id=mod_id,
        mod_name=mod_name,
        package=package,
        mc_version=actual_version,
        java_version=level,
        mod_version=mod_version,
        coords=dict(entry.get("coords") or {}),
    )

    written: set[str] = set()
    for item in sorted(source.rglob("*")):
        if item.is_dir():
            continue
        relative = item.relative_to(source).as_posix()
        relative = _render_pinned(relative, values, where=str(item))
        is_text = item.suffix.lower() in TEXT_SUFFIXES or item.name in {
            "gradlew",
            "LICENSE",
        }
        dest = target / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        if is_text:
            text = item.read_text(encoding="utf-8", errors="replace")
            rendered = _render_pinned(text, values, where=str(item))
            dest.write_text(rendered, encoding="utf-8", newline="\n")
        else:
            shutil.copy2(item, dest)
        written.add(relative)

    wrapper = templates_root / "common" / "wrapper"
    if wrapper.is_dir():
        for item in sorted(wrapper.rglob("*")):
            if item.is_dir():
                continue
            relative = item.relative_to(wrapper).as_posix()
            if relative in written:
                continue
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            if item.suffix.lower() in TEXT_SUFFIXES or item.name == "gradlew":
                dest.write_text(
                    item.read_text(encoding="utf-8", errors="replace"),
                    encoding="utf-8",
                    newline="\n",
                )
            else:
                shutil.copy2(item, dest)
            written.add(relative)

    gradlew = target / "gradlew"
    if gradlew.is_file():
        try:
            gradlew.chmod(gradlew.stat().st_mode | 0o111)
        except OSError:
            pass
    _postprocess_pinned(
        target, mod_id=mod_id, mod_name=mod_name, mod_version=mod_version
    )
    return target


def entry_class_name(loader: str, mc_version: str, mod_id: str) -> str:
    """生成骨架的入口类名；Forge 1.20.1 工坊模板沿用 ``ModMain``。"""
    version = canonical_mc_version(loader, mc_version)
    if (loader, version) == ("Forge", MC_VERSION):
        return "ModMain"
    return "".join(
        part[:1].upper() + part[1:]
        for part in re.split(r"[^A-Za-z0-9]+", mod_id)
        if part
    ) + "Mod"


def restore_incompatible_scaffold(root: str | Path, *, log=None) -> str:
    """1.20.1 工程被改写成 NeoGradle 7 时，用内置骨架恢复构建脚本。

    NeoGradle 7（`net.neoforged.gradle.userdev`）和 `net.neoforged:neoforge`
    坐标都是 1.20.2+ 的写法，1.20.1 用它只会得到“找不到模块”，再怎么调
    runs / repositories 也修不好。这里只处理这一种已确认不兼容的组合，
    原文件先备份到 .dma/backups，返回给调用方写进构建日志。
    """
    project = Path(str(root)).expanduser()
    meta_path = project / ".dma" / "project.json"
    build_file = project / "build.gradle"
    if not meta_path.is_file() or not build_file.is_file():
        return ""
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if not isinstance(meta, dict):
        return ""
    if str(meta.get("loader") or "").strip().lower() != "neoforge":
        return ""
    if str(meta.get("mc_version") or "").strip() != MC_VERSION:
        return ""
    try:
        text = build_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if (
        "net.neoforged.gradle.userdev" not in text
        and "net.neoforged:neoforge:" not in text
    ):
        return ""

    mod_id = str(meta.get("mod_id") or "").strip() or "mod"
    mod_name = str(meta.get("name") or mod_id).strip() or mod_id
    src_root = project / "src" / "main" / "java"
    package = ""
    if src_root.is_dir():
        # 骨架里除了主入口类还有 content/ 等子包（如 ModRegistries），
        # 按路径排序第一个文件可能是子包里的类；主工程的根包是所有
        # package 声明里最短的那个，用它恢复入口文件位置。
        packages: list[str] = []
        for item in sorted(src_root.rglob("*.java")):
            try:
                head = item.read_text(encoding="utf-8", errors="replace")[:400]
            except OSError:
                continue
            match = re.search(r"^\s*package\s+([\w.]+)\s*;", head, re.MULTILINE)
            if match:
                packages.append(match.group(1))
        if packages:
            package = min(packages, key=len)
    mod_version = "1.0.0"
    props_file = project / "gradle.properties"
    if props_file.is_file():
        try:
            for line in props_file.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines():
                if line.strip().startswith("mod_version="):
                    mod_version = line.split("=", 1)[1].strip() or mod_version
        except OSError:
            pass

    backup = (
        project
        / ".dma"
        / "backups"
        / f"scaffold-restore-{time.strftime('%Y%m%d-%H%M%S')}"
    )
    for relative in (
        "build.gradle",
        "settings.gradle",
        "gradle.properties",
        "src/main/resources/META-INF/mods.toml",
    ):
        source = project / relative
        if source.is_file():
            target = backup / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

    create_neoforge_project(
        project,
        mod_id=mod_id,
        mod_name=mod_name,
        package=package,
        mc_version=MC_VERSION,
        mod_version=mod_version,
    )

    # 旧骨架的 ModMain.java 会和新入口类重复声明同一个类，挪进备份目录。
    if package:
        class_name = "".join(part.capitalize() for part in mod_id.split("_")) + "Mod"
        stray = src_root / package.replace(".", "/") / "ModMain.java"
        if stray.is_file() and (stray.parent / f"{class_name}.java").is_file():
            target = backup / "src/main/java" / package.replace(".", "/") / "ModMain.java"
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stray, target)
            stray.unlink()

    notice = (
        f"[dma] {project.name} 的 build.gradle 用了 NeoGradle 7 / "
        "net.neoforged:neoforge（1.20.2+ 才支持），1.20.1 无法解析。"
        f"已用内置骨架恢复构建脚本，原文件备份在 {backup}。"
    )
    if log:
        try:
            log(notice)
        except Exception:  # noqa: BLE001 - 日志回调不能影响构建
            pass
    return notice


def supports_probe(project_root: str | Path) -> bool:
    """探针是 Forge 1.20.1 开发端 mod；其他加载器只能用日志/GameTest 验证。"""
    root = Path(str(project_root)).expanduser()
    loader = ""
    version = ""
    meta_path = root / ".dma" / "project.json"
    if meta_path.is_file():
        try:
            data = json.loads(meta_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = {}
        if isinstance(data, dict):
            loader = str(data.get("loader") or "").strip()
            version = str(data.get("mc_version") or "").strip()
    if loader or version:
        return loader.lower() == "forge" and version == MC_VERSION

    # 手工打开的工程没有元数据，从构建脚本里认。
    build_gradle = root / "build.gradle"
    properties = root / "gradle.properties"
    text = ""
    props = ""
    try:
        if build_gradle.is_file():
            text = build_gradle.read_text(encoding="utf-8", errors="replace")
        if properties.is_file():
            props = properties.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if "net.minecraftforge.gradle" not in text:
        return False
    return "minecraft_version=1.20.1" in props or "1.20.1-47" in text


def create_forge_project(
    root: str | Path,
    *,
    mod_id: str,
    mod_name: str,
    package: str = "",
    mc_version: str = MC_VERSION,
    forge_version: str = FORGE_VERSION,
    mod_version: str = "1.0.0",
    java_version: int | None = None,
) -> Path:
    """生成 Forge 骨架：1.20.1 用工坊模板，其余固定版本用上游矩阵。"""
    version = canonical_mc_version("Forge", mc_version)
    if version != MC_VERSION:
        if not supports_scaffold("Forge", version):
            supported = "、".join(lines.supported_versions("forge"))
            raise ValueError(
                f"Forge 没有锁定 {mc_version} 的模板；支持的版本：{supported}"
            )
        return create_pinned_project(
            "forge",
            root,
            mod_id=mod_id,
            mod_name=mod_name,
            package=package,
            mc_version=version,
            java_version=java_version,
            mod_version=mod_version,
        )
    target = Path(str(root)).expanduser()
    source = resources_dir() / "forge-1.20.1"
    if not source.is_dir():
        raise FileNotFoundError(f"内置 Forge 模板缺失：{source}")
    values = _values(
        mod_id=mod_id,
        mod_name=mod_name,
        package=package,
        mc_version=version,
        mod_version=mod_version,
    )
    values["forge_version"] = forge_version
    _copy_template(source, target, values)
    return target


def create_fabric_project(
    root: str | Path,
    *,
    mod_id: str,
    mod_name: str,
    package: str = "",
    mc_version: str = MC_VERSION,
    mod_version: str = "1.0.0",
    java_version: int | None = None,
) -> Path:
    """生成 Fabric 骨架：1.20.1/1.21.1 用工坊模板，其余用上游固定矩阵。"""
    version = canonical_mc_version("Fabric", mc_version)
    target = Path(str(root)).expanduser()
    source = resources_dir() / f"fabric-{version}"
    if version not in {value for (loader, value) in BUILTIN_TEMPLATES if loader == "Fabric"} or not source.is_dir():
        if not supports_scaffold("Fabric", version):
            supported = "、".join(lines.supported_versions("fabric"))
            raise ValueError(
                f"Fabric 没有锁定 {mc_version} 的模板；支持的版本：{supported}"
            )
        return create_pinned_project(
            "fabric",
            root,
            mod_id=mod_id,
            mod_name=mod_name,
            package=package,
            mc_version=version,
            java_version=java_version,
            mod_version=mod_version,
        )
    values = _values(
        mod_id=mod_id,
        mod_name=mod_name,
        package=package,
        mc_version=version,
        mod_version=mod_version,
    )
    _copy_template(source, target, values)
    return target


def create_neoforge_project(
    root: str | Path,
    *,
    mod_id: str,
    mod_name: str,
    package: str = "",
    mc_version: str = MC_VERSION,
    neo_version: str = NEOFORGE_VERSION,
    mod_version: str = "1.0.0",
    java_version: int | None = None,
) -> Path:
    """生成 NeoForge 骨架：1.20.1/1.21.1 用工坊模板，其余用上游固定矩阵。"""
    version = canonical_mc_version("NeoForge", mc_version)
    target = Path(str(root)).expanduser()
    source = resources_dir() / f"neoforge-{version}"
    if version not in {value for (loader, value) in BUILTIN_TEMPLATES if loader == "NeoForge"} or not source.is_dir():
        if not supports_scaffold("NeoForge", version):
            supported = "、".join(lines.supported_versions("neoforge"))
            raise ValueError(
                f"NeoForge 没有锁定 {mc_version} 的模板；支持的版本：{supported}"
            )
        return create_pinned_project(
            "neoforge",
            root,
            mod_id=mod_id,
            mod_name=mod_name,
            package=package,
            mc_version=version,
            java_version=java_version,
            mod_version=mod_version,
        )
    values = _values(
        mod_id=mod_id,
        mod_name=mod_name,
        package=package,
        mc_version=version,
        mod_version=mod_version,
    )
    values["neo_version"] = neo_version
    _copy_template(source, target, values)
    return target


def create_scaffold(
    loader: str,
    root: str | Path,
    *,
    mod_id: str,
    mod_name: str,
    package: str = "",
    mc_version: str = MC_VERSION,
    mod_version: str = "1.0.0",
) -> Path:
    """按加载器分派内置骨架；Architectury 不内置，交给助手按官方模板生成。"""
    if loader == "Forge":
        return create_forge_project(
            root,
            mod_id=mod_id,
            mod_name=mod_name,
            package=package,
            mc_version=mc_version,
            mod_version=mod_version,
        )
    if loader == "Fabric":
        return create_fabric_project(
            root,
            mod_id=mod_id,
            mod_name=mod_name,
            package=package,
            mc_version=mc_version,
            mod_version=mod_version,
        )
    if loader == "NeoForge":
        return create_neoforge_project(
            root,
            mod_id=mod_id,
            mod_name=mod_name,
            package=package,
            mc_version=mc_version,
            mod_version=mod_version,
        )
    raise ValueError(
        f"{loader} 没有内置骨架；请用官方模板生成，或让助手先写构建脚本。"
    )


def _probe_cache() -> Path:
    return paths.data_dir() / "cache" / PROBE_JAR_NAME


def _probe_source() -> Path:
    return resources_dir() / "mcdev-probe"


PROBE_SKIP_DIRS = {".gradle", "build", "out", "bin", ".git", "run"}


def probe_fingerprint() -> str:
    """探针源码指纹：源码一改，旧缓存必须重编，不能继续沿用旧端点。

    只统计源码与构建脚本，忽略 Gradle 的 build/.gradle 等生成目录：
    这些目录既不该影响缓存判定，编译期间还可能被别的进程锁住。
    """
    source = _probe_source()
    if not source.is_dir():
        return ""
    digest = hashlib.sha256()
    files = []
    for item in source.rglob("*"):
        if not item.is_file():
            continue
        parts = item.relative_to(source).parts
        if any(part in PROBE_SKIP_DIRS for part in parts[:-1]):
            continue
        files.append(item)
    for item in sorted(files):
        digest.update(item.relative_to(source).as_posix().encode("utf-8"))
        try:
            digest.update(hashlib.sha256(item.read_bytes()).digest())
        except OSError:
            # 文件被占用或临时不可读时只记路径，不让整次判定抛异常。
            digest.update(b"<unreadable>")
    return digest.hexdigest()


def _probe_stamp() -> Path:
    return _probe_cache().with_name(PROBE_JAR_NAME + ".sha256")


def _probe_cache_matches() -> bool:
    stamp = _probe_stamp()
    if not stamp.is_file():
        return False
    try:
        saved = stamp.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(saved) and saved == probe_fingerprint()


def find_probe_jar(project_root: str | Path | None = None) -> Path | None:
    fingerprint = probe_fingerprint()
    if not fingerprint:
        bundled = resources_dir() / PROBE_JAR_NAME
        return bundled if bundled.is_file() else None
    if not _probe_cache_matches():
        return None
    candidates: list[Path] = [_probe_cache(), resources_dir() / PROBE_JAR_NAME]
    if project_root is not None:
        libs = Path(str(project_root)).expanduser() / ".mcdev" / "probe" / "build" / "libs"
        if libs.is_dir():
            candidates.extend(sorted(libs.glob("*dev.jar")))
    for item in candidates:
        if item.is_file():
            return item
    return None


def build_probe(
    project_root: str | Path,
    *,
    log=None,
    cancel=None,
) -> Path:
    """在工程 .mcdev/probe 下编译内置探针源码，返回 dev jar。"""
    root = Path(str(project_root)).expanduser()
    source = _probe_source()
    if not source.is_dir():
        raise FileNotFoundError(
            "没有内置探针 JAR，也没有探针源码。请把 mcdev-probe-dev.jar 放到 "
            f"{resources_dir()}。"
        )
    fingerprint = probe_fingerprint()
    target = root / ".mcdev" / "probe"
    source_stamp = target / ".probe-source.sha256"
    try:
        current_stamp = (
            source_stamp.read_text(encoding="utf-8").strip()
            if source_stamp.is_file()
            else ""
        )
    except OSError:
        current_stamp = ""
    if not (target / "build.gradle").is_file() or current_stamp != fingerprint:
        target.mkdir(parents=True, exist_ok=True)
        for item in source.rglob("*"):
            if item.is_dir():
                continue
            relative = item.relative_to(source)
            dest = target / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)
        try:
            (target / "gradlew").chmod(0o755)
        except OSError:
            pass
        try:
            source_stamp.write_text(fingerprint + "\n", encoding="utf-8")
        except OSError:
            pass
    if log:
        log("[mcdev] 首次使用需要编译探针，可能要几分钟…")
    code, output = gradle.run_gradle(
        target, "devJar", timeout=1800, cancel=cancel, log=log
    )
    if code != 0:
        tail = output[-4000:]
        raise RuntimeError(f"探针编译失败（退出码 {code}）：\n{tail}")
    libs = target / "build" / "libs"
    jars = sorted(libs.glob("*dev.jar")) if libs.is_dir() else []
    if not jars:
        raise RuntimeError(f"探针编译完成，但没有找到 dev jar：{libs}")
    # 先放到用户数据目录，换工程也不用重编；程序目录只作只读兜底。
    for cached in (_probe_cache(), resources_dir() / PROBE_JAR_NAME):
        try:
            cached.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(jars[-1], cached)
            break
        except OSError:
            continue
    try:
        _probe_stamp().parent.mkdir(parents=True, exist_ok=True)
        _probe_stamp().write_text(fingerprint + "\n", encoding="utf-8")
    except OSError:
        pass
    return jars[-1]
