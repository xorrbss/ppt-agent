<#
.SYNOPSIS
    Audit one Orca run and inclusive shell resources without exposing commands.
.DESCRIPTION
    Default is read-only. ReleaseSettled requires one explicit dispatch and
    rechecks its owned, local, reclaimable terminal immediately before asking
    Orca to release it. Kept-open, reused, active and ambiguous workers stay open.
    Process counts are a machine snapshot, not proof of worker ownership.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidatePattern('^run_[a-zA-Z0-9]+$')][string]$RunId,
    [Parameter(Mandatory = $true)][ValidatePattern('^term_[a-zA-Z0-9-]+$')][string]$CoordinatorTerminal,
    [Parameter(Mandatory = $true)][ValidatePattern('^ctx_[a-zA-Z0-9]+$')][string]$CurrentDispatchId,
    [ValidatePattern('^ctx_[a-zA-Z0-9]+$')][string]$DispatchId,
    [switch]$ReleaseSettled,
    [int[]]$Ports = @(3000, 5000, 8000, 5432)
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'local-stack-lib.ps1')

function Get-Value($Object, [string]$Name) {
    if ($null -eq $Object) { return $null }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -ne $property) { return $property.Value }
    return $null
}

function Invoke-OrcaJson([string[]]$Arguments) {
    $raw = @(& orca @Arguments 2>$null)
    if ($LASTEXITCODE -ne 0) { throw 'Orca request failed; no process action inferred.' }
    try { $receipt = ($raw -join "`n") | ConvertFrom-Json }
    catch { throw 'Orca returned an unreadable receipt.' }
    if ((Get-Value $receipt 'ok') -ne $true) { throw 'Orca did not confirm the request.' }
    return $receipt.result
}

function Assert-ReleaseIdentity($Result) {
    $dispatch = Get-Value $Result 'dispatch'
    $resource = Get-Value $Result 'terminalResource'
    $terminal = Get-Value $Result 'terminal'
    $projection = Get-Value $Result 'projection'
    $observation = Get-Value $Result 'observation'
    $worker = Get-Value $Result 'worker'
    if ((Get-Value $dispatch 'id') -ne $DispatchId -or
        (Get-Value $dispatch 'runId') -ne $RunId -or $DispatchId -eq $CurrentDispatchId) {
        throw 'Release refused: dispatch/run mismatch or current worker.'
    }
    if ((Get-Value $projection 'outcome') -notin @('succeeded', 'failed') -or
        (Get-Value $dispatch 'status') -notin @('completed', 'failed')) {
        throw 'Release refused: worker is not settled.'
    }
    if ((Get-Value $resource 'ownershipState') -ne 'owned' -or
        (Get-Value $resource 'releaseState') -ne 'reclaimable' -or
        (Get-Value $resource 'retainedReason') -or
        (Get-Value $resource 'ownerDispatchId') -ne $DispatchId -or
        (Get-Value $resource 'originDispatchId') -ne $DispatchId -or
        @(Get-Value $resource 'priorOwnerDispatchIds').Count -ne 0) {
        throw 'Release refused: resource retained, pending, reused or not reclaimable.'
    }
    $handle = Get-Value $terminal 'handle'
    $pty = Get-Value $terminal 'ptyId'
    $incarnation = Get-Value $terminal 'incarnationId'
    if (-not $handle -or $handle -eq $CoordinatorTerminal -or
        (Get-Value $terminal 'executionHostId') -ne 'local' -or
        (Get-Value $terminal 'orphaned') -ne $false -or
        (Get-Value $terminal 'connected') -ne $true -or
        (Get-Value $observation 'exactWorker') -ne $true -or
        (Get-Value $observation 'status') -ne 'live' -or
        -not $pty -or -not $incarnation -or
        (Get-Value $resource 'endpointIncarnation') -ne "$pty`:$incarnation" -or
        (Get-Value $resource 'terminalHandle') -ne $handle -or
        (Get-Value $worker 'agentTerminalHandle') -ne $handle -or
        (Get-Value $dispatch 'assigneeHandle') -ne $handle) {
        throw 'Release refused: root, remote or unproven terminal identity.'
    }
    return [string](Get-Value $resource 'id')
}

