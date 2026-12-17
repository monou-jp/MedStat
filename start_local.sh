#!/bin/sh
# MedStat 担当者PCモード（macOS / Linux）。初回は .venv を作って依存ライブラリを入れます。
set -e
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "初回セットアップ中です（数分かかります）..."
  python3 -m venv .venv
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  .venv/bin/python -m pip install -r requirements.txt
fi
exec .venv/bin/python run.py local "$@"
