# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

"""高频检查上游稳定版；仅在有新版且无活跃/冷却中任务时触发 GitHub Actions。"""

import argparse
import base64
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import sys

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import run_maritime_update as runner
import sync_upstream as sync


FORK_REPO = "pjpjq/workbuddy2api-panel-maritime"
WORKFLOW_FILE = "maritime-auto-update.yml"
ACTIVE_RUN_STATUSES = {"queued", "in_progress", "waiting", "pending", "requested"}
FAILURE_COOLDOWN_SECONDS = 3600
DEFAULT_LOCK_FILE = Path.home() / ".config/workbuddy2api-maritime-dispatch/dispatch.lock"


def parse_upstream_release(release):
    if not isinstance(release, dict):
        return None
    if release.get("draft") is not False or release.get("prerelease") is not False:
        return None
    tag = release.get("tag_name")
    try:
        return tag, sync.version(tag)
    except ValueError:
        return None


def parse_fork_upstream_state(content_response):
    if not isinstance(content_response, dict):
        raise ValueError("fork upstream.json 响应格式异常")
    encoded = content_response.get("content")
    if not isinstance(encoded, str) or not encoded.strip():
        raise ValueError("fork upstream.json 缺少 content 字段")
    decoded = base64.b64decode(encoded).decode("utf-8")
    state = json.loads(decoded)
    tag = state.get("tag")
    return tag, sync.version(tag)


def _parse_iso_utc(value):
    if not isinstance(value, str) or not value:
        return None
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def should_dispatch(upstream_release, fork_state, recent_runs, now_utc):
    parsed_upstream = parse_upstream_release(upstream_release)
    if parsed_upstream is None:
        return False, "上游 latest 非正式稳定版，跳过"
    upstream_tag, upstream_ver = parsed_upstream
    current_tag, current_ver = parse_fork_upstream_state(fork_state)
    if upstream_ver <= current_ver:
        return False, "已是最新稳定版 %s，无需触发" % current_tag

    runs = recent_runs if isinstance(recent_runs, list) else []
    for run in runs:
        if not isinstance(run, dict):
            continue
        status = run.get("status")
        if status in ACTIVE_RUN_STATUSES:
            return False, "已有活跃运行 %s (%s)，跳过重复触发" % (run.get("id"), status)

    completed = [r for r in runs if isinstance(r, dict) and r.get("status") == "completed"]
    if completed:
        latest = max(
            completed,
            key=lambda r: _parse_iso_utc(r.get("updated_at") or r.get("created_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
        )
        if latest.get("conclusion") == "failure":
            updated = _parse_iso_utc(latest.get("updated_at") or latest.get("created_at"))
            if updated is not None and (now_utc - updated).total_seconds() < FAILURE_COOLDOWN_SECONDS:
                return False, "上次运行 %s 失败未满冷却期，暂缓重触发" % latest.get("id")

    return True, "发现新版本 %s -> %s，触发自动更新" % (current_tag, upstream_tag)


def fetch_json(root, endpoint, env):
    result = runner.run_with_retry(root, "gh", "api", endpoint, capture_output=True, env=env)
    return json.loads(result.stdout)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="只检查并打印决策，不触发 workflow")
    parser.add_argument("--lock-file", type=Path, default=DEFAULT_LOCK_FILE, help="防重入锁文件路径")
    args = parser.parse_args(argv)

    args.lock_file.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    with args.lock_file.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("%s 已有检查任务运行，本次跳过" % stamp, flush=True)
            return 0

        env = os.environ.copy()
        env.setdefault("GIT_TERMINAL_PROMPT", "0")
        runner.configure_network_env(env)
        root = Path(__file__).resolve().parents[2]
        try:
            upstream_release = fetch_json(root, "repos/%s/releases/latest" % sync.UPSTREAM, env)
            fork_state = fetch_json(
                root,
                "repos/%s/contents/%s?ref=main" % (FORK_REPO, sync.STATE_FILE),
                env,
            )
            runs_payload = fetch_json(
                root,
                "repos/%s/actions/workflows/%s/runs?branch=main&per_page=10"
                % (FORK_REPO, WORKFLOW_FILE),
                env,
            )
            recent_runs = runs_payload.get("workflow_runs", []) if isinstance(runs_payload, dict) else []
            now_utc = datetime.now(timezone.utc)
            dispatch, reason = should_dispatch(upstream_release, fork_state, recent_runs, now_utc)
            if dispatch and not args.dry_run:
                runner.run_with_retry(
                    root,
                    "gh",
                    "workflow",
                    "run",
                    WORKFLOW_FILE,
                    "-R",
                    FORK_REPO,
                    "--ref",
                    "main",
                    capture_output=True,
                    env=env,
                )
                print("%s [DISPATCHED] %s" % (stamp, reason), flush=True)
            elif dispatch and args.dry_run:
                print("%s [DRY-RUN] %s" % (stamp, reason), flush=True)
            else:
                print("%s [SKIP] %s" % (stamp, reason), flush=True)
            return 0
        except Exception as error:
            print("%s [ERROR] 检查或触发失败：%s" % (stamp, error), file=sys.stderr, flush=True)
            return 1


if __name__ == "__main__":
    sys.exit(main())
