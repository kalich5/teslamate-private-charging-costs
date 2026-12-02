#!/bin/sh
# Make the /data volume writable for the unprivileged app user, then drop
# root. A ./data folder created by root (e.g. with sudo) would otherwise be
# read-only for the app and saving the configuration would fail.
set -e
if [ "$(id -u)" = "0" ]; then
    mkdir -p /data
    chown -R 1000:1000 /data
    exec setpriv --reuid=1000 --regid=1000 --init-groups "$@"
fi
exec "$@"
