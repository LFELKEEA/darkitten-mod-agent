"""Automated runtime verification.

Three levels:
- server: headless dedicated server smoke test, scans the real log.
- gametest: loader GameTest server task.
- client: launches the real client, waits for the window, captures a screenshot,
  scans the log, then closes it. The screenshot is handed to a vision model by
  the Skill, which is how we catch missing/magenta textures and broken GUI.
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from ..gradle import windows_command
from .build import _java_env, ensure_gradle, forge_flags, gradle_command, local_maven_args
from .util import McmodError, read_json, run, write_json, write_text
from .versions import VersionProfile

SEVERE = [
    "failed to load", "could not load", "exception in thread",
    "missing texture", "unable to load", "unknown recipe", "failed to create",
    "crash report", "mixin apply failed", "no such method",
    "classnotfoundexception", "noclassdeffounderror", "failed to start",
    "unable to launch", "duplicate registration", "already registered",
]
IGNORE = [
    "advancement", "experimental", "deprecated", "unsupported", "legacy",
    "can't keep up", "server tick", "preparing spawn area",
    # Debug lines are diagnostic, not failures. Forge logs benign messages
    # such as "Failed to load resource META-INF/jarjar/metadata.json".
    "[debug]", "does not contain dependency information", "jarjar",
]


def _gradle_prefix(project: Path, profile: VersionProfile) -> list[str]:
    return gradle_command(project) or ensure_gradle(profile)


def _run_task_streaming(
    project: Path,
    profile: VersionProfile,
    task: str,
    *,
    timeout: int,
    stop_marker: str = "Done (",
    stop_command: str = "stop\n",
    extra_args: list[str] | None = None,
) -> dict[str, Any]:
    cmd = [*_gradle_prefix(project, profile), task, *local_maven_args(),
           *forge_flags(profile), "--console=plain"]
    if extra_args:
        cmd += extra_args
    env = os.environ.copy()
    env.update(_java_env(profile))
    logdir = project / ".mcmod" / "logs"
    logdir.mkdir(parents=True, exist_ok=True)
    logfile = logdir / f"{task}-{int(time.time())}.log"
    started = time.time()
    lines: list[str] = []
    marker_seen = False
    stop_sent = False
    stop_at = 0.0
    proc: subprocess.Popen[str] | None = None

    def watchdog() -> None:
        """Kill the run even when the server goes silent.

        Iterating stdout blocks forever when the game stops printing, so the
        timeout check inside the read loop can never fire on a stuck server.
        """
        while proc is not None and proc.poll() is None:
            time.sleep(1)
            now = time.time()
            if now - started > timeout:
                lines.append("[mcmod] hard timeout, terminating run")
                _kill_tree(proc.pid)
                return
            if stop_sent and stop_at and now - stop_at > 90:
                lines.append("[mcmod] stop did not take effect in 90s, terminating run")
                _kill_tree(proc.pid)
                return

    try:
        proc = subprocess.Popen(
            windows_command(cmd), cwd=str(project), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
            env=env, bufsize=1,
        )
        threading.Thread(target=watchdog, daemon=True).start()
        if proc.stdout is None:
            raise RuntimeError("无法读取游戏进程输出。")
        for line in proc.stdout:
            lines.append(line.rstrip("\n"))
            if stop_marker in line:
                marker_seen = True
            if marker_seen and not stop_sent:
                time.sleep(3)
                try:
                    if proc.stdin:
                        proc.stdin.write(stop_command)
                        proc.stdin.flush()
                except (BrokenPipeError, OSError):
                    pass
                stop_sent = True
                stop_at = time.time()
        try:
            proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"[mcmod] launch failed: {exc}")
    finally:
        if proc and proc.poll() is None:
            _kill_tree(proc.pid)
    elapsed = time.time() - started
    write_text(logfile, "\n".join(lines) + f"\n\n[elapsed={elapsed:.1f}s marker={marker_seen} stop_sent={stop_sent}]\n")
    severe = []
    for line in lines:
        low = line.lower()
        if any(k in low for k in SEVERE) and not any(i in low for i in IGNORE):
            severe.append(line[:500])
    return {
        "task": task,
        "marker_seen": marker_seen,
        "stop_sent": stop_sent,
        "elapsed": round(elapsed, 1),
        "severe": severe[:40],
        "log": str(logfile),
        "tail": "\n".join(lines[-40:]),
    }


def _kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def verify_server(project: Path, profile: VersionProfile, timeout: int = 600) -> dict[str, Any]:
    run_dir = project / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "eula.txt").write_text("eula=true\n", encoding="utf-8")
    props = [
        "online-mode=false",
        # 26.x rejects an empty flat generator-settings; a normal world is the
        # most version-tolerant smoke-test preset.
        "level-type=normal",
        "level-name=verify_world",
        "generate-structures=false",
        "spawn-protection=0",
        "max-tick-time=-1",
        "view-distance=4",
        "simulation-distance=4",
        "allow-nether=false",
        "enable-command-block=true",
    ]
    (run_dir / "server.properties").write_text("\n".join(props) + "\n", encoding="utf-8")
    # Never pass --args=nogui here. DevLaunch (ModDevGradle) treats the first
    # program argument as the main class; ForgeGradle prepends JavaExec args
    # before --launchTarget, and FML then fails with "Failed to find system
    # mod: minecraft". The dedicated server starts headless without the flag.
    extra: list[str] = []
    result = _run_task_streaming(project, profile, "runServer", timeout=timeout, extra_args=extra)
    ok = result["marker_seen"] and not result["severe"]
    result["ok"] = ok
    result["kind"] = "server"
    result["diagnostics"] = _diagnostics(result)
    write_json(project / ".mcmod" / "verify-server.json", result)
    return result


def _has_gametests(project: Path) -> bool:
    src = project / "src"
    if not src.exists():
        return False
    for p in src.rglob("*.java"):
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        # Ignore comments: a documentation snippet must not count as an
        # executable test suite.
        text = re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
        if re.search(r"@GameTest\b", text) and ("GameTestHelper" in text or "TestContext" in text):
            return True
    return False


def _trivial_test_assertion(source: str) -> bool:
    """Catch common constant-true assertions used to fake a green test."""
    patterns = (
        r"\bassertTrue\s*\(\s*true\s*(?:,|\))",
        r"\bassertTrue\s*\(\s*1\s*==\s*1\s*(?:,|\))",
        r"\bassertEquals\s*\(\s*(true|false|null|[-+]?\d+|\"[^\"]*\")\s*,\s*\1\s*(?:,|\))",
        r"\bassertNotNull\s*\(\s*(?:this|new\s+\w+\s*\(\s*\))",
    )
    return any(re.search(pattern, source) for pattern in patterns)


def _gametest_quality(project: Path) -> dict[str, Any]:
    """Reject placeholder or assertion-free GameTests before spending time launching Minecraft."""
    manifest_path = project / ".mcmod" / "testgen-manifest.json"
    manifest = read_json(manifest_path, {}) if manifest_path.is_file() else {}
    declared = [row for row in manifest.get("features", []) if isinstance(row, dict) and row.get("game_test")]
    targets: list[tuple[str, Path]] = []
    if declared:
        for row in declared:
            rel = str(row.get("test_file") or "").replace("\\", "/")
            if rel:
                targets.append((str(row.get("id") or rel), project / rel))
    else:
        src = project / "src"
        targets = [(p.stem, p) for p in src.rglob("*.java")] if src.exists() else []
    issues: list[dict[str, str]] = []
    checked = 0
    for feature_id, path in targets:
        if not path.is_file():
            issues.append({"code": "GAMETEST_FILE_MISSING", "feature": feature_id,
                           "message": f"GameTest 文件不存在：{path}",
                           "action": "重新运行 testgen，或修复 manifest 中声明的测试文件路径。"})
            continue
        try:
            source = path.read_text(encoding="utf-8", errors="ignore")
        except OSError as exc:
            issues.append({"code": "GAMETEST_READ_FAILED", "feature": feature_id,
                           "message": str(exc), "action": "检查测试文件权限与编码。"})
            continue
        source = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.S)
        if not re.search(r"@GameTest\b", source) or not ("GameTestHelper" in source or "TestContext" in source):
            if declared:
                issues.append({"code": "GAMETEST_ANNOTATION_MISSING", "feature": feature_id,
                               "message": f"{feature_id} 测试文件没有可执行的 @GameTest 方法。",
                               "action": "为该功能添加 @GameTest 方法并传入 GameTestHelper。"})
            continue
        checked += 1
        declared_row = next((row for row in declared if str(row.get("id") or "") == feature_id), {})
        expected_ids = declared_row.get("expected_registry_ids") or []
        manifest_modid = str(manifest.get("modid") or "")
        missing_ids = [f"{manifest_modid}:{item}" for item in expected_ids
                       if f"{manifest_modid}:{item}" not in source]
        if missing_ids:
            issues.append({"code": "GAMETEST_EXPECTED_REGISTRY_ID_MISSING", "feature": feature_id,
                           "message": "测试没有覆盖规格/注册代码中的条目：" + ", ".join(missing_ids[:12]),
                           "action": "为每个声明的注册 ID 添加独立存在性断言，不能只检查 namespace 有条目。"})
            continue
        if re.search(r"TODO|helper\.fail\(\s*\"TODO", source, flags=re.I):
            issues.append({"code": "GAMETEST_TODO", "feature": feature_id,
                           "message": f"{feature_id} 的 GameTest 仍是 TODO 占位测试。",
                           "action": "根据实际注册项/玩法补上可观察断言，不能用 succeed() 代替。"})
            continue
        has_assertion = bool(re.search(r"\b(?:\w+\.)?(?:assert|expect)[A-Z]\w*\s*\(|\bAssertions.", source))
        if not has_assertion:
            issues.append({"code": "GAMETEST_ASSERTIONS_MISSING", "feature": feature_id,
                           "message": f"{feature_id} 的 GameTest 没有可识别的行为断言。",
                           "action": "至少断言一个可观察结果，并在断言后调用 helper.succeed()/complete()。"})
        elif _trivial_test_assertion(source):
            issues.append({"code": "GAMETEST_TRIVIAL_ASSERTION", "feature": feature_id,
                           "message": f"{feature_id} 的 GameTest 只包含恒真/自证断言。",
                           "action": "改为断言实际注册项、世界状态、实体行为或玩家可观察结果。"})

    # JUnit scaffolds are also part of the generated evidence chain. Reject
    # TODOs and constant-true assertions before a Gradle test task can bless them.
    unit_root = project / "src" / "test" / "java"
    if unit_root.exists():
        for path in unit_root.rglob("*.java"):
            try:
                source = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            source = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.S)
            if "@Test" not in source:
                continue
            if re.search(r"TODO|fail\(\s*\"TODO", source, flags=re.I):
                issues.append({"code": "JUNIT_TODO", "feature": path.stem,
                               "message": f"{path.name} 仍包含未实现的 JUnit 占位测试。",
                               "action": "为该测试补充真实行为断言，不能保留 fail(TODO)。"})
            elif _trivial_test_assertion(source):
                issues.append({"code": "JUNIT_TRIVIAL_ASSERTION", "feature": path.stem,
                               "message": f"{path.name} 使用恒真/自证断言。",
                               "action": "将断言改为对实际结果或状态的检查。"})
            elif not re.search(r"\b(?:assert|expect)[A-Z]\w*\s*\(|\bAssertions.", source):
                issues.append({"code": "JUNIT_ASSERTIONS_MISSING", "feature": path.stem,
                               "message": f"{path.name} 没有可识别的断言。",
                               "action": "补充至少一条检查真实结果的 JUnit 断言。"})
    return {"ok": checked > 0 and not issues, "checked": checked, "issues": issues}


def verify_gametest(project: Path, profile: VersionProfile, timeout: int = 900) -> dict[str, Any]:
    if not _has_gametests(project):
        result = {
            # Missing tests are unverified, never a green result. Callers may
            # explicitly opt into an unverified release, but the default gate
            # must fail closed.
            "ok": False,
            "skipped": True,
            "unverified": True,
            "kind": "gametest",
            "marker_seen": False,
            "severe": [],
            "diagnostics": [{
                "code": "GAMETEST_MISSING",
                "severity": "error",
                "message": "工程中没有可执行的 GameTest；运行时行为尚未得到验证。",
                "action": "为每项核心玩法添加真实 GameTest，或显式选择允许未验证交付。",
            }],
            "reason": "没有 GameTest 用例，不能判定游戏功能通过。",
        }
        write_json(project / ".mcmod" / "verify-gametest.json", result)
        return result
    quality = _gametest_quality(project)
    if not quality["ok"]:
        result = {
            "ok": False,
            "skipped": True,
            "unverified": True,
            "kind": "gametest",
            "marker_seen": False,
            "severe": [],
            "quality": quality,
            "diagnostics": quality["issues"] or [{
                "code": "GAMETEST_QUALITY_UNKNOWN", "severity": "error",
                "message": "无法确认 GameTest 包含有效断言。",
                "action": "检查测试清单与测试方法，确保每个核心功能都有真实断言。",
            }],
            "reason": "GameTest 质量门禁未通过；未启动游戏以避免把占位测试当作证据。",
        }
        write_json(project / ".mcmod" / "verify-gametest.json", result)
        return result
    task = "runGametest" if str(getattr(profile, "loader", "")).lower() == "fabric" else "runGameTestServer"
    result = _run_task_streaming(project, profile, task, timeout=timeout,
                                 stop_marker="All required tests passed", stop_command="stop\n")
    ok = result["marker_seen"] and not result["severe"]
    result["ok"] = ok
    result["kind"] = "gametest"
    result["diagnostics"] = _diagnostics(result)
    write_json(project / ".mcmod" / "verify-gametest.json", result)
    return result


def verify_client(
    project: Path,
    profile: VersionProfile,
    *,
    wait_seconds: int = 50,
    timeout: int = 360,
    quick_play: str = "",
) -> dict[str, Any]:
    if os.name != "nt":
        result = {"ok": False, "kind": "client", "skipped": True,
                  "unverified": True,
                  "reason": "当前客户端冒烟实现依赖 Windows 窗口截图；在 CI/无头环境请用 server/gametest。"}
        result["diagnostics"] = _diagnostics(result)
        return result
    cmd = [*_gradle_prefix(project, profile), "runClient", *local_maven_args(),
           *forge_flags(profile), "--console=plain"]
    if quick_play:
        cmd += [f"--args=--quickPlayMultiplayer {quick_play}"]
    env = os.environ.copy()
    env.update(_java_env(profile))
    logdir = project / ".mcmod" / "logs"
    shotdir = project / ".mcmod" / "screenshots"
    logdir.mkdir(parents=True, exist_ok=True)
    shotdir.mkdir(parents=True, exist_ok=True)
    logfile = logdir / f"runClient-{int(time.time())}.log"
    shot = shotdir / f"client-{int(time.time())}.png"
    proc = subprocess.Popen(windows_command(cmd), cwd=str(project), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
                            text=True, encoding="utf-8", errors="replace", env=env, bufsize=1)
    lines: list[str] = []
    reader = threading.Thread(target=_drain, args=(proc.stdout, lines), daemon=True)
    reader.start()
    started = time.time()
    window_seen = False
    baseline = set(_minecraft_window_pids())
    game_pid: int | None = None
    try:
        # Wait for a *new* Minecraft window so we never touch a game the user
        # already had open.
        while time.time() - started < timeout:
            for pid in _minecraft_window_pids():
                if pid not in baseline:
                    game_pid = pid
                    break
            if game_pid is not None:
                window_seen = True
                break
            if proc.poll() is not None:
                break
            time.sleep(2)
        if window_seen and game_pid is not None:
            time.sleep(max(5, wait_seconds))
            _capture_window(project, shot, game_pid)
    finally:
        if game_pid is not None:
            _close_minecraft_window(game_pid)
            time.sleep(3)
        if proc.poll() is None:
            _kill_tree(proc.pid)
    # Also read the log file written by Gradle/Minecraft, which is more reliable.
    run_log = project / "run" / "logs" / "latest.log"
    if run_log.exists():
        file_lines = run_log.read_text(encoding="utf-8", errors="replace").splitlines()
        lines.extend(file_lines)
    write_text(logfile, "\n".join(lines) + f"\n\n[elapsed={time.time()-started:.1f}s window={window_seen}]\n")
    severe = []
    for line in lines:
        low = line.lower()
        if any(k in low for k in SEVERE) and not any(i in low for i in IGNORE):
            severe.append(line[:500])
    shot_ok, shot_stats = _screenshot_looks_alive(shot)
    result = {
        "ok": window_seen and shot.exists() and shot_ok and not severe,
        "kind": "client",
        "window_seen": window_seen,
        "screenshot": str(shot) if shot.exists() else "",
        "screenshot_stats": shot_stats,
        "severe": severe[:40],
        "log": str(logfile),
        "tail": "\n".join(lines[-60:]),
    }
    result["diagnostics"] = _diagnostics(result)
    write_json(project / ".mcmod" / "verify-client.json", result)
    return result


def _diagnostics(result: dict[str, Any]) -> list[dict[str, str]]:
    """Turn raw runtime failures into stable, actionable repair hints."""
    rows: list[dict[str, str]] = []
    if result.get("skipped"):
        rows.append({
            "code": "VERIFY_SKIPPED",
            "severity": "error" if result.get("unverified") else "warning",
            "message": str(result.get("reason") or "验证被跳过"),
            "action": "补齐对应验证用例；不要把 skipped 当作通过。",
        })
    for line in result.get("severe") or []:
        low = str(line).lower()
        if "mixin" in low:
            code, action = "MIXIN_FAILURE", "检查 Mixin 配置、目标类、目标方法描述符和注入点。"
        elif "classnotfound" in low or "noclassdeffound" in low:
            code, action = "MISSING_CLASS", "检查依赖声明、加载器版本和实际可用的 API 类名。"
        elif "no such method" in low or "nosuchmethod" in low:
            code, action = "MISSING_METHOD", "用当前 Minecraft/Loader 版本的 sources 与映射核对方法签名。"
        elif "duplicate registration" in low or "already registered" in low:
            code, action = "DUPLICATE_REGISTRATION", "检查注册入口是否被重复调用，确保注册只执行一次。"
        elif "texture" in low or "resource" in low:
            code, action = "RESOURCE_FAILURE", "核对资源 namespace、路径大小写、JSON 格式和资源引用。"
        else:
            code, action = "RUNTIME_EXCEPTION", "从首个异常向上追踪调用栈，定位 Mod 自身的首个责任帧。"
        rows.append({"code": code, "severity": "error", "message": str(line)[:500], "action": action})
    if not result.get("ok") and not rows:
        rows.append({
            "code": "RUNTIME_CHECK_FAILED",
            "severity": "error",
            "message": str(result.get("reason") or result.get("tail") or "运行时验证未通过")[:500],
            "action": "检查验证日志和启动标记；确认服务器/客户端真正进入可测试状态。",
        })
    return rows


def _screenshot_looks_alive(path: Path) -> tuple[bool, dict[str, Any]]:
    """Reject fully black/blank captures. Pillow is optional; skip if absent."""
    if not path.exists():
        return False, {}
    try:
        from PIL import Image, ImageStat  # type: ignore
    except Exception:
        return True, {}
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            stat = ImageStat.Stat(im)
            mean = sum(stat.mean) / 3.0
            std = sum(stat.stddev) / 3.0
            stats = {"size": list(im.size), "mean": round(mean, 1), "stddev": round(std, 1)}
        return (mean > 8.0 or std > 8.0), stats
    except Exception:
        return True, {}


def _drain(pipe, sink: list[str]) -> None:
    if pipe is None:
        return
    try:
        for line in pipe:
            sink.append(line.rstrip("\n"))
    except (OSError, ValueError):
        pass


def _minecraft_window_pids() -> list[int]:
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "Get-Process | Where-Object { $_.MainWindowTitle -match 'Minecraft' } | ForEach-Object { $_.Id }"
    )
    res = run(["powershell", "-NoProfile", "-Command", script], timeout=15)
    pids = []
    for line in res.stdout.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def _close_minecraft_window(pid: int) -> None:
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        f"$p=Get-Process -Id {pid};"
        "if($p){ $p.CloseMainWindow() | Out-Null }"
    )
    run(["powershell", "-NoProfile", "-Command", script], timeout=15)


def _capture_window(project: Path, out: Path, pid: int) -> None:
    """后台窗口截图：不抢焦点、不置顶、不还原窗口。

    PrintWindow 的 PW_RENDERFULLCONTENT 从 DWM 合成面取图，窗口被别的程序
    盖住时也能拿到画面；以前用 CopyFromScreen 必须先 SetForegroundWindow，
    结果每次自动验证都会把游戏窗口弹到最前、顺手接管用户的鼠标。
    """
    ps1 = project / ".mcmod" / "capture_window.ps1"
    write_text(ps1, r'''
param([string]$Out, [int]$TargetPid)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Win32 {
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint flags);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  public struct RECT { public int Left, Top, Right, Bottom; }
}
"@
[Win32]::SetProcessDPIAware() | Out-Null
$p = Get-Process -Id $TargetPid
if (-not $p) { Write-Error "Minecraft window not found"; exit 1 }
$hwnd = $p.MainWindowHandle
if ($hwnd -eq [IntPtr]::Zero) { Write-Error "Minecraft window handle not ready"; exit 2 }
if ([Win32]::IsIconic($hwnd)) { Write-Error "Minecraft window is minimized; background capture skipped"; exit 3 }
$rect = New-Object 'Win32+RECT'
[Win32]::GetWindowRect($hwnd, [ref]$rect) | Out-Null
$width = $rect.Right - $rect.Left
$height = $rect.Bottom - $rect.Top
if ($width -le 0 -or $height -le 0) { Write-Error "Invalid window size"; exit 1 }
$bmp = New-Object System.Drawing.Bitmap $width, $height
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
# 2 = PW_RENDERFULLCONTENT，窗口在后台也能从 DWM 合成面取到完整内容。
[Win32]::PrintWindow($hwnd, $hdc, 2) | Out-Null
$g.ReleaseHdc($hdc)
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
Write-Output $Out
''')
    run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1),
         "-Out", str(out), "-TargetPid", str(pid)], timeout=60)


def summarize(result: dict[str, Any]) -> str:
    kind = result.get("kind", "verify")
    if isinstance(result.get("checks"), list):
        lines = [f"运行时验收：{'通过' if result.get('ok') else '未通过'}"]
        for check in result["checks"]:
            lines.append("\n" + summarize(check))
        diagnostics = result.get("diagnostics") or []
        if diagnostics:
            lines.append("\n汇总修复建议：")
            lines.extend(f"- [{item.get('code')}] {item.get('action')}" for item in diagnostics[:20])
        return "\n".join(lines)
    if result.get("skipped"):
        status = "未验证（默认阻断交付）" if result.get("unverified") else "跳过"
        return f"{kind} 验证{status}：{result.get('reason', '')}"
    status = "通过" if result.get("ok") else "未通过"
    lines = [f"{kind} 验证：{status}"]
    if result.get("log"):
        lines.append(f"日志：{result['log']}")
    if result.get("screenshot"):
        lines.append(f"截图：{result['screenshot']}")
    if result.get("screenshot_stats"):
        lines.append(f"截图统计：{result['screenshot_stats']}")
    if result.get("severe"):
        lines.append("严重日志：")
        lines += [f"  - {x}" for x in result["severe"][:12]]
    if result.get("diagnostics"):
        lines.append("修复建议：")
        lines += [f"  - [{x.get('code')}] {x.get('action')}" for x in result["diagnostics"][:12]]
    if result.get("tail") and not result.get("ok"):
        lines.append("日志末尾（供定位）：")
        lines += [f"  {line}" for line in str(result["tail"]).splitlines()[-24:]]
    return "\n".join(lines)
