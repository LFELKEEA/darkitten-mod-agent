"""Offline API signature index built from cached loader sources.

The online search in :mod:`dma.devdocs` answers "where is this string" by
scanning a ``sources.jar`` every time.  That is fine for a one-off lookup but
wasteful inside a long agent run.  This module builds a compact, deterministic
signature index once per source jar:

* classes (kind, modifiers, extends, implements);
* public/protected methods (name, parameters, return type, static);
* public/protected fields (name, type, static).

The index lives under ``data/online/apiindex/<loader>/<jar>.json`` and is
rebuilt only when the jar changes.  Queries never touch the network; callers
can ask for the jar to be downloaded first via :func:`ensure`.
"""

from __future__ import annotations

import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from . import devdocs, paths
from .kernel.java import parse_java

SCHEMA = "dma-apiindex/1"
BUNDLED_DIRNAME = "mcdev-api-index"
MAX_ENTRY_BYTES = 1_500_000
MAX_ENTRIES = 8_000
MAX_CLASSES = 25_000
MAX_TOTAL_BYTES = 64 * 1024 * 1024
Progress = Callable[[int, str], None]


def index_root() -> Path:
    path = paths.data_dir() / "online" / "apiindex"
    path.mkdir(parents=True, exist_ok=True)
    return path


def index_path(loader: str, jar: Path) -> Path:
    key = str(loader or "unknown").lower() or "unknown"
    return index_root() / key / f"{Path(jar).stem}.json"


def _public(modifiers: Iterable[str]) -> bool:
    values = {str(item) for item in modifiers}
    return "public" in values or "protected" in values


def _walk(classes: Iterable[Any], prefix: str = "") -> Iterable[tuple[str, Any]]:
    for item in classes:
        name = f"{prefix}.{item.name}" if prefix else item.name
        yield name, item
        yield from _walk(item.inner, name)


def _signature(method: Any) -> dict[str, Any]:
    return {
        "name": "<init>" if method.is_constructor else method.name,
        "params": [str(param_type) for param_type, _ in method.params],
        "returns": str(method.return_type or ""),
        "modifiers": sorted(str(item) for item in method.modifiers),
        "static": "static" in method.modifiers,
        "constructor": bool(method.is_constructor),
    }


def _class_record(java_class: Any, entry: str) -> dict[str, Any]:
    methods: list[dict[str, Any]] = []
    for method in java_class.methods:
        if "private" in method.modifiers:
            continue
        if not _public(method.modifiers) and not method.is_constructor:
            continue
        methods.append(_signature(method))
    fields: list[dict[str, Any]] = []
    for thing in java_class.fields:
        if not _public(thing.modifiers):
            continue
        fields.append(
            {
                "name": str(thing.name),
                "type": str(thing.type or ""),
                "modifiers": sorted(str(item) for item in thing.modifiers),
                "static": "static" in thing.modifiers,
            }
        )
    return {
        "kind": str(java_class.kind or "class"),
        "modifiers": sorted(str(item) for item in java_class.modifiers),
        "extends": str(java_class.extends or ""),
        "implements": sorted(str(item) for item in java_class.implements),
        "methods": methods,
        "fields": fields,
        "path": entry,
    }


def build(
    jar: Path,
    loader: str = "",
    *,
    progress: Progress | None = None,
    force: bool = False,
    persist: bool = True,
) -> dict[str, Any]:
    jar = Path(jar)
    if not jar.is_file():
        raise FileNotFoundError(f"sources.jar 不存在：{jar}")
    target = index_path(loader, jar)
    if target.is_file() and not force:
        try:
            if target.stat().st_mtime >= jar.stat().st_mtime:
                cached = _load(target)
                if cached is not None:
                    return cached
        except OSError:
            pass

    classes: dict[str, dict[str, Any]] = {}
    entries = 0
    processed = 0
    total_bytes = 0
    truncated = False
    with zipfile.ZipFile(jar) as archive:
        infos = [item for item in archive.infolist() if not item.is_dir()]
        total = len(infos)
        for info in infos:
            name = info.filename
            if not name.lower().endswith(".java"):
                continue
            if info.file_size > MAX_ENTRY_BYTES:
                continue
            if entries >= MAX_ENTRIES or len(classes) >= MAX_CLASSES or total_bytes >= MAX_TOTAL_BYTES:
                truncated = True
                break
            try:
                raw = archive.read(info)
            except (OSError, KeyError):
                continue
            entries += 1
            total_bytes += len(raw)
            processed += 1
            if progress is not None and processed % 200 == 0:
                percent = min(95, int(processed * 100 / max(1, min(total, MAX_ENTRIES))))
                progress(percent, f"解析源码 {entries} 个文件，已索引 {len(classes)} 个类")
            text = raw.decode("utf-8", errors="replace")
            try:
                java = parse_java(text, name)
            except Exception:  # noqa: BLE001 - 单个源文件解析失败不能中断整库
                continue
            package = str(java.package or "")
            for simple, java_class in _walk(java.classes):
                qualified = f"{package}.{simple}" if package else simple
                if qualified in classes:
                    continue
                if "private" in java_class.modifiers:
                    continue
                classes[qualified] = _class_record(java_class, name)
                if len(classes) >= MAX_CLASSES:
                    truncated = True
                    break

    counts = {
        "classes": len(classes),
        "methods": sum(len(item["methods"]) for item in classes.values()),
        "fields": sum(len(item["fields"]) for item in classes.values()),
        "entries": entries,
        "bytes": total_bytes,
    }
    payload = {
        "schema": SCHEMA,
        "loader": str(loader or "").lower(),
        "source": str(jar),
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "truncated": truncated,
        "counts": counts,
        "classes": dict(sorted(classes.items())),
    }
    if persist:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
        except OSError:
            pass
    if progress is not None:
        progress(100, f"索引完成：{counts['classes']} 个类 / {counts['methods']} 个方法")
    return payload


