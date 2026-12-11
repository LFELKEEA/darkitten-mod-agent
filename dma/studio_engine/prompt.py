"""Stage prompt packs for the Skill.

The CLI provides deterministic context; the model provides creativity and
semantic fixes. Keeping the two separate stops the model from inventing APIs or
silently changing scope.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .util import read_json

BASE_RULES = """你是 Minecraft 模组设计师与工程师。交付质量同时包含玩法、表现和工程可靠性：
1. 版本已锁定；禁止使用未在 API 卡中出现的类/方法。写代码前先查 .mcmod/api-card/api-card.md。
2. 编译与运行证据只能证明工程可用，不能证明玩法有趣；不得把构建成功描述成设计质量通过。
3. 内容必须服务于一个清楚的玩家幻想和核心循环。不要为凑数量加入无关主题、重复材料或没有玩法作用的节点。
4. 每个新增物品/方块必须说明玩家为何会想要它、如何获得、如何使用、它如何改变决策；纯装饰例外，但须有明确美术/建造用途。
5. 注册内容要有合适的资源和获取方式；不是每类内容都需要配方（生物、结构、进度等须用适当的生成/解锁方式）。
6. 公共代码禁止 import net.minecraft.client.*；客户端逻辑放 client 包或用加载器提供的 Dist 隔离。
7. 不凭记忆写映射名、事件名、注册器；不确定就运行 mcmod recon / mcmod api-search。
8. 只做当前切片；若规格与玩家幻想冲突，先提出最小修正并说明影响，不要机械照做。
9. 失败两次后停止盲试，输出结构化诊断与下一步。
"""


def _load(project: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    spec = read_json(project / "mod-spec.json", {}) or {}
    state = read_json(project / ".mcmod" / "state.json", {}) or {}
    return spec, state


def _card_excerpt(project: Path, limit: int = 6000) -> str:
    path = project / ".mcmod" / "api-card" / "api-card.md"
    if not path.exists():
        return "（尚无 API 卡；先运行 mcmod recon。）"
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[:limit]


def _report_excerpt(project: Path, name: str, limit: int = 4000) -> str:
    data = read_json(project / ".mcmod" / name)
    if not data:
        return ""
    return json.dumps(data, ensure_ascii=False, indent=2)[:limit]


def stage_prompt(project: Path, stage: str) -> str:
    spec, state = _load(project)
    if not spec:
        return "缺少 mod-spec.json。先运行 `mcmod plan`。"
    ident = spec["identity"]
    profile = state.get("profile", {})
    header = f"""# 任务：{stage}

## 项目
- 名称：{ident['name_zh']} / {ident['name_en']}
- Mod ID：`{ident['modid']}`
- 包名：`{ident['package']}`
- 目标：{profile.get('loader')} {profile.get('mc')}，loader `{profile.get('loader_version')}`，Java `{profile.get('java_major')}`
- 规模：{spec.get('scope')}，内容节点 {len(spec.get('content', []))}
- 目录：{project}

{BASE_RULES}
"""
    if stage == "design":
        return header + f"""
## 设计任务
把下面的自动生成规格当作草案，而不是不可更改的清单。保持 modid、包名、加载器和版本不变；
允许删除重复/跑题节点、合并同义内容、调整阶段与依赖，并只补充真正需要的玩法节点。设计应体现：
- **独特承诺**：用一句话说清玩家在这个模组里会做什么、感受什么；至少一个机制不能被换个主题名后原样套用。
- **可玩循环**：从玩家触发、短期行动、选择/风险、可见反馈到长期解锁，写出一条可以实际游玩的循环；避免“收集→制作→更强装备”的空泛链。
- **内容必要性**：每个节点服务于循环、探索引导、表达主题或建造表达；删除纯凑数内容。写清获得方式、使用场景、成本/权衡和反馈；配方不能自循环。
- **节奏与平衡**：阶段有明确入口/出口，关键奖励改变玩法而非只加数值；目标游玩时长要有依据，避免所有模组共用同一套虚构数值。
- **美术一致性**：主题色、形状语言、材质/音效/VFX 应能区分各内容家族；名称和资源提示要描述具体轮廓、材质与识别点。
- **可交付切片**：优先完成一个从获取→使用→反馈→验收的完整核心切片，再扩展内容量；超出当前加载器能力的内容明确标为设计项。
输出可合并回 `mod-spec.json` 的 JSON，明确列出删改节点及理由、设计支柱、核心循环、阶段目标、3 个最大风险与验证办法。检查现有规格与玩家幻想冲突时，优先保持概念一致，而不是保留每个自动填充节点。

当前规格：
```json
{json.dumps(spec, ensure_ascii=False, indent=2)[:24000]}
```
"""
    if stage == "code":
        return header + f"""
## 编码任务
只实现 `IMPLEMENTATION_TODO.md` 中未完成的节点，按垂直切片推进：
1. 先读 API 卡，列出本次要用的真实签名。
2. 修改/新增源文件；注册项由 `ModRegistry.java` 生成，不手改。
3. 运行 `mcmod audit .`，修到 0 error。
4. 运行 `mcmod build . --fix`；若失败，读 `.mcmod/build-report.json`，
   只修报告中的具体错误，最多 3 轮。
5. 输出：改动的文件、每轮构建结果、仍未解决的问题。

API 卡摘要：
```markdown
{_card_excerpt(project)}
```

当前审计：
```json
{_report_excerpt(project, 'audit-report.json')}
```

当前构建：
```json
{_report_excerpt(project, 'build-report.json')}
```
"""
    if stage == "asset":
        return header + f"""
## 素材任务
按 `spec.asset_prompts` 生成贴图。要求：
- 尺寸按 target 决定：方块/物品 16x16，实体 64x64，Boss 128x128。
- 严格使用调色板：{' '.join(spec.get('palette', []))}
- 1px 深色描边、无抗锯齿、无渐变、透明背景。
- 生成后检查尺寸与文件名必须与 target 完全一致。
- 方块贴图必须能无缝平铺；物品轮廓在 16x16 内可辨认。
- 不确定的贴图先保留程序生成的占位图，不要留空。

素材提示词：
```json
{json.dumps(spec.get('asset_prompts', [])[:60], ensure_ascii=False, indent=2)}
```
"""
    if stage == "qa":
        return header + f"""
## 验收任务
先把“工程正确”和“模组值得玩”分开验收，按顺序执行并如实汇报：
1. `mcmod audit .` → 0 error；报告中无资源、注册、语言或引用缺口。
2. `mcmod build . --fix` → exit 0。
3. `mcmod verify gametest .` → 有针对核心机制的行为断言；检查没有 TODO、恒真断言或只检查对象存在的空洞测试。没有可执行断言时标记“玩法未验证”。
4. `mcmod verify server .` → 日志出现 Done 且无严重错误。
5. `mcmod verify client .` → 截图成功、无缺失贴图；检查主题视觉一致、重要物品轮廓可辨、模型与 UI 无错位。
6. 对照设计支柱与核心循环，逐条写出工程中对应的机制、玩家触发方式、可观察反馈和证据。若只能找到注册/贴图而找不到真实行为，判为功能缺失。
7. `mcmod package .` → jar 元数据与资源完整。

输出表格：门禁 / 结果 / 证据（日志、截图、测试断言或错误摘要）。分别给出“工程验收”和“玩法/表现验收”结论。未运行的门禁标记“未验证”；任何阻断门失败不得说“基本完成”。
"""
    return header + "\n未知阶段。可用阶段：design / code / asset / qa。\n"
