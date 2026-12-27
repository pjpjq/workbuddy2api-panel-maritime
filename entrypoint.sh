#!/bin/sh
# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

set -eu

mkdir -p /data/auths /data/panel
chown -R app:app /data/auths /data/panel
cd /data/panel

export WB2A_LISTEN="${WB2A_LISTEN:-:18789}"
export WB2A_AUTH_DIR="${WB2A_AUTH_DIR:-/data/auths}"
export WB2A_STATE_FILE="${WB2A_STATE_FILE:-/data/panel/state.json}"

exec su-exec app /app/wb2api -config /data/panel/config.json
