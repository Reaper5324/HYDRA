"""Bounded, non-shell subprocess execution behind explicit operator approval."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from hydra_system.tools.protocol import ToolError
from hydra_system.tools.workspace import WorkspaceTools

DEFAULT_SHELL_ALLOWLIST: frozenset[str] = frozenset({"python", "python.exe", "git", "git.exe"})
_ALLOWED_ENV_KEYS: tuple[str, ...] = ("PATH", "SystemRoot", "WINDIR", "PATHEXT", "TEMP", "TMP")


@dataclass(frozen=True, slots=True)
class ShellResult:
    executable: str
    arguments: tuple[str, ...]
    cwd: str
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    truncated: bool
    environment_keys: tuple[str, ...]
    tree_terminated: bool = True
    tree_kill_error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "executable": self.executable,
            "arguments": list(self.arguments),
            "cwd": self.cwd,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "timed_out": self.timed_out,
            "truncated": self.truncated,
            "environment_keys": list(self.environment_keys),
            "tree_terminated": self.tree_terminated,
            "tree_kill_error": self.tree_kill_error,
        }


def minimal_shell_environment() -> dict[str, str]:
    """Build a minimal OS environment that never inherits secrets or provider keys."""
    return {key: value for key in _ALLOWED_ENV_KEYS if (value := os.environ.get(key)) is not None}


def _bound_outputs(stdout: str, stderr: str, output_limit: int) -> tuple[str, str, bool]:
    total_len = len(stdout) + len(stderr)
    if total_len <= output_limit:
        return stdout, stderr, False
    # Split the budget fairly while keeping total captured characters <= output_limit.
    half = output_limit // 2
    stdout_cap = min(len(stdout), max(half, output_limit - len(stderr)))
    stderr_cap = min(len(stderr), output_limit - stdout_cap)
    return stdout[:stdout_cap], stderr[:stderr_cap], True


def _terminate_process_tree(process: subprocess.Popen[str]) -> tuple[bool, str | None]:
    """Terminate the timed-out process and its descendants where supported."""
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10.0,
                check=False,
                shell=False,
            )
            if process.poll() is None:
                process.kill()
            return True, None
        except (OSError, subprocess.SubprocessError) as error:
            try:
                process.kill()
            except OSError:
                pass
            return False, f"Could not terminate process tree: {type(error).__name__}"

    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        return True, None
    except (OSError, ProcessLookupError) as error:
        try:
            process.kill()
        except OSError:
            pass
        return False, f"Could not terminate process group: {type(error).__name__}"


class ShellTool:
    """Execute only an allowlisted executable with literal argument arrays."""

    def __init__(self, workspace_root: Path, *, allowlist: frozenset[str] | None = None) -> None:
        self.root = workspace_root.resolve(strict=True)
        self._workspace = WorkspaceTools(self.root)
        self.allowlist = allowlist if allowlist is not None else DEFAULT_SHELL_ALLOWLIST

    def validate_executable(self, executable: str) -> None:
        if not isinstance(executable, str) or not executable.strip():
            raise ToolError("Shell executable cannot be empty")
        if any(sep in executable for sep in ("/", "\\")):
            raise ToolError("Shell executable must be a bare allowlisted command name")
        if executable.lower() not in {item.lower() for item in self.allowlist}:
            raise ToolError("Executable is not in the HYDRA shell allowlist")

    def describe_invocation(
        self,
        executable: str,
        arguments: list[str],
        *,
        cwd: str = ".",
        timeout_seconds: float = 30.0,
        output_limit: int = 100_000,
    ) -> dict[str, object]:
        env = minimal_shell_environment()
        return {
            "executable": executable,
            "arguments": list(arguments),
            "cwd": cwd,
            "timeout_seconds": timeout_seconds,
            "output_limit": output_limit,
            "environment_keys": sorted(env.keys()),
        }

    def run(
        self,
        executable: str,
        arguments: list[str],
        *,
        cwd: str = ".",
        timeout_seconds: float = 30.0,
        output_limit: int = 100_000,
    ) -> ShellResult:
        self.validate_executable(executable)
        if not isinstance(arguments, list) or not all(isinstance(item, str) for item in arguments):
            raise ToolError("Shell arguments must be a string array")
        if not 0.1 <= timeout_seconds <= 300.0:
            raise ToolError("Shell timeout must be between 0.1 and 300 seconds")
        if not 1 <= output_limit <= 5_000_000:
            raise ToolError("Shell output limit is invalid")

        working = self._workspace.canonical_path(cwd)
        if not working.exists() or not working.is_dir():
            raise ToolError("Shell working directory must be an existing directory inside the workspace")

        environment = minimal_shell_environment()
        env_keys = tuple(sorted(environment.keys()))
        creationflags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
        )
        start_new_session = sys.platform != "win32"
        try:
            process = subprocess.Popen(
                [executable, *arguments],
                cwd=working,
                env=environment,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                shell=False,
                creationflags=creationflags,
                start_new_session=start_new_session,
            )
        except OSError as error:
            raise ToolError(f"Failed to start executable '{executable}': {error.strerror or error}") from error

        timed_out = False
        tree_terminated = True
        tree_kill_error: str | None = None
        try:
            stdout, stderr = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            tree_terminated, tree_kill_error = _terminate_process_tree(process)
            try:
                stdout, stderr = process.communicate(timeout=5.0)
            except subprocess.TimeoutExpired:
                stdout, stderr = "", ""
                tree_terminated = False
                tree_kill_error = tree_kill_error or "Process did not exit after termination"

        bounded_stdout, bounded_stderr, truncated = _bound_outputs(stdout, stderr, output_limit)
        return ShellResult(
            executable=executable,
            arguments=tuple(arguments),
            cwd=str(working.relative_to(self.root)),
            returncode=None if timed_out else process.returncode,
            stdout=bounded_stdout,
            stderr=bounded_stderr,
            timed_out=timed_out,
            truncated=truncated,
            environment_keys=env_keys,
            tree_terminated=tree_terminated,
            tree_kill_error=tree_kill_error,
        )