if ($ReleaseSettled) {
    if (-not $DispatchId) { throw 'ReleaseSettled requires one explicit DispatchId.' }
    $run = Invoke-OrcaJson @('orchestration', 'run-show', '--id', $RunId, '--json', '--full')
    if ((Get-Value $run.run 'coordinator_handle') -ne $CoordinatorTerminal) {
        throw 'Release refused: coordinator terminal is not authoritative for this run.'
    }
    $current = Invoke-OrcaJson @('orchestration', 'worker-show', '--dispatch', $CurrentDispatchId, '--json', '--full')
    if ((Get-Value $current.dispatch 'runId') -ne $RunId) {
        throw 'Release refused: current dispatch belongs to another run.'
    }
    $first = Invoke-OrcaJson @('orchestration', 'worker-show', '--dispatch', $DispatchId, '--json', '--full')
    $identity = Assert-ReleaseIdentity $first
    $fresh = Invoke-OrcaJson @('orchestration', 'worker-show', '--dispatch', $DispatchId, '--json', '--full')
    $freshIdentity = Assert-ReleaseIdentity $fresh
    if ($identity -ne $freshIdentity -or
        $first.terminalResource.endpointIncarnation -ne $fresh.terminalResource.endpointIncarnation) {
        throw 'Release refused: terminal resource changed during recheck.'
    }
    $null = Invoke-OrcaJson @('orchestration', 'worker-release', '--dispatch', $DispatchId, '--json')
    # A release receipt can report pending/retained. Do not claim closure from
    # its exit code: read the authoritative post-action resource state.
    $after = Invoke-OrcaJson @('orchestration', 'worker-show', '--dispatch', $DispatchId, '--json', '--full')
    [ordered]@{
        mode = 'release'; runId = $RunId; dispatchId = $DispatchId
        terminalState = Get-Value (Get-Value $after 'terminalResource') 'releaseState'
        processKillUsed = $false
    } | ConvertTo-Json -Depth 5
    return
}

$workers = @()
$cursor = $null
do {
    $arguments = @('orchestration', 'worker-list', '--run', $RunId, '--limit', '100', '--json', '--full')
    if ($cursor) { $arguments += @('--cursor', $cursor) }
    $page = Invoke-OrcaJson $arguments
    if ((Get-Value $page.scope 'run') -ne $RunId -or (Get-Value $page.scope 'source') -ne 'flag') {
        throw 'Audit refused: run scope is not authoritative.'
    }
    foreach ($row in @($page.workers)) {
        if ($row.runId -ne $RunId) { throw 'Audit refused: cross-run worker returned.' }
        $resource = Get-Value $row 'resource'
        $handle = Get-Value $row 'agentTerminalHandle'
        $workers += [ordered]@{
            dispatchId = $row.dispatchId; taskId = $row.taskId
            outcome = Get-Value (Get-Value $row 'projection') 'outcome'
            terminal = $handle; terminalState = Get-Value $row 'terminalState'
            retainedReason = Get-Value $resource 'retainedReason'
            autoReleaseAt = Get-Value $resource 'autoReleaseAt'
            protected = ($row.dispatchId -eq $CurrentDispatchId -or $handle -eq $CoordinatorTerminal)
        }
    }
    $cursor = Get-Value (Get-Value $page 'page') 'nextCursor'
    if ((Get-Value (Get-Value $page 'page') 'hasMore') -eq $true -and -not $cursor) {
        throw 'Audit incomplete: missing pagination cursor.'
    }
} while ($cursor)

$snapshot = @(Get-CimInstance Win32_Process)
$shells = @($snapshot | Where-Object { $_.Name -in @('powershell.exe', 'pwsh.exe', 'cmd.exe') })
$ids = [System.Collections.Generic.HashSet[int]]::new()
if ($shells.Count -gt 0) {
    foreach ($id in (Get-DescendantPids @($shells | ForEach-Object { [int]$_.ProcessId }))) {
        [void]$ids.Add([int]$id)
    }
}
$inclusive = @($snapshot | Where-Object { $ids.Contains([int]$_.ProcessId) })
$listeners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalPort -in $Ports } |
    Select-Object LocalAddress, LocalPort, OwningProcess)
$shellWorkingSet = ($shells | Measure-Object -Property WorkingSetSize -Sum).Sum
$shellPrivate = ($shells | Measure-Object -Property PrivatePageCount -Sum).Sum
$inclusiveWorkingSet = ($inclusive | Measure-Object -Property WorkingSetSize -Sum).Sum
$inclusivePrivate = ($inclusive | Measure-Object -Property PrivatePageCount -Sum).Sum
[ordered]@{
    mode = 'audit'; observedAt = [DateTime]::UtcNow.ToString('o'); runId = $RunId
    workers = $workers; shellCount = $shells.Count; inclusiveProcessCount = $inclusive.Count
    shellWorkingSetBytes = [int64]$shellWorkingSet; shellPrivateBytes = [int64]$shellPrivate
    inclusiveWorkingSetBytes = [int64]$inclusiveWorkingSet; inclusivePrivateBytes = [int64]$inclusivePrivate
    listeners = $listeners
    absentPorts = @($Ports | Where-Object { $_ -notin @($listeners | ForEach-Object { $_.LocalPort }) })
    limitations = @(
        'Machine-wide shell union includes transient tool shells and unrelated work; nested processes are counted once.'
        'Working-set sums include shared pages; collection is not atomic and does not prove service readiness.'
        'Orca terminal metadata supplies no authoritative OS PID mapping; no per-worker memory attribution is inferred.'
        'Release requires explicit coordinator approval and ReleaseSettled; audit never closes terminals.'
    )
} | ConvertTo-Json -Depth 7
