#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$VirtioRoot = '',
    [string]$BuildHostCidr = '',
    [switch]$AllowHttpFallback,
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$script:RebootPending = $false
$stateDirectory = 'C:\ProgramData\pvepack'
New-Item -ItemType Directory -Path $stateDirectory -Force | Out-Null
$script:StatePath = Join-Path $stateDirectory 'bootstrap.json'
$script:LogPath = 'C:\ProgramData\pvepack\bootstrap.log'
$BuildNetworkMode = '{{BUILD_NETWORK_MODE}}'
$BuildIp = '{{BUILD_IP}}'
$BuildPrefix = '{{BUILD_PREFIX}}'
$BuildGateway = '{{BUILD_GATEWAY}}'
$BuildDns = '{{BUILD_DNS}}'

function Write-Log {
    param(
        [Parameter(Mandatory = $true)][string]$Message,
        [ValidateSet('INFO', 'WARN', 'ERROR')][string]$Level = 'INFO'
    )
    $line = '{0} [{1}] {2}' -f (Get-Date).ToString('o'), $Level, $Message
    Add-Content -LiteralPath $script:LogPath -Value $line -Encoding ASCII -ErrorAction SilentlyContinue
    Write-Host $line
}

function Fail {
    param([int]$Code, [string]$Message)
    Write-Log -Level ERROR -Message $Message
    exit $Code
}

trap {
    Write-Log -Level ERROR -Message ("Unhandled error: " + $_.Exception.Message)
    exit 15
}

function Save-State {
    param([hashtable]$State)
    $State['updated'] = (Get-Date).ToString('o')
    try {
        $State | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $script:StatePath -Encoding ASCII -Force
    } catch {
        Write-Log -Level WARN -Message "Could not write state file: $($_.Exception.Message)"
    }
}

$state = @{
    guest_tools   = $false
    qga           = $false
    network       = $false
    winrm_https   = $false
    reboot_pending = $false
}
if (Test-Path -LiteralPath $script:StatePath) {
    try {
        $old = Get-Content -LiteralPath $script:StatePath -Raw | ConvertFrom-Json
        foreach ($k in @('guest_tools', 'qga', 'network', 'winrm_https', 'reboot_pending')) {
            if ($null -ne $old.$k) { $state[$k] = [bool]$old.$k }
        }
    } catch {
        Write-Log -Level WARN -Message "Ignoring unreadable state file: $($_.Exception.Message)"
    }
}

if ($state['guest_tools'] -and $state['qga'] -and $state['winrm_https'] -and -not $Force) {
    $qga = Get-Service -Name 'qemu-ga' -ErrorAction SilentlyContinue
    if ($qga -and $qga.Status -eq 'Running') {
        Write-Log 'Bootstrap already complete; nothing to do.'
        & schtasks.exe /Delete /TN 'pvepack-bootstrap-system' /F 2>$null | Out-Null
        exit 0
    }
}

Write-Log 'Starting pvepack bootstrap.'

