"""Tests for pinned Git snapshots and worktree snapshots."""

from pathlib import Path
import subprocess
import sys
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

    def test_git_snapshot_preload_completes_for_many_files_without_deadlock(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            run_git(repo, "init", "-b", "main")
            blob_content = b"def run(items):\n    for x in items:\n        print(x)\n" * 2
            blob_oid = subprocess.check_output(
                ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
                input=blob_content,
            ).decode().strip()
            count = 2500
            tree_entries = "".join(
                f"100644 blob {blob_oid}\tm{i}.py\n" for i in range(count)
            ).encode("ascii")
            tree_oid = subprocess.check_output(
                ["git", "-C", str(repo), "mktree"],
                input=tree_entries,
            ).decode().strip()
            commit_oid = subprocess.check_output(
                [
                    "git",
                    "-C",
                    str(repo),
                    "-c",
                    "user.name=Test User",
                    "-c",
                    "user.email=test@example.com",
                    "commit-tree",
                    tree_oid,
                    "-m",
                    "many files",
                ],
            ).decode().strip()
            run_git(repo, "update-ref", "HEAD", commit_oid)

            script = (
                "import sys; "
                "from pattern_core.snapshots import GitSnapshot; "
                "s = GitSnapshot(sys.argv[1], 'HEAD'); "
                "paths = sorted(s.paths); "
                "s.preload(paths); "
                "print(len(paths), len(s.read_bytes(paths[-1])))"
            )
            try:
                proc = subprocess.run(
                    [sys.executable, "-c", script, str(repo)],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=True,
                )
            except subprocess.TimeoutExpired as exc:
                self.fail(f"GitSnapshot.preload deadlocked on {count} files after {exc.timeout}s")
            self.assertEqual(proc.stdout.strip(), f"{count} {len(blob_content)}")


if __name__ == "__main__":
    unittest.main()
