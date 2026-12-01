param([ValidateSet('observe','verify-write','automatic','apply-vm','apply-hosted')][string]$Mode = 'observe')
$ErrorActionPreference = 'Stop'
try {
    $config = $env:ROUTE_CONFIG_JSON | ConvertFrom-Json
    if (-not $config.runnerName -or -not $env:GH_TOKEN) { throw 'Missing configuration.' }
    $parameters = @{ Organization = $env:GITHUB_REPOSITORY_OWNER; RunnerName = [string]$config.runnerName }
    if ($null -ne $config.includedComputeUsd) { $parameters.IncludedComputeUsd = [decimal]$config.includedComputeUsd }
    if ($null -ne $config.safetyReserveUsd) { $parameters.SafetyReserveUsd = [decimal]$config.safetyReserveUsd }
    if ($null -ne $config.expectedWindowsMinutes) { $parameters.ExpectedWindowsMinutes = [int]$config.expectedWindowsMinutes }
    $env:CI_BILLING_TOKEN = $env:GH_TOKEN
    $env:CI_RUNNER_STATUS_TOKEN = $env:GH_TOKEN
    $report = (& (Join-Path $PSScriptRoot 'Get-OrgCiCapacity.ps1') @parameters | Out-String | ConvertFrom-Json)
    if ($report.noAutomaticWrites -ne $true) { throw 'Invalid observer output.' }
    if ($report.recommendation -notin @('VM_ADVISED','LOW_HEADROOM_VM_OFFLINE','GITHUB_HOSTED_ESTIMATED','REVIEW_REQUIRED')) { throw 'Unknown recommendation.' }
    Write-Host "ROUTE_RECOMMENDATION=$($report.recommendation)"
    $known = @('READ_OK','READ_FAILED','TOKEN_MISSING','SCHEMA_UNEXPECTED','ONLINE_IDLE','ONLINE_BUSY','OFFLINE','NOT_FOUND','UNKNOWN')
    $billingStatus = if ($report.billing.status -in $known) { $report.billing.status } else { 'UNKNOWN' }
    $vmStatus = if ($report.vm.status -in $known) { $report.vm.status } else { 'UNKNOWN' }
    Write-Host "BILLING_STATUS=$billingStatus"
    Write-Host "VM_STATUS=$vmStatus"
    $path = "orgs/$($env:GITHUB_REPOSITORY_OWNER)/actions/variables/CI_ROUTER_BOOTSTRAP"
    $raw = & gh api $path 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $raw) { throw 'Route variable unavailable.' }
    $current = $raw | Out-String | ConvertFrom-Json
    if ($current.visibility -notin @('private','selected')) { throw 'Route variable must remain privately scoped.' }
    if ([string]$current.value -notin @('','github-hosted','self-hosted')) { throw 'Unknown existing route mode.' }
    if ($Mode -eq 'observe') {
        if ($billingStatus -ne 'READ_OK' -or $vmStatus -notin @('ONLINE_IDLE','ONLINE_BUSY','OFFLINE')) { exit 1 }
        Write-Host 'ROUTE_OBSERVATION=VERIFIED'
        exit 0
    }
    if ($Mode -eq 'verify-write') {
        # Confirm organization variable write authorization without changing its value.
        $desired = [string]$current.value
    } elseif ($Mode -eq 'automatic') {
        # Unknown billing/VM status is not quota evidence. Never modify payment
        # or budget settings. Recovery uses the current UTC billing month.
        switch ($report.recommendation) {
            'VM_ADVISED' { $desired = 'self-hosted' }
            'GITHUB_HOSTED_ESTIMATED' { $desired = 'github-hosted' }
            default { Write-Host 'ROUTE_HELD_UNKNOWN_OR_UNAVAILABLE'; exit 0 }
        }
    } elseif ($Mode -eq 'apply-vm') {
        if ($vmStatus -notin @('ONLINE_IDLE','ONLINE_BUSY')) { throw 'VM availability not verified.' }
        $desired = 'self-hosted'
    } else {
        if ($report.recommendation -ne 'GITHUB_HOSTED_ESTIMATED') { throw 'Hosted headroom not established.' }
        $desired = 'github-hosted'
    }
    if ($Mode -ne 'verify-write' -and [string]$current.value -eq $desired) {
        Write-Host "ROUTE_ALREADY_SET=$desired"
        exit 0
    }
    & gh api -X PATCH $path -f "value=$desired" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Route update failed.' }
    $verified = & gh api $path 2>$null
    if ($LASTEXITCODE -ne 0 -or [string]($verified | Out-String | ConvertFrom-Json).value -ne $desired) { throw 'Route verification failed.' }
    if ($Mode -eq 'verify-write') { Write-Host 'ROUTE_WRITE_PERMISSION=VERIFIED_UNCHANGED' }
    else { Write-Host "ROUTE_UPDATE_VERIFIED=$desired" }
} catch {
    # Do not expose organization metadata, billing figures, credentials or VM identities.
    Write-Host 'ROUTE_CONTROL_FAILED'
    exit 1
}
