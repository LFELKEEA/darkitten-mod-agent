"""Test generation: JUnit, GameTest and scenario cards (P1-01 / P1-02 / P1-05)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from ..spec import Feature, ModSpec


@dataclass
class Suite:
    feature_id: str
    title: str
    tests: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"feature": self.feature_id, "title": self.title, "tests": list(self.tests)}


def plan(spec: ModSpec, *, features: Iterable[str] | None = None) -> list[Suite]:
    wanted = set(features or [])
    rows: list[Suite] = []
    for feature in spec.features:
        if wanted and feature.id not in wanted:
            continue
        if feature.id in {"acceptance"}:
            continue
        tests = _tests_for(feature)
        rows.append(Suite(feature.id, feature.title, tests))
    return rows


def unit_test_source(spec: ModSpec, feature: Feature, *, package: str | None = None) -> str:
    package = package or spec.package
    class_name = _class_name(feature.id)
    lines = [
        f"package {package};",
        "",
        "import static org.junit.jupiter.api.Assertions.fail;",
        "",
        "import org.junit.jupiter.api.Test;",
        "",
        f"class {class_name}Test {{",
        "",
        "    @Test",
        "    void featureIsWired() {",
        f"        // {feature.title}: {feature.description[:80]}",
        "        fail(\"TODO: replace scaffold with an assertion against the real feature behavior\");",
        "    }",
    ]
    for index, test in enumerate(_tests_for(feature)[:6], 1):
        lines.extend([
            "",
            "    @Test",
            f"    void case{index:02d}_{_method_name(test)}() throws Exception {{",
            "        fail(\"TODO: implement this behavior assertion before treating the test as evidence\");",
            "    }",
        ])
    lines.append("}")
    return "\n".join(lines) + "\n"


def _game_test_loader(spec: ModSpec) -> str:
    lowered = (spec.loader or "").strip().lower().replace("neo forge", "neoforge")
    if "fabric" in lowered:
        return "fabric"
    if "neoforge" in lowered:
        return "neoforge"
    if "forge" in lowered:
        return "forge"
    return "neoforge"


def _game_test_imports(loader: str) -> list[str]:
    if loader == "fabric":
        return ["import net.fabricmc.fabric.api.gametest.v1.FabricGameTest;"]
    if loader == "forge":
        return [
            "import net.minecraftforge.event.RegisterGameTestsEvent;",
            "import net.minecraftforge.eventbus.api.SubscribeEvent;",
        ]
    return [
        "import net.neoforged.neoforge.event.RegisterGameTestsEvent;",
        "import net.neoforged.bus.api.SubscribeEvent;",
    ]


def _registry_probe(feature_id: str, modid: str, loader: str,
                    expected_ids: Iterable[str] = ()) -> list[str] | None:
    """Build executable registry assertions; exact IDs are preferred to namespace smoke checks."""
    category = (feature_id or "").strip().lower()
    probes = {
        "item": ("Item", "ITEM", "物品"),
        "block": ("Block", "BLOCK", "方块"),
        "entity": ("EntityType<?> ", "ENTITY_TYPE", "实体"),
    }
    probe = probes.get(category)
    if not probe:
        return None
    value_type, registry, label = probe
    ids = list(dict.fromkeys(str(value) for value in expected_ids if value))
    rows = ["        int registered = 0;"]
    if loader == "fabric":
        rows += [
            f"        for ({value_type} value : Registries.{registry}) {{",
            f"            var key = Registries.{registry}.getId(value);",
            "            if (key != null && MOD_ID.equals(key.getNamespace())) registered++;",
            "        }",
        ]
    else:
        rows += [
            f"        for ({value_type} value : BuiltInRegistries.{registry}) {{",
            f"            var key = BuiltInRegistries.{registry}.getKey(value);",
            "            if (key != null && MOD_ID.equals(key.getNamespace())) registered++;",
            "        }",
        ]
    if ids:
        for index, resource_id in enumerate(ids, 1):
            rows += [
                f"        boolean expected{index} = false;",
                f"        for ({value_type} value : " + (f"Registries.{registry}" if loader == "fabric" else f"BuiltInRegistries.{registry}") + ") {",
                f"            var key = " + (f"Registries.{registry}.getId(value);" if loader == "fabric" else f"BuiltInRegistries.{registry}.getKey(value);") ,
                f'            if (key != null && key.toString().equals("{modid}:{resource_id}")) expected{index} = true;',
                "        }",
                f'        helper.assertTrue(expected{index}, "缺少注册项 {modid}:{resource_id}");',
            ]
        rows.append("        helper.succeed();" if loader != "fabric" else "        helper.complete();")
    else:
        rows += [
            f'        helper.assertTrue(registered > 0, "{label}注册表中没有 {modid} 的条目");',
            "        helper.succeed();" if loader != "fabric" else "        helper.complete();",
        ]
    return rows


def _discover_registry_ids(root: Path, feature_id: str) -> list[str]:
    """Extract literal registry IDs from generated Java registration code."""
    category = (feature_id or "").strip().lower()
    if category not in {"item", "block", "entity"}:
        return []
    root = Path(root)
    src = root / "src" / "main" / "java"
    if not src.exists():
        return []
    field = {"item": "ITEMS", "block": "BLOCKS", "entity": "ENTITIES"}[category]
    found: list[str] = []
    for path in src.rglob("*.java"):
        try:
            source = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        source = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.S)
        found.extend(re.findall(rf"\b{field}\.register\s*\(\s*\"([a-z0-9_.-]+)\"", source))
        # Fabric's direct Registry.register(Registries.X, new Identifier(..., "path"), ...).
        registry = {"item": "ITEM", "block": "BLOCK", "entity": "ENTITY_TYPE"}[category]
        pattern = rf"Registry\.register\s*\(\s*Registries\.{registry}\s*,[\s\S]{{0,320}}?(?:new Identifier|Identifier\.of)\s*\([^,]+,\s*\"([a-z0-9_.-]+)\""
        found.extend(re.findall(pattern, source))
    return list(dict.fromkeys(found))


def _register_fabric_gametest_entrypoints(root: Path, package: str, feature_ids: Iterable[str]) -> Path | None:
    """Register generated Fabric GameTest classes in fabric.mod.json."""
    metadata = Path(root) / "src" / "main" / "resources" / "fabric.mod.json"
    if not metadata.is_file():
        return None
    data = json.loads(metadata.read_text(encoding="utf-8"))
    entrypoints = data.setdefault("entrypoints", {})
    tests = entrypoints.setdefault("fabric-gametest", [])
    if not isinstance(tests, list):
        raise ValueError("fabric.mod.json entrypoints.fabric-gametest must be an array")
    for feature_id in feature_ids:
        class_name = f"{package}.{_class_name(feature_id)}GameTest"
        if class_name not in tests:
            tests.append(class_name)
    metadata.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return metadata


def _ensure_fabric_gametest_run(root: Path) -> Path | None:
    """Configure the Fabric Loom gametest server run so `runGametest` exists and is enabled."""
    gradle = Path(root) / "build.gradle"
    if not gradle.is_file():
        return None
    source = gradle.read_text(encoding="utf-8", errors="replace")
    if re.search(r"\bgametest\s*\{", source) and "fabric-api.gametest" in source:
        return gradle
    addition = "\n\nloom {\n    runs {\n        gametest {\n            server()\n            name \"Game Test\"\n            vmArg \"-Dfabric-api.gametest\"\n            runDir \"build/gametest\"\n        }\n    }\n}\n"
    gradle.write_text(source.rstrip() + addition, encoding="utf-8")
    return gradle


def _ensure_junit(root: Path) -> Path | None:
    """Make generated JUnit 5 tests compile under the shipped Gradle templates."""
    root = Path(root)
    groovy = root / "build.gradle"
    kotlin = root / "build.gradle.kts"
    target = groovy if groovy.is_file() else kotlin if kotlin.is_file() else None
    if target is None:
        return None
    source = target.read_text(encoding="utf-8", errors="replace")
    additions: list[str] = []
    if "org.junit.jupiter" not in source:
        if target.suffix == ".kts":
            additions.append('dependencies { testImplementation("org.junit.jupiter:junit-jupiter:5.10.2") }')
        else:
            additions.append("dependencies { testImplementation 'org.junit.jupiter:junit-jupiter:5.10.2' }")
    if "useJUnitPlatform()" not in source:
        if target.suffix == ".kts":
            additions.append("tasks.withType<Test>().configureEach { useJUnitPlatform() }")
        else:
            additions.append("tasks.withType(Test).configureEach { useJUnitPlatform() }")
    if additions:
        target.write_text(source.rstrip() + "\n\n" + "\n\n".join(additions) + "\n", encoding="utf-8")
    return target


def game_test_source(spec: ModSpec, feature: Feature, *, package: str | None = None,
                    registry_ids: Iterable[str] = ()) -> str:
    package = package or spec.package
    class_name = _class_name(feature.id)
    loader = _game_test_loader(spec)
    modid = re.sub(r"[^a-z0-9_.-]", "", str(spec.modid or "darkitten_mod").lower()) or "darkitten_mod"
    if loader == "fabric":
        imports = [
            "import net.minecraft.test.GameTest;",
            "import net.minecraft.test.TestContext;",
            "import net.fabricmc.fabric.api.gametest.v1.FabricGameTest;",
        ]
    else:
        imports = [
            "import net.minecraft.gametest.framework.GameTest;",
            "import net.minecraft.gametest.framework.GameTestHelper;",
        ]
    probe = _registry_probe(feature.id, modid, loader, registry_ids)
    if probe:
        if loader == "fabric":
            imports += [
                "import net.minecraft.registry.Registries;",
                "import net.minecraft.item.Item;" if feature.id == "item" else
                "import net.minecraft.block.Block;" if feature.id == "block" else
                "import net.minecraft.entity.EntityType;",
            ]
        else:
            imports += [
                "import net.minecraft.core.registries.BuiltInRegistries;",
                "import net.minecraft.world.item.Item;" if feature.id == "item" else
                "import net.minecraft.world.level.block.Block;" if feature.id == "block" else
                "import net.minecraft.world.entity.EntityType;",
            ]
    if loader != "fabric":
        imports += _game_test_imports(loader)
    helper_type = "TestContext" if loader == "fabric" else "GameTestHelper"
    annotation = '@GameTest(templateName = FabricGameTest.EMPTY_STRUCTURE)' if loader == "fabric" else '@GameTest(template = "minecraft:empty")'
    lines = [f"package {package};", "", *imports, "",
             f"public class {class_name}GameTest" + (" implements FabricGameTest" if loader == "fabric" else "") + " {",
             f'    private static final String MOD_ID = "{modid}";', "",
             f"    {annotation}",
             f"    public void scenario({helper_type} helper) {{"]
    if probe:
        lines += [f"        // {feature.title}: verify that the feature registers real content.", *probe]
    else:
        lines += [
            f"        // {feature.title}: this category needs a behavior-specific assertion.",
            "        // Do not replace this with helper.succeed(); inspect the implementation",
            "        // and assert its observable in-world behavior before release.",
            f'        helper.fail("TODO: add behavior-specific GameTest for feature {feature.id}");',
        ]
    lines.append("    }")
    if loader != "fabric":
        if loader == "forge":
            annotation = f'@net.minecraftforge.fml.common.Mod.EventBusSubscriber(modid = "{modid}", bus = net.minecraftforge.fml.common.Mod.EventBusSubscriber.Bus.MOD)'
        else:
            annotation = f'@net.neoforged.fml.common.EventBusSubscriber(modid = "{modid}", bus = net.neoforged.fml.common.EventBusSubscriber.Bus.MOD)'
        class_index = next(i for i, line in enumerate(lines) if line.startswith("public class "))
        lines.insert(class_index, annotation)
        lines += [
            "",
            "    @SubscribeEvent",
            "    public static void register(RegisterGameTestsEvent event) {",
            f"        event.register({class_name}GameTest.class);",
            "    }",
        ]
    lines.append("}")
    return "\n".join(lines) + "\n"


def scenario_card(spec: ModSpec, feature: Feature) -> str:
    lines = [
        f"# 场景卡：{feature.title}",
        "",
        f"- 功能 ID：`{feature.id}`",
        f"- 目标平台：{spec.loader} {spec.mc}",
        f"- 描述：{feature.description}",
        "",
        "## 前置条件",
        "",
        "- 新建超平坦世界，关闭天气与随机 tick",
        "- 清理同名方块/实体/掉落物",
        "",
        "## 步骤",
        "",
    ]
    for index, test in enumerate(_tests_for(feature), 1):
        lines.append(f"{index}. {test}")
    lines.extend([
        "",
        "## 通过标准",
        "",
        "- 没有崩溃/异常日志",
        "- 服务端权威：客户端不能伪造结果",
        "- 存档退出再进入，状态保持一致",
        "",
        "## 证据",
        "",
        "- GameTest 输出片段",
        "- 截图（打开 GUI / 放置方块 / 实体行为）",
        "- 最新日志中无 ERROR",
    ])
    return "\n".join(lines) + "\n"


def write_suite(
    root: Path,
    spec: ModSpec,
    *,
    package: str | None = None,
    features: Iterable[str] | None = None,
    game_test: bool = True,
) -> list[Path]:
    root = Path(root)
    package = package or spec.package
    features = list(features) if features is not None else None
    folder = Path(*package.split("."))
    written: list[Path] = []
    for suite in plan(spec, features=features):
        feature = next((item for item in spec.features if item.id == suite.feature_id), None)
        if feature is None:
            continue
        unit_path = root / "src/test/java" / folder / f"{_class_name(feature.id)}Test.java"
        unit_path.parent.mkdir(parents=True, exist_ok=True)
        if not unit_path.exists():
            unit_path.write_text(unit_test_source(spec, feature, package=package), encoding="utf-8")
            written.append(unit_path)
        if game_test:
            # GameTests must live in the loader's main source set. A detached
            # src/gametest/java tree is not compiled by the shipped templates.
            game_path = root / "src/main/java" / folder / f"{_class_name(feature.id)}GameTest.java"
            game_path.parent.mkdir(parents=True, exist_ok=True)
            registry_ids = _discover_registry_ids(root, feature.id)
            if not game_path.exists():
                game_path.write_text(game_test_source(spec, feature, package=package,
                                                      registry_ids=registry_ids), encoding="utf-8")
                written.append(game_path)
        scenario_path = root / "scenarios" / f"{feature.id}.md"
        scenario_path.parent.mkdir(parents=True, exist_ok=True)
        scenario_path.write_text(scenario_card(spec, feature), encoding="utf-8")
        written.append(scenario_path)
    selected_features = [suite.feature_id for suite in plan(spec, features=features)]
    if _game_test_loader(spec) == "fabric" and game_test and selected_features:
        metadata = _register_fabric_gametest_entrypoints(root, package, selected_features)
        if metadata is not None:
            written.append(metadata)
        fabric_gradle = _ensure_fabric_gametest_run(root)
        if fabric_gradle is not None:
            written.append(fabric_gradle)
    junit_build = _ensure_junit(root)
    if junit_build is not None:
        written.append(junit_build)
    manifest_path = root / ".mcmod" / "testgen-manifest.json"
    try:
        previous = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    except (OSError, ValueError):
        previous = {}
    manifest_features = {
        str(row.get("id")): row
        for row in previous.get("features", [])
        if isinstance(row, dict) and row.get("id")
    }
    for suite in plan(spec, features=features):
        manifest_features[suite.feature_id] = {
            "id": suite.feature_id,
            "title": suite.title,
            "game_test": bool(game_test),
            "coverage": ("exact_registry_ids" if _discover_registry_ids(root, suite.feature_id) else "registry_namespace_presence") if suite.feature_id in {"item", "block", "entity"} else "behavior_assertion_required",
            "expected_registry_ids": _discover_registry_ids(root, suite.feature_id),
            "release_ready": bool(game_test and suite.feature_id in {"item", "block", "entity"}),
            "test_file": f"src/main/java/{folder.as_posix()}/{_class_name(suite.feature_id)}GameTest.java" if game_test else None,
        }
    manifest = {
        "schema": "dma-testgen/1",
        "modid": spec.modid,
        "loader": spec.loader,
        "mc": spec.mc,
        "features": list(manifest_features.values()),
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    written.append(manifest_path)
    return written


def matrix(spec: ModSpec) -> dict:
    return {
        "features": [suite.to_dict() for suite in plan(spec)],
        "versions": [spec.mc, *[item for item in (spec.constraints or []) if "target=" in item]],
    }


# ----------------------------------------------------------------------
def _tests_for(feature: Feature) -> list[str]:
    base = [f"{feature.title}：正常路径"]
    category = feature.id
    extras = {
        "item": ["堆叠/容器边界", "服务端拒绝非法使用"],
        "block": ["破坏掉落与正确工具", "方块状态组合"],
        "entity": ["生成/卸载/死亡数据", "AI 目标优先级"],
        "network": ["非法包被拒绝", "断线/切维度清理"],
        "gui": ["Shift 转移与关闭清理", "高 DPI/超长提示"],
        "data": ["标签 merge/replace", "配方/战利品 schema"],
        "assets": ["模型/贴图缺失降级", "动画名称一致"],
        "dimension": ["传送与重生点", "高度边界/虚空"],
        "command": ["权限与参数解析", "执行源区分"],
        "config": ["类型/范围/默认值", "旧配置迁移"],
    }
    return base + extras.get(category, ["边界输入", "失败路径与日志"])


def _class_name(feature_id: str) -> str:
    parts = re.split(r"[^A-Za-z0-9]+", feature_id)
    result = "".join(part[:1].upper() + part[1:] for part in parts if part) or "Feature"
    return "Feature" + result if result[0].isdigit() else result


def _method_name(text: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", text)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        return "case"
    if re.match(r"^\d", cleaned):
        cleaned = "case_" + cleaned
    return cleaned[:48]


def write_matrix(root: Path, spec: ModSpec) -> Path:
    target = Path(root) / "scenarios" / "matrix.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(matrix(spec), ensure_ascii=False, indent=2), encoding="utf-8")
    return target
