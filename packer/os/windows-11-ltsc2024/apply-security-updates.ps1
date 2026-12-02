#requires -Version 5.1
[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$reportPath = Join-Path $env:WINDIR 'Temp\pvepack-security-updates.json'
$allowedCategories = @('Security Updates', 'Critical Updates', 'Definition Updates', 'Update Rollups')
$policyPath = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate'
$pass = $env:PVEPACK_UPDATE_PASS
if (-not $pass) { $pass = 'unspecified' }
$FinalPass = $env:PVEPACK_UPDATE_FINAL -eq 'true'

function Write-Report([object]$Value) {
    $Value | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $reportPath -Encoding UTF8
}

New-Item -ItemType Directory -Force -Path $policyPath | Out-Null
New-ItemProperty -Path $policyPath -Name 'ExcludeWUDriversInQualityUpdate' -PropertyType DWord -Value 1 -Force | Out-Null
New-ItemProperty -Path $policyPath -Name 'ProductVersion' -PropertyType String -Value 'Windows 11' -Force | Out-Null
New-ItemProperty -Path $policyPath -Name 'TargetReleaseVersion' -PropertyType DWord -Value 1 -Force | Out-Null
New-ItemProperty -Path $policyPath -Name 'TargetReleaseVersionInfo' -PropertyType String -Value '24H2' -Force | Out-Null

$session = New-Object -ComObject Microsoft.Update.Session
$search = $session.CreateUpdateSearcher().Search("IsInstalled=0 and Type='Software' and IsHidden=0")
$selected = New-Object -ComObject Microsoft.Update.UpdateColl
$offered = @()
for ($index = 0; $index -lt $search.Updates.Count; $index++) {
    $update = $search.Updates.Item($index)
    $categories = @()
    for ($categoryIndex = 0; $categoryIndex -lt $update.Categories.Count; $categoryIndex++) {
        $categories += $update.Categories.Item($categoryIndex).Name
    }
    $isPreview = $update.Title -match '(?i)\bpreview\b'
    $allowed = (@($categories | Where-Object { $_ -in $allowedCategories }).Count -gt 0) -and -not $isPreview
    $offered += [ordered]@{
        title = $update.Title
        categories = $categories
        selected = $allowed
        exclusion = if ($isPreview) { 'preview' } elseif ($allowed) { $null } else { 'category' }
    }
    if ($allowed) {
        if (-not $update.EulaAccepted) { $update.AcceptEula() }
        [void]$selected.Add($update)
    }
}

$installed = @()
$rebootRequired = $false
if ($FinalPass -and $selected.Count -gt 0) {
    Write-Report ([ordered]@{
        generated_at = (Get-Date).ToUniversalTime().ToString('o')
        pass = $pass
        final_pass = $true
        allowed_categories = $allowedCategories
        offered = $offered
        error = "$($selected.Count) allowed update(s) remain after the bounded update passes"
    })
    throw "$($selected.Count) allowed update(s) remain after the bounded update passes"
}
if ($selected.Count -gt 0) {
    $download = $session.CreateUpdateDownloader()
    $download.Updates = $selected
    $downloadResult = $download.Download()
    if ($downloadResult.ResultCode -ne 2) {
        Write-Report ([ordered]@{
            generated_at = (Get-Date).ToUniversalTime().ToString('o')
            allowed_categories = $allowedCategories
            offered = $offered
            error = "Windows Update download failed with result code $($downloadResult.ResultCode)"
        })
        throw "Windows Update download failed with result code $($downloadResult.ResultCode)"
    }
    $installer = $session.CreateUpdateInstaller()
    $installer.Updates = $selected
    $result = $installer.Install()
    $rebootRequired = [bool]$result.RebootRequired
    $failedUpdates = @()
    for ($index = 0; $index -lt $selected.Count; $index++) {
        $item = $selected.Item($index)
        $itemResult = $result.GetUpdateResult($index)
        $installed += [ordered]@{ title = $item.Title; result_code = $itemResult.ResultCode; hresult = $itemResult.HResult }
        if ($itemResult.ResultCode -ne 2) { $failedUpdates += $item.Title }
    }
    if ($failedUpdates.Count -gt 0) {
        Write-Report ([ordered]@{
            generated_at = (Get-Date).ToUniversalTime().ToString('o')
            allowed_categories = $allowedCategories
            offered = $offered
            installed = $installed
            reboot_required = $rebootRequired
            error = "Windows Update install failed: $($failedUpdates -join '; ')"
        })
        throw "Windows Update install failed: $($failedUpdates -join '; ')"
    }
}

Write-Report ([ordered]@{
    generated_at = (Get-Date).ToUniversalTime().ToString('o')
    pass = $pass
    final_pass = [bool]$FinalPass
    allowed_categories = $allowedCategories
    offered = $offered
    installed = $installed
    reboot_required = $rebootRequired
})
exit 0
