# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

import fcntl
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import run_maritime_update as runner


class CronUpdateTests(unittest.TestCase):
    def exercise_update(self, changed, *, failure=False, signature=True, remote_matches=True):
        old, new = "a" * 40, "b" * 40
        published = {"data": {"createCommitOnBranch": {"commit": {
            "oid": new, "signature": {"isValid": signature}}}}}

        def command(root, *args, **kwargs):
            if args[:2] == ("npm", "run") and failure:
                raise subprocess.CalledProcessError(1, args)
            output = json.dumps(published) if args[:3] == ("gh", "api", "graphql") else "{}"
            return subprocess.CompletedProcess(args, 0, stdout=output)

        def git(root, *args):
            return ((new if remote_matches else old) if args == ("rev-parse", "FETCH_HEAD")
                    else old).encode()

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(runner, "run", side_effect=command) as commands, \
                patch.object(runner.sync, "prepare", return_value=(changed, "v1.15.3")), \
                patch.object(runner.sync, "git", side_effect=git), \
                patch.object(runner.sync, "commit_input", return_value={}) as publish, \
                patch.object(runner.deploy, "main") as deploy:
            if failure or not signature or not remote_matches:
                with self.assertRaises((subprocess.CalledProcessError, RuntimeError)):
                    runner.update(Path(directory), Path(directory))
                deploy.assert_not_called()
                if failure:
                    publish.assert_not_called()
            else:
                runner.update(Path(directory), Path(directory))
                deploy.assert_called_once_with(new if changed else old, "1.15.3")
                if not changed:
                    publish.assert_not_called()
                    self.assertEqual(commands.call_count, 1)

    def test_unchanged_release_still_checks_interrupted_deployment(self):
        self.exercise_update(False)

    def test_validated_signed_commit_is_deployed(self):
        self.exercise_update(True)

    def test_failed_build_is_not_published_or_deployed(self):
        self.exercise_update(True, failure=True)

    def test_invalid_signature_is_not_deployed(self):
        self.exercise_update(True, signature=False)

    def test_remote_branch_change_is_not_deployed(self):
        self.exercise_update(True, remote_matches=False)

    def test_timeout_cleans_entire_child_process_group(self):
        with patch.object(runner.subprocess, "Popen") as popen, \
                patch.object(runner.os, "killpg") as kill:
            process = popen.return_value.__enter__.return_value
            process.pid = 123
            process.communicate.side_effect = subprocess.TimeoutExpired("go", 1200)
            with self.assertRaises(subprocess.TimeoutExpired):
                runner.run(Path.cwd(), "go", "test", "./...")
            kill.assert_called_once_with(123, runner.signal.SIGKILL)
            process.wait.assert_called_once()

    def test_second_instance_skips_before_credentials_or_network(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / ".local/state/workbuddy2api-maritime"
            state.mkdir(parents=True)
            with (state / "update.lock").open("a") as lock, \
                    patch.object(Path, "home", return_value=Path(directory)), \
                    patch("sys.stdout", new_callable=io.StringIO):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.assertEqual(runner.main(), 0)
                self.assertFalse((state / "last_run.json").exists())

    def test_configure_network_env_inherits_reachable_proxy_and_sets_http11(self):
        env = {}
        with patch.object(runner.urllib.request, "getproxies", return_value={
            "http": "http://127.0.0.1:6324",
            "https": "http://127.0.0.1:6324",
        }), patch.object(runner, "_proxy_reachable", return_value=True):
            runner.configure_network_env(env)
        self.assertEqual(env["HTTP_PROXY"], "http://127.0.0.1:6324")
        self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:6324")
        self.assertEqual(env["https_proxy"], "http://127.0.0.1:6324")
        self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost")
        self.assertEqual(env["GIT_CONFIG_COUNT"], "1")
        self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.version")
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], "HTTP/1.1")

    def test_configure_network_env_skips_unreachable_proxy(self):
        env = {}
        with patch.object(runner.urllib.request, "getproxies", return_value={
            "https": "http://127.0.0.1:6324",
        }), patch.object(runner, "_proxy_reachable", return_value=False):
            runner.configure_network_env(env)
        self.assertNotIn("HTTPS_PROXY", env)
        self.assertNotIn("https_proxy", env)
        self.assertEqual(env["GIT_CONFIG_VALUE_0"], "HTTP/1.1")

    def test_run_with_retry_retries_transient_error_only(self):
        transient = subprocess.CalledProcessError(1, ("gh",), "", "HTTP 502 Bad Gateway")
        ok = subprocess.CompletedProcess(("gh",), 0, stdout="{}")
        with patch.object(runner, "run", side_effect=[transient, ok]) as call_run, \
                patch.object(runner.time, "sleep") as sleep_call:
            res = runner.run_with_retry(Path.cwd(), "gh", "api", "user", delays=(1, 2))
        self.assertEqual(res.stdout, "{}")
        self.assertEqual(call_run.call_count, 2)
        sleep_call.assert_called_once_with(1)

        auth_err = subprocess.CalledProcessError(1, ("gh",), "", "HTTP 401 Unauthorized")
        with patch.object(runner, "run", side_effect=auth_err) as call_run, \
                patch.object(runner.time, "sleep") as sleep_call:
            with self.assertRaises(subprocess.CalledProcessError):
                runner.run_with_retry(Path.cwd(), "gh", "api", "user", delays=(1, 2))
        self.assertEqual(call_run.call_count, 1)
        sleep_call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
