param(
    [string]$Organization = '',
    [string]$RunnerName = '',
    [decimal]$IncludedComputeUsd = 0,
    [decimal]$SafetyReserveUsd = 1,
    [int]$ExpectedWindowsMinutes = 30,
    [switch]$SelfTest
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

# Diagnostic-only. No GitHub writes, no retries or automation of billing/runner settings.
function Parse-Money([object]$Value) {
    [decimal]$number = 0
    if ($null -eq $Value) { throw 'BILLING_AMOUNT_MISSING' }
    if ($Value -is [bool] -or $Value -is [array] -or $Value -is [System.Collections.IDictionary]) {
        throw 'BILLING_AMOUNT_TYPE'
    }
    $text = [Convert]::ToString($Value, [Globalization.CultureInfo]::InvariantCulture)
    if (-not [decimal]::TryParse($text,[Globalization.NumberStyles]::Float,
        [Globalization.CultureInfo]::InvariantCulture,[ref]$number)) {
        throw 'BILLING_AMOUNT_FORMAT'
    }
    if ($number -lt 0) { throw 'BILLING_AMOUNT_NEGATIVE' }
    return $number
}
function Measure-Billing([object]$Payload,[decimal]$Allowance) {
    if ($null -eq $Payload -or $null -eq $Payload.usageItems) {
        throw 'BILLING_ITEMS_MISSING'
    }
    [decimal]$gross = 0
    foreach ($item in @($Payload.usageItems)) {
        $product = [string]$item.product
        if ($product -eq 'Actions' -or $product -match '(?i)cloud.?sandbox') {
            $gross += (Parse-Money $item.grossAmount)
        }
    }
    $class = 'ALLOWANCE_UNKNOWN'
    $left = $null
    if ($Allowance -gt 0) {
        $left = [Math]::Max([decimal]0,$Allowance-$gross)
        $class = if ($gross -ge $Allowance) {'POSSIBLE_EXHAUSTION'} else {'ESTIMATED_HEADROOM'}
    }
    return [pscustomobject]@{
        status = 'READ_OK'
        grossUsd = $gross
        includedUsd = $(if ($Allowance -gt 0) {$Allowance} else {$null})
        estimatedLeftUsd = $left
        estimate = $class
        exactBalanceConfirmed = $false
    }
}
function Measure-Runner([object]$Payload,[string]$Name) {
    if ($null -eq $Payload -or $null -eq $Payload.runners) {
        throw 'Runner inventory missing.'
    }
    $matches = @($Payload.runners | Where-Object { [string]$_.name -ceq $Name })
    if ($matches.Count -ne 1) {
        return [pscustomobject]@{ status='NOT_FOUND'; runner=$Name; busy=$null }
    }
    $item = $matches[0]
    if ([string]$item.status -eq 'online') {
        return [pscustomobject]@{
            status = $(if ([bool]$item.busy) {'ONLINE_BUSY'} else {'ONLINE_IDLE'})
            runner = $Name
            busy = [bool]$item.busy
        }
    }
    if ([string]$item.status -eq 'offline') {
        return [pscustomobject]@{ status='OFFLINE'; runner=$Name; busy=$null }
    }
    return [pscustomobject]@{ status='UNKNOWN'; runner=$Name; busy=$null }
}
function Choose-Route([string]$HostedEvidence,[string]$VmStatus) {
    # A usage estimate is NEVER evidence that the hosted platform refused allocation.
    if ($HostedEvidence -eq 'VERIFIED_AVAILABLE') { return 'GITHUB_HOSTED' }
    if ($HostedEvidence -eq 'VERIFIED_BLOCKED') {
        if ($VmStatus -in @('ONLINE_BUSY','ONLINE_IDLE')) { return 'SELF_HOSTED' }
        if ($VmStatus -eq 'OFFLINE') { return 'NO_AVAILABLE_RUNNER' }
    }
    return 'REVIEW_REQUIRED'
}

function Get-EstimatedChoice([object]$Bill,[string]$Vm,[decimal]$Reserve,[int]$Minutes) {
    # Conservative budget estimate; it does NOT guarantee Hosted runner allocation.
    if ($null -eq $Bill -or $Bill.status -ne 'READ_OK' -or $null -eq $Bill.estimatedLeftUsd) { return 'REVIEW_REQUIRED' }
    [decimal]$required = $Reserve + ([decimal]$Minutes * [decimal]0.010)
    if ([decimal]$Bill.estimatedLeftUsd -gt $required) { return 'GITHUB_HOSTED_ESTIMATED' }
    if ($Vm -in @('ONLINE_IDLE','ONLINE_BUSY')) { return 'VM_ADVISED' }
    if ($Vm -eq 'OFFLINE') { return 'LOW_HEADROOM_VM_OFFLINE' }
    return 'REVIEW_REQUIRED'
}
function Read-Api([string]$Token,[string]$Endpoint,[string]$Property) {
    if ([string]::IsNullOrWhiteSpace($Token)) {
        return [pscustomobject]@{ status='TOKEN_MISSING'; payload=$null }
    }
    try {
        # Match the API version qualified by the controller's PAT probe.
        # Do not emit headers, response bodies, or exception details in public logs.
        $headers = @{
            Authorization = "Bearer $Token"
            Accept = 'application/vnd.github+json'
            'X-GitHub-Api-Version' = '2022-11-28'
            'User-Agent' = 'devops-capacity-observer'
        }
        $obj = Invoke-RestMethod -Uri ("https://api.github.com/" + $Endpoint) -Headers $headers -Method Get -TimeoutSec 25 -ErrorAction Stop
        if ($null -eq $obj.$Property) {
            return [pscustomobject]@{ status='SCHEMA_UNEXPECTED'; payload=$null }
        }
        return [pscustomobject]@{ status='READ_OK'; payload=$obj }
    } catch {
        return [pscustomobject]@{ status='READ_FAILED'; payload=$null }
    }
}
function Assert([bool]$Value,[string]$Message) {
    if (-not $Value) { throw ('CI_CAPACITY_SELFTEST_FAIL: '+$Message) }
}
if ($SelfTest) {
    $sample = [pscustomobject]@{
        usageItems=@(
            [pscustomobject]@{ product='Actions'; grossAmount=8 },
            [pscustomobject]@{ product='Cloud Sandbox'; grossAmount=1 },
            [pscustomobject]@{ product='Other'; grossAmount=99 }
        )
    }
    $bill = Measure-Billing $sample 12
    Assert ($bill.grossUsd -eq 9 -and $bill.estimate -eq 'ESTIMATED_HEADROOM' -and $bill.estimatedLeftUsd -eq 3) 'valid billing estimate'
    Assert (-not $bill.exactBalanceConfirmed) 'estimate promoted to authoritative balance'
    $bill = Measure-Billing $sample 8
    Assert ($bill.estimate -eq 'POSSIBLE_EXHAUSTION' -and $bill.estimatedLeftUsd -eq 0) 'risk classification'
    $bill = Measure-Billing $sample 0
    Assert ($bill.estimate -eq 'ALLOWANCE_UNKNOWN' -and $null -eq $bill.estimatedLeftUsd) 'missing allowance'
    Assert ((Parse-Money '1.25e-5') -eq [decimal]0.0000125) 'JSON exponent representation'
    Assert ((Parse-Money ([double]0.0000125)) -eq [decimal]0.0000125) 'small JSON numeric amount'
    Assert ((Measure-Billing ([pscustomobject]@{usageItems=@()}) 12).grossUsd -eq 0) 'empty monthly usage'
    $threw = $false
    try { [void](Measure-Billing ([pscustomobject]@{usageItems=@([pscustomobject]@{product='Actions';grossAmount=-1})}) 12) } catch { $threw=$true }
    Assert $threw 'reject negative billing data'
    $runners = [pscustomobject]@{ runners=@(
        [pscustomobject]@{name='example-runner';status='online';busy=$false},
        [pscustomobject]@{name='Other';status='offline';busy=$false}
    ) }
    $vm = Measure-Runner $runners 'example-runner'
    Assert ($vm.status -eq 'ONLINE_IDLE') 'online runner'
    $runners.runners[0].busy=$true
    Assert ((Measure-Runner $runners 'example-runner').status -eq 'ONLINE_BUSY') 'busy != offline'
    $runners.runners[0].status='offline'
    Assert ((Measure-Runner $runners 'example-runner').status -eq 'OFFLINE') 'offline runner'
    Assert ((Measure-Runner $runners 'missing').status -eq 'NOT_FOUND') 'missing runner'
    Assert ((Choose-Route 'VERIFIED_AVAILABLE' 'OFFLINE') -eq 'GITHUB_HOSTED') 'hosted independent of VM'
    Assert ((Choose-Route 'VERIFIED_BLOCKED' 'ONLINE_BUSY') -eq 'SELF_HOSTED') 'verified block with busy VM'
    Assert ((Choose-Route 'VERIFIED_BLOCKED' 'OFFLINE') -eq 'NO_AVAILABLE_RUNNER') 'both unavailable'
    Assert ((Choose-Route 'UNKNOWN' 'ONLINE_IDLE') -eq 'REVIEW_REQUIRED') 'unknown quota is not a switch'
    $well = Measure-Billing $sample 12
    Assert ((Get-EstimatedChoice $well 'OFFLINE' 1 30) -eq 'GITHUB_HOSTED_ESTIMATED') 'Hosted independent of VM'
    $low = Measure-Billing $sample 10
    Assert ((Get-EstimatedChoice $low 'ONLINE_IDLE' 1 30) -eq 'VM_ADVISED') 'Low headroom VM'
    Assert ((Get-EstimatedChoice $low 'ONLINE_BUSY' 1 30) -eq 'VM_ADVISED') 'Busy VM not offline'
    Assert ((Get-EstimatedChoice $low 'OFFLINE' 1 30) -eq 'LOW_HEADROOM_VM_OFFLINE') 'Low headroom offline'
    Assert ((Get-EstimatedChoice $low 'UNKNOWN' 1 30) -eq 'REVIEW_REQUIRED') 'Runner unknown'
    Assert ((Get-EstimatedChoice (Measure-Billing $sample 0) 'ONLINE_IDLE' 1 30) -eq 'REVIEW_REQUIRED') 'Unknown allowance'
    Write-Host 'CI_CAPACITY_SELFTEST_PASS billing/runner/unknown/safety-margin/no-write'
    exit 0
}
if ($Organization -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,38}$') { throw 'Invalid organization.' }
if ($RunnerName -notmatch '^[A-Za-z0-9_.-]{1,128}$') { throw 'Invalid runner name.' }
if ($IncludedComputeUsd -lt 0) { throw 'Allowance cannot be negative.' }
if ($SafetyReserveUsd -lt 0 -or $SafetyReserveUsd -gt 100) { throw 'Invalid safety reserve USD.' }
if ($ExpectedWindowsMinutes -lt 1 -or $ExpectedWindowsMinutes -gt 240) { throw 'Invalid expected Windows minutes.' }
$utc = [DateTimeOffset]::UtcNow
$billingPath = 'organizations/'+$Organization+'/settings/billing/usage/summary?year='+$utc.Year+'&month='+$utc.Month
$runnerPath = 'orgs/'+$Organization+'/actions/runners?name='+[uri]::EscapeDataString($RunnerName)+'&per_page=100'
$billingRead = Read-Api $env:CI_BILLING_TOKEN $billingPath 'usageItems'
$runnerRead = Read-Api $env:CI_RUNNER_STATUS_TOKEN $runnerPath 'runners'
$allowanceSource='UNKNOWN'
if ($IncludedComputeUsd -gt 0) {
    $allowanceSource='VERIFIED_CONFIGURATION'
} elseif ($billingRead.status -eq 'READ_OK') {
    # Only recognize exact GitHub organization plans with published allowances.
    $org = Read-Api $env:CI_BILLING_TOKEN ('orgs/'+$Organization) 'plan'
    if ($org.status -eq 'READ_OK') {
        switch (([string]$org.payload.plan.name).ToLowerInvariant()) {
            'free' { $IncludedComputeUsd=[decimal]12; $allowanceSource='GITHUB_ORG_FREE' }
            'team' { $IncludedComputeUsd=[decimal]18; $allowanceSource='GITHUB_ORG_TEAM' }
        }
    }
}
$billing = [pscustomobject]@{status=$billingRead.status;estimate='UNKNOWN';exactBalanceConfirmed=$false}
$vm = [pscustomobject]@{status=$runnerRead.status;runner=$RunnerName;busy=$null}
if ($billingRead.status -eq 'READ_OK') {
    try { $billing = Measure-Billing $billingRead.payload $IncludedComputeUsd }
    catch {
        $schemaCode = 'BILLING_MEASUREMENT_ERROR'
        if ($_.Exception.Message -in @('BILLING_AMOUNT_MISSING','BILLING_AMOUNT_TYPE','BILLING_AMOUNT_FORMAT','BILLING_AMOUNT_NEGATIVE','BILLING_ITEMS_MISSING')) {
            $schemaCode = $_.Exception.Message
        }
        $billing = [pscustomobject]@{status='SCHEMA_UNEXPECTED';estimate='UNKNOWN';exactBalanceConfirmed=$false;schemaCode=$schemaCode}
    }
}
if ($runnerRead.status -eq 'READ_OK') {
    try { $vm=Measure-Runner $runnerRead.payload $RunnerName }
    catch { $vm = [pscustomobject]@{status='SCHEMA_UNEXPECTED';runner=$RunnerName;busy=$null} }
}
# No authoritative hosted allocation signal is available through billing summary alone.
[pscustomobject]@{
    organization = $Organization
    billingPeriodUtc = $utc.ToString('yyyy-MM')
    billing = $billing
    vm = $vm
    allowanceSource = $allowanceSource
    safetyReserveUsd = $SafetyReserveUsd
    expectedWindowsMinutes = $ExpectedWindowsMinutes
    hostedAllocationEvidence = 'UNKNOWN'
    recommendation = (Get-EstimatedChoice $billing $vm.status $SafetyReserveUsd $ExpectedWindowsMinutes)
    noAutomaticWrites = $true
} | ConvertTo-Json -Depth 8
