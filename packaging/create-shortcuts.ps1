param([Parameter(Mandatory=$true)][string]$InstallFolder)
$ErrorActionPreference = 'Stop'
$taskRoot = (Resolve-Path -LiteralPath $InstallFolder).Path
$taskExe = Join-Path $taskRoot 'CryptoQuantSystem.exe'
if (-not (Test-Path -LiteralPath $taskExe)) { throw 'Application EXE missing' }
$taskShell = New-Object -ComObject WScript.Shell
$taskDesktop = [Environment]::GetFolderPath('Desktop')
$taskMenu = Join-Path ([Environment]::GetFolderPath('Programs')) '量化交易系统'
$taskBackup = Join-Path $taskRoot 'Settings\shortcut-backup'
New-Item -ItemType Directory -Force -Path $taskMenu,$taskBackup | Out-Null
foreach ($taskItem in @(
    @('自动化交易.lnk','--page okx_trading'),
    @('量化系统.lnk','')
)) {
    $taskPath = Join-Path $taskDesktop $taskItem[0]
    $taskOld = Join-Path $taskBackup $taskItem[0]
    if ((Test-Path -LiteralPath $taskPath) -and -not (Test-Path -LiteralPath $taskOld)) {
        Copy-Item -LiteralPath $taskPath -Destination $taskOld
    }
    $taskLink = $taskShell.CreateShortcut($taskPath)
    $taskLink.TargetPath = $taskExe
    $taskLink.WorkingDirectory = $taskRoot
    $taskLink.Arguments = $taskItem[1]
    $taskLink.IconLocation = "$taskExe,0"
    $taskLink.Description = '量化交易系统 · 独立Windows应用'
    $taskLink.Save()
}
$taskObsolete = Join-Path $taskDesktop '转达板.lnk'
if (Test-Path -LiteralPath $taskObsolete) {
    $taskArchived = Join-Path $taskBackup '转达板.lnk'
    if (-not (Test-Path -LiteralPath $taskArchived)) { Copy-Item -LiteralPath $taskObsolete -Destination $taskArchived }
    Remove-Item -LiteralPath $taskObsolete
}
$taskLink = $taskShell.CreateShortcut((Join-Path $taskMenu '量化交易系统.lnk'))
$taskLink.TargetPath = $taskExe
$taskLink.WorkingDirectory = $taskRoot
$taskLink.IconLocation = "$taskExe,0"
$taskLink.Save()
$taskLink = $taskShell.CreateShortcut((Join-Path $taskMenu '打开应用文件夹.lnk'))
$taskLink.TargetPath = Join-Path $env:WINDIR 'explorer.exe'
$taskLink.Arguments = '"'+$taskRoot+'"'
$taskLink.Save()
Write-Output $taskExe
