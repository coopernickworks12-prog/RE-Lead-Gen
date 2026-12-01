@echo off
title Upload Real Estate Hub to GitHub
cd /d "%~dp0"
echo.
where git >nul 2>nul
if errorlevel 1 (
  echo Git is not installed on this computer.
  echo Install it from https://git-scm.com/download/win ^(accept the defaults^), then double-click this file again.
  echo.
  pause
  exit /b 1
)
echo Step 1 of 3: preparing the folder...
if not exist ".git" git init -b main >nul
git config user.name >nul 2>nul || git config user.name "coopernickworks12-prog"
git config user.email >nul 2>nul || git config user.email "coopernickworks12-prog@users.noreply.github.com"
git remote remove origin >nul 2>nul
git remote add origin https://github.com/coopernickworks12-prog/RE-Lead-Gen.git
git branch -M main
echo Step 2 of 3: saving the current version...
git add -A
git commit -q -m "Real Estate Hub" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -m "Claude-Session: https://claude.ai/code/session_015byhC6QS816gsSprVRmtJ3" 2>nul
echo Step 3 of 3: uploading to GitHub (a browser window may open - sign in to GitHub and approve it)...
git push -u origin main
if errorlevel 1 (
  echo GitHub already had files in it. Merging them with yours...
  git pull --no-rebase --allow-unrelated-histories -X ours --no-edit origin main
  git push -u origin main
)
if errorlevel 1 (
  echo.
  echo Something went wrong. Take a screenshot of this window and send it to Claude.
) else (
  echo.
  echo Done! Your code is on GitHub. Go back to Claude and say "pushed".
)
echo.
pause
