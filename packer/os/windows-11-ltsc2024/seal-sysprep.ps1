#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$UnattendPath = 'C:\ProgramData\pvepack\sysprep-unattend.xml',
    [int]$TimeoutMinutes = 20,
    [string]$BuildUser = ''
)

$ErrorActionPreference = 'Stop'
$script:LogPath = Join-Path $env:WINDIR 'Temp\pvepack-seal.log'
$BuildNetworkMode = $env:PVEPACK_BUILD_NETWORK_MODE

function Write-Log {
    param([string]$Message, [string]$Level = 'INFO')
    $line = '{0} [{1}] {2}' -f (Get-Date).ToString('o'), $Level, $Message
    Add-Content -LiteralPath $script:LogPath -Value $line -Encoding ASCII -ErrorAction SilentlyContinue
    Write-Host $line
}

function Remove-Tree {
    param([string]$Path)
    if (Test-Path -LiteralPath $Path) {
        try {
            Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop
            Write-Log "Removed: $Path"
        } catch {
            Write-Log -Level WARN -Message "Could not fully remove ${Path}: $($_.Exception.Message)"
        }
    }
}

trap {
    Write-Log -Level ERROR -Message ("Unhandled error: " + $_.Exception.Message)
    exit 6
}

# If launched from the staged directory, re-launch from Windows Temp so the
# directory and this script can be deleted during the scrub.
$selfPath = $MyInvocation.MyCommand.Path
if ($selfPath -and $selfPath.StartsWith('C:\ProgramData\pvepack\', [System.StringComparison]::OrdinalIgnoreCase)) {
    $tempScript = Join-Path $env:WINDIR 'Temp\pvepack-seal.ps1'
    Copy-Item -LiteralPath $selfPath -Destination $tempScript -Force
    $childArgs = @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $tempScript),
        '-UnattendPath', ('"{0}"' -f $UnattendPath),
        '-TimeoutMinutes', [string]$TimeoutMinutes
    )
    if ($BuildUser) { $childArgs += @('-BuildUser', ('"{0}"' -f $BuildUser)) }
    $child = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe') `
        -ArgumentList $childArgs -Wait -PassThru -NoNewWindow
    exit $child.ExitCode
}

$principal = New-Object Security.Principal.WindowsPrincipal(
    [Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Log -Level ERROR -Message 'seal-sysprep.ps1 must run elevated.'
    exit 2
}

Write-Log 'Starting pvepack seal.'

# cloudbase-init must exist and have the rendered configuration.
try {
    $cbRoot = 'C:\Program Files\Cloudbase Solutions\Cloudbase-Init'
    $cbConfDir = Join-Path $cbRoot 'conf'
    $cbService = Get-Service -Name 'cloudbase-init' -ErrorAction SilentlyContinue
    if (-not $cbService) {
        throw 'cloudbase-init service is not installed. Install the pinned 1.1.9 MSI before sealing.'
    }
    Set-Service -Name 'cloudbase-init' -StartupType Automatic -ErrorAction Stop
    Stop-Service -Name 'cloudbase-init' -Force -ErrorAction SilentlyContinue
    foreach ($configName in @('cloudbase-init.conf', 'cloudbase-init-unattend.conf')) {
        $staged = Join-Path 'C:\ProgramData\pvepack' $configName
        if (Test-Path -LiteralPath $staged) {
            New-Item -ItemType Directory -Force -Path $cbConfDir | Out-Null
            Copy-Item -LiteralPath $staged -Destination (Join-Path $cbConfDir $configName) -Force
            Write-Log "Installed cloudbase-init config: $configName"
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $cbConfDir 'cloudbase-init.conf'))) {
        throw "cloudbase-init.conf is missing from $cbConfDir."
    }
    Write-Log 'cloudbase-init is installed, configured and set to Automatic.'
} catch {
    Write-Log -Level ERROR -Message $_.Exception.Message
    exit 2
}

