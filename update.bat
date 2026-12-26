@echo off
title AI Fund - Update and Restart Services
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\windows\update.ps1"
pause
