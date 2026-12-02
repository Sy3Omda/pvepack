#requires -Version 5.1
[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$PvepackProfile = $env:PVEPACK_PROFILE
if ([string]::IsNullOrWhiteSpace($PvepackProfile)) { $PvepackProfile = 'standard' }
$PvepackProfile = $PvepackProfile.Trim().ToLowerInvariant()
if ($PvepackProfile -notin @('standard', 'lightweight')) {
    throw "unsupported PVEPACK_PROFILE: $PvepackProfile"
}

$ReportPath = Join-Path $env:WINDIR 'Temp\pvepack-profile.json'
$script:Actions = New-Object System.Collections.Generic.List[object]

$AppxPatterns = @(
    'Microsoft.Xbox*'
    'Microsoft.BingNews'
    'Microsoft.GetHelp'
    'Microsoft.Getstarted'
    'Microsoft.MicrosoftSolitaireCollection'
    'Microsoft.People'
    'Microsoft.WindowsFeedbackHub'
    'Microsoft.WindowsMaps'
    'Microsoft.Zune*'
    'Microsoft.YourPhone'
)

function Add-Action {
    param(
        [string]$Name,
        [ValidateSet('success', 'skipped', 'failed')]
        [string]$Status,
        [string]$Details = ''
    )
    $script:Actions.Add([ordered]@{ name = $Name; status = $Status; details = $Details })
}

function Invoke-ProfileAction {
    param(
        [Parameter(Mandatory)][string]$Name,
        [Parameter(Mandatory)][scriptblock]$ScriptBlock
    )
    try {
        $result = & $ScriptBlock
        Add-Action -Name $Name -Status 'success' -Details "$result"
        Write-Host "[ok] $Name"
    }
    catch {
        $message = $_.Exception.Message
        # A cosmetic failure must not abort a build that is otherwise ready to seal.
        if ($message.StartsWith('SKIP:')) {
            Add-Action -Name $Name -Status 'skipped' -Details $message.Substring(5).Trim()
            Write-Host "[skip] $Name"
        }
        else {
            Add-Action -Name $Name -Status 'failed' -Details $message
            Write-Warning "$Name : $message"
        }
    }
}

function Test-AppxMatch {
    param([string]$Name, [string[]]$Patterns)
    foreach ($pattern in $Patterns) {
        if ($Name -like $pattern) { return $true }
    }
    return $false
}

$OS = Get-CimInstance -ClassName Win32_OperatingSystem
$OSCaption = $OS.Caption
$OSVersion = $OS.Version
$OSBuild = [int]$OS.BuildNumber
if ($OSCaption -notmatch 'Windows 10|Windows 11') {
    throw "unsupported operating system: $OSCaption"
}
$OSFamily = if ($OSBuild -ge 22000) { 'Windows 11' } else { 'Windows 10' }
# StrictMode 2.0 rejects a property lookup that may be absent on $null.
$Edition = 'unknown'
$VersionKey = Get-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion' `
    -ErrorAction SilentlyContinue
if ($null -ne $VersionKey -and $null -ne $VersionKey.PSObject.Properties['EditionID']) {
    $Edition = $VersionKey.EditionID
}

Write-Host ''
Write-Host 'pvepack profile' -ForegroundColor Cyan
Write-Host "OS      : $OSCaption ($OSFamily, build $OSBuild)"
Write-Host "Edition : $Edition"
Write-Host "Profile : $PvepackProfile"
Write-Host ''

if ($PvepackProfile -eq 'lightweight') {

    $CloudContent = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\CloudContent'
    foreach ($Policy in @(
            'DisableWindowsConsumerFeatures'
            'DisableSoftLanding'
            'DisableConsumerAccountStateContent'
            'DisableWindowsSpotlightFeatures')) {
        Invoke-ProfileAction -Name "policy:$Policy" -ScriptBlock {
            if (-not (Test-Path -LiteralPath $CloudContent)) {
                New-Item -Path $CloudContent -Force | Out-Null
            }
            New-ItemProperty -Path $CloudContent -Name $Policy -PropertyType DWord -Value 1 -Force |
                Out-Null
            'DWORD=1'
        }
    }

    # Provisioned packages are what new users (clones) would receive.
    $MatchedProvisioned = @()
    try {
        $MatchedProvisioned = @(Get-AppxProvisionedPackage -Online | Where-Object {
                Test-AppxMatch -Name $_.DisplayName -Patterns $AppxPatterns
            })
    }
    catch {
        Add-Action -Name 'enumerate-provisioned-appx' -Status 'failed' -Details $_.Exception.Message
    }
    if ($MatchedProvisioned.Count -eq 0) {
        Add-Action -Name 'remove-provisioned-appx' -Status 'skipped' -Details 'no matching packages'
    }
    foreach ($Package in $MatchedProvisioned) {
        $PackageFullName = $Package.PackageName
        Invoke-ProfileAction -Name "remove-provisioned:$($Package.DisplayName)" -ScriptBlock {
            Remove-AppxProvisionedPackage -Online -PackageName $PackageFullName -ErrorAction Stop |
                Out-Null
            'removed from image'
        }
    }

    $MatchedInstalled = @()
    try {
        $MatchedInstalled = @(Get-AppxPackage -AllUsers | Sort-Object -Property PackageFullName -Unique |
            Where-Object { Test-AppxMatch -Name $_.Name -Patterns $AppxPatterns })
    }
    catch {
        Add-Action -Name 'enumerate-installed-appx' -Status 'failed' -Details $_.Exception.Message
    }
    if ($MatchedInstalled.Count -eq 0) {
        Add-Action -Name 'remove-installed-appx' -Status 'skipped' -Details 'no matching packages'
    }
    $RemoveAllUsers = (Get-Command Remove-AppxPackage).Parameters.ContainsKey('AllUsers')
    foreach ($Package in $MatchedInstalled) {
        $PackageFullName = $Package.PackageFullName
        Invoke-ProfileAction -Name "remove-installed:$($Package.Name)" -ScriptBlock {
            if ($RemoveAllUsers) {
                try {
                    Remove-AppxPackage -Package $PackageFullName -AllUsers -ErrorAction Stop
                    'removed for all users'
                }
                catch {
                    # 0x80073D19: a logged-off session blocks -AllUsers. The package
                    # is not provisioned, so new users (clones) do not receive it.
                    throw 'SKIP: -AllUsers blocked by a logged-off session; not provisioned, so clones do not get it'
                }
            }
            else {
                Remove-AppxPackage -Package $PackageFullName -ErrorAction Stop
                'removed for the build user only (AllUsers unsupported)'
            }
        }
    }

    $OneDriveInstaller = @(
        (Join-Path $env:SystemRoot 'SysWOW64\OneDriveSetup.exe')
        (Join-Path $env:SystemRoot 'System32\OneDriveSetup.exe')
    ) | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    if ($OneDriveInstaller) {
        Invoke-ProfileAction -Name 'remove-onedrive' -ScriptBlock {
            $Process = Start-Process -FilePath $OneDriveInstaller -ArgumentList '/uninstall' `
                -Wait -PassThru -WindowStyle Hidden
            if ($Process.ExitCode -ne 0) {
                throw "OneDrive uninstall returned exit code $($Process.ExitCode)"
            }
            'uninstalled'
        }
    }
    else {
        Add-Action -Name 'remove-onedrive' -Status 'skipped' -Details 'installer not found'
    }

    Invoke-ProfileAction -Name 'disable-hibernation' -ScriptBlock {
        & powercfg.exe /hibernate off
        if ($LASTEXITCODE -ne 0) { throw "powercfg returned exit code $LASTEXITCODE" }
        'hibernate off'
    }

    # Fast startup keeps a hiberfile and makes a clone's first boot non-deterministic.
    Invoke-ProfileAction -Name 'disable-fast-startup' -ScriptBlock {
        Set-ItemProperty -Path 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' `
            -Name HiberbootEnabled -Type DWord -Value 0 -ErrorAction Stop
        'HiberbootEnabled=0'
    }
}
else {
    Write-Host 'standard profile: no optimizations applied' -ForegroundColor Yellow
}

# Always: drop the update payload cache so the template ships no stale downloads.
Invoke-ProfileAction -Name 'cleanup-update-download-cache' -ScriptBlock {
    $Download = Join-Path $env:WINDIR 'SoftwareDistribution\Download'
    if (-not (Test-Path -LiteralPath $Download)) { return 'cache absent' }
    $Entries = @(Get-ChildItem -LiteralPath $Download -Force -ErrorAction SilentlyContinue)
    if ($Entries.Count -gt 0) {
        $Entries | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    "removed $($Entries.Count) entries"
}

$Failed = @($script:Actions | Where-Object { $_.status -eq 'failed' }).Count
$Report = [ordered]@{
    schema_version = 2
    generated_at   = (Get-Date).ToUniversalTime().ToString('o')
    profile        = $PvepackProfile
    os             = [ordered]@{
        caption = $OSCaption
        family  = $OSFamily
        version = $OSVersion
        build   = $OSBuild
        edition = $Edition
    }
    summary        = [ordered]@{
        total      = $script:Actions.Count
        successful = @($script:Actions | Where-Object { $_.status -eq 'success' }).Count
        skipped    = @($script:Actions | Where-Object { $_.status -eq 'skipped' }).Count
        failed     = $Failed
    }
    actions        = @($script:Actions.ToArray())
}

$TemporaryReport = "$ReportPath.tmp"
$Report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $TemporaryReport -Encoding UTF8
Move-Item -LiteralPath $TemporaryReport -Destination $ReportPath -Force

# The seal scrubs %WINDIR%\Temp\pvepack-*, so keep the record in the Packer log too.
Write-Host ('pvepack-profile-report: ' + ($Report | ConvertTo-Json -Compress -Depth 6))

Write-Host "profile $PvepackProfile complete: $($Report.summary.successful) ok, " -NoNewline
Write-Host "$($Report.summary.skipped) skipped, " -NoNewline
Write-Host "$Failed failed"
if ($Failed -gt 0) { Write-Warning 'some profile actions failed; see pvepack-profile-report above' }

# Packer runs the elevated wrapper with `exit $LastExitCode`, so a failed native
# command would fail the provisioner; the report already recorded it.
exit 0
