"""仲裁引擎的文件系统契约。

每个工件都在 ``<project>/.mcdev/`` 下；所有写入路径都经过 :func:`resolve_inside`，
manifest 和生成的 stub 不能把写入引到工程之外（越界抛 ``E_PATH_ESCAPE``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MCDEV_DIR = ".mcdev"

FILES = {
    "contract": "contract/contract.json",
    "allowlist": "contract/api-allowlist.json",
    "memory": "memory.json",
    "status": "reports/run-status.json",
    "merge_report": "reports/merge-report.md",
    "diff_report": "reports/diff-report.md",
    "brief": "BRIEF.md",
    "manifest": "RegistrationManifest.json",
    "findings": "audit-findings.json",
    "routes": "compile-routes.json",
}

PATH_ESCAPE = "E_PATH_ESCAPE"


class PathEscapeError(ValueError):
    """解析后的路径落在工程目录之外。"""

    code = PATH_ESCAPE


def assert_inside(project_dir: str | Path, candidate: str | Path) -> Path:
    """``candidate`` 必须是 ``project_dir`` 内的路径，返回解析后的路径。"""
    root = Path(project_dir).expanduser().resolve()
    full = Path(candidate).expanduser().resolve()
    try:
        full.relative_to(root)
    except ValueError:
        raise PathEscapeError(
            f"路径越界：{full} 不在工程目录 {root} 内"
        ) from None
    return full


def resolve_inside(project_dir: str | Path, *parts: str) -> Path:
    root = Path(project_dir).expanduser().resolve()
    return assert_inside(root, root.joinpath(*parts))


def resolve_relative(project_dir: str | Path, relative_path: str) -> Path:
    """解析 manifest 使用的项目相对 POSIX 路径。"""
    root = Path(project_dir).expanduser().resolve()
    return assert_inside(root, root.joinpath(*relative_path.split("/")))


def ensure_dir(path: str | Path) -> Path:
    target = Path(path)
    target.mkdir(parents=True, exist_ok=True)
    return target


def write_text(path: str | Path, text: str) -> Path:
    """按 UTF-8 写文本并统一 LF 换行。

    ``Path.write_text(newline=...)`` 要到 Python 3.10 才支持，DMA 只声明
    ``PySide6>=6.6``，不能假定解释器版本，所以这里直接用 ``open``。
    """
    target = Path(path)
    ensure_dir(target.parent)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return target


@dataclass(frozen=True)
class ArbitrationPaths:
    project_dir: Path
    root: Path
    contract_dir: Path
    stubs_dir: Path
    contract_file: Path
    allowlist_file: Path
    shards_dir: Path
    reports_dir: Path
    memory_file: Path
    status_file: Path
    merge_report: Path
    diff_report: Path

    def shard_dir(self, shard_id: str) -> Path:
        return assert_inside(self.shards_dir, self.shards_dir / shard_id)

    def shard_file(self, shard_id: str, name: str) -> Path:
        return self.shard_dir(shard_id) / name


def arbitration_paths(project_dir: str | Path) -> ArbitrationPaths:
    root = resolve_inside(project_dir, MCDEV_DIR)
    project = Path(project_dir).expanduser().resolve()

    def inside(*parts: str) -> Path:
        return root.joinpath(*parts)

    return ArbitrationPaths(
        project_dir=project,
        root=root,
        contract_dir=inside("contract"),
        stubs_dir=inside("contract", "stubs"),
        contract_file=inside(*FILES["contract"].split("/")),
        allowlist_file=inside(*FILES["allowlist"].split("/")),
        shards_dir=inside("shards"),
        reports_dir=inside("reports"),
        memory_file=inside(*FILES["memory"].split("/")),
        status_file=inside(*FILES["status"].split("/")),
        merge_report=inside(*FILES["merge_report"].split("/")),
        diff_report=inside(*FILES["diff_report"].split("/")),
    )


def ensure_arbitration_layout(project_dir: str | Path) -> ArbitrationPaths:
    paths = arbitration_paths(project_dir)
    for directory in (
        paths.root,
        paths.contract_dir,
        paths.stubs_dir,
        paths.shards_dir,
        paths.reports_dir,
    ):
        ensure_dir(directory)
    return paths
