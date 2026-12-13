# Dodaje bota IBS do autostartu Windows (skrot w folderze Autostart biezacego uzytkownika).
# Usuniecie: autostart_wylacz.ps1 albo recznie skrot "Bot IBS" z shell:startup
$startup = [Environment]::GetFolderPath('Startup')
$lnk = Join-Path $startup 'Bot IBS.lnk'
$sh = New-Object -ComObject WScript.Shell
$s = $sh.CreateShortcut($lnk)
$s.TargetPath = Join-Path $PSScriptRoot 'start_bot.bat'
$s.WorkingDirectory = $PSScriptRoot
$s.WindowStyle = 7
$s.Description = 'Bot IBS - paper trading 24/7 (bez prawdziwych zlecen)'
$s.Save()
Write-Host "Autostart wlaczony: $lnk"
