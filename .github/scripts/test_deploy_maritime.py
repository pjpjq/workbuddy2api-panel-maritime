# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

import os
import unittest
import urllib.error
from unittest.mock import call, patch

import deploy_maritime as deploy


class DeploymentTests(unittest.TestCase):
    def test_waits_for_requested_id(self):
        with patch.object(deploy, "api", side_effect=[
            [{"id": "other", "status": "success"}, {"id": "target", "status": "pending"}],
            [{"id": "target", "status": "success"}],
        ]) as api, patch.object(deploy.time, "sleep"):
            deploy.wait_deployment("target")
        self.assertEqual(api.call_count, 2)

    def test_read_timeout_repolls_same_deployment(self):
        with patch.object(deploy, "api", side_effect=[
            urllib.error.URLError("timeout"), [{"id": "target", "status": "completed"}],
        ]) as api, patch.object(deploy.time, "sleep"):
            deploy.wait_deployment("target")
        self.assertEqual(api.call_args_list, [call(f"/api/deploy/agent/{deploy.AGENT}")] * 2)

    def test_terminal_failure_is_distinct_from_timeout(self):
        with patch.object(deploy, "api", return_value=[{"id": "target", "status": "failed"}]):
            with self.assertRaises(deploy.DeploymentFailed):
                deploy.wait_deployment("target")
        with patch.object(deploy, "api", return_value=[{"id": "target", "status": "pending"}]), \
                patch.object(deploy.time, "monotonic", side_effect=[0, 0, 1201]), \
                patch.object(deploy.time, "sleep"):
            with self.assertRaises(TimeoutError):
                deploy.wait_deployment("target")

    def run_main(self, actual, deployment_error=None):
        agent = {"id": deploy.AGENT, "githubRepo": deploy.REPOSITORY, "imageName": "old"}
        fresh = {**agent, "imageName": "current"}
        effects = None if deployment_error is None else [deployment_error, None]
        with patch.dict(os.environ, {"MARITIME_TOKEN": "test", "WORKBUDDY_API_KEY": "test"}), \
                patch.object(deploy, "api", side_effect=[agent, [], fresh]), \
                patch.object(deploy, "running_version", side_effect=[actual, "1.15.3"]), \
                patch.object(deploy, "verify_public") as verify, \
                patch.object(deploy, "deploy", side_effect=effects) as launch:
            try:
                deploy.main("a" * 40, "1.15.3")
            except (TimeoutError, deploy.DeploymentFailed, RuntimeError) as error:
                return launch.call_args_list, verify.call_args_list, error
            return launch.call_args_list, verify.call_args_list, None

    def test_same_version_verifies_without_redeploy(self):
        launches, checks, error = self.run_main("1.15.3")
        self.assertEqual(launches, [])
        self.assertEqual(checks, [call("1.15.3")])
        self.assertIsNone(error)

    def test_observation_timeout_never_reposts_or_rolls_back(self):
        launches, _, error = self.run_main("1.15.1", TimeoutError())
        self.assertEqual(len(launches), 1)
        self.assertEqual(launches[0].args[0]["source"], "github")
        self.assertIsInstance(error, TimeoutError)

    def test_failure_rolls_back_to_refreshed_image(self):
        launches, checks, error = self.run_main("1.15.1", deploy.DeploymentFailed())
        self.assertEqual(launches[-1], call({"source": "docker", "imageName": "current"}))
        self.assertEqual(checks, [call("1.15.1"), call("1.15.1")])
        self.assertIsInstance(error, deploy.DeploymentFailed)

    def test_refuses_runtime_downgrade(self):
        launches, _, error = self.run_main("1.16.0")
        self.assertEqual(launches, [])
        self.assertIsInstance(error, RuntimeError)

    def test_same_version_repairs_missing_maritime_adaptation(self):
        agent = {"id": deploy.AGENT, "githubRepo": deploy.REPOSITORY, "imageName": "old"}
        with patch.dict(os.environ, {"MARITIME_TOKEN": "test", "WORKBUDDY_API_KEY": "test"}), \
                patch.object(deploy, "api", side_effect=[agent, [], agent]), \
                patch.object(deploy, "running_version", return_value="1.15.3"), \
                patch.object(deploy, "verify_public", side_effect=[RuntimeError("missing adaptation"), None]), \
                patch.object(deploy, "deploy") as launch:
            deploy.main("a" * 40, "1.15.3")
        self.assertEqual(launch.call_count, 1)

    def test_verify_public_uses_mtm_subdomain_bearer_and_upstream_assets(self):
        class FakeResp:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return self.body

        seen = []

        def fake_urlopen(req, timeout=30):
            seen.append((req.full_url, dict(req.header_items())))
            if req.full_url.endswith("/panel/api/version"):
                return FakeResp(b'{"version":"1.16.1"}')
            if req.full_url.endswith("/panel/"):
                return FakeResp(b'<script type="module" src="/panel/assets/app.js"></script>')
            if req.full_url.endswith("/panel/assets/app.js"):
                return FakeResp(b"console.log('ok')")
            raise AssertionError(req.full_url)

        with patch.dict(os.environ, {"WORKBUDDY_API_KEY": "secret-key"}), \
                patch.object(deploy.urllib.request, "urlopen", side_effect=fake_urlopen):
            deploy.verify_public("1.16.1")
        self.assertEqual(seen[0][0], f"https://{deploy.AGENT}.mtm.sh/panel/api/version")
        self.assertEqual(seen[0][1]["Authorization"], "Bearer secret-key")
        self.assertEqual(seen[0][1]["User-agent"], deploy.PUBLIC_USER_AGENT)
        self.assertEqual(seen[2][0], f"https://{deploy.AGENT}.mtm.sh/panel/assets/app.js")


if __name__ == "__main__":
    unittest.main()
