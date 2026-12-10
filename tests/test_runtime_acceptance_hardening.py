from __future__ import annotations

import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dma.kernel.spec import Feature, ModSpec
from dma.kernel.tools.testgen import game_test_source, unit_test_source, write_suite, _discover_registry_ids
from dma.studio_engine.verify import _diagnostics, _has_gametests, _gametest_quality, verify_gametest
from dma.mcdev import gameplay
from dma.mcdev.gameplay import playtest
from dma.studio_engine import cli


class RuntimeAcceptanceHardeningTests(unittest.TestCase):
    def test_missing_gametest_is_unverified_and_fails_closed(self):
        root = Path(tempfile.mkdtemp(prefix="dma-no-gametest-"))
        report = verify_gametest(root, SimpleNamespace(), timeout=1)
        self.assertFalse(report["ok"])
        self.assertTrue(report["skipped"])
        self.assertTrue(report["unverified"])
        self.assertEqual(report["diagnostics"][0]["code"], "GAMETEST_MISSING")

    def test_comment_does_not_count_as_gametest(self):
        root = Path(tempfile.mkdtemp(prefix="dma-comment-test-"))
        source = root / "src" / "main" / "java" / "Example.java"
        source.parent.mkdir(parents=True)
        source.write_text("// @GameTest\n/* GameTestHelper helper; */\nclass Example {}\n", encoding="utf-8")
        self.assertFalse(_has_gametests(root))

    def test_real_gametest_annotation_is_detected(self):
        root = Path(tempfile.mkdtemp(prefix="dma-real-test-"))
        source = root / "src" / "gametest" / "java" / "Example.java"
        source.parent.mkdir(parents=True)
        source.write_text("import net.minecraft.gametest.framework.GameTestHelper;\n@GameTest class Example {}\n", encoding="utf-8")
        self.assertTrue(_has_gametests(root))

    def test_entity_game_test_checks_real_registry_presence(self):
        feature = Feature("entity", "实体", "生成并驯服实体")
        spec = ModSpec("实体 Mod", "NeoForge", "1.21.1", "example", "com.example", [feature])
        source = game_test_source(spec, feature)
        self.assertIn("BuiltInRegistries.ENTITY_TYPE", source)
        self.assertIn("helper.assertTrue(registered > 0", source)
        self.assertNotIn('helper.fail("TODO:', source)

    def test_item_gametest_contains_real_registry_assertion(self):
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        source = game_test_source(spec, feature)
        self.assertIn("BuiltInRegistries.ITEM", source)
        self.assertIn("helper.assertTrue(registered > 0", source)
        self.assertNotIn('helper.fail("TODO:', source)
        self.assertIn("EventBusSubscriber", source)

    def test_item_gametest_asserts_exact_ids_when_registration_source_is_available(self):
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        source = game_test_source(spec, feature, registry_ids=["copper_ingot", "silver_ingot"])
        self.assertIn('key.toString().equals("samplemod:copper_ingot")', source)
        self.assertIn('key.toString().equals("samplemod:silver_ingot")', source)
        self.assertIn('缺少注册项 samplemod:copper_ingot', source)

    def test_fabric_gametest_uses_yarn_registry_names(self):
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "Fabric", "1.20.1", "samplemod", "com.example", [feature])
        source = game_test_source(spec, feature)
        self.assertIn("Registries.ITEM", source)
        self.assertIn("net.minecraft.item.Item", source)
        self.assertNotIn("BuiltInRegistries", source)

    def test_fabric_gametest_uses_yarn_test_context(self):
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "Fabric", "1.20.1", "samplemod", "com.example", [feature])
        source = game_test_source(spec, feature)
        self.assertIn("net.minecraft.test.TestContext", source)
        self.assertIn("templateName = FabricGameTest.EMPTY_STRUCTURE", source)
        self.assertIn("helper.complete()", source)
        self.assertNotIn("GameTestHelper", source)

    def test_registry_ids_are_discovered_from_neoforge_registration(self):
        root = Path(tempfile.mkdtemp(prefix="dma-registry-id-discovery-"))
        source = root / "src/main/java/com/example/ModRegistry.java"
        source.parent.mkdir(parents=True)
        java = 'package com.example;\nclass ModRegistry {\n  ITEMS.register("copper_ingot", () -> new Item());\n  ITEMS.register("silver_ingot", () -> new Item());\n}\n'
        source.write_text(java, encoding="utf-8")
        self.assertEqual(_discover_registry_ids(root, "item"), ["copper_ingot", "silver_ingot"])

    def test_registry_ids_are_discovered_from_fabric_registration(self):
        root = Path(tempfile.mkdtemp(prefix="dma-fabric-registry-id-discovery-"))
        source = root / "src/main/java/com/example/ModRegistry.java"
        source.parent.mkdir(parents=True)
        java = 'package com.example;\nclass ModRegistry {\n  void register() { Registry.register(Registries.ITEM, new Identifier(MOD_ID, "star_ingot"), ITEM); }\n}\n'
        source.write_text(java, encoding="utf-8")
        self.assertEqual(_discover_registry_ids(root, "item"), ["star_ingot"])

    def test_testgen_preserves_existing_authored_game_test(self):
        root = Path(tempfile.mkdtemp(prefix="dma-testgen-preserve-"))
        target = root / "src/main/java/com/example/ItemGameTest.java"
        target.parent.mkdir(parents=True)
        target.write_text("// authored by developer\n", encoding="utf-8")
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        write_suite(root, spec)
        self.assertEqual(target.read_text(encoding="utf-8"), "// authored by developer\n")

    def test_quality_gate_requires_all_discovered_registry_ids_in_test(self):
        root = Path(tempfile.mkdtemp(prefix="dma-required-registry-ids-"))
        source = root / "src/main/java/com/example/ModRegistry.java"
        source.parent.mkdir(parents=True)
        source.write_text('class ModRegistry { ITEMS.register("sunstone", () -> new Item()); ITEMS.register("moonstone", () -> new Item()); }', encoding="utf-8")
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        write_suite(root, spec)
        target = root / "src/main/java/com/example/ItemGameTest.java"
        text = target.read_text(encoding="utf-8").replace('samplemod:moonstone', 'samplemod:missing')
        target.write_text(text, encoding="utf-8")
        quality = _gametest_quality(root)
        self.assertFalse(quality["ok"])
        self.assertIn("GAMETEST_EXPECTED_REGISTRY_ID_MISSING", [row["code"] for row in quality["issues"]])

    def test_testgen_writes_exact_registry_ids_into_game_test(self):
        root = Path(tempfile.mkdtemp(prefix="dma-testgen-exact-registry-"))
        source = root / "src/main/java/com/example/ModRegistry.java"
        source.parent.mkdir(parents=True)
        source.write_text('class ModRegistry { ITEMS.register("sunstone", () -> new Item()); }', encoding="utf-8")
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        write_suite(root, spec)
        test_source = (root / "src/main/java/com/example/ItemGameTest.java").read_text(encoding="utf-8")
        self.assertIn('key.toString().equals("samplemod:sunstone")', test_source)

    def test_testgen_manifest_accumulates_feature_specific_runs(self):
        root = Path(tempfile.mkdtemp(prefix="dma-testgen-manifest-"))
        features = [Feature("item", "物品", "注册物品"), Feature("block", "方块", "注册方块")]
        spec = ModSpec("完整 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", features)
        write_suite(root, spec, features=["item"])
        write_suite(root, spec, features=["block"])
        import json
        manifest = json.loads((root / ".mcmod/testgen-manifest.json").read_text(encoding="utf-8"))
        self.assertEqual({row["id"] for row in manifest["features"]}, {"item", "block"})

    def test_testgen_adds_junit_runtime_to_gradle_project(self):
        root = Path(tempfile.mkdtemp(prefix="dma-junit-gradle-"))
        (root / "build.gradle").write_text("plugins { id 'java' }\n", encoding="utf-8")
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        write_suite(root, spec)
        gradle = (root / "build.gradle").read_text(encoding="utf-8")
        self.assertIn("org.junit.jupiter:junit-jupiter:5.10.2", gradle)
        self.assertIn("useJUnitPlatform()", gradle)

    def test_fabric_testgen_registers_fabric_gametest_entrypoint(self):
        root = Path(tempfile.mkdtemp(prefix="dma-fabric-entrypoint-"))
        resources = root / "src/main/resources"
        resources.mkdir(parents=True)
        (resources / "fabric.mod.json").write_text('{"entrypoints":{"main":["com.example.Main"]}}', encoding="utf-8")
        (root / "build.gradle").write_text("plugins { id 'fabric-loom' }\n", encoding="utf-8")
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "Fabric", "1.20.1", "samplemod", "com.example", [feature])
        write_suite(root, spec)
        import json
        metadata = json.loads((resources / "fabric.mod.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["entrypoints"]["fabric-gametest"], ["com.example.ItemGameTest"])
        gradle = (root / "build.gradle").read_text(encoding="utf-8")
        self.assertIn("-Dfabric-api.gametest", gradle)
        self.assertIn("gametest {", gradle)

    def test_game_tests_are_written_into_compiled_main_source_set(self):
        root = Path(tempfile.mkdtemp(prefix="dma-testgen-source-set-"))
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        written = write_suite(root, spec)
        game_files = [path for path in written if path.name.endswith("GameTest.java")]
        self.assertEqual(len(game_files), 1)
        self.assertTrue(str(game_files[0]).replace("\\", "/").endswith("src/main/java/com/example/ItemGameTest.java"))
        self.assertTrue((root / ".mcmod" / "testgen-manifest.json").is_file())

    def test_todo_game_test_fails_quality_gate_before_launch(self):
        root = Path(tempfile.mkdtemp(prefix="dma-gametest-todo-"))
        feature = Feature("network", "网络", "同步数据包")
        spec = ModSpec("网络 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        write_suite(root, spec)
        quality = _gametest_quality(root)
        self.assertFalse(quality["ok"])
        self.assertIn("GAMETEST_TODO", [row["code"] for row in quality["issues"]])

    def test_missing_annotation_in_declared_feature_fails_quality_gate(self):
        root = Path(tempfile.mkdtemp(prefix="dma-gametest-no-annotation-"))
        feature = Feature("item", "物品", "注册自定义物品")
        spec = ModSpec("物品 Mod", "NeoForge", "1.21.1", "samplemod", "com.example", [feature])
        written = write_suite(root, spec)
        target = next(path for path in written if path.name.endswith("GameTest.java"))
        target.write_text("package com.example; class ItemGameTest {}\n", encoding="utf-8")
        quality = _gametest_quality(root)
        self.assertFalse(quality["ok"])
        self.assertIn("GAMETEST_ANNOTATION_MISSING", [row["code"] for row in quality["issues"]])

    def test_generated_unit_test_fails_until_real_assertions_are_written(self):
        feature = Feature("item", "物品", "特殊武器")
        spec = ModSpec("武器 Mod", "NeoForge", "1.21.1", "example", "com.example", [feature])
        source = unit_test_source(spec, feature)
        self.assertIn("fail(\"TODO:", source)
        self.assertNotIn("assertTrue(true", source)

    def test_invalid_custom_entity_id_is_rejected_before_game_commands(self):
        report = playtest(entity_id="minecraft:zombie;op @a")
        self.assertFalse(report["ok"])
        self.assertTrue(report["feature_specific"])
        self.assertIn("namespace:path", report["reason"])

    def test_missing_custom_entity_never_falls_back_to_vanilla_zombie(self):
        state = {"inWorld": True, "screen": "", "name": "Dev", "creative": True,
                 "gameMode": "creative", "x": 0.0, "y": 64.0, "z": 0.0,
                 "onGround": True, "nearby": []}
        fake_call = Mock(return_value={"ok": True, "data": {
            "looked": True, "yaw": 0.0, "used": False, "opened": True,
            "path": "screenshot.png"}})
        fake_command = Mock(return_value={"ok": True, "data": {}})
        with patch.object(gameplay, "_state", return_value=state), \
             patch.object(gameplay, "_call", side_effect=fake_call), \
             patch.object(gameplay, "_command_any", side_effect=fake_command), \
             patch.object(gameplay, "_block_at", return_value="minecraft:air"), \
             patch.object(gameplay.time, "sleep", return_value=None):
            report = gameplay.playtest(entity_id="samplemod:sky_wyrm")
        summon_commands = [call.args[0] for call in fake_command.call_args_list
                           if call.args and str(call.args[0]).startswith("summon ")]
        self.assertEqual(summon_commands, [
            "summon samplemod:sky_wyrm 2.50 64.00 2.50"
        ])
        self.assertFalse(report["ok"])
        self.assertTrue(report["feature_specific"])
        self.assertIn("mod_entity_spawn", [row["step"] for row in report["steps"]])

    def test_cli_verify_does_not_treat_skipped_gametest_as_pass(self):
        args = SimpleNamespace(mode="gametest", project=".", timeout=1, wait=1,
                               quick_play="", json=False, allow_unverified=False)
        with patch.object(cli, "_project", return_value=Path(".")), \
             patch.object(cli, "_profile_for", return_value=SimpleNamespace()), \
             patch.object(cli, "verify_gametest", return_value={
                 "ok": False, "skipped": True, "unverified": True,
                 "kind": "gametest", "reason": "missing tests"}):
            self.assertEqual(cli.cmd_verify(args), 1)

    def test_cli_requires_explicit_opt_in_for_unverified_gametest(self):
        args = SimpleNamespace(mode="gametest", project=".", timeout=1, wait=1,
                               quick_play="", json=False, allow_unverified=True)
        with patch.object(cli, "_project", return_value=Path(".")), \
             patch.object(cli, "_profile_for", return_value=SimpleNamespace()), \
             patch.object(cli, "verify_gametest", return_value={
                 "ok": False, "skipped": True, "unverified": True,
                 "kind": "gametest", "reason": "missing tests",
                 "diagnostics": [{"code": "GAMETEST_MISSING"}]}):
            self.assertEqual(cli.cmd_verify(args), 0)

    def test_fabric_verify_uses_loom_gametest_task(self):
        root = Path(tempfile.mkdtemp(prefix="dma-fabric-gametest-task-"))
        source = root / "src/main/java/com/example/Test.java"
        source.parent.mkdir(parents=True)
        source.write_text("import net.minecraft.test.TestContext; @GameTest class Test { void run(TestContext context) { context.assertTrue(context != null, \"context exists\"); context.complete(); } }", encoding="utf-8")
        profile = SimpleNamespace(loader="fabric")
        with patch("dma.studio_engine.verify._run_task_streaming", return_value={"marker_seen": True, "severe": [], "tail": "All required tests passed"}) as run_task:
            report = verify_gametest(root, profile, timeout=1)
        self.assertTrue(report["ok"])
        self.assertEqual(run_task.call_args.args[2], "runGametest")

    def test_constant_true_gametest_assertion_is_rejected(self):
        root = Path(tempfile.mkdtemp(prefix="dma-trivial-gametest-"))
        source = root / "src/main/java/com/example/Test.java"
        source.parent.mkdir(parents=True)
        source.write_text('import net.minecraft.gametest.framework.GameTestHelper; class Test { @GameTest void run(GameTestHelper helper) { helper.assertTrue(true, "always"); helper.succeed(); } }', encoding="utf-8")
        quality = _gametest_quality(root)
        self.assertFalse(quality["ok"])
        self.assertIn("GAMETEST_TRIVIAL_ASSERTION", [row["code"] for row in quality["issues"]])

    def test_expect_block_counts_as_a_real_gametest_assertion(self):
        root = Path(tempfile.mkdtemp(prefix="dma-expect-block-"))
        source = root / "src/main/java/com/example/Test.java"
        source.parent.mkdir(parents=True)
        source.write_text('import net.minecraft.test.TestContext; class Test { @GameTest void run(TestContext context) { context.expectBlock(Blocks.AIR, new BlockPos(0, 0, 0)); context.complete(); } }', encoding="utf-8")
        quality = _gametest_quality(root)
        self.assertTrue(quality["ok"])

    def test_constant_true_junit_assertion_is_rejected(self):
        root = Path(tempfile.mkdtemp(prefix="dma-trivial-junit-"))
        game = root / "src/main/java/com/example/Test.java"
        game.parent.mkdir(parents=True)
        game.write_text('import net.minecraft.gametest.framework.GameTestHelper; class Test { @GameTest void run(GameTestHelper helper) { helper.assertTrue(1 > 0, "registered"); helper.succeed(); } }', encoding="utf-8")
        unit = root / "src/test/java/com/example/TestTest.java"
        unit.parent.mkdir(parents=True)
        unit.write_text('import org.junit.jupiter.api.Test; class TestTest { @Test void fake() { assertTrue(true); } }', encoding="utf-8")
        quality = _gametest_quality(root)
        self.assertFalse(quality["ok"])
        self.assertIn("JUNIT_TRIVIAL_ASSERTION", [row["code"] for row in quality["issues"]])

    def test_allow_unverified_does_not_bypass_todo_game_tests(self):
        args = SimpleNamespace(mode="gametest", project=".", timeout=1, wait=1,
                               quick_play="", json=False, allow_unverified=True)
        with patch.object(cli, "_project", return_value=Path(".")), \
             patch.object(cli, "_profile_for", return_value=SimpleNamespace()), \
             patch.object(cli, "verify_gametest", return_value={
                 "ok": False, "skipped": True, "unverified": True,
                 "kind": "gametest", "reason": "TODO tests",
                 "diagnostics": [{"code": "GAMETEST_TODO"}]}):
            self.assertEqual(cli.cmd_verify(args), 1)

    def test_package_blocks_unverified_release_by_default(self):
        args = SimpleNamespace(project=".", json=False, verify_timeout=1, allow_unverified=False)
        with patch.object(cli, "_project", return_value=Path(".")), \
             patch.object(cli, "_profile_for", return_value=SimpleNamespace()), \
             patch.object(cli, "_spec_for", return_value={}), \
             patch.object(cli, "verify_gametest", return_value={
                 "ok": False, "skipped": True, "unverified": True, "kind": "gametest",
                 "diagnostics": [{"code": "GAMETEST_MISSING"}]}), \
             patch.object(cli, "package_project") as package:
            self.assertEqual(cli.cmd_package(args), 1)
            package.assert_not_called()

    def test_runtime_diagnostics_are_actionable(self):
        rows = _diagnostics({"ok": False, "severe": ["Mixin apply failed: target method not found"]})
        self.assertEqual(rows[0]["code"], "MIXIN_FAILURE")
        self.assertIn("Mixin", rows[0]["action"])


if __name__ == "__main__":
    unittest.main()
