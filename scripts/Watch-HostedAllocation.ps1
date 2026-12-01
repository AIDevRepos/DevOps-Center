param([int]$StallMinutes=20,[int]$WaitSeconds=180,[switch]$SelfTest,
      [switch]$CompletedFailureOnly,[switch]$QueuedStallOnly,[switch]$DryRun,[long]$TargetRunId=0,[string]$TargetWorkflowName='')
$ErrorActionPreference = 'Stop'
$repos = @($env:GITHUB_REPOSITORY)

function Test-HostedWindowsJob([object]$Job) {
    $labels = @($Job.labels)
    return ($labels.Count -eq 1 -and $labels[0] -in @('windows-latest','windows-2022','windows-2025'))
}
function Get-AllocationProblem([object]$Run, [object[]]$Jobs, [int]$LimitMinutes, [DateTimeOffset]$Now) {
    if ($Run.event -notin @('push','pull_request') -or $Run.run_attempt -ne 1) { return $null }
    if ($Run.status -notin @('queued','in_progress','completed')) { return $null }
    $hosted = @($Jobs | Where-Object { Test-HostedWindowsJob $_ })
    if ($hosted.Count -eq 0) { return $null }
    $active = @($hosted | Where-Object { $_.status -eq 'in_progress' -and -not [string]::IsNullOrWhiteSpace($_.runner_name) })
    if ($active.Count -gt 0) { return $null }

    # A failure with no allocated runner or steps is a platform pre-run failure,
    # not a source-code test failure. This does not prove a billing quota issue.
    if ($Run.status -eq 'completed' -and $Run.conclusion -eq 'failure') {
        $platformFailures = @($hosted | Where-Object {
            $_.status -eq 'completed' -and $_.conclusion -eq 'failure' -and
            [string]::IsNullOrWhiteSpace($_.runner_name) -and
            ($null -eq $_.steps -or @($_.steps).Count -eq 0)
        })
        $realFailures = @($Jobs | Where-Object {
            $_.conclusion -eq 'failure' -and $_.id -notin @($platformFailures | ForEach-Object { $_.id })
        })
        if ($platformFailures.Count -gt 0 -and $realFailures.Count -eq 0) {
            return 'pre-run-hosted-allocation-failure'
        }
        return $null
    }

    if ($Run.status -in @('queued','in_progress') -and
        ($Now - [DateTimeOffset]::Parse($Run.created_at)).TotalMinutes -ge $LimitMinutes) {
        $waiting = @($hosted | Where-Object {
            $_.status -eq 'queued' -and
            ($Now - [DateTimeOffset]::Parse($_.created_at)).TotalMinutes -ge $LimitMinutes
        })
        if ($waiting.Count -gt 0) { return 'hosted-allocation-stall' }
    }
    return $null
}

function Get-SafeAllocationFailure([object]$Run, [object[]]$Jobs) {
    # Conservative mode never cancels running/queued work or retries test failures.
    if ($Run.event -notin @('push','pull_request') -or
        $Run.run_attempt -ne 1 -or $Run.status -ne 'completed' -or
        $Run.conclusion -ne 'failure' -or @($Jobs).Count -eq 0) { return $null }
    # A full rerun changes runner only for workflows using the central router.
    # The router itself may be the failed, unallocated hosted job.
    $routerJobs = @($Jobs | Where-Object { [string]$_.name -match '(^|/)\s*Resolve organization CI runner mode$' })
    if ($routerJobs.Count -ne 1) { return $null }
    $failedJobs = @($Jobs | Where-Object { $_.conclusion -eq 'failure' })
    if ($failedJobs.Count -eq 0) { return $null }
    foreach ($job in $failedJobs) {
        if (-not (Test-HostedWindowsJob $job) -or
            -not [string]::IsNullOrWhiteSpace([string]$job.runner_name) -or
            ($null -ne $job.steps -and @($job.steps).Count -gt 0)) { return $null }
    }
    # A full rerun re-evaluates the router, but must not replay a successful
    # product/test job. Only the central routing job may already have succeeded.
    if (@($Jobs | Where-Object { $_.status -in @('queued','in_progress') }).Count -gt 0) { return $null }
    if (@($Jobs | Where-Object {
        $_.conclusion -eq 'success' -and
        [string]$_.name -notmatch '(^|/)\s*Resolve organization CI runner mode$'
    }).Count -gt 0) { return $null }
    return 'pre-run-hosted-allocation-failure'
}


