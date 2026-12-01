param(
    [string]$Organization='AIDevRepos',
    [ValidateRange(0,36500)][int]$RecentDays=21,
    [switch]$Apply,
    [switch]$SelfTest
)
$ErrorActionPreference='Stop'
$NL=[string][char]10
$Central='AIDevRepos/DevOps-Center/.github/workflows/runner-router.yml@main'
$WatchPath='.github/workflows/org-runner-watchdog.yml'

function Update-RunnerWorkflow([string]$Source) {
    $content=$Source.Replace(([string][char]13+$NL),$NL)
    $nameMatch=[regex]::Match($content,'(?m)^name:\s*(.+?)\s*$')
    $name=if($nameMatch.Success){$nameMatch.Groups[1].Value.Trim().Trim("'".ToCharArray()).Trim('"'.ToCharArray())}else{''}
    $already=$content.Contains($Central)
    if($already){return [pscustomobject]@{Text=$Source;Name=$name;Routed=$true;Changed=$false;Unsafe=$false}}
    $events=[regex]::Match($content,'(?m)^on:[ \t]*(?:#[^\n]*)?\n((?:[ \t]+[^\n]*\n|\n)*)')
    $branchCi=$content -match '(?m)^on:[ \t]*(push|pull_request)[ \t]*(?:#.*)?$' -or
        $events.Groups[1].Value -match '(?m)^  (push|pull_request):'
    $specialEvents=$events.Groups[1].Value -match '(?m)^  (release|pull_request_target|workflow_run|workflow_call):|^    tags(?:-ignore)?:'
    if(-not $branchCi -or $specialEvents){
        $pinnedHosted=$content -match '(?m)^    runs-on:[ \t]*[''"]?windows-(latest|2022|2025)\b'
        return [pscustomobject]@{Text=$Source;Name=$name;Routed=$false;Changed=$false;Unsafe=$pinnedHosted}
    }
    $changed=$false
    $unsafe=$false
    $jobs=[regex]::Match($content,'(?m)^jobs:\s*$')
    if(-not $jobs.Success){return [pscustomobject]@{Text=$content;Name=$name;Routed=$already;Changed=$false;Unsafe=$false}}
    $matches=[regex]::Matches($content,'(?m)^  ([A-Za-z0-9_-]+):[ \t]*$')
    for($i=$matches.Count-1;$i -ge 0;$i--){
        $start=$matches[$i].Index
        if($start -le $jobs.Index){continue}
        $end=if($i -lt $matches.Count-1){$matches[$i+1].Index}else{$content.Length}
        $part=$content.Substring($start,$end-$start)
        $run=[regex]::Match($part,'(?m)^    runs-on:[ \t]*(.+?)\s*$')
        if(-not $run.Success){continue}
        $runner=$run.Groups[1].Value.Trim().Trim("'".ToCharArray()).Trim('"'.ToCharArray())
        if($runner -notmatch '^windows-(latest|2022|2025)$'){continue}
        if($runner -ne 'windows-latest' -or
            $part -match '(?m)^    (needs|if|uses|strategy):' -or
            $content -match '(?m)^  route:\s*$'){
            $unsafe=$true
            continue
        }
        $expr='$'+'{{ fromJSON(needs.route.outputs.runner_json) }}'
        $replacement='    needs: route'+$NL+'    runs-on: '+$expr
        $part=$part.Substring(0,$run.Index)+$replacement+$part.Substring($run.Index+$run.Length)
        $content=$content.Substring(0,$start)+$part+$content.Substring($end)
        $changed=$true
    }
    if($unsafe){return [pscustomobject]@{Text=$Source;Name=$name;Routed=$already;Changed=$false;Unsafe=$true}}
    if($changed){
        $trustedPr='$'+'{{ github.event_name != ''pull_request'' || github.event.pull_request.head.repo.full_name == github.repository }}'
        $router=@(
            '  route:',
            ('    if: '+$trustedPr),
            ('    uses: '+$Central),
            '    secrets:',
            ('      router_token: '+('$'+'{{ secrets.CI_ROUTER_TOKEN }}')),
            ''
        ) -join $NL
        $content=$content.Substring(0,$jobs.Index+$jobs.Length)+$NL+$router+
            $content.Substring($jobs.Index+$jobs.Length)
    }
    if($Source.Contains(([string][char]13+$NL))){
        $content=$content.Replace($NL,([string][char]13+$NL))
    }
    return [pscustomobject]@{Text=$content;Name=$name;Routed=($already -or $changed);Changed=$changed;Unsafe=$false}
}
function New-Watchdog([string[]]$WorkflowNames){
    $names=@($WorkflowNames|Where-Object{-not [string]::IsNullOrWhiteSpace([string]$_)}|Sort-Object -Unique)
    if($names.Count -eq 0){throw 'WATCHDOG_WORKFLOW_NAME_REQUIRED'}
    $call='AIDevRepos/DevOps-Center/.github/workflows/org-runner-watchdog.yml@main'
    $runName='$'+'{{ github.event.workflow_run.name }}'
    $runId='$'+'{{ github.event.workflow_run.id }}'
    $failureIf='$'+'{{ github.event.workflow_run.conclusion == ''failure'' && (github.event.workflow_run.event == ''push'' || github.event.workflow_run.event == ''pull_request'') }}'
    $scheduleIf='$'+'{{ github.event_name == ''schedule'' }}'
    $secret='$'+'{{ secrets.CI_ROUTER_TOKEN }}'
    $lines=@('# Managed by AIDevRepos/DevOps-Center / Sync-OrgCiOnboarding.ps1',
        'name: Organization CI hosted allocation recovery','','on:',
        '  workflow_run:','    workflows:')
    foreach($n in $names){$lines+=("      - '"+$n.Replace("'","''")+"'")}
    $lines+=@('    types: [completed]','  schedule:',
        "    - cron: '7,22,37,52 * * * *'",'',
        'permissions:','  contents: read','  actions: write','  pull-requests: read',
        '','jobs:','  recover:',
        ('    if: '+$failureIf),('    uses: '+$call),
        '    with:','      completed_failure_only: true',
        ('      target_run_id: "'+$runId+'"'),
        ('      target_workflow_name: "'+$runName+'"'),
        '    secrets:',('      router_token: '+$secret))
    $i=0
    foreach($n in $names){
        $i++
        $lines+=@('',('  recover-stalled-'+$i+':'),
            ('    if: '+$scheduleIf),('    uses: '+$call),
            '    with:','      completed_failure_only: false',
            '      queued_stall_only: true',
            ("      target_workflow_name: '"+$n.Replace("'","''")+"'"),
            '    secrets:',('      router_token: '+$secret))
    }
    $lines+=''
    return ($lines -join $NL)
}
function Get-ManagedWatchdogNames([string]$Source){
    $list=[regex]::Match($Source,'(?m)^  workflow_run:\r?\n    workflows:\r?\n((?:      - ''(?:[^''\r\n]|'''')*''\r?\n)+)    types:')
    if(-not $list.Success){return @()}
    foreach($entry in [regex]::Matches($list.Groups[1].Value,'(?m)^      - ''((?:[^''\r\n]|'''')*)''\r?$')){
        $entry.Groups[1].Value.Replace("''","'")
    }
}
if($SelfTest){
    $simple=@('name: CI','on: push','jobs:','  build:',
        '    runs-on: windows-latest','    steps:','      - run: echo hello','') -join $NL
    $test=Update-RunnerWorkflow $simple
    if(-not $test.Changed -or $test.Unsafe -or -not $test.Routed -or
        $test.Text -notmatch 'needs: route' -or $test.Text -notmatch 'router_token:'){
        throw 'Basic runner routing test failed.'
    }
    $complex=$simple.Replace('    runs-on:',('    strategy: matrix'+$NL+'    runs-on:'))
    $reject=Update-RunnerWorkflow $complex
    if(-not $reject.Unsafe -or $reject.Changed){throw 'Unsafe workflow rewrite test failed.'}
    $probe=Update-RunnerWorkflow ($simple.Replace('on: push',('on:'+$NL+'  workflow_dispatch:')))
    if(-not $probe.Unsafe -or $probe.Changed){throw 'Hosted probes and dispatch-only jobs must stay pinned.'}
    $release=Update-RunnerWorkflow ($simple.Replace('on: push',('on:'+$NL+'  push:'+$NL+'    tags: [v*]')))
    if(-not $release.Unsafe -or $release.Changed){throw 'Tag and release workflows require manual review.'}
    $pinned=Update-RunnerWorkflow ($simple.Replace('windows-latest','windows-2022'))
    if(-not $pinned.Unsafe -or $pinned.Changed){throw 'Pinned runner must be reviewed manually.'}
    $watch=New-Watchdog @('CI',"Legacy's CI")
    $retained=@(Get-ManagedWatchdogNames $watch)
    if($retained.Count -ne 2 -or $retained -cnotcontains "Legacy's CI"){
        throw 'Watchdog names from non-default branches must survive refresh.'
    }
    if((New-Watchdog ($retained+@('CI'))) -cne $watch){throw 'Watchdog refresh must be idempotent.'}
    if(-not $watch.StartsWith('# Managed by AIDevRepos/DevOps-Center / Sync-OrgCiOnboarding.ps1') -or
        -not $watch.Contains('completed_failure_only: true') -or
        -not $watch.Contains('queued_stall_only: true') -or
        -not $watch.Contains('target_run_id: "') -or
        -not $watch.Contains('target_workflow_name: "') -or
        -not $watch.Contains('pull-requests: read') -or
        $watch.Contains('workflow_dispatch:') -or
        [regex]::Matches($watch,'(?m)^  recover-stalled-[0-9]+:').Count -ne 2 -or
        -not $watch.Contains("target_workflow_name: 'Legacy''s CI'")){
        throw 'Watchdog scheduling / input / escaping contract failed.'
    }
    Write-Host 'ORG_CI_ONBOARDING_SELFTEST_PASS'
    exit 0
}
if($Organization -notmatch '^[A-Za-z0-9][A-Za-z0-9-]{0,38}$'){throw 'Invalid organization.'}
if(-not $env:GH_TOKEN){throw 'ONBOARDING_TOKEN_REQUIRED: configure CI_ONBOARDING_TOKEN in DevOps-Center.'}