# Copy the sysprep answer file somewhere that survives the scrub.
$sysprepUnattend = Join-Path $env:WINDIR 'System32\Sysprep\unattend.xml'
if (-not (Test-Path -LiteralPath $UnattendPath)) {
    Write-Log -Level ERROR -Message "sysprep answer file not found: $UnattendPath"
    exit 2
}
try {
    Copy-Item -LiteralPath $UnattendPath -Destination $sysprepUnattend -Force
    Write-Log "Sysprep answer file copied to $sysprepUnattend"
} catch {
    Write-Log -Level ERROR -Message "Could not copy sysprep answer file: $($_.Exception.Message)"
    exit 2
}

Write-Log 'Output ends here: WinRM and the build account are removed next, then sysprep /generalize (2-4 min) and power off; the disconnect is expected.'

# Remove the build-only remote access surface.  Packer needs WinRM during the
# build, so the bootstrap creates an HTTPS/HTTP listener, firewall rules and a
# self-signed certificate; a clone must not inherit them.  Stop the service
# first (Packer's channel is already expected to drop and the elevated task
# keeps running), then remove the listeners, rules and certificate.  Refuse to
# seal if any of it remains.
$winrmRules = @(Get-NetFirewallRule -DisplayName 'pvepack WinRM *' -ErrorAction SilentlyContinue)
if ($winrmRules.Count -gt 0) {
    $winrmRules | Remove-NetFirewallRule -ErrorAction SilentlyContinue
}
try {
    Stop-Service -Name WinRM -Force -ErrorAction SilentlyContinue
    $listenerRoot = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WSMAN\Listener'
    if (Test-Path -LiteralPath $listenerRoot) {
        foreach ($listener in @(Get-ChildItem -LiteralPath $listenerRoot -ErrorAction SilentlyContinue)) {
            Remove-Item -LiteralPath $listener.PSPath -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
    Set-Service -Name WinRM -StartupType Manual -ErrorAction Stop
} catch {
    Write-Log -Level WARN -Message "Could not remove the build WinRM configuration: $($_.Exception.Message)"
}
Get-ChildItem -Path Cert:\LocalMachine\My -ErrorAction SilentlyContinue |
    Where-Object { $_.Subject -like 'CN=PVEPACK-*' } |
    Remove-Item -Force -ErrorAction SilentlyContinue

$leftoverRules = @(Get-NetFirewallRule -DisplayName 'pvepack WinRM *' -ErrorAction SilentlyContinue)
$leftoverListeners = @()
$listenerRoot = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WSMAN\Listener'
if (Test-Path -LiteralPath $listenerRoot) {
    $leftoverListeners = @(Get-ChildItem -LiteralPath $listenerRoot -ErrorAction SilentlyContinue)
}
$winrmMode = [string](Get-Service -Name WinRM -ErrorAction SilentlyContinue).StartType
if ($leftoverRules.Count -gt 0 -or $leftoverListeners.Count -gt 0 -or $winrmMode -ne 'Manual') {
    Write-Log -Level ERROR -Message "Build-only WinRM access remains (rules=$($leftoverRules.Count), listeners=$($leftoverListeners.Count), startType=$winrmMode); refusing to seal."
    exit 5
}
Write-Log 'Build-only WinRM firewall rules, listeners and certificate removed; WinRM set to Manual.'

# Remove the build account and its profile.
try {
    $targets = @()
    if ($BuildUser) { $targets += $BuildUser }
    $byDescription = @(Get-LocalUser -ErrorAction SilentlyContinue |
        Where-Object { $_.Description -like 'pvepack build account*' } |
        ForEach-Object { $_.Name })
    $targets += $byDescription
    if ($targets.Count -eq 0) {
        # Fallback for a description that did not survive Setup: the documented
        # build-user convention is pvbuild-<4 hex>.
        $targets = @(Get-LocalUser -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like 'pvbuild-*' -and $_.Name -ne 'Administrator' } |
            ForEach-Object { $_.Name })
    }
    $targets = @($targets | Where-Object { $_ -and $_ -ne 'Administrator' } | Select-Object -Unique)

    foreach ($target in $targets) {
        Write-Log "Removing build account: $target"
        # Do not log the user off here: that severs Packer's WinRM shell before
        # sysprep runs. The profile removal below may warn if it is still in
        # use; Remove-LocalUser is sufficient.

        try {
            $profile = Get-CimInstance -ClassName Win32_UserProfile -ErrorAction SilentlyContinue |
                Where-Object { $_.LocalPath -and ($_.LocalPath.Split('\')[-1] -ieq $target) }
            foreach ($p in @($profile)) {
                if ($p) {
                    Remove-CimInstance -InputObject $p -ErrorAction Stop
                    Write-Log "Removed profile: $($p.LocalPath)"
                }
            }
        } catch {
            Write-Log -Level WARN -Message "Profile removal failed for ${target}: $($_.Exception.Message)"
        }

        try {
            Remove-LocalUser -Name $target -ErrorAction Stop
        } catch {
            Write-Log -Level WARN -Message "Remove-LocalUser failed for ${target}: $($_.Exception.Message)"
        }
        if (Get-LocalUser -Name $target -ErrorAction SilentlyContinue) {
            Write-Log -Level ERROR -Message "Build account still exists after removal: $target"
            exit 3
        }
    }
} catch {
    Write-Log -Level ERROR -Message "Build account cleanup failed: $($_.Exception.Message)"
    exit 3
}

# Scrub plaintext answer files and setup logs.
try {
    Remove-Tree 'C:\Windows\Panther\UnattendGC'
    Remove-Tree 'C:\Windows\System32\Sysprep\Panther'
    Remove-Tree 'C:\Windows\Setup\Scripts'

    foreach ($answerFile in @(
        'C:\Windows\Panther\unattend.xml',
        'C:\Windows\Panther\Unattend\unattend.xml',
        'C:\Windows\System32\Sysprep\unattend.xml.old'
    )) {
        if (Test-Path -LiteralPath $answerFile) {
            Remove-Item -LiteralPath $answerFile -Force -ErrorAction SilentlyContinue
            Write-Log "Removed answer file: $answerFile"
        }
    }

    if (Test-Path -LiteralPath 'C:\Windows\Panther') {
        Get-ChildItem -LiteralPath 'C:\Windows\Panther' -Recurse -Force -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -in @('.log', '.xml', '.txt', '.etl') } |
            ForEach-Object {
                try {
                    Remove-Item -LiteralPath $_.FullName -Force -ErrorAction Stop
                } catch {
                    Write-Log -Level WARN -Message "Could not remove Panther file $($_.FullName): $($_.Exception.Message)"
                }
            }
        Write-Log 'Scrubbed C:\Windows\Panther log/xml/txt files.'
    }

    Remove-Tree 'C:\ProgramData\pvepack'
    Get-ChildItem -LiteralPath (Join-Path $env:WINDIR 'Temp') -Filter 'pvepack-*' -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -ne 'pvepack-seal.log' } |
        Remove-Item -Force -ErrorAction SilentlyContinue
} catch {
    Write-Log -Level WARN -Message "Scrub completed with warnings: $($_.Exception.Message)"
}

# Remove autologon values and rotate the Administrator password in memory.
$winlogon = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
Set-ItemProperty -LiteralPath $winlogon -Name 'AutoAdminLogon' -Value '0' -Type String
foreach ($name in @('DefaultPassword', 'DefaultUserName', 'DefaultDomainName', 'AutoLogonCount', 'AutoLogonSID')) {
    Remove-ItemProperty -LiteralPath $winlogon -Name $name -ErrorAction SilentlyContinue
}

# Restore Windows' default remote-UAC filtering.  This was temporarily disabled
# only so the disposable local build administrator could run machine-wide
# provisioning through WinRM after reboots.  Refuse to seal if it cannot be
# removed: the template must not inherit the build-only policy.
$uacPolicyPath = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
$uacValue = Get-ItemProperty -LiteralPath $uacPolicyPath -Name 'LocalAccountTokenFilterPolicy' -ErrorAction SilentlyContinue
if ($null -ne $uacValue) {
    Remove-ItemProperty -LiteralPath $uacPolicyPath -Name 'LocalAccountTokenFilterPolicy' -ErrorAction Stop
}
$uacValue = Get-ItemProperty -LiteralPath $uacPolicyPath -Name 'LocalAccountTokenFilterPolicy' -ErrorAction SilentlyContinue
if ($null -ne $uacValue) {
    Write-Log -Level ERROR -Message 'LocalAccountTokenFilterPolicy is still present; refusing to seal.'
    throw 'Build-only UAC policy could not be removed.'
}
Write-Log 'Build-only UAC policy is absent.'
$defaultPassword = (Get-ItemProperty -LiteralPath $winlogon -Name 'DefaultPassword' -ErrorAction SilentlyContinue).DefaultPassword
if ($defaultPassword) {
    Write-Log -Level ERROR -Message 'DefaultPassword is still present under Winlogon; refusing to seal.'
    exit 3
}
$autoAdminLogon = (Get-ItemProperty -LiteralPath $winlogon -Name 'AutoAdminLogon' -ErrorAction SilentlyContinue).AutoAdminLogon
if ($autoAdminLogon -and $autoAdminLogon -ne '0') {
    Write-Log -Level ERROR -Message "AutoAdminLogon is '$autoAdminLogon'; refusing to seal."
    exit 3
}
Write-Log 'Winlogon autologon values removed.'

try {
    $admin = Get-LocalUser -Name 'Administrator' -ErrorAction Stop
    if (-not $admin.Enabled) {
        Enable-LocalUser -Name 'Administrator' -ErrorAction Stop
    }
    $sets = @(
        'ABCDEFGHJKLMNPQRSTUVWXYZ',
        'abcdefghijkmnopqrstuvwxyz',
        '23456789',
        '!@#%+=?-_'
    )
    $bytes = New-Object byte[] 32
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $rng.GetBytes($bytes)
    $rng.Dispose()
    $password = New-Object System.Text.StringBuilder
    for ($i = 0; $i -lt $bytes.Length; $i++) {
        $set = $sets[$i % $sets.Count]
        [void]$password.Append($set[$bytes[$i] % $set.Length])
    }
    $adminEntry = [ADSI]"WinNT://$env:COMPUTERNAME/Administrator,user"
    $adminEntry.SetPassword($password.ToString())
    $adminEntry.SetInfo()
    $password.Clear() | Out-Null
    $password = $null
    $bytes = $null
    [GC]::Collect()
    Write-Log 'Administrator password rotated to an unlogged random value.'
} catch {
    Write-Log -Level ERROR -Message "Administrator password rotation failed: $($_.Exception.Message)"
    exit 3
}

# Sysprep refuses to generalize a BitLocker-encrypted volume. Windows 11 may
# auto-enable device encryption even though the Autounattend disables it; be
# defensive and decrypt before sealing.
$bitlocker = $null
if (Get-Command Get-BitLockerVolume -ErrorAction SilentlyContinue) {
    $bitlocker = Get-BitLockerVolume -MountPoint $env:SystemDrive -ErrorAction SilentlyContinue
}
if ($null -ne $bitlocker -and $bitlocker.VolumeStatus -ne 'FullyDecrypted') {
    Write-Log "BitLocker volume status is $($bitlocker.VolumeStatus); decrypting before sysprep."
    & "$env:SystemRoot\System32\manage-bde.exe" -off $env:SystemDrive | Out-Null
    $deadline = (Get-Date).AddMinutes(30)
    do {
        Start-Sleep -Seconds 10
        $bitlocker = Get-BitLockerVolume -MountPoint $env:SystemDrive -ErrorAction SilentlyContinue
        if ($null -eq $bitlocker -or $bitlocker.VolumeStatus -eq 'FullyDecrypted') { break }
        Write-Log "BitLocker decryption: $($bitlocker.EncryptionPercentage)%"
    } while ((Get-Date) -lt $deadline)
    if ($null -ne $bitlocker -and $bitlocker.VolumeStatus -ne 'FullyDecrypted') {
        Write-Log -Level ERROR -Message 'BitLocker did not decrypt within 30 minutes; refusing to seal.'
        exit 2
    }
    Write-Log 'BitLocker is fully decrypted.'
}

# Verify ImageState and pending reboot before sysprep.
$imageState = (Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Setup\State' `
    -Name 'ImageState' -ErrorAction SilentlyContinue).ImageState
if ($imageState -ne 'IMAGE_STATE_COMPLETE') {
    Write-Log -Level ERROR -Message "ImageState is '$imageState', expected IMAGE_STATE_COMPLETE; refusing to seal."
    exit 2
}
$generalizationState = (Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\Setup\Status\SysprepStatus' `
    -Name 'GeneralizationState' -ErrorAction SilentlyContinue).GeneralizationState
$cleanupState = (Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\Setup\Status\SysprepStatus' `
    -Name 'CleanupState' -ErrorAction SilentlyContinue).CleanupState
Write-Log "ImageState=IMAGE_STATE_COMPLETE GeneralizationState=$generalizationState CleanupState=$cleanupState"

$pending = @()
if (Test-Path -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') {
    $pending += 'CBS RebootPending'
}
if (Test-Path -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') {
    $pending += 'WindowsUpdate RebootRequired'
}
if ($pending.Count -gt 0) {
    Write-Log -Level ERROR -Message ("Reboot pending ($($pending -join ', ')); reboot the VM before sealing.")
    exit 2
}

# Restore DHCP only after every remote provisioner has completed. Sysprep is
# next, so losing the temporary WinRM address cannot strand another stage.
if ($BuildNetworkMode -eq 'ephemeral-static') {
    try {
        $interfaceIndex = (Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' |
            Sort-Object RouteMetric | Select-Object -First 1).InterfaceIndex
        if (-not $interfaceIndex) { throw 'No active IPv4 default-route interface found.' }
        Get-NetRoute -InterfaceIndex $interfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.Protocol -eq 'NetMgmt' } |
            Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
        Get-NetIPAddress -InterfaceIndex $interfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.PrefixOrigin -eq 'Manual' } |
            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        Set-NetIPInterface -InterfaceIndex $interfaceIndex -Dhcp Enabled -ErrorAction Stop
        Set-DnsClientServerAddress -InterfaceIndex $interfaceIndex -ResetServerAddresses -ErrorAction Stop
        & ipconfig.exe /renew | Out-Null
        Write-Log "Restored DHCP and DHCP DNS on interface $interfaceIndex."
    } catch {
        Write-Log -Level ERROR -Message "Could not restore DHCP networking: $($_.Exception.Message)"
        exit 3
    }
}

