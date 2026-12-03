#!/bin/sh
# SPDX-FileCopyrightText: 2026 yreidev 与贡献者（见 NOTICE）
# SPDX-License-Identifier: AGPL-3.0-only
# 复制或改写本文件须保留以上声明，并按 NOTICE 的署名条款注明出处：https://github.com/yreidev/workbuddy2api-panel

set -eu

mkdir -p /data/auths /data/panel
if [ ! -f /data/panel/config.json ]; then
  cp /app/config.maritime.json /data/panel/config.json
fi
chown -R app:app /data/auths /data/panel
cd /data/panel

exec su-exec app /app/wb2api -config /data/panel/config.json
