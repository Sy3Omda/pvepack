#requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$reportPath = Join-Path $env:WINDIR 'Temp\pvepack-windows-update.json'

$policy = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate'
$au = Join-Path $policy 'AU'
New-Item -ItemType Directory -Force -Path $au | Out-Null
New-ItemProperty -Path $policy -Name 'ExcludeWUDriversInQualityUpdate' -PropertyType DWord -Value 1 -Force | Out-Null
New-ItemProperty -Path $policy -Name 'ProductVersion' -PropertyType String -Value 'Windows 10' -Force | Out-Null
New-ItemProperty -Path $policy -Name 'TargetReleaseVersion' -PropertyType DWord -Value 1 -Force | Out-Null
New-ItemProperty -Path $policy -Name 'TargetReleaseVersionInfo' -PropertyType String -Value '21H2' -Force | Out-Null
New-ItemProperty -Path $au -Name 'NoAutoUpdate' -PropertyType DWord -Value 0 -Force | Out-Null
New-ItemProperty -Path $au -Name 'AUOptions' -PropertyType DWord -Value 4 -Force | Out-Null
New-ItemProperty -Path $au -Name 'ScheduledInstallDay' -PropertyType DWord -Value 0 -Force | Out-Null
New-ItemProperty -Path $au -Name 'ScheduledInstallTime' -PropertyType DWord -Value 3 -Force | Out-Null

[ordered]@{ generated_at = (Get-Date).ToUniversalTime().ToString('o'); action = 'configured'; product = 'Windows 10'; target_release = '21H2' } |
    ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $reportPath -Encoding UTF8
