@echo off
setlocal
cd /d "%~dp0"
py -3.13 subtitle_pipeline.py %*
pause
