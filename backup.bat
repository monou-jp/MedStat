@echo off
rem タスクスケジューラで毎日実行すると backups\ に30世代残します
cd /d %~dp0
.venv\Scripts\python.exe run.py backup --keep 30
