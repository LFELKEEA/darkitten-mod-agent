# Runtime Acceptance & Gameplay Test Hardening

This patch focuses on preventing false-positive Minecraft Mod verification.

## Changes

- A project without executable GameTests is now reported as `ok=false`, `skipped=true`, `unverified=true` with `GAMETEST_MISSING`; it is not a passing test result.
- The CLI `verify` command and end-to-end `run` pipeline fail closed when GameTests are absent. `--allow-unverified` is an explicit opt-in for projects where the user accepts that gap; the report remains marked unverified.
- `studio_verify` now runs both the server smoke test and GameTest suite, returns a combined acceptance report, and writes `.mcmod/verify-acceptance.json`.
- GameTest discovery ignores Java comments so documentation snippets cannot masquerade as executable tests.
- Generated JUnit scaffolds and GameTests for feature types whose behavior cannot be inferred safely remain explicitly failing TODOs until real assertions are implemented. Item/block/entity GameTests instead assert registered mod content (and exact literal IDs when discoverable); these are registration checks, not full gameplay proofs.
- Runtime reports include structured diagnostic codes, actionable repair hints, and the relevant log tail. The agent prompt requires rebuild + re-verification after runtime fixes.
- The generic gameplay smoke test is explicitly separated from Mod-specific entity verification. Passing `entity_id` triggers an exact spawn/attack check; a missing Mod entity never falls back to a vanilla zombie. Resource IDs are validated before issuing game commands.

## Validation

- `python -m compileall -q dma tests`: passed.
- `python -m unittest tests.test_runtime_acceptance_hardening`: 10 passed.
- `python -m unittest tests.test_mcdev.GameplayTests tests.test_workflow_tools tests.test_runtime_acceptance_hardening`: 20 passed.
- Full Minecraft/Gradle runtime execution was not performed in this environment. It requires a supported local JDK, Gradle dependencies, Minecraft loader runtime, and a project containing real GameTests.
- Some unrelated existing test modules cannot run here because PySide6 is absent; a broader mcdev test batch also exposed environment-specific mocked-process failures outside this patch.


## Follow-up: executable test wiring (2026-12-10)

- GameTest source is now emitted into `src/main/java`, which is part of the shipped loader templates' compiled source set. The former detached `src/gametest/java` path could silently leave tests uncompiled.
- Fabric tests use Yarn-mapped `GameTest` / `TestContext`, `FabricGameTest.EMPTY_STRUCTURE`, `TestContext.complete()`, the `fabric-gametest` metadata entrypoint, and a Loom `gametest` run configuration. The verifier invokes `runGametest` for Fabric and `runGameTestServer` for Forge/NeoForge.
- Forge/NeoForge test classes register through the loader's mod event bus subscriber and `RegisterGameTestsEvent`.
- For `item`, `block`, and `entity`, testgen scans literal registration calls and asserts the exact IDs when available; otherwise it performs an explicitly weaker namespace-presence assertion. These checks prove registration, not full gameplay behavior.
- JUnit 5 dependency and `useJUnitPlatform()` are added when generating JUnit tests. Existing test files are preserved rather than overwritten by later testgen calls; the manifest accumulates feature entries across calls.
- The GameTest quality gate validates every feature declared in `.mcmod/testgen-manifest.json`, rejects missing test files, missing annotations, TODO placeholders, and assertion-free tests before launching a game process.
- The end-to-end CLI and `studio_verify` run the cheap GameTest quality gate before the slower dedicated-server smoke test.

## Follow-up validation

- `python -m unittest tests.test_runtime_acceptance_hardening`: 31 passed.
- `python -m unittest tests.test_runtime_acceptance_hardening tests.test_workflow_tools tests.test_mcdev.GameplayTests`: 42 passed.
- `python -m compileall -q dma tests`: passed.
- `python tests/studio_bridge_smoke.py`: passed; generated a Forge 1.20.1 project and resource audit scored 100/100.
- No local Gradle executable/wrapper cache was available in this environment, so Java/Gradle compilation and actual Minecraft GameTest execution remain unverified here.
- The quality gate also rejects constant-true/self-referential GameTest and JUnit assertions, and recognizes both assertion-style methods (`assert*`) and world expectation methods (`expect*`).

- Release packaging now has its own GameTest gate in the CLI and Studio bridge. `--allow-unverified` can only waive a genuinely missing GameTest suite; it cannot waive TODO tests, assertion-free tests, or constant-true assertions.

## Applied in 3.9.2

- Merged into the local 3.9.1 tree; the 3.9.1 reliability patch remains in place.
- `python -m compileall -q dma tests`: passed.
- `python -m unittest tests.test_runtime_acceptance_hardening`: 31 passed.
- Runtime acceptance + workflow + kernel + gameplay targeted tests: 106 passed.
- Full suite with real PySide6 6.12 (offscreen): 694 tests passed in 159s.
- Still not validated locally: launching Minecraft and executing real GameTests on a live client/server; actual in-game behavior of generated tests beyond the static quality gate.