# VM-only queue watchdog: stalled allocation is NOT proof of exhausted billing.
function Get-SafeQueuedStall([object]$Run,[object[]]$Jobs,[string]$Name,[int]$Minutes,[DateTimeOffset]$Now) {
    if ([string]$Run.name -cne $Name -or $Run.event -notin @('push','pull_request') -or
        [int]$Run.run_attempt -ne 1 -or $Run.status -notin @('queued','in_progress') -or
        $Minutes -lt 20 -or @($Jobs).Count -eq 0) { return $false }
    $routers=@($Jobs | Where-Object { [string]$_.name -match '(^|/)\s*Resolve (organization CI runner mode|central Windows runner)$' })
    if ($routers.Count -ne 1) { return $false }
    foreach ($job in $Jobs) {
        $isRouter=([long]$job.id -eq [long]$routers[0].id)
        if ($isRouter) {
            if ($job.status -notin @('queued','completed') -or
                ($job.status -eq 'completed' -and $job.conclusion -ne 'success') -or
                ($job.status -eq 'queued' -and (-not [string]::IsNullOrWhiteSpace([string]$job.runner_name) -or @($job.steps).Count -gt 0))) { return $false }
        } else {
            if ($job.status -notin @('queued','waiting') -or
                -not [string]::IsNullOrWhiteSpace([string]$job.runner_name) -or
                @($job.steps | Where-Object { $_.status -in @('in_progress','completed') }).Count -gt 0) { return $false }
        }
    }
    foreach ($job in $Jobs) {
        if ($job.status -eq 'queued' -and (Test-HostedWindowsJob $job) -and
            [string]::IsNullOrWhiteSpace([string]$job.runner_name)) {
            $created=[DateTimeOffset]::MinValue
            if ([DateTimeOffset]::TryParse([string]$job.created_at,[ref]$created) -and
                ($Now-$created).TotalMinutes -ge $Minutes) { return $true }
        }
    }
    return $false
}
# The external workflow guard should also enforce mutually exclusive mode inputs.
function Assert-WatchdogMode([bool]$Complete,[bool]$Queue) {
    if ($Complete -and $Queue) { throw 'WATCHDOG_MODES_MUTUALLY_EXCLUSIVE' }
}
function Test-PushHeadCurrent([object]$Run,[object]$BranchRecord) {
    if ([string]$Run.event -ne 'push') { return $true }
    if ($null -eq $BranchRecord -or [string]::IsNullOrWhiteSpace([string]$Run.head_branch)) { return $false }
    return ([string]$BranchRecord.name -ceq [string]$Run.head_branch -and
            [string]$BranchRecord.commit.sha -ceq [string]$Run.head_sha)
}
function Test-SafeQueuedStall {
    $now=[DateTimeOffset]::UtcNow
    $run=[pscustomobject]@{name='Organization CI';event='push';run_attempt=1;status='in_progress'}
    $router=[pscustomobject]@{id=1;name='route / Resolve organization CI runner mode';status='completed';conclusion='success';runner_name='VM';labels=@('self-hosted');steps=@()}
    $queue=[pscustomobject]@{id=2;name='build';status='queued';conclusion=$null;runner_name='';labels=@('windows-latest');created_at=$now.AddMinutes(-31).ToString('o');steps=@()}
    if (-not (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now)) { throw 'Safe queue missed' }
    $queue.labels=@('windows-2022')
    if (-not (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now)) { throw 'Pinned Windows queue missed' }
    $queue.labels=@('self-hosted','Windows','X64','windows-2022')
    if (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now) { throw 'Self-hosted job selected' }
    $queue.labels=@('windows-latest')
    $queue.created_at=$now.AddMinutes(-3).ToString('o')
    if (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now) { throw 'Recent queue selected' }
    $queue.created_at=$now.AddMinutes(-31).ToString('o')
    $queue.runner_name='Hosted'
    if (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now) { throw 'Allocated work selected' }
    $queue.runner_name=''
    $active=[pscustomobject]@{id=3;name='test';status='in_progress';conclusion=$null;runner_name='VM';labels=@('self-hosted');steps=@()}
    if (Get-SafeQueuedStall $run @($router,$queue,$active) 'Organization CI' 30 $now) { throw 'Active work selected' }
    $done=[pscustomobject]@{id=4;name='test';status='completed';conclusion='success';runner_name='VM';labels=@('self-hosted');steps=@()}
    if (Get-SafeQueuedStall $run @($router,$queue,$done) 'Organization CI' 30 $now) { throw 'Successful work selected' }
    $run.run_attempt=2
    if (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now) { throw 'Attempt 2 selected' }
    $run.run_attempt=1
    $run.status='completed'
    if (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now) { throw 'Completed selected' }
    $run.status='in_progress'
    if (Get-SafeQueuedStall $run @($queue) 'Organization CI' 30 $now) { throw 'Unrecognized router selected' }
    $router.status='queued'
    if (Get-SafeQueuedStall $run @($router,$queue) 'Organization CI' 30 $now) { throw 'Allocated queued router selected' }
    $router.status='completed'
    $push=[pscustomobject]@{event='push';head_branch='main';head_sha='abc'}
    $head=[pscustomobject]@{name='main';commit=[pscustomobject]@{sha='abc'}}
    if (-not (Test-PushHeadCurrent $push $head)) { throw 'Current push branch rejected' }
    $head.commit.sha='def'
    if (Test-PushHeadCurrent $push $head) { throw 'Stale push branch accepted' }
    $conflict=$false
    try { Assert-WatchdogMode $true $true } catch { $conflict=($_.Exception.Message -eq 'WATCHDOG_MODES_MUTUALLY_EXCLUSIVE') }
    if (-not $conflict) { throw 'Both watchdog modes accepted' }
    Assert-WatchdogMode $true $false
    Assert-WatchdogMode $false $true
    Write-Host 'WATCHDOG_QUEUE_SELFTEST_PASS'
}

