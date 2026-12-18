"""Pinned Git commit and working-tree snapshots for deterministic scanning."""

from __future__ import annotations

from collections.abc import Sequence
from functools import cached_property
import os
from pathlib import Path
import subprocess
import threading

from .languages import language_for_path
from .types import SnapshotError


_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", ".dart_tool", "build"})


def _relative_to_root(root: Path, raw: str | Path, *, allow_lexical_relative: bool = False) -> str:
    p = Path(raw)
    if root.is_file():
        candidate = p if p.is_absolute() else root.parent / p
        resolved = (candidate.parent.resolve() / candidate.name) if candidate.is_symlink() else candidate.resolve()
        if resolved == root:
            return root.name
        raise SnapshotError(f"path {raw!r} is outside target {root}")
    if not p.is_absolute() and allow_lexical_relative:
        norm = os.path.normpath(str(p))
        if norm == ".":
            return ""
        if norm == ".." or norm.startswith("../"):
            raise SnapshotError(f"path {raw!r} is outside target {root}")
        return Path(norm).as_posix()
    candidate = p if p.is_absolute() else root / p
    resolved = (candidate.parent.resolve() / candidate.name) if candidate.is_symlink() else candidate.resolve()
    try:
        rel = resolved.relative_to(root).as_posix()
    except ValueError as exc:
        raise SnapshotError(f"path {raw!r} is outside target {root}") from exc
    return "" if rel == "." else rel


def _run_git(repo: Path, *args: str) -> bytes:
    try:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), *args],
            stderr=subprocess.PIPE,
        )
    except subprocess.CalledProcessError as exc:
        msg = exc.stderr.decode("utf-8", errors="replace").strip()
        raise SnapshotError(msg or f"git {' '.join(args)} failed") from exc


class GitSnapshot:
    """Reads immutable Git blobs for one resolved commit SHA without following symlinks."""

    def __init__(self, repo: Path | str, revision: str, *, include_unknown: bool = False) -> None:
        self.include_unknown = include_unknown
        self.repo = Path(repo).resolve()
        self.revision = (
            _run_git(self.repo, "rev-parse", "--verify", "--end-of-options", f"{revision}^{{commit}}")
            .decode("utf-8")
            .strip()
        )
        self._blob_cache: dict[str, bytes] = {}
        self._path_to_oid: dict[str, str] = {}
        self._init_tree()

    def _init_tree(self) -> None:
        raw = _run_git(self.repo, "ls-tree", "-r", "-z", "--full-tree", self.revision)
        for entry in raw.rstrip(b"\0").split(b"\0"):
            if not entry:
                continue
            meta, path_bytes = entry.split(b"\t", 1)
            mode, kind, oid = meta.decode("ascii").split(" ")
            if kind != "blob" or mode == "120000":
                continue
            path = path_bytes.decode("utf-8", errors="surrogateescape")
            if self.include_unknown or language_for_path(path) is not None:
                self._path_to_oid[path] = oid

    @cached_property
    def paths(self) -> frozenset[str]:
        return frozenset(self._path_to_oid.keys())

    def preload(self, paths: Sequence[str]) -> None:
        missing = list(dict.fromkeys(p for p in paths if p in self._path_to_oid and p not in self._blob_cache))
        if not missing:
            return
        oids = [self._path_to_oid[p] for p in missing]

        def _feed_stdin(stdin) -> None:
            try:
                for start in range(0, len(oids), 256):
                    chunk = ("\n".join(oids[start : start + 256]) + "\n").encode("ascii")
                    stdin.write(chunk)
                stdin.flush()
            except OSError:
                pass
            finally:
                try:
                    stdin.close()
                except OSError:
                    pass

        with subprocess.Popen(
            ["git", "--no-replace-objects", "-C", str(self.repo), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as proc:
            assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
            writer = threading.Thread(target=_feed_stdin, args=(proc.stdin,), daemon=True)
            writer.start()
            try:
                for path in missing:
                    header = proc.stdout.readline()
                    if not header:
                        raise SnapshotError(f"unexpected EOF from git cat-file --batch reading {path}")
                    parts = header.decode("ascii").strip().split(" ")
                    if len(parts) < 3 or parts[1] != "blob":
                        raise SnapshotError(f"failed to read blob for {path}: {header!r}")
                    size = int(parts[2])
                    data = proc.stdout.read(size)
                    proc.stdout.read(1)  # trailing LF
                    self._blob_cache[path] = data
            except Exception:
                proc.kill()
                writer.join()
                raise
            writer.join()
            stderr_text = proc.stderr.read().decode("utf-8", errors="replace").strip()
            code = proc.wait()
            if code != 0:
                raise SnapshotError(stderr_text or "git cat-file --batch failed")

    def release(self, paths: Sequence[str]) -> None:
        for path in paths:
            self._blob_cache.pop(path, None)

    def normalize_path_filter(self, raw: str | Path) -> str:
        return _relative_to_root(self.repo, raw, allow_lexical_relative=True)

    def read_bytes(self, path: str) -> bytes:
        if path not in self._path_to_oid:
            raise SnapshotError(f"path {path!r} is not in snapshot {self.revision}")
        if path not in self._blob_cache:
            self.preload([path])
        return self._blob_cache[path]


class WorktreeSnapshot:
    """Reads supported source files from a local working directory without following symlinks."""

    def __init__(self, root: Path | str, paths: Sequence[Path | str] | None = None, *, include_unknown: bool = False) -> None:
        self.include_unknown = include_unknown
        self.root = Path(root).resolve()
        if not self.root.exists():
            raise SnapshotError(f"worktree path does not exist: {self.root}")
        self._explicit_paths = tuple(Path(p) for p in paths) if paths is not None else None

    @cached_property
    def paths(self) -> frozenset[str]:
        collected: set[str] = set()
        if self.root.is_file():
            if not self.root.is_symlink() and (self.include_unknown or language_for_path(self.root) is not None):
                collected.add(self.root.name)
            return frozenset(collected)

        targets = [self.root] if self._explicit_paths is None else [
            t for p in self._explicit_paths if (t := self._resolve_target(p)) is not None
        ]
        for target in targets:
            if not target.exists() or target.is_symlink():
                continue
            if target.is_file():
                rel = target.relative_to(self.root).as_posix()
                if self.include_unknown or language_for_path(rel) is not None:
                    collected.add(rel)
                continue
            for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS and not (Path(dirpath) / d).is_symlink())
                for fname in sorted(filenames):
                    full = Path(dirpath) / fname
                    if full.is_symlink():
                        continue
                    rel = full.relative_to(self.root).as_posix()
                    if self.include_unknown or language_for_path(rel) is not None:
                        collected.add(rel)
        return frozenset(collected)

    def _resolve_target(self, rel_or_abs: Path) -> Path | None:
        candidate = rel_or_abs if rel_or_abs.is_absolute() else self.root / rel_or_abs
        if candidate.is_symlink():
            return None
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise SnapshotError(f"path {rel_or_abs} is outside target {self.root}") from exc
        return resolved

    def normalize_path_filter(self, raw: str | Path) -> str:
        return _relative_to_root(self.root, raw, allow_lexical_relative=False)

    def release(self, paths: Sequence[str]) -> None:
        return None

    def preload(self, paths: Sequence[str]) -> None:
        return None

    def read_bytes(self, path: str) -> bytes:
        full = self.root if self.root.is_file() else self.root / path
        if full.is_symlink():
            raise SnapshotError(f"refusing to read symlink: {path}")
        try:
            return full.read_bytes()
        except OSError as exc:
            raise SnapshotError(f"failed to read {path}: {exc}") from exc
