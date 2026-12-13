@echo off
rem Uruchamia lokalny PODGLAD rynku (co minute w sesji, wynik w podglad.json).
rem Wirtualne transakcje sklada GitHub Actions w chmurze, wiec dzialaja tez przy wylaczonym komputerze.
rem Zatrzymanie: stop_bot.bat
cd /d "%~dp0"
start "" pythonw paper_ibs.py --monitor
echo Podglad bota IBS uruchomiony w tle. Log: bot.log
