from pathlib import Path
import subprocess
import tempfile
import unittest

from harness import Workspace, current_repository, default_base, materialize_snapshot


class GitApplyTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Workspace(Path(directory.name), None, [])
        self.workspace.git("init")
        self.workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                           "commit", "--allow-empty", "-m", "Start")
        self.base = self.workspace.git("rev-parse", "HEAD").strip()
        self.path = "probe.txt"
        (self.workspace.path / self.path).write_bytes(b"alpha\nbeta\n")
        self.workspace.git("add", self.path)

    def test_patch_without_final_newline_updates_a_staged_new_file(self):
        patch = "--- a/probe.txt\n+++ b/probe.txt\n@@ -1,2 +1,3 @@\n alpha\n beta\n+marker"
        self.workspace.apply(patch, self.base, [self.path], [])
        self.assertEqual(self.workspace.git("show", ":probe.txt"), "alpha\nbeta\nmarker\n")

    def test_recounts_incorrect_hunk_counts_without_disabling_context_checks(self):
        patch = "--- a/probe.txt\n+++ b/probe.txt\n@@ -1,2 +1,2 @@\n alpha\n beta\n+marker\n"
        self.workspace.apply(patch, self.base, [self.path], [])
        self.assertEqual(self.workspace.git("show", ":probe.txt"), "alpha\nbeta\nmarker\n")

    def test_git_diagnostic_is_visible_and_invalid_patch_leaves_index_intact(self):
        patch = "--- a/probe.txt\n+++ b/probe.txt\n@@ -1,2 +1,3 @@\n stale context\n beta\n+marker\n"
        with self.assertRaisesRegex(ValueError, "patch does not apply"):
            self.workspace.apply(patch, self.base, [self.path], [])
        self.assertEqual(self.workspace.git("show", ":probe.txt"), "alpha\nbeta\n")

    def test_normalized_patch_still_requires_write_permission(self):
        patch = "--- a/probe.txt\n+++ b/probe.txt\n@@ -1,2 +1,3 @@\n alpha\n beta\n+marker"
        with self.assertRaisesRegex(ValueError, "Path gate denied"):
            self.workspace.apply(patch, self.base, ["other.txt"], [])
        self.assertEqual(self.workspace.git("show", ":probe.txt"), "alpha\nbeta\n")

    def test_marked_format_and_mixed_trailer_are_supported(self):
        marked = "*** Begin Patch\n*** Update File: probe.txt\n@@\n-alpha\n+first\n beta\n*** End Patch"
        self.workspace.apply(marked, self.base, [self.path], [])
        mixed = "--- a/probe.txt\n+++ b/probe.txt\n@@ -1,2 +1,2 @@\n first\n-beta\n+second\n*** End Patch"
        self.workspace.apply(mixed, self.base, [self.path], [])
        self.assertEqual(self.workspace.git("show", ":probe.txt"), "first\nsecond\n")

    def test_batch_is_atomic_and_uses_original_staged_text(self):
        changes = [{"old_text": "alpha", "new_text": "beta"}, {"old_text": "beta", "new_text": "alpha"}]
        with self.assertRaisesRegex(ValueError, "exactly once"):
            self.workspace.edit_text(self.path, "", "", self.base, [self.path], [],
                                     replacements=[*changes, {"old_text": "missing", "new_text": "new"}])
        self.assertEqual(self.workspace.git("show", ":probe.txt"), "alpha\nbeta\n")
        self.workspace.edit_text(self.path, "", "", self.base, [self.path], [], replacements=changes)
        self.assertEqual(self.workspace.git("show", ":probe.txt"), "beta\nalpha\n")

    def test_append_creates_and_extends_one_staged_test(self):
        path = "tests/example.js"
        self.workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Fixture")
        base = self.workspace.git("rev-parse", "HEAD").strip()
        self.workspace.append_test(path, "const x = 1;", base, ["tests"], [])
        self.workspace.append_test(path, "assert.equal(x, 1);", base, ["tests"], [])
        self.assertEqual(self.workspace.git("show", f":{path}"), "const x = 1;\nassert.equal(x, 1);\n")
        with self.assertRaisesRegex(ValueError, "Path gate denied"):
            self.workspace.append_test("index.html", "bad", base, ["tests"], [])
        section = "ä" * 4096
        self.workspace.append_test(path, section, base, ["tests"], [])
        self.assertTrue(self.workspace.git("show", f":{path}").endswith(section + "\n"))
        with self.assertRaisesRegex(ValueError, "8192"):
            self.workspace.append_test(path, section + "x", base, ["tests"], [])

    def test_edit_creates_and_replaces_exact_text_inside_allowed_paths(self):
        path = "notes/new.txt"
        allowed = [self.path, "notes"]
        self.workspace.edit_text(path, "", "aaa\nbeta", self.base, allowed, [])
        self.workspace.edit_text(path, "beta", "γ", self.base, allowed, [])
        with self.assertRaisesRegex(ValueError, "exactly once"):
            self.workspace.edit_text(path, "aa", "b", self.base, allowed, [])
        with self.assertRaisesRegex(ValueError, "Path gate denied"):
            self.workspace.edit_text(path, "aaa", "b", self.base, allowed, ["notes"])
        self.assertEqual(self.workspace.git("show", f":{path}"), "aaa\nγ\n")

    def test_materializing_snapshot_preserves_a_conflicting_local_file(self):
        self.workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "Snapshot")
        target = self.workspace.git("rev-parse", "HEAD").strip()
        (self.workspace.path / self.path).write_bytes(b"local edit\n")
        with self.assertRaisesRegex(ValueError, "conflict"):
            materialize_snapshot(self.workspace.path, self.base, target)
        self.assertEqual((self.workspace.path / self.path).read_bytes(), b"local edit\n")
        self.assertEqual(self.workspace.git("show", f":{self.path}"), "alpha\nbeta\n")

    def test_unborn_repository_gets_reusable_private_baseline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            repo = Workspace(path, None, [])
            repo.git("init")
            (path / "local.txt").write_text("leave intact", encoding="utf-8")
            head = repo.git("symbolic-ref", "HEAD")
            base = default_base(path)
            self.assertEqual(default_base(path), base)
            self.assertEqual(repo.git("symbolic-ref", "HEAD"), head)
            with self.assertRaises(subprocess.CalledProcessError):
                repo.git("rev-parse", "--verify", "HEAD")
            self.assertEqual(repo.git("ls-tree", "-r", base), "")
            self.assertEqual((path / "local.txt").read_text(encoding="utf-8"), "leave intact")

    def test_current_directory_is_initialized_only_when_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory).resolve()
            self.assertEqual(current_repository(path), path)
            nested = path / "nested"
            nested.mkdir()
            self.assertEqual(current_repository(nested), path)
            self.assertFalse((nested / ".git").exists())
            with self.assertRaises(subprocess.CalledProcessError):
                current_repository(path / ".git")

class IsolatedCheckoutTest(unittest.TestCase):
    def test_isolated_checkout_overrides_windows_defaults_across_resets(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Workspace(Path(directory), None, [])
            workspace.git("init")
            workspace.git("config", "core.autocrlf", "true")
            workspace.git("config", "core.eol", "crlf")
            probe = workspace.path / "probe.sh"
            probe.write_bytes(b"#!/bin/bash\nset -euo pipefail\n")
            workspace.git("add", "probe.sh")
            workspace.git("-c", "user.name=Test", "-c", "user.email=test@example.com",
                          "commit", "-m", "Script")
            clone = Path(directory) / "isolated"
            workspace.git("clone", "--no-checkout", ".", str(clone))
            workspace = Workspace(clone, None, [])
            workspace.git("config", "core.autocrlf", "true")
            workspace.git("config", "core.eol", "crlf")
            probe = clone / "probe.sh"
            workspace.checkout_isolated("HEAD")
            self.assertEqual(probe.read_bytes(), b"#!/bin/bash\nset -euo pipefail\n")
            probe.unlink()
            workspace.git("reset", "--hard", "HEAD")
            self.assertNotIn(b"\r", probe.read_bytes())
