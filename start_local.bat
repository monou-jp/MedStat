@echo off
chcp 65001 > nul
cd /d %~dp0
echo MedStat 担当者PCモード（この PC だけで使う）
if not exist .venv\Scripts\python.exe (
  echo 初回セットアップ中です（数分かかります）...
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python.exe -m pip install --upgrade pip > nul
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
.venv\Scripts\python.exe run.py local
pause
