@echo off
chcp 65001 >nul
title Podesavanje automatskog pokretanja
cd /d "%~dp0"

echo ===================================================
echo  Automatsko pokretanje scrapera svakog sata
echo  (ovaj racunar radi Halo Oglase i salje ih na sajt)
echo ===================================================
echo.

set "PYW="
for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW set "PYW=%%i"
if not defined PYW (
    echo GRESKA: pythonw.exe nije pronadjen. Da li je Python instaliran?
    pause
    exit /b 1
)
echo Python: %PYW%
echo Folder: %~dp0
echo.

REM Grana koju objavljuje sajt (Vercel). Lokalne izmene (npr. config.json) ostaju.
set "BRANCH=claude/twitter-access-messaging-anytjb"
echo Prebacujem na granu sa sajtom: %BRANCH%
git fetch origin %BRANCH%
if %errorlevel% neq 0 (
    echo GRESKA: git fetch nije uspeo. Proveri internet i GitHub pristup.
    pause
    exit /b 1
)
git checkout -B %BRANCH% origin/%BRANCH%
if %errorlevel% neq 0 (
    echo GRESKA: ne mogu da predjem na granu - verovatno lokalne izmene u fajlovima.
    echo Pokreni "git status" i posalji Claudeu sta pise.
    pause
    exit /b 1
)
git branch --set-upstream-to=origin/%BRANCH% >nul 2>&1
echo.

pip install -r requirements.txt --quiet

REM Svaki sat, u 5 minuta posle punog sata, bez prozora (pythonw).
schtasks /create /tn "Stanovi scraper" /tr "\"%PYW%\" \"%~dp0scraper.py\" --local" /sc hourly /mo 1 /st 08:05 /f
if %errorlevel% neq 0 (
    echo GRESKA pri pravljenju zadatka!
    pause
    exit /b 1
)

REM Telegram komande (/cena, /lokacije, /svi...) - listener u pozadini, bez prozora.
REM Pokrece se sam pri svakom paljenju racunara (Startup folder).
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
del "%STARTUP%\Stanovi Telegram.cmd" >nul 2>&1
REM .vbs pokrece listener potpuno skriveno (bez treptaja prozora pri paljenju)
> "%STARTUP%\Stanovi Telegram.vbs" (
    echo CreateObject^("WScript.Shell"^).Run """%PYW%"" ""%~dp0scraper.py"" --listen", 0, False
)
REM Ugasi stari listener (ako radi) i pokreni novi odmah
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*scraper.py*--listen*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
start "" "%PYW%" "%~dp0scraper.py" --listen
echo Telegram komande rade u pozadini (pali se sam sa racunarom).

echo.
echo Pokrecem prvi run odmah...
schtasks /run /tn "Stanovi scraper"
echo.
echo GOTOVO. Svakog sata: Halo oglasi na Telegram + na sajt
echo   https://stanovi-beograd.vercel.app
echo Ostale sajtove (4zida, City Expert, Nekretnine) radi cloud.
echo Log:     %~dp0scraper_log.txt  i  listener_log.txt
echo Ukloni:  ukloni_automatski.bat
pause
