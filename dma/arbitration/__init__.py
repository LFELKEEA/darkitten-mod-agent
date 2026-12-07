"""分片仲裁引擎（移植自 minecraft-dev 0.15.1，Apache-2.0）。

一个工程在 ``.mcdev/`` 下维护冻结契约、shard 任务书、注册清单、审计发现和
编译路由；``mc_arbitrate`` 的七个动作把这套流程暴露给主 agent。
"""

from .engine import ACTIONS, NEEDS_CONTRACT, arbitrate, render_result

__all__ = ["ACTIONS", "NEEDS_CONTRACT", "arbitrate", "render_result"]
