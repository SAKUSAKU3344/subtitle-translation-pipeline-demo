@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "PYTHONPATH=%CD%\packages\core\src;%CD%\packages\agent\src;%PYTHONPATH%"
py -3.13 -c "from subtitle_pipeline_agent.cli import main; main()" %*
