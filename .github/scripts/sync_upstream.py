# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

"""把固定上游的稳定版本三方合并到 fork，或生成 GitHub 签名提交请求。"""

import argparse
import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


UPSTREAM = "yreidev/workbuddy2api-panel"
UPSTREAM_URL = f"https://github.com/{UPSTREAM}.git"
STATE_FILE = ".github/upstream.json"
FETCH_RETRY_DELAYS = (2, 4)
TRANSIENT_NETWORK_MARKERS = (
    "unable to access",
    "http2",
    "timed out",
    "timeout",
    "connection reset",
    "early eof",
    "unexpected eof",
    "expected flush",
    "invalid index-pack",
    "ssl",
    "tls",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    "temporarily unavailable",
    "could not resolve",
)


def is_transient_network_error(message):
    lowered = (message or "").lower()
    return any(marker in lowered for marker in TRANSIENT_NETWORK_MARKERS)


def git(root, *args, input=None):
    result = subprocess.run(
        ["git", "-C", str(root), *args], input=input, capture_output=True
    )
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", errors="replace").strip())
    return result.stdout


def git_fetch(root, *args, delays=FETCH_RETRY_DELAYS):
    for attempt in range(len(delays) + 1):
        try:
            return git(root, "fetch", *args)
        except ValueError as error:
            if attempt >= len(delays) or not is_transient_network_error(str(error)):
                raise
            time.sleep(delays[attempt])


def version(tag):
    if not isinstance(tag, str) or not re.fullmatch(
        r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", tag
    ):
        raise ValueError(f"不是稳定语义版本：{tag!r}")
    return tuple(int(part) for part in tag[1:].split("."))


def check_app_version(root, tag):
    source = (root / "cmd/server/main.go").read_text(encoding="utf-8")
    matches = re.findall(r'^const appVersion = "([^"]+)"\s*$', source, re.MULTILINE)
    if matches != [tag[1:]]:
        raise ValueError(f"cmd/server/main.go 的 appVersion 与 {tag} 不一致")


def prepare(root, release):
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("prepare 必须从干净工作区开始")
    state = json.loads((root / STATE_FILE).read_text(encoding="utf-8"))
    if state.get("repository") != UPSTREAM:
        raise ValueError("upstream.json 的仓库不是固定上游")
    base = state.get("commit", "")
    if not isinstance(base, str) or not re.fullmatch(r"[0-9a-f]{40}", base):
        raise ValueError("upstream.json 的 commit 必须是完整 SHA")
    current_version = version(state.get("tag"))
    check_app_version(root, state["tag"])
    if release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("只接受非 draft、非 prerelease 的正式发布")
    tag = release.get("tag_name")
    target_version = version(tag)
    if target_version < current_version:
        raise ValueError(f"拒绝降级：{state['tag']} → {tag}")
    if target_version == current_version:
        return False, tag

    git_fetch(root, "--no-tags", UPSTREAM_URL, base)
    git_fetch(root, "--no-tags", UPSTREAM_URL, f"refs/tags/{tag}")
    target = git(root, "rev-parse", "--verify", "FETCH_HEAD^{commit}").decode().strip()
    git(root, "merge-base", "--is-ancestor", base, target)
    patch = git(root, "diff", "--binary", base, target, "--", ".", ":!.github")
    if patch:
        git(root, "apply", "--3way", "--index", input=patch)
    check_app_version(root, tag)
    state = {"repository": UPSTREAM, "tag": tag, "commit": target}
    (root / STATE_FILE).write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    git(root, "add", "--", STATE_FILE)
    return True, tag


def commit_input(root, repository, branch, headline):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository):
        raise ValueError("仓库名必须是 owner/repository")
    git(root, "check-ref-format", "--branch", branch)
    if not headline.strip() or "\n" in headline or "\r" in headline:
        raise ValueError("提交标题必须是非空单行")
    head = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if git(root, "ls-files", "--unmerged", "-z"):
        raise ValueError("索引中仍有冲突")
    entries = git(
        root, "diff", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z", head
    ).split(b"\0")
    additions = []
    deletions = []
    for index in range(0, len(entries) - 1, 2):
        metadata, file_path = entries[index:index + 2]
        old_mode, new_mode, _, new_oid, status = metadata.decode().split()
        old_mode = old_mode.removeprefix(":")
        file_path = file_path.decode("utf-8")
        if status == "D":
            deletions.append({"path": file_path})
            continue
        if status not in {"A", "M"} or new_mode not in {"100644", "100755"}:
            raise ValueError(f"GitHub 提交接口不能准确表示该文件类型：{file_path}")
        if (status == "A" and new_mode != "100644") or (
            status == "M" and old_mode != new_mode
        ):
            raise ValueError(f"GitHub 提交接口不能准确表示文件模式变化：{file_path}")
        contents = git(root, "cat-file", "blob", new_oid)
        additions.append({
            "path": file_path,
            "contents": base64.b64encode(contents).decode("ascii"),
        })
    if not additions and not deletions:
        raise ValueError("没有暂存的修改")
    return {
        "query": (
            "mutation($input: CreateCommitOnBranchInput!) { "
            "createCommitOnBranch(input: $input) { commit { oid signature { isValid } } } }"
        ),
        "variables": {"input": {
            "branch": {"repositoryNameWithOwner": repository, "branchName": branch},
            "expectedHeadOid": head,
            "message": {"headline": headline},
            "fileChanges": {"additions": additions, "deletions": deletions},
        }},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_parser = commands.add_parser("prepare")
    prepare_parser.add_argument("release_json", type=Path)
    commit_parser = commands.add_parser("commit-input")
    commit_parser.add_argument("repository")
    commit_parser.add_argument("branch")
    commit_parser.add_argument("headline")
    args = parser.parse_args()
    try:
        root = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").decode().strip())
        if args.command == "prepare":
            release = json.loads(args.release_json.read_text(encoding="utf-8"))
            changed, tag = prepare(root, release)
            output = f"changed={str(changed).lower()}\ntag={tag}\n"
            print(output, end="")
            if os.environ.get("GITHUB_OUTPUT"):
                with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as stream:
                    stream.write(output)
        else:
            print(json.dumps(commit_input(root, args.repository, args.branch, args.headline)))
    except (OSError, ValueError, TypeError) as error:
        print(f"同步失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
