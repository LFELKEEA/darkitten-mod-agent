"""Sharded arbitration engine tests (port of minecraft-dev 0.15.1)."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from dma.arbitration import audit, contract, engine, manifest, merge, route, status, timing
from dma.arbitration.paths import arbitration_paths
from dma.arbitration.timing import read_timings

from .base import TempDataCase

PACKAGE = "com.example.test"

ENTRY = """package com.example.test;

import net.fabricmc.api.ModInitializer;

public final class ExampleMod implements ModInitializer {
    // [mc:fields]

    @Override
    public void onInitialize() {
        // [mc:init]
    }

    public static void shutdown() {
        // [mc:shutdown]
    }
}
"""

BUILD_GRADLE = """plugins {
    id 'fabric-loom' version '1.17.19'
}

dependencies {
    // [mc:dependencies]
    minecraft "com.mojang:minecraft:1.21.11"
}
"""

FABRIC_MOD_JSON = """{
  "schemaVersion": 1,
  "id": "examplemod",
  "version": "1.0.0",
  "entrypoints": {
    "main": ["com.example.test.ExampleMod"]
  }
}
"""

COMBAT_IMPL = """package com.example.test.combat;

import com.example.test.CombatService;
import com.example.test.CombatStats;

public final class CombatServiceImpl implements CombatService {
    private static CombatServiceImpl instance;

    public static CombatServiceImpl getInstance() {
        return instance;
    }

    public void shutdown() {
    }

    @Override
    public void attack(CombatStats stats) {
    }
}
"""

STORAGE_IMPL = """package com.example.test.storage;

import com.example.test.StorageService;

