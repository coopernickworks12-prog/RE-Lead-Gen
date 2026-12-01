@echo off
REM Double-click to put the Real Estate Hub online (Vercel project "re-lead-gen" in My Space).
cd /d "%~dp0"
where npx >nul 2>nul
if errorlevel 1 (
  echo.
  echo Node.js is not installed yet.
  echo Download the LTS version from https://nodejs.org , install it, then double-click this file again.
  echo.
  pause
  exit /b 1
)
echo Step 1 of 3: signing in to Vercel (a browser window may open - approve it there)...
call npx --yes vercel@latest whoami >nul 2>nul
if errorlevel 1 call npx --yes vercel@latest login
echo.
echo Step 2 of 3: connecting this folder to your "re-lead-gen" project...
call npx --yes vercel@latest link --yes --project re-lead-gen --scope lootlens
if errorlevel 1 goto failed
echo.
echo Step 3 of 3: uploading and deploying (takes a minute or two)...
call npx --yes vercel@latest deploy --prod --scope lootlens
if errorlevel 1 goto failed
echo.
echo Done! Go back to Claude and say "deployed".
pause
exit /b 0
:failed
echo.
echo Something went wrong. Take a screenshot of this window and show it to Claude.
pause
exit /b 1