# Optional build-only static networking. This runs before WinRM/QGA so Packer
# can use a known address without relying on guest-agent IP discovery.
if ($BuildNetworkMode -eq 'ephemeral-static') {
    try {
        $adapter = Get-NetAdapter -Physical -ErrorAction Stop |
            Where-Object { $_.Status -eq 'Up' } |
            Select-Object -First 1
        if (-not $adapter) { throw 'No connected physical network adapter found.' }
        $interfaceIndex = $adapter.ifIndex
        Get-NetIPAddress -InterfaceIndex $interfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.PrefixOrigin -eq 'Manual' } |
            Remove-NetIPAddress -Confirm:$false -ErrorAction SilentlyContinue
        Get-NetRoute -InterfaceIndex $interfaceIndex -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.Protocol -eq 'NetMgmt' } |
            Remove-NetRoute -Confirm:$false -ErrorAction SilentlyContinue
        Set-NetIPInterface -InterfaceIndex $interfaceIndex -Dhcp Disabled -ErrorAction Stop
        New-NetIPAddress -InterfaceIndex $interfaceIndex -IPAddress $BuildIp -PrefixLength ([int]$BuildPrefix) `
            -DefaultGateway $BuildGateway -AddressFamily IPv4 -ErrorAction Stop | Out-Null
        Set-DnsClientServerAddress -InterfaceIndex $interfaceIndex -ServerAddresses $BuildDns -ErrorAction Stop
        Write-Log "Applied ephemeral static IPv4 $BuildIp/$BuildPrefix on $($adapter.Name)."
    } catch {
        Fail -Code 13 -Message "Could not apply ephemeral static networking: $($_.Exception.Message)"
    }
}

# Locate the virtio-win ISO root.
function Find-VirtioRoot {
    param([string]$ExplicitRoot)

    if ($ExplicitRoot) {
        $candidate = $ExplicitRoot.TrimEnd('\') + '\'
        if (Test-Path -LiteralPath (Join-Path $candidate 'virtio-win-gt-x64.msi')) { return $candidate }
    }

    $volumes = @()
    try {
        $volumes = Get-CimInstance -ClassName Win32_Volume -ErrorAction Stop |
            Where-Object { $_.DriveLetter -and (Test-Path -LiteralPath ($_.DriveLetter + '\')) }
    } catch {
        Write-Log -Level WARN -Message "Win32_Volume enumeration failed: $($_.Exception.Message)"
    }

    foreach ($volume in $volumes) {
        $root = $volume.DriveLetter.TrimEnd('\') + '\'
        if (Test-Path -LiteralPath (Join-Path $root 'virtio-win-gt-x64.msi')) { return $root }
    }
    foreach ($volume in $volumes) {
        $root = $volume.DriveLetter.TrimEnd('\') + '\'
        if (Test-Path -LiteralPath (Join-Path $root 'viostor\2k25\amd64\viostor.inf')) { return $root }
    }

    foreach ($letter in [char[]]'DEFGHIJKLMNOPQRSTUVWXYZ') {
        $root = '{0}:\' -f $letter
        if (Test-Path -LiteralPath (Join-Path $root 'virtio-win-gt-x64.msi')) { return $root }
    }
    return $null
}

$virtio = Find-VirtioRoot -ExplicitRoot $VirtioRoot
if (-not $virtio) {
    Fail -Code 10 -Message 'virtio-win ISO not found: no volume contains virtio-win-gt-x64.msi.'
}
$guestToolsMsi = Join-Path $virtio 'virtio-win-gt-x64.msi'
$qgaMsi = Join-Path $virtio 'guest-agent\qemu-ga-x86_64.msi'
if (-not (Test-Path -LiteralPath $guestToolsMsi)) {
    Fail -Code 10 -Message "Missing payload: $guestToolsMsi"
}
if (-not (Test-Path -LiteralPath $qgaMsi)) {
    Fail -Code 10 -Message "Missing payload: $qgaMsi"
}
Write-Log "virtio-win root: $virtio"

# MSI helpers.
function Install-Msi {
    param(
        [Parameter(Mandatory = $true)][string]$MsiPath,
        [Parameter(Mandatory = $true)][string]$Tag
    )

    if (-not (Test-Path -LiteralPath $MsiPath)) {
        throw "MSI not found: $MsiPath"
    }
    $msiLog = Join-Path $env:WINDIR ("Temp\pvepack-" + $Tag + "-msi.log")
    Write-Log "Installing $Tag ($MsiPath)"
    $arguments = '/i "{0}" /qn /norestart /l*v "{1}"' -f $MsiPath, $msiLog
    $process = Start-Process -FilePath (Join-Path $env:SystemRoot 'System32\msiexec.exe') `
        -ArgumentList $arguments -Wait -PassThru -NoNewWindow
    Write-Log "$Tag msiexec exit code: $($process.ExitCode)"
    if ($process.ExitCode -eq 3010) {
        $script:RebootPending = $true
        $state['reboot_pending'] = $true
        return
    }
    if ($process.ExitCode -ne 0) {
        throw "$Tag MSI failed with exit code $($process.ExitCode); see $msiLog"
    }
}

# Guest tools + QEMU guest agent.
if (-not $state['guest_tools'] -or $Force) {
    try {
        Install-Msi -MsiPath $guestToolsMsi -Tag 'virtio-guest-tools'
        $state['guest_tools'] = $true
        Save-State -State $state
    } catch {
        Fail -Code 11 -Message "virtio-win guest tools install failed: $($_.Exception.Message)"
    }
} else {
    Write-Log 'Guest tools already recorded as installed.'
}

$qgaService = Get-Service -Name 'qemu-ga' -ErrorAction SilentlyContinue
if (-not $qgaService) {
    $qgaService = Get-Service -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -eq 'QEMU Guest Agent' } |
        Select-Object -First 1
}
if ($qgaService -and -not $Force) {
    $state['qga'] = $true
    Save-State -State $state
    Write-Log 'QEMU guest agent already present; skipping MSI.'
} else {
    try {
        Install-Msi -MsiPath $qgaMsi -Tag 'qemu-ga'
        $state['qga'] = $true
        Save-State -State $state
    } catch {
        Fail -Code 11 -Message "QEMU guest agent install failed: $($_.Exception.Message)"
    }
}

