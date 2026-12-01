@echo off
title Upload to GitHub
REM Changed in Phase 1: this used to push straight to "main" (which goes live).
REM New work now arrives as a branch; use push-phase-branch.bat for that, and
REM changes go live only when you approve a merge into main.
cd /d "%~dp0"
echo.
echo This script no longer uploads to "main", because main goes live immediately.
echo.
echo  - To upload a phase branch Claude prepared: put the .bundle file in this folder
echo    and double-click push-phase-branch.bat.
echo  - To publish an approved phase: ask Claude to merge it, or merge the branch on GitHub.
echo.
pause
