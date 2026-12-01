param([ValidateSet('observe','apply-vm','apply-hosted')][string]$Mode = 'observe')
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
    if ($Mode -eq 'observe') {
        $known = @('READ_OK','READ_FAILED','TOKEN_MISSING','SCHEMA_UNEXPECTED','ONLINE_IDLE','ONLINE_BUSY','OFFLINE','NOT_FOUND','UNKNOWN')
        $billingStatus = if ($report.billing.status -in $known) { $report.billing.status } else { 'UNKNOWN' }
        $vmStatus = if ($report.vm.status -in $known) { $report.vm.status } else { 'UNKNOWN' }
        Write-Host "BILLING_STATUS=$billingStatus"
        Write-Host "VM_STATUS=$vmStatus"
        if ($report.billing.schemaCode -in @('BILLING_AMOUNT_MISSING','BILLING_AMOUNT_TYPE','BILLING_AMOUNT_FORMAT','BILLING_AMOUNT_NEGATIVE','BILLING_ITEMS_MISSING','BILLING_MEASUREMENT_ERROR')) {
            Write-Host "BILLING_SCHEMA_CODE=$($report.billing.schemaCode)"
        }
        if ($billingStatus -ne 'READ_OK' -or $vmStatus -notin @('ONLINE_IDLE','ONLINE_BUSY','OFFLINE')) { exit 1 }
        $path = "orgs/$($env:GITHUB_REPOSITORY_OWNER)/actions/variables/CI_ROUTER_BOOTSTRAP"
        $raw = & gh api $path 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $raw) { throw 'Route variable unavailable.' }
        $current = $raw | Out-String | ConvertFrom-Json
        if ($current.visibility -notin @('private','selected','all')) { throw 'Unknown route visibility.' }
        Write-Host 'BILLING_OBSERVATION=VERIFIED'
        Write-Host 'VM_OBSERVATION=VERIFIED'
        Write-Host 'ROUTE_VARIABLE_READ=VERIFIED'
        if ($current.visibility -eq 'all') { Write-Host 'ROUTE_SCOPE=ALL' }
        else { Write-Host 'ROUTE_SCOPE=RESTRICTED' }
        Write-Host 'ROUTE_WRITE=NOT_TESTED'
        exit 0
    }
    # A public controller never allocates a private VM. This setting is consumed
    # by private workflows before GitHub assigns their runner.
    if ($env:ROUTE_CONTROL_ACTIVE -ne 'true') { throw 'Cutover not activated.' }
    if ($Mode -eq 'apply-vm') {
        if ($report.vm.status -notin @('ONLINE_IDLE','ONLINE_BUSY')) { throw 'VM availability not verified.' }
        $desired = 'self-hosted'
    } else {
        if ($report.recommendation -ne 'GITHUB_HOSTED_ESTIMATED') { throw 'Hosted headroom not established.' }
        $desired = 'github-hosted'
    }
    $path = "orgs/$($env:GITHUB_REPOSITORY_OWNER)/actions/variables/CI_ROUTER_BOOTSTRAP"
    $currentRaw = & gh api $path 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $currentRaw) { throw 'Existing route variable unavailable.' }
    $current = $currentRaw | Out-String | ConvertFrom-Json
    if ($current.visibility -notin @('private','selected')) { throw 'Route variable must be privately scoped.' }
    if ($current.value -eq $desired) { Write-Host 'ROUTE_ALREADY_SET'; exit 0 }
    & gh api -X PATCH $path -f "value=$desired" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Route update failed.' }
    $verified = & gh api $path 2>$null
    if ($LASTEXITCODE -ne 0 -or ($verified | Out-String | ConvertFrom-Json).value -ne $desired) { throw 'Route verification failed.' }
    Write-Host 'ROUTE_UPDATE_VERIFIED'
} catch {
    # Do not expose organization metadata, billing figures, credentials or VM identities.
    Write-Host 'ROUTE_CONTROL_FAILED'
    exit 1
}