function Api([string]$Path,[string]$Method='GET',[string[]]$Fields=@(),[switch]$Optional){
    $params=@('api','-X',$Method,$Path)+@($Fields)
    $output=& gh @params 2>&1
    if($LASTEXITCODE -ne 0){
        $err=($output|Out-String)
        if($Optional -and $err -match '(HTTP 404|Not Found)'){return $null}
        if($err -match '(HTTP 403|status.{0,5}403|not accessible by personal access token)'){
            throw "ONBOARDING_PERMISSIONS_REQUIRED: CI_ONBOARDING_TOKEN needs repository Metadata(read), Contents(read/write), Pull requests(read/write), Workflows(read/write) for this target. API=$Method $Path"
        }
        throw "GitHub API error: $Method $Path : $err"
    }
    $raw=($output|Out-String).Trim()
    if(-not $raw){return $null}
    return ($raw|ConvertFrom-Json)
}
function Workflows([string]$Repo,[string]$Ref){
    $uri=[uri]::EscapeDataString($Ref)
    $files=@(Api -Path "repos/$Repo/contents/.github/workflows?ref=$uri" -Optional)
    return @($files|Where-Object{$null -ne $_ -and $_.type -eq 'file' -and $_.name -match '\.ya?ml$'})
}
function ReadFile([string]$Repo,[string]$Ref,[string]$Path,[switch]$Optional){
    $uri=[uri]::EscapeDataString($Ref)
    $item=Api -Path "repos/$Repo/contents/$($Path)?ref=$uri" -Optional:$Optional
    if(-not $item){return $null}
    if($item.type -ne 'file' -or -not $item.content){throw "Not a file: $Path"}
    $bytes=[Convert]::FromBase64String(($item.content -replace '\s',''))
    return [pscustomobject]@{Sha=$item.sha;Text=[Text.Encoding]::UTF8.GetString($bytes)}
}
function Onboard([object]$Repo,[string]$Base,[string]$ExpectedHead,[object[]]$OpenPRs){
    $full=[string]$Repo.full_name
    $files=@(Workflows -Repo $full -Ref $Base)
    if($files.Count -eq 0){return $false}
    $changes=New-Object System.Collections.ArrayList
    $names=New-Object System.Collections.ArrayList
    foreach($f in $files){
        if($f.path -eq $WatchPath){continue}
        $old=ReadFile -Repo $full -Ref $Base -Path $f.path
        $new=Update-RunnerWorkflow ([string]$old.Text)
        if($new.Unsafe){Write-Warning "ONBOARDING_WORKFLOW_REVIEW repo=$full;path=$($f.path)"}
        if($new.Routed -and $new.Name){[void]$names.Add($new.Name)}
        if($new.Changed){[void]$changes.Add([pscustomobject]@{Path=$f.path;Sha=$old.Sha;Text=$new.Text})}
    }
    if($names.Count -gt 0){
        $expectedWatch=New-Watchdog @($names|Select-Object -Unique)
        $watches=@($files|Where-Object{$_.path -eq $WatchPath})
        if($watches.Count -eq 0){
            [void]$changes.Add([pscustomobject]@{Path=$WatchPath;Sha=$null;Text=$expectedWatch})
        } elseif($watches.Count -eq 1){
            $existing=ReadFile -Repo $full -Ref $Base -Path $WatchPath
            $existingText=([string]$existing.Text).Replace(([string][char]13+$NL),$NL)
            if($existingText -match '(?m)^# Managed by AIDevRepos/[A-Za-z0-9_.-]+ / Sync-OrgCiOnboarding\.ps1\r?){
                $retained=@(Get-ManagedWatchdogNames $existingText)
                if($retained.Count -eq 0){
                    Write-Warning "ONBOARDING_WATCHDOG_REVIEW repo=$full;managed names could not be read"
                    return $true
                }
                $expectedWatch=New-Watchdog (@($names)+$retained)
                if($existingText.TrimEnd() -cne $expectedWatch.TrimEnd()){
                    [void]$changes.Add([pscustomobject]@{Path=$WatchPath;Sha=$existing.Sha;Text=$expectedWatch})
                }
            } else {
                Write-Warning "ONBOARDING_WATCHDOG_REVIEW repo=$full;existing custom/unmarked workflow preserved"
            }
        } else {
            Write-Warning "ONBOARDING_WATCHDOG_REVIEW repo=$full;ambiguous workflow files preserved"
        }
    }
    if($changes.Count -eq 0){Write-Host "ONBOARDING_NOT_NEEDED repo=$full;base=$Base";return $true}
    Write-Host "ONBOARDING_CANDIDATE repo=$full;base=$Base;files=$($changes.Count)"
    if(-not $Apply){return $true}
    $short=($Base -replace '[^A-Za-z0-9_-]','-')
    if($short.Length -gt 60){$short=$short.Substring(0,60)}
    $target='automation/org-runner-onboarding-'+$short
    if(@($OpenPRs|Where-Object{$_.head.ref -eq $target -and $_.base.ref -eq $Base}).Count -gt 0){
        Write-Host "ONBOARDING_PR_EXISTS repo=$full;base=$Base";return $true
    }
    if(Api -Path "repos/$full/git/ref/heads/$target" -Optional){
        Write-Warning "ONBOARDING_BRANCH_EXISTS repo=$full;branch=$target";return $true
    }
    $current=Api -Path "repos/$full/git/ref/heads/$Base"
    if($current.object.sha -ne $ExpectedHead){
        Write-Warning "ONBOARDING_STALE_HEAD repo=$full;base=$Base";return $true
    }
    $null=Api -Path "repos/$full/git/refs" -Method 'POST' -Fields @(
        '-f',('ref=refs/heads/'+$target),'-f',('sha='+$ExpectedHead))
    foreach($change in $changes){
        $base64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$change.Text))
        $fields=@('-f','message=ci: propose organization runner onboarding',
            '-f',('branch='+$target),'-f',('content='+$base64))
        if($change.Sha){$fields+=@('-f',('sha='+$change.Sha))}
        $null=Api -Path "repos/$full/contents/$($change.Path)" -Method 'PUT' -Fields $fields
    }
    $body=@(
        'Automated proposed routing from AIDevRepos/DevOps-Center.',
        'Simple windows-latest push and pull request jobs use central routing for trusted source branches.',
        'Hosted allocation watchdog is installed where necessary.',
        'Pinned or complex workflows require separate review. Existing tests are retained.',
        'Review before merge. Requires CI_ROUTER_TOKEN access to central repo.',
        'No automatic merge is performed.'
    ) -join $NL
    $pr=Api -Path "repos/$full/pulls" -Method 'POST' -Fields @(
        '-f','title=ci: adopt automatic Windows runner routing and watchdog',
        '-f',('head='+$target),'-f',('base='+$Base),'-f',('body='+$body))
    Write-Host "ONBOARDING_PR_CREATED repo=$full;number=$($pr.number);url=$($pr.html_url)"
    return $true
}

