# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

"""macminim2 的 cron 入口；沿用稳定版合并、签名发布和部署验收。"""

from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

import deploy_maritime as deploy
import sync_upstream as sync


API_RETRY_DELAYS = (2, 4)


def _proxy_reachable(proxy_url, timeout=1.0):
    parsed = urllib.parse.urlsplit(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    if not parsed.hostname or not parsed.port:
        return False
    try:
        with socket.create_connection((parsed.hostname, parsed.port), timeout=timeout):
            return True
    except OSError:
        return False


def configure_network_env(env):
    """继承存活的本机系统代理（供 cron 中的 git/gh/go/npm 使用）并固定 Git 为 HTTP/1.1。"""
    proxies = urllib.request.getproxies()
    inherited = False
    for scheme in ("http", "https"):
        upper = f"{scheme.upper()}_PROXY"
        lower = f"{scheme}_proxy"
        if env.get(upper) or env.get(lower):
            continue
        candidate = proxies.get(scheme)
        if candidate and _proxy_reachable(candidate):
            env[upper] = candidate
            env[lower] = candidate
            inherited = True
    if inherited:
        for key in ("NO_PROXY", "no_proxy"):
            if not env.get(key):
                env[key] = "127.0.0.1,localhost"

    count = int(env.get("GIT_CONFIG_COUNT") or "0")
    existing_keys = {env.get(f"GIT_CONFIG_KEY_{i}", "").lower() for i in range(count)}
    if "http.version" not in existing_keys:
        env[f"GIT_CONFIG_KEY_{count}"] = "http.version"
        env[f"GIT_CONFIG_VALUE_{count}"] = "HTTP/1.1"
        env["GIT_CONFIG_COUNT"] = str(count + 1)


def run(root, *args, input=None, capture_output=False, env=None):
    with subprocess.Popen(args, cwd=root, text=True, env=env, start_new_session=True,
                          stdin=subprocess.PIPE if input is not None else None,
                          stdout=subprocess.PIPE if capture_output else None,
                          stderr=subprocess.PIPE if capture_output else None) as process:
        try:
            stdout, stderr = process.communicate(input, timeout=1200)
        except BaseException:
            # 超时或中断时同时回收 npm/Go 派生的子进程。
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
        if process.returncode:
            raise subprocess.CalledProcessError(process.returncode, args, stdout, stderr)
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)


def run_with_retry(root, *args, delays=API_RETRY_DELAYS, **kwargs):
    for attempt in range(len(delays) + 1):
        try:
            return run(root, *args, **kwargs)
        except subprocess.CalledProcessError as error:
            detail = f"{error.stderr or ''}\n{error.stdout or ''}"
            if attempt >= len(delays) or not sync.is_transient_network_error(detail):
                raise
            time.sleep(delays[attempt])


def update(root, temporary):
    release = json.loads(run_with_retry(root, "gh", "api", f"repos/{sync.UPSTREAM}/releases/latest",
                                        capture_output=True).stdout)
    changed, tag = sync.prepare(root, release)
    commit = sync.git(root, "rev-parse", "HEAD").decode().strip()
    if changed:
        run(root, sys.executable, "-m", "unittest", "discover", "-s", ".github/scripts",
            "-p", "test_*.py")
        run(root / "web", "npm", "ci", "--no-audit", "--no-fund", "--engine-strict")
        run(root / "web", "npm", "run", "build")
        run(root, "go", "vet", "./...")
        run(root, "go", "test", "-p", "2", "-count=1", "-timeout=180s", "./...")
        run(root / "third_party/req", "go", "test", "-p", "2", "./...")
        output = temporary / "bin"
        output.mkdir()
        run(root, "go", "build", "-trimpath", "-ldflags=-s -w", "-o", str(output),
            "./cmd/server", "./cmd/signin", "./cmd/login", "./cmd/credit",
            env={**os.environ, "CGO_ENABLED": "0", "GOOS": "linux", "GOARCH": "amd64"})
        payload = sync.commit_input(root, "pjpjq/workbuddy2api-panel-maritime", "main",
                                    f"chore(upstream): 同步稳定版 {tag}")
        published = json.loads(run(root, "gh", "api", "graphql", "--input", "-",
                                   input=json.dumps(payload), capture_output=True).stdout)
        result = published["data"]["createCommitOnBranch"]["commit"]
        if result["signature"]["isValid"] is not True:
            raise RuntimeError("GitHub 提交签名未通过验证")
        commit = result["oid"]
        sync.git_fetch(root, "origin", "main")
        if sync.git(root, "rev-parse", "FETCH_HEAD").decode().strip() != commit:
            raise RuntimeError("远端 main 与签名提交不一致，不部署")
    deploy.main(commit, tag[1:])
    return tag


def main():
    os.umask(0o077)
    state = Path.home() / ".local/state/workbuddy2api-maritime"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / "update.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("已有更新任务运行，本次跳过", flush=True)
            return 0
        started = datetime.now(timezone.utc).isoformat()
        print(f"{started} 开始检查上游稳定版", flush=True)
        try:
            config = Path.home() / ".config/workbuddy2api-maritime/updater.json"
            if config.stat().st_mode & 0o077:
                raise RuntimeError("更新凭据必须仅当前用户可读写（0600）")
            credentials = json.loads(config.read_text())
            for name in ("GH_TOKEN", "MARITIME_TOKEN", "WORKBUDDY_API_KEY"):
                if not isinstance(credentials.get(name), str) or not credentials[name]:
                    raise RuntimeError(f"缺少凭据 {name}")
                os.environ[name] = credentials[name]
            os.environ.update({
                "PATH": str(Path.home() / ".local/share/workbuddy2api-maritime/node/bin")
                        + ":/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                "GOMAXPROCS": "2", "GOMEMLIMIT": "1GiB", "GOTOOLCHAIN": "auto",
                "NODE_OPTIONS": "--max-old-space-size=1024", "PYTHONDONTWRITEBYTECODE": "1",
                "GIT_TERMINAL_PROMPT": "0",
            })
            configure_network_env(os.environ)
            repository = Path(__file__).resolve().parents[2]
            origin = sync.git(repository, "remote", "get-url", "origin").decode().strip()
            if origin.removesuffix(".git") != deploy.REPOSITORY:
                raise RuntimeError("本机仓库与现役服务不一致")
            account = json.loads(run_with_retry(repository, "gh", "api", "user",
                                                capture_output=True).stdout)
            if account["login"].lower() != "pjpjq":
                raise RuntimeError("GitHub 凭据不是目标仓库账号")
            sync.git_fetch(repository, "origin", "main")
            with tempfile.TemporaryDirectory(prefix="run-", dir=state) as directory:
                temporary = Path(directory)
                root = temporary / "source"
                sync.git(repository, "worktree", "add", "--detach", str(root), "origin/main")
                try:
                    tag = update(root, temporary)
                finally:
                    sync.git(repository, "worktree", "remove", "--force", str(root))
            result = {"started": started, "finished": datetime.now(timezone.utc).isoformat(),
                      "status": "success", "version": tag}
        except (Exception, KeyboardInterrupt) as error:
            result = {"started": started, "finished": datetime.now(timezone.utc).isoformat(),
                      "status": "failure", "error": str(error)}
            print(f"更新失败：{error}", file=sys.stderr, flush=True)
        (state / "last_run.json").write_text(json.dumps(result, ensure_ascii=False) + "\n")
        print(json.dumps(result, ensure_ascii=False), flush=True)
        return 0 if result["status"] == "success" else 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    sys.exit(main())