# Run sysprep. Success is judged by Sysprep_succeeded.tag, which sysprep writes
# only after generalization completes: /shutdown terminates the process before
# an exit code can be read, so $process.ExitCode is often $null on success.
# The VM shuts down; pvepack recovers the stopped VM and converts it to a
# template (Packer's post-shutdown cleanup disconnect is expected).
$sysprep = Join-Path $env:WINDIR 'System32\Sysprep\sysprep.exe'
if (-not (Test-Path -LiteralPath $sysprep)) {
    Write-Log -Level ERROR -Message "sysprep.exe not found: $sysprep"
    exit 2
}
$succeededTag = Join-Path (Join-Path $env:WINDIR 'System32\Sysprep') 'Sysprep_succeeded.tag'
Remove-Item -LiteralPath $succeededTag -Force -ErrorAction SilentlyContinue
$sysprepArgs = @(
    '/generalize',
    '/oobe',
    '/mode:vm',
    '/shutdown',
    ('/unattend:{0}' -f $sysprepUnattend)
)
Write-Log "Running: sysprep.exe $($sysprepArgs -join ' ')"
$process = Start-Process -FilePath $sysprep -ArgumentList $sysprepArgs -PassThru -NoNewWindow
try {
    Wait-Process -Id $process.Id -Timeout ($TimeoutMinutes * 60) -ErrorAction Stop
} catch {
    if (Get-Process -Id $process.Id -ErrorAction SilentlyContinue) {
        Write-Log -Level ERROR -Message "sysprep did not finish within $TimeoutMinutes minutes; not killing it."
        exit 4
    }
}
$process.Refresh()
$exitCode = $process.ExitCode
$tagPresent = Test-Path -LiteralPath $succeededTag
Write-Log "sysprep exit code: $exitCode; success tag present: $tagPresent"
if (-not $tagPresent) {
    Write-Log -Level ERROR -Message 'sysprep did not create Sysprep_succeeded.tag; refusing to seal.'
    exit 5
}
Write-Log 'sysprep generalized the image and initiated shutdown.'
exit 0
