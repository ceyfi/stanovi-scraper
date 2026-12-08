@echo off
schtasks /delete /tn "Stanovi scraper" /f
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Stanovi Telegram.cmd" >nul 2>&1
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Stanovi Telegram.vbs" >nul 2>&1
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*scraper.py*--listen*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
echo Automatsko pokretanje i Telegram listener su uklonjeni.
pause
