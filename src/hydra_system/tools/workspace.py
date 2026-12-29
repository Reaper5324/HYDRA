"""Workspace-only filesystem operations with traversal and secret protections."""

from __future__ import annotations

import difflib
import hashlib
import os
import tempfile
from pathlib import Path

from hydra_system.tools.protocol import ToolError

SECRET_NAMES = {
    ".env",
    ".netrc",
    ".npmrc",
    "credentials.json",
    "id_rsa",
    "id_ed25519",
}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SECRET_DIRECTORY_NAMES = {".aws", ".azure", ".config"}


class WorkspaceTools:
    def __init__(self, workspace_root: Path, *, max_read_bytes: int = 1_000_000) -> None:
        self.root = workspace_root.resolve(strict=True)
        if not self.root.is_dir():
            raise ToolError("Workspace root is not a directory")
        self.max_read_bytes = max_read_bytes

    def canonical_path(self, relative_path: str) -> Path:
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise ToolError("Path cannot be empty")
        candidate = (self.root / relative_path).resolve(strict=False)
        try:
            candidate.relative_to(self.root)
        except ValueError as error:
            raise ToolError("Path escapes the selected workspace") from error
        for current in (candidate, *candidate.parents):
            if current == self.root:
                break
            if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                resolved = current.resolve(strict=False)
                try:
                    resolved.relative_to(self.root)
                except ValueError as error:
                    raise ToolError("Symlink or junction escapes the selected workspace") from error
                if resolved != current:
                    raise ToolError("Symlink or junction is not allowed")
        return candidate

    def list(self, relative_path: str = ".") -> list[dict[str, object]]:
        directory = self.canonical_path(relative_path)
        if not directory.is_dir():
            raise ToolError("workspace.list requires a directory")
        return [
            {"name": item.name, "directory": item.is_dir()}
            for item in sorted(directory.iterdir(), key=lambda path: path.name.lower())
            if not self._is_secret(item)
        ]

    def stat(self, relative_path: str) -> dict[str, object]:
        path = self.canonical_path(relative_path)
        if self._is_secret(path):
            raise ToolError("Access to credential-like files is denied by default")
        if not path.exists():
            raise ToolError("Path does not exist")
        return {"path": str(path.relative_to(self.root)), "directory": path.is_dir(), "size": path.stat().st_size}

    def read(self, relative_path: str, *, allow_secret: bool = False) -> dict[str, object]:
        path = self.canonical_path(relative_path)
        if self._is_secret(path) and not allow_secret:
            raise ToolError("Access to credential-like files is denied by default")
        if not path.is_file():
            raise ToolError("workspace.read requires a file")
        if path.stat().st_size > self.max_read_bytes:
            raise ToolError("File exceeds the configured read limit")
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as error:
            raise ToolError("Binary or non-UTF-8 files cannot be read") from error
        return {"path": str(path.relative_to(self.root)), "content": content}

    def stage_write(self, relative_path: str, replacement: str, expected_sha256: str | None) -> dict[str, object]:
        path = self.canonical_path(relative_path)
        if self._is_secret(path):
            raise ToolError("Writes to credential-like files are denied")
        if path.exists() and not path.is_file():
            raise ToolError("workspace.write requires a file path")
        current_hash = _sha256(path) if path.exists() else None
        if current_hash != expected_sha256:
            raise ToolError("File changed or expected original hash is incorrect")
        replacement.encode("utf-8")
        operation = "create" if current_hash is None else "update"
        original = "" if not path.exists() else path.read_text(encoding="utf-8")
        diff = "".join(difflib.unified_diff(
            original.splitlines(keepends=True),
            replacement.splitlines(keepends=True),
            fromfile=f"a/{relative_path}",
            tofile=f"b/{relative_path}",
        ))
        return {
            "path": str(path.relative_to(self.root)),
            "operation": operation,
            "replacement": replacement,
            "expected_sha256": expected_sha256,
            "replacement_sha256": _sha256_bytes(replacement.encode("utf-8")),
            "diff": diff,
        }

    def apply_write(
        self,
        relative_path: str,
        replacement: str,
        expected_sha256: str | None,
    ) -> dict[str, object]:
        path = self.canonical_path(relative_path)
        if self._is_secret(path):
            raise ToolError("Writes to credential-like files are denied")
        if path.exists() and not path.is_file():
            raise ToolError("workspace.write requires a file path")

        before_hash = _sha256(path) if path.exists() else None
        if before_hash != expected_sha256:
            raise ToolError("File changed since the patch was staged")
        replacement_bytes = replacement.encode("utf-8")
        after_hash = _sha256_bytes(replacement_bytes)

        if before_hash == after_hash:
            return {
                "path": str(path.relative_to(self.root)),
                "operation": "update",
                "before_sha256": before_hash,
                "after_sha256": after_hash,
                "changed": False,
            }

        path.parent.mkdir(parents=True, exist_ok=True)
        parent = path.parent
        temporary_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=parent,
                prefix=f".{path.name}.",
                suffix=".hydra.tmp",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                temporary.write(replacement_bytes)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, path)
            temporary_name = None
            try:
                directory_fd = os.open(str(parent), os.O_RDONLY)
            except OSError:
                directory_fd = None
            if directory_fd is not None:
                try:
                    os.fsync(directory_fd)
                except OSError:
                    pass
                finally:
                    os.close(directory_fd)
        finally:
            if temporary_name is not None:
                Path(temporary_name).unlink(missing_ok=True)

        current_hash = _sha256(path)
        if current_hash != after_hash:
            raise ToolError("Atomic write completed but resulting file hash did not match")
        return {
            "path": str(path.relative_to(self.root)),
            "operation": "create" if before_hash is None else "update",
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "changed": True,
        }

    @staticmethod
    def _is_secret(path: Path) -> bool:
        name = path.name.lower()
        if name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES):
            return True
        if name.startswith(".env"):
            return True
        return any(
            str(part).lower() in SECRET_DIRECTORY_NAMES
            for part in path.parents
        )


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()