$count=0
$eligible=0
$errorsFound=0
for($page=1;$page -le 20;$page++){
    $all=@(Api -Path "orgs/$Organization/repos?type=all&per_page=100&page=$page")
    if($all.Count -eq 0){break}
    foreach($repo in $all){
        $count++
        if(-not $repo.private -or $repo.archived -or $repo.disabled -or $repo.fork -or
            -not $repo.default_branch){continue}
        if($RecentDays -gt 0 -and (([DateTimeOffset]::UtcNow)-[DateTimeOffset]::Parse([string]$repo.created_at)).TotalDays -gt $RecentDays){continue}
        $eligible++
        $full=[string]$repo.full_name
        try{
            $prs=@(Api -Path "repos/$full/pulls?state=open&per_page=100")
            if($prs.Count -ge 100){throw 'PR list incomplete; manual review'}
            $main=Api -Path "repos/$full/git/ref/heads/$($repo.default_branch)"
            if(@(Workflows -Repo $full -Ref $repo.default_branch).Count -gt 0){
                [void](Onboard -Repo $repo -Base $repo.default_branch -ExpectedHead $main.object.sha -OpenPRs $prs)
                continue
            }
            $handled=$false
            foreach($pr in $prs){
                if($pr.head.repo.full_name -ne $full -or $pr.base.ref -ne $repo.default_branch){continue}
                $handled=Onboard -Repo $repo -Base $pr.head.ref -ExpectedHead $pr.head.sha -OpenPRs $prs
                if($handled){break}
            }
            if(-not $handled){Write-Host "NO_WINDOWS_WORKFLOW repo=$full"}
        }catch{
            $errorsFound++
            Write-Warning "ONBOARDING_ERROR repo=$full;reason=$($_.Exception.Message)"
        }
    }
    if($all.Count -lt 100){break}
}
Write-Host "ORG_ONBOARDING_SUMMARY repos=$count;eligible=$eligible;errors=$errorsFound;apply=$Apply"
if($errorsFound -gt 0){throw "Onboarding could not finish for $errorsFound repositories."}
){
                $retained=@(Get-ManagedWatchdogNames $existingText)
                if($retained.Count -eq 0){
                    Write-Warning "ONBOARDING_WATCHDOG_REVIEW repo=$full;managed names could not be read"
                    return $true
                }
                $expectedWatch=New-Watchdog (@($names)+$retained)
                if($existingText.TrimEnd() -cne $expectedWatch.TrimEnd()){
                    [void]$changes.Add([pscustomobject]@{Path=$WatchPath;Sha=$existing.Sha;Text=$expectedWatch})
                }
            } else {
                Write-Warning "ONBOARDING_WATCHDOG_REVIEW repo=$full;existing custom/unmarked workflow preserved"
            }
        } else {
            Write-Warning "ONBOARDING_WATCHDOG_REVIEW repo=$full;ambiguous workflow files preserved"
        }
    }
    if($changes.Count -eq 0){Write-Host "ONBOARDING_NOT_NEEDED repo=$full;base=$Base";return $true}
    Write-Host "ONBOARDING_CANDIDATE repo=$full;base=$Base;files=$($changes.Count)"
    if(-not $Apply){return $true}
    $short=($Base -replace '[^A-Za-z0-9_-]','-')
    if($short.Length -gt 60){$short=$short.Substring(0,60)}
    $target='automation/org-runner-onboarding-'+$short
    if(@($OpenPRs|Where-Object{$_.head.ref -eq $target -and $_.base.ref -eq $Base}).Count -gt 0){
        Write-Host "ONBOARDING_PR_EXISTS repo=$full;base=$Base";return $true
    }
    if(Api -Path "repos/$full/git/ref/heads/$target" -Optional){
        Write-Warning "ONBOARDING_BRANCH_EXISTS repo=$full;branch=$target";return $true
    }
    $current=Api -Path "repos/$full/git/ref/heads/$Base"
    if($current.object.sha -ne $ExpectedHead){
        Write-Warning "ONBOARDING_STALE_HEAD repo=$full;base=$Base";return $true
    }
    $null=Api -Path "repos/$full/git/refs" -Method 'POST' -Fields @(
        '-f',('ref=refs/heads/'+$target),'-f',('sha='+$ExpectedHead))
    foreach($change in $changes){
        $base64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes([string]$change.Text))
        $fields=@('-f','message=ci: propose organization runner onboarding',
            '-f',('branch='+$target),'-f',('content='+$base64))
        if($change.Sha){$fields+=@('-f',('sha='+$change.Sha))}
        $null=Api -Path "repos/$full/contents/$($change.Path)" -Method 'PUT' -Fields $fields
    }
    $body=@(
        'Automated proposed routing from AIDevRepos/DevOps-Center.',
        'Simple windows-latest push and pull request jobs use central routing for trusted source branches.',
        'Hosted allocation watchdog is installed where necessary.',
        'Pinned or complex workflows require separate review. Existing tests are retained.',
        'Review before merge. Requires CI_ROUTER_TOKEN access to central repo.',
        'No automatic merge is performed.'
    ) -join $NL
    $pr=Api -Path "repos/$full/pulls" -Method 'POST' -Fields @(
        '-f','title=ci: adopt automatic Windows runner routing and watchdog',
        '-f',('head='+$target),'-f',('base='+$Base),'-f',('body='+$body))
    Write-Host "ONBOARDING_PR_CREATED repo=$full;number=$($pr.number);url=$($pr.html_url)"
    return $true
}