function Test-AllocationProblem {
    $now = [DateTimeOffset]::UtcNow
    $old = $now.AddMinutes(-30).ToString('o')
    $recent = $now.AddMinutes(-1).ToString('o')
    $base = [pscustomobject]@{ event='pull_request';run_attempt=1;status='completed';conclusion='failure';created_at=$recent }
    $failed = [pscustomobject]@{id=1;status='completed';conclusion='failure';labels=@('windows-latest');runner_name='';steps=@();created_at=$recent}
    $testFailure = [pscustomobject]@{id=2;status='completed';conclusion='failure';labels=@('windows-latest');runner_name='Hosted-1';steps=@([pscustomobject]@{name='Test';conclusion='failure'});created_at=$recent}
    $early = Get-AllocationProblem $base @($failed) 20 $now
    if ($early -ne 'pre-run-hosted-allocation-failure') { throw 'Platform allocation failure not recognized.' }
    if (Get-AllocationProblem $base @($testFailure) 20 $now) { throw 'Product test failure classified as allocation failure.' }
    if (Get-AllocationProblem $base @($failed,$testFailure) 20 $now) { throw 'Mixed test failure classified as allocation failure.' }
    $base.run_attempt=2
    if (Get-AllocationProblem $base @($failed) 20 $now) { throw 'Repeated workflow run selected for another automatic retry.' }
    $base.run_attempt=1
    $base.status='in_progress'
    $base.conclusion=$null
    $base.created_at=$old
    $queued = [pscustomobject]@{id=3;status='queued';conclusion=$null;labels=@('windows-latest');runner_name='';steps=@();created_at=$old}
    if ((Get-AllocationProblem $base @($queued) 20 $now) -ne 'hosted-allocation-stall') { throw 'Long queue not recognized.' }
    $queued.created_at=$recent
    if (Get-AllocationProblem $base @($queued) 20 $now) { throw 'Recent queue incorrectly classified.' }
    # Conservative completed-only negative and positive classification tests.
    $safeRun = [pscustomobject]@{event='pull_request';run_attempt=1;status='completed';conclusion='failure';created_at=$old}
    $routeJob = [pscustomobject]@{id=4;name='route / Resolve organization CI runner mode';status='completed';conclusion='success';labels=@('self-hosted');runner_name='Windows-1';steps=@([pscustomobject]@{name='route';conclusion='success'})}
    $failedHosted = [pscustomobject]@{id=5;name='dll';status='completed';conclusion='failure';labels=@('windows-latest');runner_name='';steps=@()}
    $passedHosted = [pscustomobject]@{id=6;name='inline';status='completed';conclusion='success';labels=@('windows-latest');runner_name='Hosted-1';steps=@([pscustomobject]@{name='Build';conclusion='success'})}
    $runningJob = [pscustomobject]@{id=7;name='other';status='in_progress';conclusion=$null;labels=@('self-hosted');runner_name='Windows-2';steps=@([pscustomobject]@{name='Test';conclusion=$null})}
    $realFailure = [pscustomobject]@{id=8;name='compile';status='completed';conclusion='failure';labels=@('windows-latest');runner_name='Hosted-1';steps=@([pscustomobject]@{name='Compile';conclusion='failure'})}
    if ((Get-SafeAllocationFailure $safeRun @($routeJob,$failedHosted)) -ne 'pre-run-hosted-allocation-failure') { throw 'Safe pre-run failure was rejected.' }
    $failedHosted.labels=@('windows-2025')
    if (-not (Get-SafeAllocationFailure $safeRun @($routeJob,$failedHosted))) { throw 'Pinned Windows allocation failure missed.' }
    $failedHosted.labels=@('windows-latest')
    if (Get-SafeAllocationFailure $safeRun @($routeJob,$failedHosted,$passedHosted)) { throw 'Would rerun successful product job.' }
    if (Get-SafeAllocationFailure $safeRun @($routeJob,$failedHosted,$runningJob)) { throw 'Would interrupt running job.' }
    if (Get-SafeAllocationFailure $safeRun @($routeJob,$failedHosted,$realFailure)) { throw 'Would rerun compiler failure.' }
    if (Get-SafeAllocationFailure $safeRun @($failedHosted)) { throw 'Would rerun unrelated hosted workflow.' }
    $failedRouter = [pscustomobject]@{id=9;name='route / Resolve organization CI runner mode';status='completed';conclusion='failure';labels=@('windows-latest');runner_name='';steps=@()}
    if ((Get-SafeAllocationFailure $safeRun @($failedRouter)) -ne 'pre-run-hosted-allocation-failure') { throw 'Did not recognize unallocated router failure.' }
    $safeRun.status='in_progress'
    if (Get-SafeAllocationFailure $safeRun @($routeJob,$failedHosted)) { throw 'Would cancel running workflow.' }
    $safeRun.status='queued'
    if (Get-SafeAllocationFailure $safeRun @($failedHosted)) { throw 'Would cancel queued workflow.' }
    $safeRun.status='completed'
    $safeRun.run_attempt=2
    if (Get-SafeAllocationFailure $safeRun @($routeJob,$failedHosted)) { throw 'Would repeat automatic retry.' }
    Write-Host 'HOSTED_ALLOCATION_CLASSIFICATION_PASS platform/real-failure/mixed/retry/stall/recent/conservative'
}
function Invoke-GhJson([string]$Path) {
    $raw = & gh api $Path 2>&1
    if ($LASTEXITCODE -ne 0) { throw "GitHub API failed ($Path): $($raw | Out-String)" }
    return ($raw | Out-String | ConvertFrom-Json)
}
# Reusable watchdog runs only inside an authorized private VM job.
function Invoke-QueuedStall {
    $repo=[string]$repos[0]
    $runs=Invoke-GhJson "repos/$repo/actions/runs?per_page=100"
    foreach($run in $runs.workflow_runs) {
        if ([string]$run.name -cne $TargetWorkflowName -or $run.status -notin @('queued','in_progress')) { continue }
        $jobsJson=Invoke-GhJson "repos/$repo/actions/runs/$($run.id)/jobs?per_page=100&filter=latest"
        if ([int]$jobsJson.total_count -gt @($jobsJson.jobs).Count) { continue } # Truncated job results are not safe to cancel.
        if (-not (Get-SafeQueuedStall $run @($jobsJson.jobs) $TargetWorkflowName $StallMinutes ([DateTimeOffset]::UtcNow))) { continue }
        $current=Invoke-GhJson "repos/$repo/actions/runs/$($run.id)"
        if ([long]$current.id -ne [long]$run.id -or [string]$current.head_sha -cne [string]$run.head_sha) { continue }
        $freshJobs=Invoke-GhJson "repos/$repo/actions/runs/$($run.id)/jobs?per_page=100&filter=latest"
        if ([int]$freshJobs.total_count -gt @($freshJobs.jobs).Count) { continue }
        if (-not (Get-SafeQueuedStall $current @($freshJobs.jobs) $TargetWorkflowName $StallMinutes ([DateTimeOffset]::UtcNow))) { continue }
        if ($current.event -eq 'pull_request') {
            $prs=@($current.pull_requests)
            if ($prs.Count -ne 1) { continue }
            $pr=Invoke-GhJson "repos/$repo/pulls/$($prs[0].number)"
            if ($pr.state -ne 'open' -or [string]$pr.head.sha -cne [string]$current.head_sha -or [string]$pr.head.repo.full_name -cne $repo) { continue }
        } elseif ($current.event -eq 'push') {
            $branchName=[string]$current.head_branch
            if ([string]::IsNullOrWhiteSpace($branchName)) { continue }
            $branchRef=[uri]::EscapeDataString($branchName)
            try { $head=Invoke-GhJson "repos/$repo/branches/$branchRef" }
            catch { Write-Warning 'Queue watchdog skipped push: branch no longer readable.'; continue }
            if (-not (Test-PushHeadCurrent $current $head)) {
                Write-Host "WATCHDOG_QUEUE_SKIP stale push run=$($run.id)"
                continue
            }
        }
        Write-Host "WATCHDOG_QUEUE_DETECTED repo=$repo;run=$($run.id);notQuotaProof=true"
        if ($DryRun) {
            Write-Host "WATCHDOG_QUEUE_DRY_RUN eligible=true;wouldCancel=$($run.id);wouldRerunAttempt=2;actualWrites=0"
            continue
        }
        & gh api -X POST "repos/$repo/actions/runs/$($run.id)/cancel" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Cancellation not accepted; no rerun' }
        $deadline=[DateTimeOffset]::UtcNow.AddSeconds(120)
        $stopped=$null
        while ([DateTimeOffset]::UtcNow -lt $deadline) {
            Start-Sleep -Seconds 5
            $sample=Invoke-GhJson "repos/$repo/actions/runs/$($run.id)"
            if ($sample.status -eq 'completed') { $stopped=$sample; break }
        }
        if (-not $stopped -or $stopped.conclusion -ne 'cancelled') { throw 'Cancellation not confirmed; no duplicate rerun' }
        if ([int]$stopped.run_attempt -ne 1 -or [string]$stopped.head_sha -cne [string]$run.head_sha) { throw 'Run identity changed after cancellation' }
        if ($stopped.event -eq 'pull_request') {
            $prs=@($stopped.pull_requests)
            if ($prs.Count -ne 1) { throw 'Cancelled PR has no unique current target; no rerun' }
            $pr=Invoke-GhJson "repos/$repo/pulls/$($prs[0].number)"
            if ($pr.state -ne 'open' -or [string]$pr.head.sha -cne [string]$stopped.head_sha -or [string]$pr.head.repo.full_name -cne $repo) {
                Write-Host "WATCHDOG_QUEUE_SKIP PR changed during cancellation id=$($run.id)"
                return
            }
        } elseif ($stopped.event -eq 'push') {
            $branchRef=[uri]::EscapeDataString([string]$stopped.head_branch)
            try { $head=Invoke-GhJson "repos/$repo/branches/$branchRef" }
            catch { throw 'Cancelled stale push: branch is no longer readable; no rerun' }
            if (-not (Test-PushHeadCurrent $stopped $head)) {
                Write-Host "WATCHDOG_QUEUE_SKIP push superseded during cancellation id=$($run.id)"
                return
            }
        }
        & gh api -X POST "repos/$repo/actions/runs/$($run.id)/rerun" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'Cancelled run but rerun request rejected' }
        Write-Host "WATCHDOG_QUEUE_VM_RERUN repo=$repo;run=$($run.id);attempt=2;reason=stalled-not-proven-quota"
        return
    }
    Write-Host "WATCHDOG_QUEUE_OK dryRun=$DryRun;no eligible unallocated CI stall"
    return
}