$qgaService = Get-Service -Name 'qemu-ga' -ErrorAction SilentlyContinue
if (-not $qgaService) {
    $qgaService = Get-Service -ErrorAction SilentlyContinue |
        Where-Object { $_.DisplayName -eq 'QEMU Guest Agent' } |
        Select-Object -First 1
}
if (-not $qgaService) {
    Fail -Code 12 -Message 'QEMU guest agent service not found after MSI install.'
}
try {
    Set-Service -Name $qgaService.Name -StartupType Automatic -ErrorAction Stop
    if ($qgaService.Status -ne 'Running') {
        Start-Service -Name $qgaService.Name -ErrorAction Stop
    }
    $qgaService.Refresh()
    Write-Log "QEMU guest agent service: $($qgaService.Status)"
} catch {
    Fail -Code 12 -Message "Could not start QEMU guest agent: $($_.Exception.Message)"
}

# Network profile: Private, so the WinRM firewall rule applies.
try {
    $profiles = @()
    for ($i = 0; $i -lt 90; $i++) {
        $profiles = @(Get-NetConnectionProfile -ErrorAction SilentlyContinue)
        if ($profiles.Count -gt 0) { break }
        Start-Sleep -Seconds 2
    }
    if ($profiles.Count -eq 0) {
        Fail -Code 13 -Message 'No network profile found after 180 seconds; check the virtio NIC driver/DHCP.'
    }
    foreach ($profile in $profiles) {
        if ($profile.NetworkCategory -ne 'DomainAuthenticated') {
            if ($profile.NetworkCategory -ne 'Private') {
                Set-NetConnectionProfile -InterfaceIndex $profile.InterfaceIndex -NetworkCategory Private -ErrorAction Stop
                Write-Log "Network profile set to Private: $($profile.Name)"
            }
        }
    }
    $state['network'] = $true
    Save-State -State $state
} catch {
    Fail -Code 13 -Message "Could not set network profile to Private: $($_.Exception.Message)"
}

