# Usuwa bota IBS z autostartu Windows.
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Bot IBS.lnk'
if (Test-Path $lnk) { Remove-Item $lnk; Write-Host 'Autostart wylaczony.' } else { Write-Host 'Autostart nie byl wlaczony.' }
