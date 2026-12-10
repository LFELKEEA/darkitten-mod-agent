# Darkitten Mod Agent — Reliability Patch Notes

This patch applies the first reliability fixes against the uploaded source snapshot.

## Changes

1. **Source-edit invalidation** (`dma/kernel_bridge.py`, `dma/kernel/workflow.py`)
   - Any tracked source/resource/build edit clears cached build, unit-test, runtime and lint results.
   - The affected feature task is reopened and marked running.
   - All downstream tasks, including lint, build, runtime verification, acceptance and packaging, are reset to pending and their prior evidence is removed.
   - Unmapped edits under `src/` and Gradle configuration invalidate the shared quality pipeline.

2. **Strict task graph validation** (`dma/kernel/workflow.py`)
   - Duplicate/empty task IDs, self-dependencies and missing dependency references now raise `WorkflowDependencyError`.
   - Invalid task graphs cannot produce ready tasks.

3. **Runtime verification is a required gate** (`dma/kernel/gate.py`, `dma/kernel/spec.py`)
   - Runtime checks for applicable features and the system verification task are blocking.
   - A missing runtime result is not represented as a successful delivery.

4. **Agent cannot impersonate user confirmation** (`dma/kernel_bridge.py`)
   - Agent-provided `manual_ok=True` or `force=True` is rejected unless an internal caller explicitly supplies `user_confirmed=True`.
   - The agent tool route does not expose this confirmation capability. A dedicated UI confirmation action is still future work.

5. **Regression coverage**
   - Tests cover edit invalidation, missing/self/duplicate dependency rejection, runtime gate behavior and rejection of agent self-confirmation.

## Validation performed

- `python -m compileall -q dma tests`: passed.
- Targeted tests `tests/test_kernel_2_0.py` and `tests/test_workflow_tools.py`: 71 passed using a minimal QtCore test shim because PySide6 is not installed in this execution environment.
- Direct bridge reproduction confirmed that editing an item resets `F-item` to running, clears cached evidence, and resets downstream lint/build/runtime/acceptance/package tasks.
- Direct gate reproduction confirmed runtime failure blocks the gate and runtime success passes it.

## Applied in 3.9.1

- `python -m compileall -q dma tests`: passed.
- Full suite with real PySide6 6.12 (offscreen): 663 tests passed.
- Not validated yet: launching Minecraft and loading generated JARs, actual GameTest/Forge/Fabric/NeoForge behavior coverage, and a dedicated UI confirmation dialog for manual acceptance.