# Same production queue path under a synthetic, in-memory gh API. Never talks to GitHub.
function Test-QueueLifecycleMock {
    $priorTarget=$script:TargetWorkflowName
    $priorStall=$script:StallMinutes
    $priorDryRun=$script:DryRun
    $priorRepo=$script:repos
    $priorGhToken=$env:GH_TOKEN
    $priorRouterToken=$env:ROUTER_TOKEN
    $script:TargetWorkflowName='Organization CI'
    $script:StallMinutes=30
    $script:repos=@('example-org/example-project')
    $env:GH_TOKEN='TEST_NO_NETWORK'
    $env:ROUTER_TOKEN='TEST_NO_NETWORK'
    $script:MockCancelCount=0
    $script:MockRerunCount=0
    $script:MockSleepCount=0
    $now=[DateTimeOffset]::UtcNow
    $script:MockRun=[pscustomobject]@{
        id=900001;name='Organization CI';event='push';status='in_progress';
        conclusion=$null;run_attempt=1;head_sha='mock-source-abc';
        head_branch='main';created_at=$now.AddMinutes(-32).ToString('o');pull_requests=@()
    }
    $script:MockJobs=@(
        [pscustomobject]@{id=10;name='route / Resolve organization CI runner mode';status='completed';conclusion='success';labels=@('self-hosted','Windows','X64');runner_name='VM';steps=@([pscustomobject]@{name='Route';status='completed'})},
        [pscustomobject]@{id=11;name='build';status='queued';conclusion=$null;labels=@('windows-latest');runner_name='';created_at=$now.AddMinutes(-31).ToString('o');steps=@()}
    )
    function gh {
        if ($args.Count -lt 2 -or [string]$args[0] -ne 'api') { throw 'Mock GH received unexpected command' }
        $method='GET'
        $uri=[string]$args[1]
        if ($uri -eq '-X') {
            if ($args.Count -ne 4) { throw 'Mock GH unsafe POST arguments' }
            $method=[string]$args[2]
            $uri=[string]$args[3]
        }
        if ($method -eq 'POST') {
            if ($uri -eq 'repos/example-org/example-project/actions/runs/900001/cancel') {
                if ($script:MockCancelCount -ne 0) { throw 'Mock cancelled twice' }
                $script:MockCancelCount++
                $script:MockRun.status='completed'
                $script:MockRun.conclusion='cancelled'
            } elseif ($uri -eq 'repos/example-org/example-project/actions/runs/900001/rerun') {
                if ($script:MockCancelCount -ne 1 -or $script:MockRun.conclusion -ne 'cancelled') { throw 'Mock reran before cancellation' }
                $script:MockRerunCount++
            } else { throw "Mock GH unexpected POST $uri" }
            $global:LASTEXITCODE=0
            return
        }
        $response=switch ($uri) {
            'repos/example-org/example-project/actions/runs?per_page=100' {
                @{workflow_runs=@($script:MockRun)};break
            }
            'repos/example-org/example-project/actions/runs/900001/jobs?per_page=100&filter=latest' {
                @{total_count=2;jobs=$script:MockJobs};break
            }
            'repos/example-org/example-project/actions/runs/900001' {
                $script:MockRun;break
            }
            'repos/example-org/example-project/branches/main' {
                @{name='main';commit=@{sha='mock-source-abc'}};break
            }
            default { throw "Mock GH unexpected GET $uri" }
        }
        $global:LASTEXITCODE=0
        $response | ConvertTo-Json -Depth 12 -Compress
    }
    function Start-Sleep([int]$Seconds) {
        $script:MockSleepCount++
        if ($Seconds -gt 5) { throw 'Unexpected mock sleep' }
    }
    try {
        $script:DryRun=$true
        Invoke-QueuedStall
        if ($script:MockCancelCount -ne 0 -or $script:MockRerunCount -ne 0) {
            throw 'DryRun unexpectedly wrote to Mock GH'
        }
        $script:DryRun=$false
        Invoke-QueuedStall
        if ($script:MockCancelCount -ne 1 -or $script:MockRerunCount -ne 1 -or
            $script:MockSleepCount -lt 1) {
            throw 'Mock cancel-confirm-rerun lifecycle incomplete'
        }
        Write-Host 'WATCHDOG_MOCK_LIFECYCLE_PASS dryrun=0writes;cancel=1;confirmedCancelled=true;rerun=1;realApiCalls=0'
    } finally {
        $script:TargetWorkflowName=$priorTarget
        $script:StallMinutes=$priorStall
        $script:DryRun=$priorDryRun
        $script:repos=$priorRepo
        $env:GH_TOKEN=$priorGhToken
        $env:ROUTER_TOKEN=$priorRouterToken
    }
}

