#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$BuildHostCidr = ''
)

$ErrorActionPreference = 'Stop'
$logPath = Join-Path $env:WINDIR 'Temp\pvepack-firstlogon.log'

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date).ToString('o'), $Level, $Message
    Add-Content -LiteralPath $logPath -Value $line -Encoding ASCII -ErrorAction SilentlyContinue
    Write-Host $line
}

$principal = New-Object Security.Principal.WindowsPrincipal(
    [Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Log -Level ERROR -Message 'First-logon bootstrap is not elevated.'
    exit 4
}

Write-Log 'Starting pvepack first-logon cleanup.'

# Remove the one-shot autologon and the plaintext password stored by Setup.
$winlogon = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
try {
    Set-ItemProperty -LiteralPath $winlogon -Name 'AutoAdminLogon' -Value '0' -Type String -ErrorAction Stop
    foreach ($name in @('DefaultPassword', 'DefaultUserName', 'DefaultDomainName', 'AutoLogonCount', 'AutoLogonSID')) {
        Remove-ItemProperty -LiteralPath $winlogon -Name $name -ErrorAction SilentlyContinue
    }
    Write-Log 'Autologon registry values cleared.'
} catch {
    Write-Log -Level WARN -Message "Could not clear all autologon values: $($_.Exception.Message)"
}

# Find bootstrap-system.ps1: staged copy first, then the OEMDRV CD, then any
# candidate volume.  Running from the CD is acceptable if staging failed.
$bootstrap = 'C:\ProgramData\pvepack\bootstrap-system.ps1'
if (-not (Test-Path -LiteralPath $bootstrap)) {
    $candidates = @()
    try {
        $candidates = Get-CimInstance -ClassName Win32_Volume -ErrorAction Stop |
            Where-Object { $_.DriveLetter } |
            ForEach-Object { Join-Path ($_.DriveLetter + '\') 'bootstrap-system.ps1' }
    } catch {
        Write-Log -Level WARN -Message "Volume enumeration failed: $($_.Exception.Message)"
    }
    $candidates = @($candidates) + @(
        'D:\bootstrap-system.ps1',
        'E:\bootstrap-system.ps1',
        'F:\bootstrap-system.ps1'
    )
    foreach ($candidate in $candidates) {
        if (Test-Path -LiteralPath $candidate) {
            $bootstrap = $candidate
            break
        }
    }
}

if (-not (Test-Path -LiteralPath $bootstrap)) {
    Write-Log -Level ERROR -Message 'bootstrap-system.ps1 was not found in C:\ProgramData\pvepack or on a CD volume.'
    exit 5
}

Write-Log "Registering SYSTEM bootstrap retry task for: $bootstrap"
$taskName = 'pvepack-bootstrap-system'
$taskCommand = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "{0}"' -f $bootstrap
if ($BuildHostCidr) {
    $taskCommand += ' -BuildHostCidr "{0}"' -f $BuildHostCidr
}

# A first-logon command is a handoff only: running installation work directly
# here can leave the build stranded when a guest-tools MSI asks for a reboot.
# The SYSTEM task retries every minute and bootstrap-system.ps1 deletes it only
# after QGA and WinRM are both ready.
& schtasks.exe /Create /TN $taskName /SC MINUTE /MO 1 /RU SYSTEM /RL HIGHEST /TR $taskCommand /F 2>&1 |
    ForEach-Object { Write-Log "schtasks: $_" }
if ($LASTEXITCODE -ne 0) {
    Write-Log -Level ERROR -Message "Could not create SYSTEM bootstrap task; exit code $LASTEXITCODE"
    exit 6
}
& schtasks.exe /Run /TN $taskName 2>&1 | ForEach-Object { Write-Log "schtasks: $_" }
if ($LASTEXITCODE -ne 0) {
    Write-Log -Level ERROR -Message "Could not start SYSTEM bootstrap task; exit code $LASTEXITCODE"
    exit 7
}
Write-Log 'SYSTEM bootstrap task started; it will retry until bootstrap-system.ps1 succeeds.'

# Delete this script (best effort; a CD source is read-only).
$self = $MyInvocation.MyCommand.Path
if ($self) {
    try {
        Remove-Item -LiteralPath $self -Force -ErrorAction Stop
    } catch {
        Write-Log -Level WARN -Message "Could not delete first-logon script: $($_.Exception.Message)"
    }
}

exit 0
