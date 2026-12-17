#!/bin/sh
# MedStat サーバーモード（macOS / Linux）。院内LANで共有する場合に使います。
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "初回セットアップ中です（数分かかります）..."
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  .venv/bin/python -m pip install -r requirements.txt
fi
exec .venv/bin/python run.py server "$@"