def _load(path: Path) -> dict[str, Any] | None:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return None
    if not isinstance(raw.get("classes"), dict):
        return None
    return raw


def load(loader: str, jar: Path) -> dict[str, Any] | None:
    return _load(index_path(loader, jar))


# ---------------------------------------------------------------------------
# Bundled offline indexes (minecraft-dev 0.15.1, Apache-2.0)
# ---------------------------------------------------------------------------

_BUNDLED_CACHE: dict[str, dict[str, Any] | None] = {}
_HEADING_RE = re.compile(r"^##\s+([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+)\s*$")
_MEMBER_RE = re.compile(r"^-\s+(.+?);?\s*$")
_MODIFIERS_RE = re.compile(
    r"^(?:(?:public|protected|private|static|final|abstract|default|"
    r"synchronized|native|strictfp)\s+)+"
)


def bundled_root() -> Path:
    """``dma/resources/mcdev-api-index``（打包后从 ``_MEIPASS`` 取）。"""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        return base / "dma" / "resources" / BUNDLED_DIRNAME
    return Path(__file__).resolve().parent / "resources" / BUNDLED_DIRNAME


def bundled_versions(loader: str) -> list[str]:
    """内置索引覆盖的完整版本列表；只认 `1.20.1` 这类版本号文件。"""
    directory = bundled_root() / str(loader or "").strip().lower()
    if not directory.is_dir():
        return []
    return sorted(
        item.stem for item in directory.glob("*.md") if re.match(r"^\d+\.\d+", item.stem)
    )


def bundled_mc_version(loader: str, mc: str) -> str | None:
    """把版本线/完整版本映射到内置索引文件对应的完整版本。"""
    key = str(loader or "").strip().lower()
    versions = bundled_versions(key)
    if not versions:
        return None
    requested = str(mc or "").strip()
    if requested in versions:
        return requested
    try:
        from .mcdev import lines

        platform = lines.platform_of(key)
        if platform is None:
            return None
        resolved = str(lines.resolve_line(platform, requested)["default_mc_version"])
        if resolved in versions:
            return resolved
    except Exception:  # noqa: BLE001 - 版本解析失败就按无内置索引处理
        return None
    return None


def _split_params(text: str) -> list[str]:
    """按顶层逗号拆参数列表；泛型里的逗号不拆。"""
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for char in str(text):
        if char in "<([{":
            depth += 1
        elif char in ">)]}":
            depth = max(0, depth - 1)
        if char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    tail = "".join(current).strip()
    if tail:
        parts.append(tail)
    return [part for part in parts if part]


def _strip_type_parameters(text: str) -> str:
    value = text.lstrip()
    while value.startswith("<"):
        depth = 0
        end = -1
        for index, char in enumerate(value):
            if char == "<":
                depth += 1
            elif char == ">":
                depth -= 1
                if depth == 0:
                    end = index
                    break
        if end < 0:
            break
        value = value[end + 1 :].lstrip()
    return value


