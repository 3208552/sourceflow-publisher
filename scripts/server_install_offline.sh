#!/usr/bin/env bash
set -euo pipefail

APP_DIR="/opt/sourceflow-publisher"
SERVICE_NAME="sourceflow-publisher"
ARCHIVE_PATH="${1:-/tmp/sourceflow-publisher-offline.zip}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root"
  exit 1
fi

if [[ ! -f "${ARCHIVE_PATH}" ]]; then
  echo "Archive not found: ${ARCHIVE_PATH}"
  exit 1
fi

mkdir -p "${APP_DIR}"
rm -rf "${APP_DIR:?}"/*

python3 - <<PY
from pathlib import Path
from zipfile import ZipFile

archive = Path("${ARCHIVE_PATH}")
target = Path("${APP_DIR}")
with ZipFile(archive) as zf:
    zf.extractall(target)
print(f"Extracted {archive} -> {target}")
PY

rm -rf "${APP_DIR}/vendor"
mkdir -p "${APP_DIR}/vendor"

python3 - "${APP_DIR}/wheelhouse-linux" \
  install \
  --no-index \
  --find-links "${APP_DIR}/wheelhouse-linux" \
  --target "${APP_DIR}/vendor" \
  -r "${APP_DIR}/requirements.server.txt" <<'PY'
import pathlib
import sys

wheelhouse = pathlib.Path(sys.argv[1])
pip_wheel = next(wheelhouse.glob("pip-*.whl"), None)
if pip_wheel is None:
    raise SystemExit("pip wheel not found in wheelhouse")

sys.path.insert(0, str(pip_wheel))
from pip._internal.cli.main import main as pip_main

raise SystemExit(pip_main(sys.argv[2:]))
PY

cat >"/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=SourceFlow Publisher Backend
After=network.target

[Service]
Type=simple
User=ubuntu
Group=ubuntu
WorkingDirectory=${APP_DIR}
Environment=PYTHONPATH=${APP_DIR}/vendor
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 ${APP_DIR}/main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

chown -R ubuntu:ubuntu "${APP_DIR}"
systemctl daemon-reload
systemctl enable "${SERVICE_NAME}"
systemctl restart "${SERVICE_NAME}"
systemctl status "${SERVICE_NAME}" --no-pager || true