# WinRM HTTPS listener (Packer: winrm_use_ssl=true, default port 5986).
try {
    Set-Service -Name WinRM -StartupType Automatic -ErrorAction Stop
    Start-Service -Name WinRM -ErrorAction Stop

    # A local administrator authenticating remotely is otherwise subject to
    # UAC token filtering after the first reboot.  The Packer account must
    # retain its elevated token for machine-wide updates and tuning.  The seal
    # script removes this build-only policy before Sysprep shuts the VM down.
    $uacPolicyPath = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System'
    New-ItemProperty -Path $uacPolicyPath -Name 'LocalAccountTokenFilterPolicy' `
        -PropertyType DWord -Value 1 -Force -ErrorAction Stop | Out-Null
    Write-Log 'Enabled full remote token for the temporary build administrator.'

    Set-Item -Path WSMan:\localhost\Service\Auth\Basic -Value $true -ErrorAction Stop
    Set-Item -Path WSMan:\localhost\Service\AllowUnencrypted -Value $false -ErrorAction Stop

    $cert = Get-ChildItem -Path Cert:\LocalMachine\My |
        Where-Object {
            $_.Subject -eq "CN=$env:COMPUTERNAME" -and
            $_.HasPrivateKey -and
            $_.NotAfter -gt (Get-Date).AddDays(30)
        } | Select-Object -First 1

    if (-not $cert) {
        $dnsNames = @($env:COMPUTERNAME)
        $ip = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
            Select-Object -First 1).IPAddress
        if ($ip) { $dnsNames += $ip }
        Write-Log "Creating WinRM HTTPS certificate for: $($dnsNames -join ', ')"
        $cert = New-SelfSignedCertificate `
            -DnsName $dnsNames `
            -CertStoreLocation 'Cert:\LocalMachine\My' `
            -KeyAlgorithm RSA `
            -KeyLength 2048 `
            -NotAfter (Get-Date).AddYears(5) `
            -Type SSLServerAuthentication
    }

    # Query the listener collection before applying selectors.  Querying a
    # nonexistent listener by selector throws WSManFault 0x80338000 instead of
    # returning $null, which previously prevented the initial HTTPS listener
    # from being created.
    $listener = @(Get-WSManInstance -ResourceURI 'winrm/config/Listener' -Enumerate `
        -ErrorAction Stop | Where-Object { $_.Transport -eq 'HTTPS' -and $_.Address -eq '*' }) |
        Select-Object -First 1

    if ($listener -and $listener.CertificateThumbprint -ne $cert.Thumbprint) {
        Write-Log 'Replacing WinRM HTTPS listener with the current certificate.'
        Remove-WSManInstance -ResourceURI 'winrm/config/Listener' `
            -SelectorSet @{ Transport = 'HTTPS'; Address = '*' } -ErrorAction SilentlyContinue
        $listener = $null
    }
    if (-not $listener) {
        New-WSManInstance -ResourceURI 'winrm/config/Listener' `
            -SelectorSet @{ Transport = 'HTTPS'; Address = '*' } `
            -ValueSet @{ Hostname = $env:COMPUTERNAME; CertificateThumbprint = $cert.Thumbprint } |
            Out-Null
        Write-Log 'WinRM HTTPS listener created on port 5986.'
    } else {
        Write-Log 'WinRM HTTPS listener already present.'
    }

    $ruleName = 'pvepack WinRM HTTPS 5986'
    $rule = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if (-not $rule) {
        $params = @{
            DisplayName = $ruleName
            Direction   = 'Inbound'
            Action      = 'Allow'
            Protocol    = 'TCP'
            LocalPort   = 5986
            Profile     = 'Private,Domain'
            Enabled     = 'True'
        }
        if ($BuildHostCidr) { $params['RemoteAddress'] = $BuildHostCidr }
        New-NetFirewallRule @params | Out-Null
        Write-Log "Firewall rule created: $ruleName (remote: $(if ($BuildHostCidr) { $BuildHostCidr } else { 'not scoped' }))"
    } else {
        Set-NetFirewallRule -DisplayName $ruleName -Enabled True -Profile 'Private,Domain' -Action Allow
        if ($BuildHostCidr) {
            Set-NetFirewallRule -DisplayName $ruleName -RemoteAddress $BuildHostCidr
            Write-Log "Firewall rule updated with build-host scope: $BuildHostCidr"
        }
    }
    if (-not $BuildHostCidr) {
        Write-Log -Level WARN -Message 'WinRM firewall rule is not address-scoped; pass -BuildHostCidr and keep the build VM on an isolated VLAN.'
    }

    $tcp = Get-NetTCPConnection -LocalPort 5986 -State Listen -ErrorAction SilentlyContinue
    if (-not $tcp) {
        throw 'Port 5986 is not listening after WinRM listener creation.'
    }
    $state['winrm_https'] = $true
    Save-State -State $state

    if ($AllowHttpFallback) {
        Write-Log -Level WARN -Message 'Creating WinRM HTTP fallback on 5985 (Packer must use winrm_use_ssl=false, winrm_port=5985).'
        $http = Get-WSManInstance -ResourceURI 'winrm/config/Listener' `
            -SelectorSet @{ Transport = 'HTTP'; Address = '*' } -ErrorAction SilentlyContinue
        if (-not $http) {
            New-WSManInstance -ResourceURI 'winrm/config/Listener' `
                -SelectorSet @{ Transport = 'HTTP'; Address = '*' } | Out-Null
        }
        Set-Item -Path WSMan:\localhost\Service\AllowUnencrypted -Value $true
        $httpRuleName = 'pvepack WinRM HTTP 5985'
        if (-not (Get-NetFirewallRule -DisplayName $httpRuleName -ErrorAction SilentlyContinue)) {
            $params = @{
                DisplayName = $httpRuleName
                Direction   = 'Inbound'
                Action      = 'Allow'
                Protocol    = 'TCP'
                LocalPort   = 5985
                Profile     = 'Private,Domain'
                Enabled     = 'True'
            }
            if ($BuildHostCidr) { $params['RemoteAddress'] = $BuildHostCidr }
            New-NetFirewallRule @params | Out-Null
        }
    }
} catch {
    Fail -Code 14 -Message "WinRM configuration failed: $($_.Exception.Message)"
}

# Time sync is best effort; failure is not fatal.
try {
    Set-Service -Name w32time -StartupType Automatic -ErrorAction Stop
    Start-Service -Name w32time -ErrorAction Stop
    & "$env:SystemRoot\System32\w32tm.exe" /resync /force 2>&1 | Out-Null
} catch {
    Write-Log -Level WARN -Message "Time sync setup failed (non-fatal): $($_.Exception.Message)"
}

$state['reboot_pending'] = $script:RebootPending
Save-State -State $state
Write-Log "Bootstrap complete. reboot_pending=$($script:RebootPending)"

# The specialize launcher schedules this task as SYSTEM every minute so an
# early, offline attempt cannot prevent WinRM setup. Delete it only after every
# bootstrap step succeeds; failures remain scheduled and keep diagnostics in
# C:\Windows\Temp.
& schtasks.exe /Delete /TN 'pvepack-bootstrap-system' /F 2>$null | Out-Null
exit 0
