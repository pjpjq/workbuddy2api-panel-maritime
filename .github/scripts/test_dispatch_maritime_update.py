# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

"""dispatch_maritime_update 决策与解析逻辑单元测试。"""

import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import unittest

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import dispatch_maritime_update as dispatcher


def make_fork_state(tag, multiline=False):
    raw = json.dumps(
        {
            "repository": "yreidev/workbuddy2api-panel",
            "tag": tag,
            "commit": "a" * 40,
        },
        indent=2,
    ).encode("utf-8")
    encoded = base64.b64encode(raw).decode("ascii")
    if multiline:
        encoded = "\n".join(encoded[i:i + 20] for i in range(0, len(encoded), 20)) + "\n"
    return {"content": encoded, "encoding": "base64"}


def make_release(tag, draft=False, prerelease=False):
    return {"tag_name": tag, "draft": draft, "prerelease": prerelease}


class DispatchMaritimeUpdateTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 29, 20, 0, 0, tzinfo=timezone.utc)

    def test_parse_fork_upstream_state_multiline_base64(self):
        tag, ver = dispatcher.parse_fork_upstream_state(make_fork_state("v1.16.1", multiline=True))
        self.assertEqual(tag, "v1.16.1")
        self.assertEqual(ver, (1, 16, 1))

    def test_same_version_skips(self):
        dispatch, reason = dispatcher.should_dispatch(
            make_release("v1.16.1"), make_fork_state("v1.16.1"), [], self.now
        )
        self.assertFalse(dispatch)
        self.assertIn("v1.16.1", reason)

    def test_older_version_skips(self):
        dispatch, _ = dispatcher.should_dispatch(
            make_release("v1.16.0"), make_fork_state("v1.16.1"), [], self.now
        )
        self.assertFalse(dispatch)

    def test_new_stable_version_dispatches(self):
        dispatch, reason = dispatcher.should_dispatch(
            make_release("v1.16.2"), make_fork_state("v1.16.1"), [], self.now
        )
        self.assertTrue(dispatch)
        self.assertIn("v1.16.1 -> v1.16.2", reason)

    def test_prerelease_draft_and_non_semver_skip(self):
        for release in (
            make_release("v1.16.2", prerelease=True),
            make_release("v1.16.2", draft=True),
            make_release("v1.16.2-rc.1"),
            make_release("latest"),
        ):
            with self.subTest(release=release):
                dispatch, _ = dispatcher.should_dispatch(
                    release, make_fork_state("v1.16.1"), [], self.now
                )
                self.assertFalse(dispatch)

    def test_active_run_skips(self):
        for status in ("queued", "in_progress"):
            with self.subTest(status=status):
                runs = [{"id": 123, "status": status, "conclusion": None}]
                dispatch, reason = dispatcher.should_dispatch(
                    make_release("v1.16.2"), make_fork_state("v1.16.1"), runs, self.now
                )
                self.assertFalse(dispatch)
                self.assertIn("123", reason)

    def test_recent_failure_respects_cooldown(self):
        recent = (self.now - timedelta(seconds=1800)).isoformat().replace("+00:00", "Z")
        runs = [{"id": 456, "status": "completed", "conclusion": "failure", "updated_at": recent}]
        dispatch, reason = dispatcher.should_dispatch(
            make_release("v1.16.2"), make_fork_state("v1.16.1"), runs, self.now
        )
        self.assertFalse(dispatch)
        self.assertIn("456", reason)

        expired = (self.now - timedelta(seconds=3601)).isoformat().replace("+00:00", "Z")
        runs_expired = [{"id": 456, "status": "completed", "conclusion": "failure", "updated_at": expired}]
        dispatch_after, _ = dispatcher.should_dispatch(
            make_release("v1.16.2"), make_fork_state("v1.16.1"), runs_expired, self.now
        )
        self.assertTrue(dispatch_after)

    def test_recent_success_dispatches_immediately(self):
        recent = (self.now - timedelta(seconds=60)).isoformat().replace("+00:00", "Z")
        runs = [{"id": 789, "status": "completed", "conclusion": "success", "updated_at": recent}]
        dispatch, _ = dispatcher.should_dispatch(
            make_release("v1.16.2"), make_fork_state("v1.16.1"), runs, self.now
        )
        self.assertTrue(dispatch)

    def test_completed_runs_checked_by_latest_timestamp(self):
        older_failure = (self.now - timedelta(seconds=300)).isoformat().replace("+00:00", "Z")
        newer_success = (self.now - timedelta(seconds=60)).isoformat().replace("+00:00", "Z")
        runs = [
            {"id": 1, "status": "completed", "conclusion": "failure", "updated_at": older_failure},
            {"id": 2, "status": "completed", "conclusion": "success", "updated_at": newer_success},
        ]
        dispatch, _ = dispatcher.should_dispatch(
            make_release("v1.16.2"), make_fork_state("v1.16.1"), runs, self.now
        )
        self.assertTrue(dispatch)


if __name__ == "__main__":
    unittest.main()
