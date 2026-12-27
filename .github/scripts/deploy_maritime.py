# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request


API = "https://api.maritime.sh"
AGENT = "ea8f768d-d7a5-44ab-8aaa-c7bab5304e34"
REPOSITORY = "https://github.com/pjpjq/workbuddy2api-panel-maritime"
PUBLIC = f"https://{AGENT}.mtm.sh"
PUBLIC_USER_AGENT = "wb2api-maritime-deploy/1.0"


class DeploymentFailed(RuntimeError):
    pass


def api(endpoint, body=None):
    request = urllib.request.Request(
        API + endpoint,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + os.environ["MARITIME_TOKEN"],
                 "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=45) as response:
        return json.load(response)


def wait_deployment(deployment_id):
    deadline = time.monotonic() + 1200
    while time.monotonic() < deadline:
        try:
            records = api(f"/api/deploy/agent/{AGENT}")
        except (urllib.error.URLError, TimeoutError):
            time.sleep(10)
            continue
        record = next((item for item in records if item["id"] == deployment_id), None)
        if record and record["status"] in ("success", "completed"):
            return
        if record and record["status"] == "failed":
            raise DeploymentFailed(f"部署 {deployment_id} 已失败")
        time.sleep(10)
    raise TimeoutError(f"部署 {deployment_id} 尚未确认终态；保留原任务，不重复部署")


def running_version():
    code = (
        'import json,os,urllib.request; '
        'key=os.environ.get("WB2A_API_KEY") or json.load(open("/data/panel/config.json"))["api_key"]; '
        'request=urllib.request.Request("http://127.0.0.1:18789/panel/api/version",'
        'headers={"Authorization":"Bearer "+key}); '
        'print(json.load(urllib.request.urlopen(request,timeout=10))["version"])'
    )
    result = api(f"/api/agents/{AGENT}/exec", {"command": ["python3", "-c", code]})
    if result.get("exitCode") != 0:
        raise RuntimeError("无法读取运行版本，不据此触发重建")
    version = result["stdout"].strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise RuntimeError("运行版本格式异常")
    return version


def verify_public(expected):
    request = urllib.request.Request(
        PUBLIC + "/panel/api/version",
        headers={
            "Authorization": "Bearer " + os.environ["WORKBUDDY_API_KEY"],
            "User-Agent": PUBLIC_USER_AGENT,
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        version = json.load(response)["version"]
    if version != expected:
        raise RuntimeError(f"面板版本 {version} 与目标 {expected} 不一致")
    panel_request = urllib.request.Request(
        PUBLIC + "/panel/",
        headers={"User-Agent": PUBLIC_USER_AGENT},
    )
    with urllib.request.urlopen(panel_request, timeout=30) as response:
        html = response.read().decode()
    match = re.search(r'<script\b[^>]*\bsrc="(/panel/assets/[^"?]+\.js)"', html)
    if not match:
        raise RuntimeError("面板资源未按纯上游根路径 /panel/assets/ 输出")
    asset_request = urllib.request.Request(
        PUBLIC + match[1],
        headers={"User-Agent": PUBLIC_USER_AGENT},
    )
    with urllib.request.urlopen(asset_request, timeout=30) as response:
        script = response.read()
    if not script.strip():
        raise RuntimeError("面板前端入口脚本为空")


def deploy(source):
    result = api("/api/deploy", {"agentId": AGENT, **source})
    deployment_id = result["id"]
    print(f"等待部署 {deployment_id}", flush=True)
    wait_deployment(deployment_id)


def main(commit, expected):
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"\d+\.\d+\.\d+", expected):
        raise ValueError("提交或版本格式异常")
    if not os.environ.get("MARITIME_TOKEN") or not os.environ.get("WORKBUDDY_API_KEY"):
        raise RuntimeError("缺少自动部署凭据")
    agent = api(f"/api/agents/{AGENT}")
    if agent["id"] != AGENT or agent["githubRepo"].removesuffix(".git") != REPOSITORY:
        raise RuntimeError("现役服务或仓库与目标不一致")
    records = api(f"/api/deploy/agent/{AGENT}")
    for record in records:
        if record["status"] not in ("success", "completed", "failed"):
            wait_deployment(record["id"])
    agent = api(f"/api/agents/{AGENT}")
    actual = running_version()
    public_available = True
    try:
        verify_public(actual)
    except (urllib.error.URLError, TimeoutError, RuntimeError):
        public_available = False
    if actual == expected:
        if public_available:
            print(f"已是 v{expected}；面板 API 和静态资源验证通过，无需部署")
            return
        print("版本相同但 Maritime 适配验收失败，将重建本仓库适配版", flush=True)
    if tuple(map(int, actual.split("."))) > tuple(map(int, expected.split("."))):
        raise RuntimeError(f"现役 v{actual} 高于目标 v{expected}，拒绝降级")
    previous_image = agent["imageName"]
    try:
        deploy({"source": "github", "repoUrl": REPOSITORY, "branch": commit})
    except DeploymentFailed:
        deploy({"source": "docker", "imageName": previous_image})
        if public_available:
            verify_public(actual)
        elif running_version() != actual:
            raise RuntimeError("回滚后运行版本不一致") from None
        raise
    # 仅在指定部署已成功后验收；观测超时不启动另一次部署。
    for attempt in range(12):
        try:
            if running_version() != expected:
                raise RuntimeError("新程序版本尚未就绪")
            verify_public(expected)
            print(f"v{expected} 部署完成；运行版本、面板 API 和静态资源验证通过")
            return
        except (urllib.error.URLError, TimeoutError, RuntimeError):
            if attempt == 11:
                deploy({"source": "docker", "imageName": previous_image})
                if public_available:
                    verify_public(actual)
                elif running_version() != actual:
                    raise RuntimeError("回滚后运行版本不一致") from None
                raise RuntimeError("新版验收失败，已退回原镜像") from None
            time.sleep(5)


if __name__ == "__main__":
    main(*sys.argv[1:])
