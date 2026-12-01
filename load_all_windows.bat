@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Initial load to Supabase
if not exist keys.txt (
  echo Create keys.txt next to this file with two lines:
  echo SUPABASE_URL=https://xxxx.supabase.co
  echo SUPABASE_SERVICE_KEY=your-service-role-key
  echo Keep this file private - it is a password to your database.
  pause & exit /b 1
)
for /f "usebackq tokens=1,* delims==" %%a in ("keys.txt") do set "%%a=%%b"
set PY=
py -3 --version >nul 2>&1 && set PY=py -3
if not defined PY ( python --version >nul 2>&1 && set PY=python )
if not defined PY ( echo Python is not installed - see python.org & pause & exit /b 1 )
echo Loading all settlements into your database. This takes many hours; you can stop and run again - it resumes.
%PY% worker\sync.py --all
pause
