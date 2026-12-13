@echo off
rem Zatrzymuje bota IBS uruchomionego przez start_bot.bat
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | Where-Object { $_.CommandLine -like '*paper_ibs.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId; Write-Host ('Zatrzymano bota, PID ' + $_.ProcessId) }"
