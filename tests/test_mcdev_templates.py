"""固定版本矩阵模板测试：每个矩阵行都要能落成完整工程，占位符不能漏配。"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from dma.mcdev import lines, templates

from .base import TempDataCase

TEXT_SUFFIXES = {".gradle", ".properties", ".java", ".toml", ".json", ".mcmeta", ".txt"}
_PLACEHOLDER = re.compile(r"\$\{([A-Za-z0-9_.]+)\}")
_TEMPLATE_PLACEHOLDER = re.compile(r"\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\}")


class PinnedMatrixScaffoldTests(TempDataCase):
    def test_every_matrix_row_scaffolds_without_placeholders(self) -> None:
        for platform, rows in lines.PLATFORM_LINES.items():
            for entry in rows:
                mc = str(entry["default_mc_version"])
                with self.subTest(platform=platform, mc=mc):
                    root = self.tmp / f"{platform}-{mc}"
                    project = templates.create_pinned_project(
                        platform,
                        root,
                        mod_id="matrixmod",
                        mod_name="Matrix Mod",
                        mc_version=mc,
                    )
                    self.assertTrue((project / "build.gradle").is_file())
                    self.assertTrue((project / "gradlew.bat").is_file())
                    sources = list((project / "src/main/java").rglob("*.java"))
                    self.assertTrue(sources, f"{platform} {mc} 没有 Java 源码")
                    for path in project.rglob("*"):
                        if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
                            continue
                        text = path.read_text(encoding="utf-8", errors="replace")
                        self.assertFalse(
                            _TEMPLATE_PLACEHOLDER.search(text),
                            f"{path} 还有未渲染的模板占位符",
                        )


class PinnedTemplatePropertyTests(unittest.TestCase):
    def _template_root(self, platform: str, mc: str) -> Path:
        entry = lines.resolve_line(platform, mc)
        return templates._mcdev_templates_dir() / str(entry["template_dir"])

    def test_forge_mods_toml_keys_are_expanded(self) -> None:
        # processResources 的 expand 只认 replaceProperties 里的键；少一个键
        # 就会在构建时直接失败（历史上漏过 loader_version_range）。
        root = self._template_root("forge", "1.20.1")
        build = (root / "build.gradle").read_text(encoding="utf-8")
        block = build.split("def replaceProperties", 1)[1].split("]", 1)[0]
        # 键可能写在同一行的逗号之后，不能加行首锚点。
        keys = set(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\s*:", block))
        toml = (root / "src/main/resources/META-INF/mods.toml").read_text(encoding="utf-8")
        missing = {name for name in _PLACEHOLDER.findall(toml) if name not in keys}
        self.assertFalse(missing, f"mods.toml 引用了未提供的键：{sorted(missing)}")

    def test_neoforge_toml_keys_exist_in_gradle_properties(self) -> None:
        # NeoForge 模板用 expand project.properties，键必须写在 gradle.properties。
        for mc in ("1.20.1", "1.21.1"):
            with self.subTest(mc=mc):
                root = self._template_root("neoforge", mc)
                props = (root / "gradle.properties").read_text(encoding="utf-8")
                keys = set(
                    re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", props, re.MULTILINE)
                )
                metadata = next((root / "src/main/resources/META-INF").glob("*.toml"))
                text = metadata.read_text(encoding="utf-8")
                missing = {name for name in _PLACEHOLDER.findall(text) if name not in keys}
                self.assertFalse(missing, f"{metadata.name} 引用了未提供的键：{sorted(missing)}")


if __name__ == "__main__":
    unittest.main()
