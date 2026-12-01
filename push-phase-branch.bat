@echo off
title Upload a phase branch to GitHub
REM Uploads the branch inside a .bundle file Claude gave you. It works in a
REM temporary copy, so this folder (and your data) is never changed, and it
REM refuses to touch "main". Nothing goes live: Vercel only builds a preview.
cd /d "%~dp0"
echo.
where git >nul 2>nul
if errorlevel 1 (
  echo Git is not installed. Install it from https://git-scm.com/download/win ^(accept the defaults^), then try again.
  pause
  exit /b 1
)
set "BUNDLE="
for %%f in (*.bundle) do set "BUNDLE=%%f"
if not defined BUNDLE (
  echo No .bundle file in this folder. Save the file Claude sent you into this folder first.
  pause
  exit /b 1
)
set "REF="
for /f "tokens=2" %%b in ('git bundle list-heads "%BUNDLE%"') do set "REF=%%b"
if not defined REF goto failed
set "BRANCH=%REF:refs/heads/=%"
if /i "%BRANCH%"=="main" (
  echo This file would change main, which only happens after you approve. Stopped.
  pause
  exit /b 1
)
set "WORK=%TEMP%\rehub-upload-%RANDOM%%RANDOM%"
echo Step 1 of 3: getting a fresh copy from GitHub...
git clone --quiet https://github.com/coopernickworks12-prog/RE-Lead-Gen.git "%WORK%"
if errorlevel 1 goto failed
echo Step 2 of 3: adding branch %BRANCH%...
git -C "%WORK%" fetch --quiet "%CD%\%BUNDLE%" "%REF%:%REF%"
if errorlevel 1 goto failed
echo Step 3 of 3: uploading branch %BRANCH% (a browser window may open - sign in to GitHub and approve it)...
git -C "%WORK%" push -u origin "%BRANCH%"
if errorlevel 1 goto failed
rmdir /s /q "%WORK%" >nul 2>nul
del "%BUNDLE%"
echo.
echo Done! Branch %BRANCH% is on GitHub. Vercel builds a preview in about a minute.
echo Go back to Claude and say "pushed".
pause
exit /b 0
:failed
echo.
echo Something went wrong. Take a screenshot of this window and send it to Claude.
pause
exit /b 1
