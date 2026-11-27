#!/bin/sh
set -eu

mkdir -p /data/auths /data/panel
if [ ! -f /data/panel/config.json ]; then
  cp /app/config.maritime.json /data/panel/config.json
fi
chown -R app:app /data/auths /data/panel
cd /data/panel

exec su-exec app /app/wb2api -config /data/panel/config.json
