# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

"""只用临时本地 Git 仓库验证上游同步与签名提交输入。"""

import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import sync_upstream as sync


class SyncUpstreamTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.upstream = self.directory / "upstream"
        self.fork = self.directory / "fork"
        for root in (self.upstream, self.fork):
            root.mkdir()
            sync.git(root, "init", "-q", "-b", "main")
            sync.git(root, "config", "core.filemode", "true")
            (root / "cmd/server").mkdir(parents=True)
            (root / ".github/workflows").mkdir(parents=True)
            (root / "cmd/server/main.go").write_text(
                'package main\nconst appVersion = "1.15.1"\n', encoding="utf-8"
            )
            (root / "feature.txt").write_text(
                "".join(f"line {number}\n" for number in range(20)), encoding="utf-8"
            )
            (root / ".github/workflows/publish.yml").write_text("upstream\n")
        self.commit(self.upstream)
        self.base = sync.git(self.upstream, "rev-parse", "HEAD").decode().strip()
        sync.git(self.upstream, "tag", "v1.15.1")
        self.state = {
            "repository": sync.UPSTREAM, "tag": "v1.15.1", "commit": self.base
        }
        (self.fork / sync.STATE_FILE).write_text(json.dumps(self.state) + "\n")
        self.change_line(self.fork, 2, "fork patch")
        (self.fork / ".github/workflows/publish.yml").write_text("fork workflow\n")
        self.commit(self.fork)
        self.head = sync.git(self.fork, "rev-parse", "HEAD").decode().strip()
        # 只改 Git 的传输映射，生产代码的固定上游地址与仓库校验保持原样。
        sync.git(
            self.fork, "config", f"url.{self.upstream}.insteadOf", sync.UPSTREAM_URL
        )

    def commit(self, root):
        sync.git(root, "add", "--all")
        sync.git(
            root, "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
            "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-q", "-m", "fixture",
        )

    def change_line(self, root, number, value):
        file_path = root / "feature.txt"
        lines = file_path.read_text().splitlines(keepends=True)
        lines[number] = value + "\n"
        file_path.write_text("".join(lines))

    def release(self, tag="v1.15.2", app_version="1.15.2", conflict=False):
        (self.upstream / "cmd/server/main.go").write_text(
            f'package main\nconst appVersion = "{app_version}"\n'
        )
        self.change_line(self.upstream, 2 if conflict else 18, "upstream change")
        (self.upstream / ".github/workflows/publish.yml").write_text("new upstream\n")
        self.commit(self.upstream)
        sync.git(self.upstream, "tag", tag)
        return {"tag_name": tag, "draft": False, "prerelease": False}

    def assert_clean(self):
        self.assertEqual(sync.git(self.fork, "status", "--porcelain"), b"")

    def test_three_way_merge_keeps_fork_patch_and_workflows(self):
        release = self.release()
        self.assertEqual(sync.prepare(self.fork, release), (True, "v1.15.2"))
        source = (self.fork / "feature.txt").read_text()
        self.assertIn("fork patch\n", source)
        self.assertIn("upstream change\n", source)
        self.assertEqual(
            (self.fork / ".github/workflows/publish.yml").read_text(), "fork workflow\n"
        )
        state = json.loads((self.fork / sync.STATE_FILE).read_text())
        self.assertEqual(state["tag"], "v1.15.2")
        self.assertEqual(
            state["commit"], sync.git(self.upstream, "rev-parse", "HEAD").decode().strip()
        )
        self.assertEqual(sync.git(self.fork, "rev-parse", "HEAD").decode().strip(), self.head)
        self.assertEqual(sync.git(self.fork, "diff"), b"")
        self.assertIn(b".github/upstream.json", sync.git(self.fork, "diff", "--cached", "--name-only"))

    def test_conflict_fails_without_recording_new_version(self):
        with self.assertRaises(ValueError):
            sync.prepare(self.fork, self.release(conflict=True))
        self.assertTrue(sync.git(self.fork, "ls-files", "--unmerged"))
        self.assertEqual(json.loads((self.fork / sync.STATE_FILE).read_text()), self.state)

    def test_equal_version_and_downgrade_leave_worktree_unchanged(self):
        release = {"tag_name": "v1.15.1", "draft": False, "prerelease": False}
        self.assertEqual(sync.prepare(self.fork, release), (False, "v1.15.1"))
        self.assert_clean()
        release["tag_name"] = "v1.9.99"
        with self.assertRaisesRegex(ValueError, "拒绝降级"):
            sync.prepare(self.fork, release)
        self.assert_clean()

    def test_unstable_or_invalid_release_is_rejected(self):
        releases = [
            {"tag_name": "v1.15.2", "draft": True, "prerelease": False},
            {"tag_name": "v1.15.2", "draft": False, "prerelease": True},
            {"tag_name": "v1.15.2-rc.1", "draft": False, "prerelease": False},
            {"tag_name": "v01.15.2", "draft": False, "prerelease": False},
            {"tag_name": "v1.15.2", "draft": False},
        ]
        for release in releases:
            with self.subTest(release=release), self.assertRaises(ValueError):
                sync.prepare(self.fork, release)
        self.assert_clean()

    def test_dirty_worktree_is_rejected(self):
        (self.fork / "untracked.txt").write_text("local work\n")
        with self.assertRaisesRegex(ValueError, "干净工作区"):
            sync.prepare(self.fork, self.release())

    def test_target_version_mismatch_does_not_advance_state(self):
        with self.assertRaisesRegex(ValueError, "appVersion"):
            sync.prepare(self.fork, self.release(app_version="1.15.9"))
        self.assertEqual(json.loads((self.fork / sync.STATE_FILE).read_text()), self.state)

    def test_current_version_mismatch_is_rejected_before_fetch(self):
        (self.fork / "cmd/server/main.go").write_text('const appVersion = "1.14.0"\n')
        self.commit(self.fork)
        with self.assertRaisesRegex(ValueError, "appVersion"):
            sync.prepare(self.fork, {"tag_name": "v1.15.2", "draft": False, "prerelease": False})
        self.assert_clean()

    def test_unrelated_target_is_rejected(self):
        sync.git(self.upstream, "checkout", "--orphan", "unrelated")
        release = self.release()
        with self.assertRaises(ValueError):
            sync.prepare(self.fork, release)
        self.assert_clean()

    def test_repository_override_is_rejected(self):
        state = dict(self.state, repository="other/upstream")
        (self.fork / sync.STATE_FILE).write_text(json.dumps(state))
        self.commit(self.fork)
        with self.assertRaisesRegex(ValueError, "固定上游"):
            sync.prepare(self.fork, self.release())
        self.assertEqual(sync.UPSTREAM_URL, "https://github.com/yreidev/workbuddy2api-panel.git")
        self.assert_clean()

    def test_commit_payload_reads_staged_contents_and_expected_head(self):
        binary = b"staged\x00\xff\n"
        (self.fork / "feature.txt").write_bytes(binary)
        (self.fork / "新增.txt").write_text("新文件\n", encoding="utf-8")
        (self.fork / "cmd/server/main.go").unlink()
        sync.git(self.fork, "add", "--all")
        (self.fork / "feature.txt").write_text("unstaged work\n")
        payload = sync.commit_input(self.fork, "owner/fork", "auto-update", "同步上游")
        commit = payload["variables"]["input"]
        self.assertEqual(commit["expectedHeadOid"], self.head)
        self.assertEqual(commit["branch"], {
            "repositoryNameWithOwner": "owner/fork", "branchName": "auto-update"
        })
        additions = {
            entry["path"]: base64.b64decode(entry["contents"])
            for entry in commit["fileChanges"]["additions"]
        }
        self.assertEqual(additions, {"feature.txt": binary, "新增.txt": "新文件\n".encode()})
        self.assertEqual(commit["fileChanges"]["deletions"], [{"path": "cmd/server/main.go"}])
        self.assertIn("signature { isValid }", payload["query"])
        self.assertEqual(sync.git(self.fork, "rev-parse", "HEAD").decode().strip(), self.head)

    def test_commit_rejects_mode_change(self):
        sync.git(self.fork, "update-index", "--chmod=+x", "feature.txt")
        with self.assertRaisesRegex(ValueError, "模式变化"):
            sync.commit_input(self.fork, "owner/fork", "auto-update", "同步上游")

    def test_commit_rejects_new_executable_and_symlink(self):
        file_path = self.fork / "new-file"
        file_path.write_text("executable\n")
        sync.git(self.fork, "add", "--", "new-file")
        sync.git(self.fork, "update-index", "--chmod=+x", "new-file")
        with self.assertRaisesRegex(ValueError, "模式变化"):
            sync.commit_input(self.fork, "owner/fork", "auto-update", "同步上游")
        sync.git(self.fork, "reset", "-q", "--", "new-file")
        file_path.unlink()
        file_path.symlink_to("feature.txt")
        sync.git(self.fork, "add", "--", "new-file")
        with self.assertRaisesRegex(ValueError, "文件类型"):
            sync.commit_input(self.fork, "owner/fork", "auto-update", "同步上游")

    def test_commit_rejects_empty_index(self):
        with self.assertRaisesRegex(ValueError, "没有暂存"):
            sync.commit_input(self.fork, "owner/fork", "auto-update", "同步上游")

    def test_cli_reports_no_update_to_stdout_and_github_output(self):
        release_path = self.directory / "release.json"
        release_path.write_text(json.dumps({
            "tag_name": "v1.15.1", "draft": False, "prerelease": False
        }))
        output_path = self.directory / "github-output"
        result = subprocess.run(
            [sys.executable, str(Path(sync.__file__).resolve()), "prepare", str(release_path)],
            cwd=self.fork, capture_output=True, text=True,
            env=dict(os.environ, GITHUB_OUTPUT=str(output_path)),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "changed=false\ntag=v1.15.1\n")
        self.assertEqual(output_path.read_text(), result.stdout)
        self.assert_clean()

    def test_git_fetch_retries_transient_error_and_fails_fast_otherwise(self):
        with patch.object(sync, "git", side_effect=[
            ValueError("fatal: unable to access '...': Error in the HTTP2 framing layer"),
            b"",
        ]) as git_call, patch.object(sync.time, "sleep") as sleep_call:
            sync.git_fetch(self.fork, "origin", "main", delays=(1, 2))
        self.assertEqual(git_call.call_count, 2)
        sleep_call.assert_called_once_with(1)

        with patch.object(sync, "git", side_effect=ValueError("fatal: couldn't find remote ref bad")) as git_call, \
                patch.object(sync.time, "sleep") as sleep_call:
            with self.assertRaisesRegex(ValueError, "couldn't find remote ref"):
                sync.git_fetch(self.fork, "origin", "bad", delays=(1, 2))
        self.assertEqual(git_call.call_count, 1)
        sleep_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
