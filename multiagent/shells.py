"""Shell backends. On Windows: cmd, PowerShell (pwsh preferred) and WSL. On Linux / macOS: bash, zsh, fish and sh
(whichever are installed), plus PowerShell 7 if it is installed."""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable


@dataclass
class Shell:
    name: str
    label: str
    build: Callable[[str, str], "list[str] | str"]  # (command, cwd) -> argv or command string

    @property
    def title(self) -> str:
        """How the shell is named in pickers: "powershell  (PowerShell 7+)", or just "bash" when the label adds nothing."""
        return self.name if self.label == self.name else f"{self.name}  ({self.label})"


# name -> the flags that make the shell run one command string. bash and zsh read your profile (-l), so tools you
# installed with nvm, pyenv, asdf ... are on the PATH, the same as in your own terminal.
UNIX_SHELLS = (("bash", ("-lc",)), ("zsh", ("-lc",)), ("fish", ("-c",)), ("sh", ("-c",)))


def build_shells(platform: str | None = None, which=shutil.which) -> dict[str, Shell]:
    platform = platform or sys.platform
    shells: dict[str, Shell] = {}
    if platform.startswith("win"):
        shells["cmd"] = Shell(
            "cmd", "Command Prompt",
            # a single string keeps cmd.exe quoting intact; chcp makes output UTF-8
            lambda c, cwd: f'cmd.exe /d /s /c "chcp 65001>nul & {c}"')
        ps = which("pwsh") or which("powershell")
        if ps:
            shells["powershell"] = Shell(
                "powershell", "PowerShell" + (" 7+" if which("pwsh") else ""),
                lambda c, cwd, ps=ps: [ps, "-NoProfile", "-NonInteractive", "-Command",
                                       "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + c])
        if which("wsl") or which("wsl.exe"):
            # --cd makes WSL start in the same folder (it maps C:\x to /mnt/c/x)
            shells["wsl"] = Shell("wsl", "WSL (bash)",
                                  lambda c, cwd: ["wsl.exe", "--cd", cwd, "--", "bash", "-lc", c])
    else:
        for name, flags in UNIX_SHELLS:
            exe = which(name) or ("/bin/sh" if name == "sh" else None)
            if exe:
                shells[name] = Shell(name, name, lambda c, cwd, exe=exe, flags=flags: [exe, *flags, c])
        if which("pwsh"):
            shells["powershell"] = Shell(
                "powershell", "PowerShell 7+",
                lambda c, cwd: ["pwsh", "-NoProfile", "-NonInteractive", "-Command", c])
    return shells


WINDOWS_PREFERENCE = ("wsl", "powershell", "bash", "cmd")        # richest environment first
UNIX_PREFERENCE = ("bash", "zsh", "sh", "fish", "powershell")    # what commands written for an agent usually assume


def default_shell(shells: dict[str, Shell], preferred: str | None = None) -> str:
    if preferred in shells:
        return preferred
    for name in (WINDOWS_PREFERENCE if "cmd" in shells else UNIX_PREFERENCE):
        if name in shells:
            return name
    return next(iter(shells))


SECRET_VARS = {
    "MULTIAGENT_PASSWORD", "GOOGLE_APPLICATION_CREDENTIALS", "SSH_AUTH_SOCK", "SSH_AGENT_PID",
}
SECRET_ENV_SUFFIX = re.compile(
    r"(?:API[_-]?KEY|ACCESS[_-]?KEY|TOKEN|SECRET|PASSWORD|PRIVATE[_-]?KEY|CREDENTIALS?)(?:[_-].*)?$", re.I
)


def child_env(environ=None) -> dict[str, str]:
    """Copy the environment without common credentials, credential files, or SSH agent access."""
    source = os.environ if environ is None else environ
    return {k: v for k, v in source.items()
            if k.upper() not in SECRET_VARS and not SECRET_ENV_SUFFIX.search(k)}


def stop_tree(proc: subprocess.Popen, grace: float = 1.0) -> None:
    """Stop a command and everything it started (a dev server, a test runner's workers ...), not just the shell.
    POSIX: the command runs in its own process group, so one signal reaches them all (polite first, then forceful).
    Windows: taskkill /T does the same."""
    try:
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                return
            end = time.time() + grace
            while time.time() < end and proc.poll() is None:
                time.sleep(0.05)
            try:
                os.killpg(proc.pid, signal.SIGKILL)       # the shell may be gone while a child is still running
            except ProcessLookupError:
                pass
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def run_in_shell(shell: Shell, command: str, cwd: str, timeout: int = 60) -> str:
    """Run one command and return its exit code and output. The command never reads your keyboard (its input is
    empty), and when it runs out of time it is stopped together with everything it started."""
    argv = shell.build(command, cwd)
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=child_env(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                start_new_session=(os.name == "posix"))
    except FileNotFoundError as e:
        return f"error: shell '{shell.name}' not available: {e}"
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_tree(proc)
        try:
            out, err = proc.communicate(timeout=3)         # what it printed before it was stopped
        except subprocess.TimeoutExpired:                  # something escaped the group and still holds the pipes
            out, err = "", ""
        seen = ((out or "") + (("\n" + err) if err and err.strip() else ""))[-1500:].strip()
        return (f"error: command timed out after {timeout}s (it and the programs it started were stopped)"
                + (f"\n--- output so far (last part) ---\n{seen}" if seen else ""))
    except BaseException:
        stop_tree(proc)
        raise
    err_block = f"--- stderr ---\n{err}" if err.strip() else ""
    return f"[{shell.name}] exit code {proc.returncode}\n{out}{err_block}"
# Updated 2026-10-28
