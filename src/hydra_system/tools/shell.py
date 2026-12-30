"""Bounded, non-shell subprocess execution."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from hydra_system.tools.protocol import ToolError


@dataclass(frozen=True, slots=True)
class ShellResult:
    executable: str
    arguments: tuple[str, ...]
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    truncated: bool


class ShellTool:
    """Execute only an allowlisted executable with literal argument arrays."""

    def __init__(self, workspace_root: Path, *, allowlist: frozenset[str] | None = None) -> None:
        self.root = workspace_root.resolve(strict=True)
        self.allowlist = allowlist or frozenset({"python", "python.exe", "git", "git.exe"})

    def run(
        self, executable: str, arguments: list[str], *, cwd: str = ".", timeout_seconds: float = 30.0,
        output_limit: int = 100_000,
    ) -> ShellResult:
        if Path(executable).name.lower() not in {item.lower() for item in self.allowlist}:
            raise ToolError("Executable is not in the HYDRA shell allowlist")
        if not 0.1 <= timeout_seconds <= 300:
            raise ToolError("Shell timeout must be between 0.1 and 300 seconds")
        if not 1 <= output_limit <= 5_000_000:
            raise ToolError("Shell output limit is invalid")
        working = (self.root / cwd).resolve(strict=True)
        try:
            working.relative_to(self.root)
        except ValueError as error:
            raise ToolError("Shell working directory escapes the workspace") from error
        environment = {"PATH": os.environ.get("PATH", ""), "SystemRoot": os.environ.get("SystemRoot", "")}
        process = subprocess.Popen(
            [executable, *arguments], cwd=working, env=environment, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=False,
        )
        timed_out = False
        try:
            stdout, stderr = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            process.kill()
            stdout, stderr = process.communicate()
        combined = stdout + stderr
        truncated = len(combined) > output_limit
        return ShellResult(
            executable=executable, arguments=tuple(arguments), returncode=process.returncode,
            stdout=stdout[:output_limit], stderr=stderr[:output_limit], timed_out=timed_out,
            truncated=truncated,
        )
