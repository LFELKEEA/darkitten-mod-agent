"""Offline API signature index tests."""

from __future__ import annotations

import json
import zipfile
import unittest
from pathlib import Path

from dma import apiindex

from .base import TempDataCase

JAVA = """package com.example.api;

public class RubySword extends ToolItem implements Wieldable {
    public static final int MAX_DAMAGE = 512;

    private int charge = 0;

    public RubySword() {
    }

    public int attack(int amount) {
        return amount * 2;
    }

    private void internalTick() {
    }
}
"""


class ApiIndexTests(TempDataCase):
    def setUp(self) -> None:
        super().setUp()
        self.jar = self.tmp / "fabric-loader-sources.jar"
        with zipfile.ZipFile(self.jar, "w") as archive:
            archive.writestr("com/example/api/RubySword.java", JAVA)
            archive.writestr("com/example/api/Unrelated.txt", "not java")
        self.index = apiindex.build(self.jar, "fabric")

    def test_counts_skip_private_members(self) -> None:
        counts = self.index["counts"]
        self.assertEqual(counts["classes"], 1)
        self.assertEqual(counts["entries"], 1)
        item = self.index["classes"]["com.example.api.RubySword"]
        names = {method["name"] for method in item["methods"]}
        self.assertIn("<init>", names)
        self.assertIn("attack", names)
        self.assertNotIn("internalTick", names)
        self.assertEqual([field["name"] for field in item["fields"]], ["MAX_DAMAGE"])
        self.assertEqual(item["extends"], "ToolItem")
        self.assertIn("Wieldable", item["implements"])

    def test_query_class_method_and_field(self) -> None:
        classes = apiindex.query(self.index, "RubySword", kind="class")
        self.assertEqual(classes[0]["class"], "com.example.api.RubySword")
        self.assertEqual(classes[0]["hit"], "class")

        methods = apiindex.query(self.index, "attack", kind="method")
        self.assertTrue(methods)
        self.assertEqual(methods[0]["name"], "attack")
        self.assertEqual(methods[0]["params"], ["int"])

        fields = apiindex.query(self.index, "MAX_DAMAGE", kind="field")
        self.assertTrue(fields)
        self.assertEqual(fields[0]["type"], "int")

    def test_auto_query_renders_copyable_lines(self) -> None:
        hits = apiindex.query(self.index, "attack")
        text = apiindex.render(hits)
        self.assertIn("com.example.api.RubySword#attack(int)", text)
        self.assertIn("→ int", text)

    def test_index_is_cached_on_disk(self) -> None:
        path = apiindex.index_path("fabric", self.jar)
        self.assertTrue(path.is_file())
        cached = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(cached["schema"], apiindex.SCHEMA)
        again = apiindex.build(self.jar, "fabric")
        self.assertEqual(again["counts"], self.index["counts"])
        loaded = apiindex.load("fabric", self.jar)
        self.assertIsNotNone(loaded)

    def test_stats_reports_source_and_counts(self) -> None:
        stats = apiindex.stats(self.index)
        self.assertEqual(stats["loader"], "fabric")
        self.assertIn("fabric-loader-sources.jar", stats["source"])
        self.assertFalse(stats["truncated"])


BUNDLED_SAMPLE = """# fabric 1.21.11 API 签名索引

## com.example.api.RubySword

- public static final int MAX_DAMAGE;
- public int attack(int amount);
- public com.example.api.RubySword();

TRUNCATED: kept 1/2 classes
"""


class BundledIndexTests(TempDataCase):
    def test_markdown_members_are_parsed(self) -> None:
        index = apiindex._parse_bundled_markdown(
            BUNDLED_SAMPLE, "fabric", Path("1.21.11.md")
        )
        item = index["classes"]["com.example.api.RubySword"]
        names = {method["name"] for method in item["methods"]}
        self.assertIn("<init>", names)
        self.assertIn("attack", names)
        self.assertEqual([field["name"] for field in item["fields"]], ["MAX_DAMAGE"])
        self.assertEqual(index["counts"]["methods"], 2)
        self.assertEqual(index["counts"]["fields"], 1)
        self.assertTrue(index["truncated"])
        hits = apiindex.query(index, "attack", kind="method")
        self.assertTrue(hits)

    def test_bundled_versions_exclude_non_version_files(self) -> None:
        for loader in ("fabric", "forge", "neoforge"):
            versions = apiindex.bundled_versions(loader)
            self.assertTrue(versions, loader)
            self.assertNotIn("NOTICE", versions)
            self.assertNotIn("COVERAGE", versions)
            self.assertTrue(all(version[0].isdigit() for version in versions))

    def test_bundled_version_resolves_from_line(self) -> None:
        self.assertEqual(apiindex.bundled_mc_version("fabric", "1.21"), "1.21.11")
        self.assertEqual(apiindex.bundled_mc_version("forge", "1.12"), "1.12.2")

    def test_ensure_falls_back_to_bundled_index(self) -> None:
        index, jar, notes = apiindex.ensure(
            "fabric", "1.21.11", allow_download=False
        )
        self.assertIsNotNone(index)
        self.assertIsNone(jar)
        self.assertTrue(index["bundled"])
        self.assertGreater(index["counts"]["methods"], 0)
        self.assertTrue(any("内置离线索引" in note for note in notes))


if __name__ == "__main__":
    unittest.main()
