"""Tests for pinned Git snapshots and worktree snapshots."""

from pathlib import Path
import subprocess
import tempfile
import unittest

from pattern_core.snapshots import GitSnapshot, SnapshotError, WorktreeSnapshot


def run_git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        stderr=subprocess.PIPE,
    ).decode().strip()


class SnapshotTests(unittest.TestCase):
    def test_git_snapshot_reads_pinned_blobs_ignores_dirty_worktree_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run_git(repo, "init", "-b", "main")
            run_git(repo, "config", "user.name", "Test User")
            run_git(repo, "config", "user.email", "test@example.com")

            (repo / "src").mkdir()
            (repo / "src" / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
            (repo / "src" / "link.py").symlink_to("app.py")
            (repo / "notes.txt").write_text("ignored\n", encoding="utf-8")
            run_git(repo, "add", ".")
            run_git(repo, "commit", "-m", "Initial commit")
            sha = run_git(repo, "rev-parse", "HEAD")

            # Dirty the working tree and add an untracked python file.
            (repo / "src" / "app.py").write_text("def f():\n    return 999\n", encoding="utf-8")
            (repo / "src" / "untracked.py").write_text("x = 1\n", encoding="utf-8")

            snap = GitSnapshot(repo, "HEAD")
            self.assertEqual(snap.revision, sha)
            self.assertEqual(snap.paths, frozenset({"src/app.py"}))
            self.assertEqual(snap.read_bytes("src/app.py"), b"def f():\n    return 1\n")

            with self.assertRaises(SnapshotError):
                GitSnapshot(repo, "does-not-exist-rev")

    def test_worktree_snapshot_walks_and_filters_paths_skipping_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "lib").mkdir()
            (root / "other").mkdir()
            (root / ".git").mkdir()
            (root / ".git" / "ignored.py").write_text("x = 1\n", encoding="utf-8")
            (root / "lib" / "a.dart").write_text("void a() {}\n", encoding="utf-8")
            (root / "lib" / "link.dart").symlink_to("a.dart")
            (root / "other" / "b.java").write_text("class B {}\n", encoding="utf-8")

            all_snap = WorktreeSnapshot(root)
            self.assertEqual(all_snap.paths, frozenset({"lib/a.dart", "other/b.java"}))

            lib_snap = WorktreeSnapshot(root, paths=["lib"])
            self.assertEqual(lib_snap.paths, frozenset({"lib/a.dart"}))

            link_snap = WorktreeSnapshot(root, paths=["lib/link.dart"])
            self.assertEqual(link_snap.paths, frozenset())


if __name__ == "__main__":
    unittest.main()