$count=0
$eligible=0
$errorsFound=0
for($page=1;$page -le 20;$page++){
    $all=@(Api -Path "orgs/$Organization/repos?type=all&per_page=100&page=$page")
    if($all.Count -eq 0){break}
    foreach($repo in $all){
        $count++
        if(-not $repo.private -or $repo.archived -or $repo.disabled -or $repo.fork -or
            -not $repo.default_branch){continue}
        if($RecentDays -gt 0 -and (([DateTimeOffset]::UtcNow)-[DateTimeOffset]::Parse([string]$repo.created_at)).TotalDays -gt $RecentDays){continue}
        $eligible++
        $full=[string]$repo.full_name
        try{
            $prs=@(Api -Path "repos/$full/pulls?state=open&per_page=100")
            if($prs.Count -ge 100){throw 'PR list incomplete; manual review'}
            $main=Api -Path "repos/$full/git/ref/heads/$($repo.default_branch)"
            if(@(Workflows -Repo $full -Ref $repo.default_branch).Count -gt 0){
                [void](Onboard -Repo $repo -Base $repo.default_branch -ExpectedHead $main.object.sha -OpenPRs $prs)
                continue
            }
            $handled=$false
            foreach($pr in $prs){
                if($pr.head.repo.full_name -ne $full -or $pr.base.ref -ne $repo.default_branch){continue}
                $handled=Onboard -Repo $repo -Base $pr.head.ref -ExpectedHead $pr.head.sha -OpenPRs $prs
                if($handled){break}
            }
            if(-not $handled){Write-Host "NO_WINDOWS_WORKFLOW repo=$full"}
        }catch{
            $errorsFound++
            Write-Warning "ONBOARDING_ERROR repo=$full;reason=$($_.Exception.Message)"
        }
    }
    if($all.Count -lt 100){break}
}
Write-Host "ORG_ONBOARDING_SUMMARY repos=$count;eligible=$eligible;errors=$errorsFound;apply=$Apply"
if($errorsFound -gt 0){throw "Onboarding could not finish for $errorsFound repositories."}
