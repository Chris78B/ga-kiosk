#!/bin/bash
# Compatibility entry point for the root-owned 5.7 update job.
set -euo pipefail
if [[ ${EUID} -eq 0 ]]; then
    exec /usr/local/sbin/groupalarm-maintenance.py update --auto
fi
exec sudo -n /usr/bin/systemctl start --no-block groupalarm-auto-update.service