def _parse_member(line: str, simple_class: str) -> dict[str, Any] | None:
    text = str(line).strip()
    if text.startswith("- "):
        text = text[2:].strip()
    text = text.rstrip(";")
    modifiers_match = _MODIFIERS_RE.match(text)
    modifiers_text = modifiers_match.group(0) if modifiers_match else ""
    modifiers = modifiers_text.split()
    rest = text[len(modifiers_text) :].strip()
    rest = _strip_type_parameters(rest)
    open_at = rest.find("(")
    if open_at < 0:
        # Field: `<type> <name>`.
        match = re.match(r"^(.+?)\s+([A-Za-z_$][\w$]*)$", rest)
        if not match:
            return None
        return {
            "hit": "field",
            "name": match.group(2),
            "type": match.group(1).strip(),
            "modifiers": modifiers,
            "static": "static" in modifiers,
        }
    close_at = rest.rfind(")")
    if close_at < open_at:
        return None
    before = rest[:open_at].strip()
    name_match = re.search(r"([A-Za-z_$][\w$]*)$", before)
    if not name_match:
        return None
    name = name_match.group(1)
    returns = before[: name_match.start()].strip()
    # javap 打印构造器时用全限定类名、没有返回类型：`com.example.Foo()`。
    constructor = name == simple_class and (not returns or returns.endswith("."))
    if constructor:
        returns = ""
    params = _split_params(rest[open_at + 1 : close_at])
    return {
        "hit": "method",
        "name": "<init>" if constructor else name,
        "params": params,
        "returns": returns,
        "modifiers": modifiers,
        "static": "static" in modifiers,
        "constructor": constructor,
    }


def _parse_bundled_markdown(text: str, loader: str, source: Path) -> dict[str, Any]:
    classes: dict[str, dict[str, Any]] = {}
    current: str | None = None
    for raw in str(text).splitlines():
        heading = _HEADING_RE.match(raw)
        if heading:
            current = heading.group(1)
            classes[current] = {
                "kind": "class",
                "modifiers": ["public"],
                "extends": "",
                "implements": [],
                "methods": [],
                "fields": [],
                "path": source.name,
            }
            continue
        if current is None:
            continue
        member = _MEMBER_RE.match(raw.strip())
        if not member:
            continue
        simple = current.rsplit(".", 1)[-1]
        parsed = _parse_member(member.group(1), simple)
        if parsed is None:
            continue
        if parsed.pop("hit") == "method":
            classes[current]["methods"].append(parsed)
        else:
            classes[current]["fields"].append(parsed)

    for record in classes.values():
        methods = record["methods"]
        if methods and all(
            "abstract" in method["modifiers"] or "default" in method["modifiers"]
            for method in methods
        ) and not any(method.get("constructor") for method in methods):
            record["kind"] = "interface"

    counts = {
        "classes": len(classes),
        "methods": sum(len(item["methods"]) for item in classes.values()),
        "fields": sum(len(item["fields"]) for item in classes.values()),
        "entries": 1,
        "bytes": len(str(text).encode("utf-8")),
    }
    return {
        "schema": SCHEMA,
        "loader": str(loader or "").lower(),
        "source": str(source),
        "built_at": "",
        "bundled": True,
        "truncated": "TRUNCATED" in text,
        "counts": counts,
        "classes": dict(sorted(classes.items())),
    }


def load_bundled(loader: str, mc: str = "") -> tuple[dict[str, Any] | None, Path | None]:
    """读取随程序附带的离线 API 签名索引。

    没有 sources.jar 或下载失败时用它兜底；索引已注明截断与命名空间
    （例如 Fabric 的 intermediary），查询结果只用于定位签名，不能凭它
    臆造类型名。
    """
    version = bundled_mc_version(loader, mc)
    if version is None:
        return None, None
    path = bundled_root() / str(loader or "").strip().lower() / f"{version}.md"
    if not path.is_file():
        return None, None
    try:
        stamp = f"{path}:{path.stat().st_mtime_ns}"
    except OSError:
        stamp = str(path)
    if stamp in _BUNDLED_CACHE:
        return _BUNDLED_CACHE[stamp], path
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        _BUNDLED_CACHE[stamp] = None
        return None, path
    index = _parse_bundled_markdown(text, loader, path)
    _BUNDLED_CACHE[stamp] = index
    return index, path


def ensure(
    loader: str,
    mc: str = "",
    version: str = "",
    *,
    allow_download: bool = True,
    force: bool = False,
    progress: Progress | None = None,
) -> tuple[dict[str, Any] | None, Path | None, list[str]]:
    """Return ``(index, jar, notes)``; download the sources jar if allowed."""
    notes: list[str] = []
    jar: Path | None = None
    if allow_download:
        try:
            jar = devdocs.ensure_sources(loader, mc, version, progress=progress, force=False)
        except Exception as exc:  # noqa: BLE001 - 下载失败要退回缓存
            notes.append(str(exc))
    if jar is None:
        jar = devdocs.cached_sources(loader, mc, version)
    if jar is None or not Path(jar).is_file():
        bundled, bundled_path = load_bundled(loader, mc or version)
        if bundled is not None:
            notes.append(
                f"没有 sources.jar，改用内置离线索引 {Path(bundled_path).name}"
                "（固定版本工件，可能已截断；签名以官方文档为准）。"
            )
            return bundled, None, notes
        available = "、".join(bundled_versions(loader)) or "无"
        notes.append(
            "没有可用的 sources.jar，也没有该版本的内置离线索引"
            f"（内置版本：{available}）。请先调用 resource_ensure kind=sources "
            "或 dev_docs action=sources。"
        )
        return None, None, notes
    try:
        index = build(jar, loader, progress=progress, force=force)
    except Exception as exc:  # noqa: BLE001
        notes.append(f"构建签名索引失败：{exc}")
        bundled, bundled_path = load_bundled(loader, mc or version)
        if bundled is not None:
            notes.append(
                f"已退回内置离线索引 {Path(bundled_path).name}。"
            )
            return bundled, Path(jar), notes
        return None, Path(jar), notes
    if index.get("truncated"):
        notes.append(
            "源码规模超过索引上限，结果只覆盖前 "
            f"{index['counts']['entries']} 个文件；需要更精确的结果时用 dev_docs lookup。"
        )
    return index, Path(jar), notes