public final class StorageServiceImpl implements StorageService {
    @Override
    public boolean save(String name) {
        return name != null;
    }
}
"""

def manifest_for(**overrides) -> dict:
    """上游清单要求显式写出所有分区；空的分区写空值，而不是省略键。"""
    base = {
        "version": 1,
        "mavenDependencies": [],
        "lifecycleHooks": {"onEnablePriority": 50, "initStatements": [], "onDisableStatements": []},
        "bukkitRegistrations": {"listeners": [], "commands": [], "permissions": []},
        "configDefaults": {},
        "modMetadata": {},
        "mainClassFields": [],
    }
    base.update(overrides)
    return base


COMBAT_MANIFEST = manifest_for(
    shardId="combat",
    packageScope="com.example.test.combat",
    ownedFiles=["src/main/java/com/example/test/combat/CombatServiceImpl.java"],
    mavenDependencies=[
        {"group": "com.example", "name": "combat-lib", "version": "1.0.0", "scope": "compile"}
    ],
    lifecycleHooks={
        "onEnablePriority": 20,
        "initStatements": ["new com.example.test.combat.CombatServiceImpl();"],
        "onDisableStatements": ["com.example.test.combat.CombatServiceImpl.getInstance().shutdown();"],
    },
    mainClassFields=[{"type": "CombatService", "name": "combat"}],
)

STORAGE_MANIFEST = manifest_for(
    shardId="storage",
    packageScope="com.example.test.storage",
    ownedFiles=["src/main/java/com/example/test/storage/StorageServiceImpl.java"],
    lifecycleHooks={
        "onEnablePriority": 30,
        "initStatements": ["new com.example.test.storage.StorageServiceImpl();"],
    },
)

MODULES = [
    {
        "id": "combat",
        "interfaceName": "CombatService",
        "methods": ["void attack(CombatStats stats)"],
        "dto": [{"name": "CombatStats", "fields": ["int damage", "double speed"]}],
        "configKeys": ["combat.enabled"],
        "permissions": ["example.combat.use"],
    },
    {
        "id": "storage",
        "interfaceName": "StorageService",
        "methods": ["boolean save(java.lang.String name)"],
    },
]


class ArbitrationCase(TempDataCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / "project"
        self.root.mkdir(parents=True)
        self.write("build.gradle", BUILD_GRADLE)
        self.write(f"src/main/java/com/example/test/ExampleMod.java", ENTRY)
        self.write("src/main/resources/fabric.mod.json", FABRIC_MOD_JSON)

    def write(self, relative: str, content: str) -> Path:
        target = self.root.joinpath(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def freeze(self, **overrides):
        payload = {
            "projectDir": str(self.root),
            "platform": "fabric",
            "minecraftVersion": "1.21.11",
            "packageName": PACKAGE,
            "modules": MODULES,
        }
        payload.update(overrides)
        return engine.arbitrate({"action": "freeze", **payload})

    def add_shards(self) -> None:
        self.write("src/main/java/com/example/test/combat/CombatServiceImpl.java", COMBAT_IMPL)
        self.write("src/main/java/com/example/test/storage/StorageServiceImpl.java", STORAGE_IMPL)
        self.write(
            ".mcdev/shards/combat/RegistrationManifest.json",
            json.dumps(COMBAT_MANIFEST, ensure_ascii=False),
        )
        self.write(
            ".mcdev/shards/storage/RegistrationManifest.json",
            json.dumps(STORAGE_MANIFEST, ensure_ascii=False),
        )


class ContractFreezeTests(ArbitrationCase):
    def test_freeze_writes_contract_stubs_and_allowlist(self) -> None:
        result = self.freeze()
        self.assertTrue(result["ok"], result)
        paths = arbitration_paths(self.root)
        self.assertTrue(paths.contract_file.is_file())
        self.assertTrue(paths.allowlist_file.is_file())
        model = json.loads(paths.contract_file.read_text(encoding="utf-8"))
        self.assertEqual(model["platform"], "fabric")
        self.assertEqual(model["javaVersion"], 21)
        self.assertEqual([module["id"] for module in model["modules"]], ["combat", "storage"])
        self.assertTrue((self.root / "src/main/java/com/example/test/CombatService.java").is_file())
        self.assertTrue((self.root / "src/main/java/com/example/test/CombatStats.java").is_file())
        allowlist = json.loads(paths.allowlist_file.read_text(encoding="utf-8"))
        self.assertGreater(allowlist["count"], 0)
        self.assertIn("net.fabricmc.fabric.api.event.Event", allowlist["classes"])

    def test_freeze_refuses_existing_contract_without_force(self) -> None:
        self.freeze()
        with self.assertRaises(contract.ContractError) as caught:
            self.freeze()
        self.assertEqual(caught.exception.code, "E_CONTRACT_EXISTS")
        self.assertTrue(self.freeze(force=True)["ok"])

    def test_build_contract_model_is_deterministic(self) -> None:
        kwargs = {
            "platform": "fabric",
            "minecraft_version": "1.21.11",
            "package_name": PACKAGE,
            "modules": MODULES,
            "allowlist": {"source": "test", "sha1": "0", "count": 0},
        }
        first = contract.build_contract_model(generated_at="2026-01-01T00:00:00.000Z", **kwargs)
        second = contract.build_contract_model(generated_at="2026-01-01T00:00:00.000Z", **kwargs)
        self.assertEqual(contract.hash_of(first["model"]), contract.hash_of(second["model"]))
        self.assertEqual(
            [stub["content"] for stub in first["stubs"]],
            [stub["content"] for stub in second["stubs"]],
        )


class ManifestValidationTests(TempDataCase):
    def test_denied_shared_files_and_escapes_are_rejected(self) -> None:
        verdict = manifest.validate_manifest(
            {
                "version": 1,
                "shardId": "combat",
                "packageScope": "com.example.test.combat",
                "ownedFiles": ["build.gradle"],
            }
        )
        self.assertFalse(verdict["ok"])
        self.assertTrue(
            any("build.gradle" in error["message"] for error in verdict["errors"]), verdict
        )
        escape = manifest.validate_manifest(
            {
                "version": 1,
                "shardId": "combat",
                "packageScope": "com.example.test.combat",
                "ownedFiles": ["src/main/java/../../escape.java"],
            }
        )
        self.assertFalse(escape["ok"])

    def test_cross_validate_reports_duplicate_ownership(self) -> None:
        base = {
            "version": 1,
            "packageScope": "com.example.test.combat",
            "ownedFiles": ["src/main/java/com/example/test/combat/A.java"],
        }
        conflicts = manifest.cross_validate(
            [
                {"shardId": "combat", "manifest": {**base}},
                {"shardId": "storage", "manifest": {**base}},
            ]
        )
        self.assertEqual(len(conflicts["ownedFiles"]), 1)


class AuditTests(ArbitrationCase):
    def test_source_rules_fire_with_file_and_line(self) -> None:
        self.freeze()
        bad = """package com.example.test.combat;

public final class WrongName {
    // TODO: finish
    @SubscribeEvent
    public void onJoin(com.example.test.CombatStats stats) {
        Thread.sleep(10);
        getConfig().getString("missing.key");
    }
}
"""
        self.write("src/main/java/com/example/test/combat/BadImpl.java", bad)
        self.write(
            ".mcdev/shards/combat/RegistrationManifest.json",
            json.dumps(
                manifest_for(
                    shardId="combat",
                    packageScope="com.example.test.combat",
                    ownedFiles=["src/main/java/com/example/test/combat/BadImpl.java"],
                )
            ),
        )
        result = audit.audit_project(project_dir=self.root)
        rules = {finding["ruleId"] for finding in result["findings"]}
        self.assertIn("public-class-name-mismatch", rules)
        self.assertIn("async-io-in-listener", rules)
        self.assertIn("config-key-undeclared", rules)
        self.assertIn("unfinished-todo", rules)
        self.assertEqual(result["verdict"], "reject")
        for finding in result["findings"]:
            self.assertGreater(finding["line"], 0)
            self.assertTrue(finding["file"].endswith(".java"))

    def test_circuit_breaker_opens_after_retries(self) -> None:
        self.freeze()
        broken = """package com.example.test.combat;