if ($SelfTest) { Test-AllocationProblem; Test-SafeQueuedStall; Test-QueueLifecycleMock; exit 0 }
Assert-WatchdogMode ([bool]$CompletedFailureOnly) ([bool]$QueuedStallOnly)
if (-not $CompletedFailureOnly -and -not $QueuedStallOnly) { throw 'WATCHDOG_EXACT_SAFE_MODE_REQUIRED' }
if ($DryRun -and -not $QueuedStallOnly) { throw 'DRY_RUN_SUPPORTED_ONLY_FOR_QUEUED_STALL' }
if ([string]::IsNullOrWhiteSpace($TargetWorkflowName)) { throw 'WATCHDOG_TARGET_REQUIRED' }
if ($env:WATCHDOG_RUNNER_ENV -ne 'self-hosted' -or $env:GITHUB_REPOSITORY -notlike "$($env:GITHUB_REPOSITORY_OWNER)/*") {
    throw 'Private VM caller required.'
}
if (-not $env:GH_TOKEN) { throw 'Caller token missing.' }
if ($QueuedStallOnly) { Invoke-QueuedStall; exit 0 }
if ($TargetRunId -le 0) { throw 'Exact completed run ID required.' }
$repo = [string]$repos[0]
$run = Invoke-GhJson "repos/$repo/actions/runs/$TargetRunId"
if ([long]$run.id -ne $TargetRunId -or [string]$run.name -cne $TargetWorkflowName) { exit 0 }
$jobsJson = Invoke-GhJson "repos/$repo/actions/runs/$TargetRunId/jobs?per_page=100&filter=latest"
if ([int]$jobsJson.total_count -gt @($jobsJson.jobs).Count) { exit 0 }
if (-not (Get-SafeAllocationFailure $run @($jobsJson.jobs))) { exit 0 }
# Recheck exact run identity, source and all jobs immediately before rerun.
$current = Invoke-GhJson "repos/$repo/actions/runs/$TargetRunId"
$fresh = Invoke-GhJson "repos/$repo/actions/runs/$TargetRunId/jobs?per_page=100&filter=latest"
if ([long]$current.id -ne $TargetRunId -or [string]$current.name -cne $TargetWorkflowName -or
    [string]$current.head_sha -cne [string]$run.head_sha -or
    [int]$fresh.total_count -gt @($fresh.jobs).Count -or
    -not (Get-SafeAllocationFailure $current @($fresh.jobs))) { exit 0 }
if ($current.event -eq 'pull_request') {
    $prs = @($current.pull_requests)
    if ($prs.Count -ne 1) { exit 0 }
    $pr = Invoke-GhJson "repos/$repo/pulls/$($prs[0].number)"
    if ($pr.state -ne 'open' -or [string]$pr.head.sha -cne [string]$current.head_sha -or
        [string]$pr.head.repo.full_name -cne $repo) { exit 0 }
} elseif ($current.event -eq 'push') {
    $branchRef = [uri]::EscapeDataString([string]$current.head_branch)
    $head = Invoke-GhJson "repos/$repo/branches/$branchRef"
    if (-not (Test-PushHeadCurrent $current $head)) { exit 0 }
}
& gh api -X POST "repos/$repo/actions/runs/$TargetRunId/rerun" | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Safe completed-run rerun was not accepted.' }
Write-Host "WATCHDOG_SAFE_RETRIED run=$TargetRunId;runner=self-hosted;bootstrap=attempt-2"