def _tokens(text: str) -> list[str]:
    return [item for item in re.split(r"[^A-Za-z0-9_$]+", text) if item]


def query(
    index: dict[str, Any],
    text: str,
    *,
    kind: str = "auto",
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Search an index by class / method / field name, ranked deterministically."""
    value = str(text or "").strip()
    if not value:
        return []
    lowered = value.lower()
    simple_query = lowered.rsplit(".", 1)[-1]
    kind = str(kind or "auto").lower()
    limit = max(1, min(int(limit or 20), 100))
    rows: list[tuple[int, dict[str, Any]]] = []

    def add(score: int, payload: dict[str, Any]) -> None:
        if score > 0:
            rows.append((score, payload))

    for name, item in (index.get("classes") or {}).items():
        lowered_name = name.lower()
        simple = lowered_name.rsplit(".", 1)[-1]
        if kind in {"auto", "class"}:
            if lowered_name == lowered:
                add(140, {"hit": "class", "class": name, **item})
            elif simple == simple_query:
                add(120, {"hit": "class", "class": name, **item})
            elif simple.startswith(simple_query):
                add(80, {"hit": "class", "class": name, **item})
            elif simple_query in simple:
                add(55, {"hit": "class", "class": name, **item})
            elif simple_query in lowered_name:
                add(25, {"hit": "class", "class": name, **item})
        if kind in {"auto", "method"}:
            for method in item.get("methods") or []:
                method_name = str(method.get("name") or "").lower()
                if method_name == lowered or method_name == simple_query:
                    add(110, {"hit": "method", "class": name, **method})
                elif simple_query and method_name.startswith(simple_query):
                    add(70, {"hit": "method", "class": name, **method})
                elif simple_query and simple_query in method_name:
                    add(45, {"hit": "method", "class": name, **method})
        if kind in {"auto", "field"}:
            for field_item in item.get("fields") or []:
                field_name = str(field_item.get("name") or "").lower()
                if field_name == lowered or field_name == simple_query:
                    add(100, {"hit": "field", "class": name, **field_item})
                elif simple_query and field_name.startswith(simple_query):
                    add(60, {"hit": "field", "class": name, **field_item})

    rows.sort(key=lambda pair: pair[0], reverse=True)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for _score, payload in rows:
        key = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        if key in seen:
            continue
        seen.add(key)
        out.append(payload)
        if len(out) >= limit:
            break
    return out


def render(result: list[dict[str, Any]], *, limit: int = 20) -> str:
    """Render query hits as compact, copyable lines."""
    if not result:
        return "没有匹配的类 / 方法 / 字段。"
    lines: list[str] = []
    for item in result[:limit]:
        hit = item.get("hit")
        owner = item.get("class") or ""
        if hit == "class":
            header = f"{'interface' if item.get('kind') == 'interface' else item.get('kind', 'class')} {owner}"
            lines.append(f"- {header}")
            if item.get("extends"):
                lines.append(f"  extends {item['extends']}")
            if item.get("implements"):
                lines.append(f"  implements {', '.join(item['implements'])}")
        elif hit == "method":
            params = ", ".join(item.get("params") or [])
            static = "static " if item.get("static") else ""
            returns = item.get("returns") or ""
            lines.append(f"- {owner}#{item.get('name')}({params}) → {returns}  [{static}method]")
        elif hit == "field":
            static = "static " if item.get("static") else ""
            lines.append(f"- {owner}#{item.get('name')} : {item.get('type') or '?'}  [{static}field]")
    return "\n".join(lines)


def stats(index: dict[str, Any]) -> dict[str, Any]:
    return {
        "loader": index.get("loader", ""),
        "source": index.get("source", ""),
        "built_at": index.get("built_at", ""),
        "bundled": bool(index.get("bundled")),
        "truncated": bool(index.get("truncated")),
        "counts": index.get("counts") or {},
    }