public final class BrokenName {
}
"""
        self.write("src/main/java/com/example/test/combat/Broken.java", broken)
        self.write(
            ".mcdev/shards/combat/RegistrationManifest.json",
            json.dumps(
                manifest_for(
                    shardId="combat",
                    packageScope="com.example.test.combat",
                    ownedFiles=["src/main/java/com/example/test/combat/Broken.java"],
                )
            ),
        )
        first = audit.audit_project(project_dir=self.root, max_retries=1)
        self.assertTrue(first["circuitOpen"])
        self.assertEqual(first["attempts"]["combat"], 1)


class MergeTests(ArbitrationCase):
    def test_merge_injects_and_is_idempotent(self) -> None:
        self.freeze()
        self.add_shards()
        first = engine.arbitrate({"action": "merge", "projectDir": str(self.root)})
        self.assertTrue(first["ok"], first)
        gradle = (self.root / "build.gradle").read_text(encoding="utf-8")
        self.assertIn("com.example:combat-lib:1.0.0", gradle)
        entry = (self.root / "src/main/java/com/example/test/ExampleMod.java").read_text(encoding="utf-8")
        self.assertIn("import com.example.test.CombatService;", entry)
        self.assertIn("private CombatService combat;", entry)
        self.assertIn("new com.example.test.combat.CombatServiceImpl();", entry)
        self.assertIn("new com.example.test.storage.StorageServiceImpl();", entry)
        self.assertIn("CombatServiceImpl.getInstance().shutdown();", entry)
        self.assertLess(
            entry.index("CombatServiceImpl();"), entry.index("StorageServiceImpl();")
        )

        second = engine.arbitrate({"action": "merge", "projectDir": str(self.root)})
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["counts"]["filesWritten"], 0, second)
        self.assertEqual(
            (self.root / "build.gradle").read_text(encoding="utf-8").count("com.example:combat-lib:1.0.0"),
            1,
        )
        self.assertEqual(
            (self.root / "src/main/java/com/example/test/ExampleMod.java")
            .read_text(encoding="utf-8")
            .count("private CombatService combat;"),
            1,
        )

    def test_merge_aborts_on_ownership_conflict(self) -> None:
        self.freeze()
        self.add_shards()
        # 同一文件被两个 shard 目录声明：协议唯一的硬规则是整体中止。
        self.write(
            ".mcdev/shards/combat-copy/RegistrationManifest.json",
            json.dumps(COMBAT_MANIFEST),
        )
        result = merge.merge_project(project_dir=self.root)
        self.assertEqual(result["aborted"], "ownership-conflict")
        self.assertEqual((self.root / "build.gradle").read_text(encoding="utf-8").count("combat-lib"), 0)


class RouteTests(ArbitrationCase):
    def test_routes_by_shard_and_detects_contract_collapse(self) -> None:
        self.freeze()
        self.add_shards()
        merged = engine.arbitrate({"action": "merge", "projectDir": str(self.root)})
        self.assertTrue(merged["ok"], merged)
        entry_lines = (
            self.root / "src/main/java/com/example/test/ExampleMod.java"
        ).read_text(encoding="utf-8").splitlines()
        injected_line = next(
            index
            for index, line in enumerate(entry_lines, start=1)
            if "new com.example.test.combat.CombatServiceImpl();" in line
        )
        log = "\n".join(
            [
                r"C:\proj\src\main\java\com\example\test\combat\CombatServiceImpl.java:12: error: cannot find symbol",
                "  symbol:   class CombatStats",
                r"C:\proj\src\main\java\com\example\test\storage\StorageServiceImpl.java:10: error: cannot find symbol",
                "  symbol:   class CombatStats",
                rf"C:\proj\src\main\java\com\example\test\ExampleMod.java:{injected_line}: error: cannot find symbol",
                "BUILD FAILED in 2s",
            ]
        )
        parsed = route.parse_compile_errors(log, self.root)
        self.assertEqual(len(parsed["errors"]), 3)
        self.assertEqual(parsed["unparsed"], [])
        outcome = route.route_errors(project_dir=self.root, errors=parsed["errors"])
        by_shard = {item["shard"]: item for item in outcome["routes"]}
        self.assertEqual(by_shard["combat"]["count"], 2)
        self.assertEqual(by_shard["storage"]["count"], 1)
        combat_errors = by_shard["combat"]["errors"]
        self.assertTrue(any(error.get("origin") == "injected-statement" for error in combat_errors))
        self.assertEqual(outcome["contractCollapse"]["symbol"], "CombatStats")
        self.assertEqual(outcome["contractCollapse"]["ratio"], 1.0)
        self.assertIn("Fix only these files", by_shard["combat"]["fixBrief"])

    def test_unowned_error_is_reported_not_guessed(self) -> None:
        self.freeze()
        self.add_shards()
        log = "src/main/java/com/other/Unknown.java:3: error: package does not exist"
        parsed = route.parse_compile_errors(log, self.root)
        outcome = route.route_errors(project_dir=self.root, errors=parsed["errors"])
        self.assertEqual(outcome["routes"], [])
        self.assertEqual(len(outcome["unowned"]), 1)


class StatusAndEngineTests(ArbitrationCase):
    def test_brief_writes_identical_shared_prefix(self) -> None:
        self.freeze()
        result = engine.arbitrate({"action": "brief", "projectDir": str(self.root)})
        self.assertTrue(result["ok"], result)
        first = (self.root / ".mcdev/shards/combat/BRIEF.md").read_text(encoding="utf-8")
        second = (self.root / ".mcdev/shards/storage/BRIEF.md").read_text(encoding="utf-8")
        prefix = first.split("-->")[0].split("prefix=")[1].split()[0]
        self.assertIn(f"prefix={prefix}", second)
        self.assertIn("RegistrationManifest.json", first)

    def test_status_writes_report_and_timing(self) -> None:
        self.freeze()
        self.add_shards()
        result = engine.arbitrate({"action": "status", "projectDir": str(self.root)})
        self.assertTrue(result["ok"], result)
        self.assertTrue((self.root / ".mcdev/reports/run-status.json").is_file())
        actions = [entry["action"] for entry in read_timings(self.root)]
        self.assertIn("freeze", actions)
        self.assertIn("status", actions)
        summary = timing.summarize_timings(read_timings(self.root))
        self.assertGreater(summary["totalMs"], 0)

    def test_memory_records_repeated_rules(self) -> None:
        self.freeze()
        status.record_memory(str(self.root), [{"ruleId": "unfinished-todo"}, {"ruleId": "unfinished-todo"}])
        memory = status.read_memory(str(self.root))
        self.assertEqual(memory["rules"]["unfinished-todo"], 2)
        self.assertIsNotNone(memory["updatedAt"])

    def test_status_requires_a_frozen_contract(self) -> None:
        with self.assertRaises(contract.ContractError):
            engine.arbitrate({"action": "status", "projectDir": str(self.root)})

    def test_unknown_action_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            engine.arbitrate({"action": "explode", "projectDir": str(self.root)})


class ToolSchemaTests(unittest.TestCase):
    def test_mc_arbitrate_schema_matches_engine(self) -> None:
        from dma import tool_schema

        items = {
            item["function"]["name"]: item for item in tool_schema.TOOL_DEFINITIONS
        }
        self.assertIn("mc_arbitrate", items)
        function = items["mc_arbitrate"]["function"]
        props = function["parameters"]["properties"]
        self.assertEqual(props["action"]["enum"], engine.ACTIONS)
        self.assertEqual(function["parameters"]["required"], ["action"])
        for key in (
            "projectDir", "platform", "minecraftVersion", "packageName", "modules",
            "extraAllowlist", "allowlistNote", "shard", "force", "dryRun",
            "compileLog", "reason",
        ):
            self.assertIn(key, props)
        self.assertEqual(props["platform"]["enum"], ["fabric", "forge", "neoforge"])


class TemplateAnchorTests(unittest.TestCase):
    """五个工坊模板必须带合并锚点，否则 merge 只能静默跳过。"""

    def test_builtin_templates_have_merge_anchors(self) -> None:
        from dma.mcdev import templates

        for (loader, version), directory in templates.BUILTIN_TEMPLATES.items():
            root = templates.resources_dir() / directory
            build = (root / "build.gradle").read_text(encoding="utf-8")
            self.assertIn("// [mc:dependencies]", build, f"{loader} {version} build.gradle")
            sources = list((root / "src/main/java").rglob("*.java"))
            self.assertTrue(sources, f"{loader} {version} 没有入口源码")
            joined = "\n".join(path.read_text(encoding="utf-8") for path in sources)
            self.assertIn("// [mc:fields]", joined, f"{loader} {version} 入口类缺 fields 锚点")
            self.assertIn("// [mc:init]", joined, f"{loader} {version} 入口类缺 init 锚点")


if __name__ == "__main__":
    unittest.main()
