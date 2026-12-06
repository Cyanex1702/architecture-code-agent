"""Safe scoped workspace management, path policy enforcement, and atomic I/O."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import InputError, PolicyError
from .models import Json

MAX_PATH_LENGTH = 240
MAX_FILE_BYTES = 256 * 1024  # 256 KiB
MAX_TOTAL_SOURCE_BYTES = 20 * 1024 * 1024  # 20 MiB
MAX_SOURCE_FILES = 500
MAX_INPUT_FILE_BYTES = 512 * 1024  # 512 KiB

FILE_ATTRIBUTE_REPARSE_POINT = 0x400

PROTECTED_DIRS = frozenset(
    {
        ".agent",
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
    }
)
EXCLUDED_SCAN_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        "htmlcov",
    }
)
EXCLUDED_SCAN_FILES = frozenset({".coverage"})
PROTECTED_LOCKFILES = frozenset({"package-lock.json", "npm-shrinkwrap.json", "yarn.lock"})

WINDOWS_FORBIDDEN_CHARS = set('<>:"|?*')
WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
        "COM¹",
        "COM²",
        "COM³",
        "LPT¹",
        "LPT²",
        "LPT³",
    }
)

_SECRET_FILENAME_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\.env$", re.IGNORECASE),
    re.compile(r"^\.env\.(?!example$).+", re.IGNORECASE),
    re.compile(r"^\.(?:npmrc|yarnrc(?:\.ya?ml)?|pypirc)$", re.IGNORECASE),
    re.compile(r"^pip\.(?:conf|ini)$", re.IGNORECASE),
    re.compile(r"^.*\.pem$", re.IGNORECASE),
    re.compile(r"^.*\.key$", re.IGNORECASE),
    re.compile(r"^.*\.p12$", re.IGNORECASE),
    re.compile(r"^.*\.pfx$", re.IGNORECASE),
    re.compile(r"^id_(?:rsa|dsa|ecdsa|ed25519)(?:\..+)?$", re.IGNORECASE),
    re.compile(r"^(?:credentials|secrets)\.(?:json|ya?ml|toml|txt)$", re.IGNORECASE),
    re.compile(r"^key\.dpapi$", re.IGNORECASE),
)

_SECRET_CONTENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:DEEPSEEK_API_KEY|OPENAI_API_KEY)\s*=\s*['\"]?sk-[A-Za-z0-9_-]{12,}"),
)


def _is_reparse_or_link(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT)


def _check_segment(segment: str) -> None:
    if not segment or segment in {".", ".."}:
        raise PolicyError("PATH_DENIED", f"Invalid path segment: {segment!r}")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in segment):
        raise PolicyError("PATH_DENIED", "Control characters are forbidden in paths.")
    if "\\" in segment or ":" in segment:
        raise PolicyError("PATH_DENIED", f"Forbidden separator or colon in {segment!r}")
    if any(ch in WINDOWS_FORBIDDEN_CHARS for ch in segment):
        raise PolicyError("PATH_DENIED", f"Forbidden Windows character in {segment!r}")
    if segment.endswith(".") or segment.endswith(" "):
        raise PolicyError("PATH_DENIED", f"Trailing dot or space forbidden in {segment!r}")
    stem = segment.split(".", 1)[0].upper()
    if stem in WINDOWS_RESERVED_NAMES:
        raise PolicyError("PATH_DENIED", f"Reserved Windows device name forbidden: {segment!r}")
    if segment.lower() in PROTECTED_DIRS:
        raise PolicyError("PATH_DENIED", f"Protected directory forbidden: {segment!r}")


def _is_secret_filename(filename: str) -> bool:
    return any(p.match(filename) for p in _SECRET_FILENAME_PATTERNS)


def normalize_lf(text: str) -> str:
    """Normalize CRLF/CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Workspace:
    """Isolated run workspace containing model-visible project/ and host-owned .agent/."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        self._project = (self._root / "project").resolve()
        self._meta = (self._root / ".agent").resolve()

    @property
    def root(self) -> Path:
        return self._root

    @property
    def project(self) -> Path:
        return self._project

    @property
    def meta(self) -> Path:
        return self._meta

    @classmethod
    def create(cls, parent: Path) -> Workspace:
        """Create an exclusive timestamped run directory under parent."""
        if not isinstance(parent, Path):
            parent = Path(parent)
        try:
            if parent.exists() and not parent.is_dir():
                raise InputError(
                    "OUTPUT_UNWRITABLE",
                    f"Output parent is not a directory: {parent}",
                )
            parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise InputError(
                "OUTPUT_UNWRITABLE",
                f"Cannot access or create output directory: {exc}",
            ) from exc

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        for _ in range(10):
            run_name = f"run-{stamp}-{secrets.token_hex(4)}"
            run_root = parent / run_name
            try:
                run_root.mkdir(parents=False, exist_ok=False)
                (run_root / "project").mkdir(parents=False, exist_ok=False)
                (run_root / ".agent").mkdir(parents=False, exist_ok=False)
                return cls(run_root)
            except FileExistsError:
                continue
            except OSError as exc:
                raise InputError(
                    "OUTPUT_UNWRITABLE",
                    f"Cannot create run workspace under {parent}: {exc}",
                ) from exc
        raise InputError("OUTPUT_CONFLICT", "Failed to allocate unique run workspace directory.")

    def _assert_safe_dir_entry(self, path: Path) -> None:
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise PolicyError("PATH_DENIED", f"Unable to inspect path {path.name}: {exc}") from exc
        if _is_reparse_or_link(st):
            raise PolicyError("PATH_DENIED", f"Symlink/reparse point forbidden: {path.name}")
        if stat.S_ISREG(st.st_mode) and st.st_nlink > 1:
            raise PolicyError("PATH_DENIED", f"Hardlinked file forbidden: {path.name}")

    def _check_case_collision(self, parent_dir: Path, segment: str) -> None:
        if not parent_dir.is_dir():
            return
        seg_fold = segment.casefold()
        try:
            with os.scandir(parent_dir) as entries:
                for entry in entries:
                    if entry.name.casefold() == seg_fold and entry.name != segment:
                        raise PolicyError(
                            "PATH_DENIED",
                            f"Case-fold collision with existing entry {entry.name!r}.",
                        )
        except OSError as exc:
            raise PolicyError("PATH_DENIED", f"Directory scan failed: {exc}") from exc

    def resolve(
        self,
        relative: str,
        *,
        write: bool = False,
        allow_root: bool = False,
    ) -> Path:
        """Validate and resolve a portable relative POSIX path strictly inside project/."""
        if not isinstance(relative, str) or not relative:
            raise PolicyError("PATH_DENIED", "Path must be a non-empty string.")
        if len(relative) > MAX_PATH_LENGTH:
            raise PolicyError("PATH_DENIED", f"Path exceeds {MAX_PATH_LENGTH} characters.")
        if "\x00" in relative or "\\" in relative:
            raise PolicyError("PATH_DENIED", "Invalid separator or NUL byte in path.")
        if relative.startswith("/") or relative.startswith("//"):
            raise PolicyError("PATH_DENIED", "Absolute or UNC paths are forbidden.")
        if len(relative) >= 2 and relative[1] == ":":
            raise PolicyError("PATH_DENIED", "Drive-prefixed paths are forbidden.")

        if relative == ".":
            if not allow_root or write:
                raise PolicyError("PATH_DENIED", "Root '.' is only valid for read-only list_dir.")
            self._assert_safe_dir_entry(self._project)
            return self._project

        if relative.endswith("/") or "//" in relative:
            raise PolicyError("PATH_DENIED", f"Malformed path separators in {relative!r}")

        segments = relative.split("/")
        for idx, seg in enumerate(segments):
            _check_segment(seg)
            if idx == len(segments) - 1 and _is_secret_filename(seg):
                raise PolicyError("PATH_DENIED", f"Secret-like filename forbidden: {seg!r}")
            if write and idx == len(segments) - 1 and seg.lower() in PROTECTED_LOCKFILES:
                raise PolicyError(
                    "PATH_DENIED",
                    f"Lockfile {seg!r} is host-managed and cannot be written directly.",
                )

        self._assert_safe_dir_entry(self._project)
        cur = self._project
        for seg in segments:
            self._check_case_collision(cur, seg)
            cur = cur / seg
            self._assert_safe_dir_entry(cur)

        resolved_target = cur.resolve(strict=False)
        if not resolved_target.is_relative_to(self._project):
            raise PolicyError("PATH_DENIED", "Resolved path escapes project workspace.")
        return cur

    def _iter_project_files(self) -> list[tuple[str, Path]]:
        files: list[tuple[str, Path]] = []
        if not self._project.exists():
            return files
        self._assert_safe_dir_entry(self._project)

        for dirpath, dirnames, filenames in os.walk(self._project, followlinks=False):
            dp = Path(dirpath)
            self._assert_safe_dir_entry(dp)
            kept: list[str] = []
            for dname in sorted(dirnames):
                if dname in EXCLUDED_SCAN_DIRS or dname == ".agent" or dname.endswith(".egg-info"):
                    continue
                dpath = dp / dname
                try:
                    st = os.lstat(dpath)
                except OSError:
                    continue
                if _is_reparse_or_link(st):
                    continue
                kept.append(dname)
            dirnames[:] = kept

            for fname in sorted(filenames):
                if fname in EXCLUDED_SCAN_FILES or fname.endswith((".pyc", ".pyo")):
                    continue
                fpath = dp / fname
                try:
                    st = os.lstat(fpath)
                except OSError:
                    continue
                if _is_reparse_or_link(st) or not stat.S_ISREG(st.st_mode):
                    continue
                rel = fpath.relative_to(self._project).as_posix()
                files.append((rel, fpath))
        files.sort(key=lambda item: item[0])
        return files

    def _check_write_quotas(self, rel: str, new_size: int) -> None:
        existing = self._iter_project_files()
        total_bytes = new_size
        count = 1
        for existing_rel, fpath in existing:
            if existing_rel == rel:
                continue
            count += 1
            try:
                total_bytes += fpath.stat().st_size
            except OSError:
                pass
        if count > MAX_SOURCE_FILES:
            raise PolicyError(
                "FILE_TOO_LARGE",
                f"Workspace file quota ({MAX_SOURCE_FILES}) exceeded.",
            )
        if total_bytes > MAX_TOTAL_SOURCE_BYTES:
            raise PolicyError(
                "FILE_TOO_LARGE",
                f"Workspace total size quota ({MAX_TOTAL_SOURCE_BYTES} bytes) exceeded.",
            )

    def _check_content_policy(self, relative: str, content: str) -> bytes:
        if not isinstance(content, str):
            raise PolicyError("INVALID_ARGS", "File content must be a string.")
        if "\x00" in content:
            raise PolicyError("PATH_DENIED", "Binary NUL bytes are forbidden in workspace files.")
        normalized = normalize_lf(content)
        encoded = normalized.encode("utf-8")
        if len(encoded) > MAX_FILE_BYTES:
            raise PolicyError(
                "FILE_TOO_LARGE",
                f"File {relative!r} exceeds {MAX_FILE_BYTES} bytes.",
            )
        for pattern in _SECRET_CONTENT_PATTERNS:
            if pattern.search(normalized):
                raise PolicyError(
                    "SECRET_DETECTED",
                    f"Refusing to write credential-like pattern into {relative!r}.",
                )
        return encoded

    def atomic_write(
        self,
        relative: str,
        content: str,
        *,
        expected_sha256: str | None = None,
        create_only: bool = False,
    ) -> str:
        """Atomically write LF-normalized UTF-8 text into project/ with hash check."""
        target = self.resolve(relative, write=True)
        encoded = self._check_content_policy(relative, content)
        self._check_write_quotas(relative, len(encoded))

        # Re-check existing state and parent chain
        self._assert_safe_dir_entry(target)
        exists = target.exists()
        if exists:
            if target.is_dir():
                raise PolicyError("PATH_DENIED", f"Target is an existing directory: {relative!r}")
            current_bytes = target.read_bytes()
            current_sha = sha256_bytes(current_bytes)
            if create_only or expected_sha256 is None:
                raise PolicyError(
                    "FILE_EXISTS",
                    f"File already exists: {relative!r} (current_sha256={current_sha}). "
                    f"Pass expected_sha256={current_sha!r} to overwrite.",
                    details={"current_sha256": current_sha},
                )
            if current_sha != expected_sha256:
                raise PolicyError(
                    "STALE_HASH",
                    f"SHA256 mismatch for {relative!r}: "
                    f"expected {expected_sha256}, got {current_sha}",
                    details={"current_sha256": current_sha},
                )
        else:
            if expected_sha256 is not None:
                raise PolicyError(
                    "STALE_HASH",
                    f"File {relative!r} does not exist for expected_sha256 {expected_sha256}.",
                )

        # Create parent directories safely
        cur = self._project
        for seg in relative.split("/")[:-1]:
            cur = cur / seg
            if cur.exists():
                self._assert_safe_dir_entry(cur)
                if not cur.is_dir():
                    raise PolicyError("PATH_DENIED", f"Parent path is not a directory: {seg!r}")
            else:
                cur.mkdir(exist_ok=True)
                self._assert_safe_dir_entry(cur)

        # Re-check target immediately before temp write + replace
        self._assert_safe_dir_entry(target)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o644)
            self._assert_safe_dir_entry(target)
            os.replace(tmp_path, target)
        except Exception as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            if isinstance(exc, PolicyError):
                raise
            raise InputError("OUTPUT_UNWRITABLE", f"Failed writing {relative!r}: {exc}") from exc

        return sha256_bytes(encoded)

    def write_meta(self, name: str, value: Json | list[Any]) -> None:
        """Atomically write host metadata JSON inside .agent/."""
        if "/" in name or "\\" in name or ".." in name or not name.strip():
            raise PolicyError("PATH_DENIED", f"Invalid metadata filename: {name!r}")
        target = (self._meta / name).resolve(strict=False)
        if not target.is_relative_to(self._meta):
            raise PolicyError("PATH_DENIED", "Metadata path escapes .agent/")
        self._meta.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode(
            "utf-8"
        )
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=str(self._meta)
        )
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp_path, 0o644)
            os.replace(tmp_path, target)
        except Exception as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise InputError("OUTPUT_UNWRITABLE", f"Failed writing metadata {name}: {exc}") from exc

    def snapshot(self) -> Json:
        """Return deterministic snapshot of project/ files, sizes, hashes, and manifest_hash."""
        files_map: dict[str, dict[str, Any]] = {}
        total_bytes = 0
        for rel, fpath in self._iter_project_files():
            data = fpath.read_bytes()
            size = len(data)
            total_bytes += size
            files_map[rel] = {"sha256": sha256_bytes(data), "size": size}
        canonical = json.dumps(files_map, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return {
            "files": files_map,
            "file_count": len(files_map),
            "total_bytes": total_bytes,
            "manifest_hash": sha256_bytes(canonical),
        }

    def read_input(self, path: Path) -> str:
        """Strictly validate and read a Markdown input file (UTF-8/BOM, <=512 KiB, non-empty)."""
        if not isinstance(path, Path):
            path = Path(path)
        if path.suffix.lower() != ".md":
            raise InputError("INPUT_INVALID", f"Input must be a .md file: {path.name}")
        if not path.exists() or not path.is_file():
            raise InputError("INPUT_INVALID", f"Input file does not exist or is not a file: {path}")
        try:
            raw = path.read_bytes()
        except OSError as exc:
            raise InputError("INPUT_INVALID", f"Cannot read input file {path.name}: {exc}") from exc
        if len(raw) == 0:
            raise InputError("INPUT_INVALID", f"Input file is empty: {path.name}")
        if len(raw) > MAX_INPUT_FILE_BYTES:
            raise InputError(
                "INPUT_TOO_LARGE",
                f"Input file {path.name} exceeds {MAX_INPUT_FILE_BYTES} bytes.",
            )
        if b"\x00" in raw:
            raise InputError("INPUT_INVALID", f"Input file contains NUL bytes: {path.name}")
        try:
            text = raw.decode("utf-8-sig", errors="strict")
        except UnicodeDecodeError as exc:
            raise InputError(
                "INPUT_INVALID", f"Input file is not valid UTF-8: {path.name}"
            ) from exc
        normalized = normalize_lf(text)
        if not normalized.strip():
            raise InputError("INPUT_INVALID", f"Input file contains only whitespace: {path.name}")
        return normalized
