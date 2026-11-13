param(
    [Parameter(Mandatory=$true)][string]$PackageRoot,
    [string]$InstallRoot = (Join-Path $env:LOCALAPPDATA 'Programs\CryptoQuantSystem'),
    [string]$Version = '1.0.25',
    [Parameter(Mandatory=$true)][string]$ExistingWorkspace,
    [Parameter(Mandatory=$true)][string]$EnvFile,
    [Parameter(Mandatory=$true)][string]$DataStore,
    [string]$ResearchLocations = ''
)
$ErrorActionPreference = 'Stop'
$taskSource = (Resolve-Path -LiteralPath $PackageRoot).Path
if (-not (Test-Path -LiteralPath (Join-Path $taskSource 'CryptoQuantSystem.exe'))) { throw 'Application EXE missing' }
$taskTarget = Join-Path ([IO.Path]::GetFullPath($InstallRoot)) $Version
if (Test-Path -LiteralPath $taskTarget) { throw 'Version folder already exists; keep old versions and use a new version directory' }
New-Item -ItemType Directory -Force -Path $taskTarget | Out-Null
Copy-Item -LiteralPath (Join-Path $taskSource 'CryptoQuantSystem.exe') -Destination $taskTarget
Copy-Item -LiteralPath (Join-Path $taskSource '_internal') -Destination $taskTarget -Recurse
$taskSettings = Join-Path $taskTarget 'Settings'
New-Item -ItemType Directory -Force -Path $taskSettings | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $taskTarget 'Logs') | Out-Null
$taskConfig = @{
    env_file = $EnvFile
    history_file = (Join-Path $ExistingWorkspace 'config\demo_history.local.sqlite3')
    research_runs = (Join-Path $ExistingWorkspace 'research-runs')
    data_store = $DataStore
}
if ($ResearchLocations) {
    $taskConfig.research_locations = (Resolve-Path -LiteralPath $ResearchLocations).Path
}
$taskConfig | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $taskSettings 'desktop.json') -Encoding utf8
@'
量化交易系统

双击 CryptoQuantSystem.exe 启动。_internal 是程序运行依赖，请保留在主程序旁边。
Settings\desktop.json 只保存本机的数据和凭证文件路径，不含密钥。
Logs 保存启动错误；原账户、研究记录及数据仍在原路径。
更新时保留旧版本文件夹，不要删除原研究数据或账户账本。
'@ | Set-Content -LiteralPath (Join-Path $taskTarget '使用说明.txt') -Encoding utf8
Write-Output $taskTarget
