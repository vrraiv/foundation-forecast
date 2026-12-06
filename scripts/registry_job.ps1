# Monthly registry job for Windows Task Scheduler. Run daily, repeated through the evening; it
# does nothing unless a run is due.
#
#   0. Lock: only one instance runs at a time. If another holds `registry\job.lock`, this start
#      logs SKIPPED and exits 0.
#   1. `ffcast registry-status`: is the current origin (25th or next business day) done?
#      Not due (registry off, no pre-registration, or already done): log one line and stop
#      (with a WARNING if the working tree is dirty, since a live run would be refused).
#      If the status command fails or gives no answer, log STATUS FAILED and exit 6.
#   2. `ffcast registry-run`: snapshot, forecast, seal, ledger line, time stamp. A run started
#      after the origin day is recorded as late by the registry itself. If the run fails, the job
#      stops with a non-zero exit code; nothing was sealed, and the next start (45 minutes later
#      the same evening, or tomorrow) tries again, reusing files already downloaded that day.
#      A run interrupted after sealing is completed by the same command.
#      End-of-day cut-off (Amendment 2, item 2.1.3): every attempt passes
#      `--incomplete-after 23:15 --min-required-share 0.5`. If the snapshot stage finishes at or
#      after 23:15 America/Toronto on the run day, the run seals with failed required downloads
#      provided at least half of them succeeded (so an attempt started at 22:30 that is still
#      downloading at 23:15 applies the rule too). A foundation-model worker failure is never
#      sealed by this job (item 2.2); the owner decides on `--allow-worker-failure`.
#      An uncommitted ledger line (for example line 0 from registry-init) is committed locally
#      before the run so the run starts from a clean tree (never fetched or rebased before a run).
#   3. `ffcast registry-verify`: every ledger line against the private files.
#   4. Backup, if `scripts/registry_backup.ps1` exists (set up by the owner; restic to OneDrive).
#   5. Commit and push `ledger/ledger.jsonl` only. If the push fails the commit stays local and
#      the next start pushes it; the time stamp already proves the date independently. If
#      origin/main has moved on and the only local commits touch the ledger, they are rebased
#      onto it first (after sealing only, never before a run; clean tree only; a failed rebase is
#      aborted and the commit stays local).
#   6. Publish (Amendment 1): `ffcast registry-publish-pending` creates the GitHub release
#      `registry-<origin>` for every sealed origin whose ledger line is on the remote and that has
#      no release yet. Runs at every start once the ledger is pushed, so a failed publication is
#      retried the next day. A failure here logs PUBLISH FAILED and exits 7 (forecasts are sealed,
#      time-stamped and pushed regardless).
#
# Nothing private is committed: `registry/` and `data/` are git-ignored, and step 5 stages one
# file by name. Results go to `registry/job.log` (private). The exit code is 0 only if every
# step that ran succeeded, so "Last Run Result" in Task Scheduler shows a failure.
#
# Register (owner, once, after HUMAN GATE 5): daily at 18:00 (machine clock in America/Toronto),
# repeated every 45 minutes for 5 h 30 min, i.e. attempts at 18:00, 18:45, 19:30, 20:15, 21:00,
# 21:45, 22:30 and 23:15 (the cut-off itself is checked inside registry-run), catching up after a missed
# start and never starting a second instance while one runs:
#   $a = New-ScheduledTaskAction -Execute "pwsh.exe" -Argument "-NoProfile -File C:\projects\foundation-forecast\scripts\registry_job.ps1"
#   $t = New-ScheduledTaskTrigger -Daily -At 18:00
#   $t.Repetition = (New-ScheduledTaskTrigger -Once -At 18:00 -RepetitionInterval (New-TimeSpan -Minutes 45) -RepetitionDuration (New-TimeSpan -Hours 5 -Minutes 30)).Repetition
#   $s = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Hours 8)
#   Register-ScheduledTask -TaskName "foundation-forecast registry" -Action $a -Trigger $t -Settings $s
# (an already registered task: Set-ScheduledTask -TaskName "foundation-forecast registry" -Trigger $t -Settings $s)

$ErrorActionPreference = "Stop"
if (Get-Variable PSNativeCommandUseErrorActionPreference -ErrorAction SilentlyContinue) {
    $PSNativeCommandUseErrorActionPreference = $false
}
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
New-Item -ItemType Directory -Force (Join-Path $repo "registry") | Out-Null
$log = Join-Path $repo "registry\job.log"

function Write-Log([string]$msg) {
    "$((Get-Date).ToString('s')) $msg" | Add-Content -Path $log -Encoding utf8
}

function Publish-Releases {
    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = uv run ffcast registry-publish-pending 2>> (Join-Path $repo "registry\job_run.log")
        $relCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $eap }
    if ($relCode -ne 0) { Write-Log "PUBLISH FAILED (exit $relCode); see registry\job_run.log; will retry at the next start"; return $false }
    $line = ($out | Select-Object -Last 1)
    if ($line -notmatch "nothing pending") { Write-Log $line }
    return $true
}

function Publish-Ledger {
    # Commit the ledger file if it has an uncommitted line (a start that was interrupted after
    # sealing), then push. Only ever pushes when the ledger file is the ONLY thing that differs
    # from the remote, so no other local commit is published by this job.
    $dirty = git status --porcelain -- ledger/ledger.jsonl
    if ($dirty) {
        git add -- ledger/ledger.jsonl
        git commit -q -m "ledger: update" -- ledger/ledger.jsonl
        if ($LASTEXITCODE -ne 0) { Write-Log "COMMIT FAILED"; return $false }
        Write-Log "ledger committed"
    }
    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        git fetch -q origin 2>$null | Out-Null
        $fetchCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $eap }
    if ($fetchCode -ne 0) { Write-Log "FETCH FAILED: cannot reach the remote; will retry"; return $false }
    # three dots: files changed by the local commits only (since the merge base), so commits that
    # arrived on origin/main from GitHub do not count as local changes
    $files = @(git diff --name-only "origin/main...HEAD" | Where-Object { $_ })
    $behind = [int](git rev-list --count "HEAD..origin/main")
    if ($files.Count -eq 0) {
        if ($behind -gt 0) { Write-Log "WARNING: local branch is $behind commit(s) behind origin/main" }
        return $true
    }
    if (@($files | Where-Object { $_ -ne "ledger/ledger.jsonl" }).Count -gt 0) {
        Write-Log "NOT PUSHED: other local commits are ahead of the remote; the owner pushes"
        return $false
    }
    if ($behind -gt 0) {
        # origin/main moved on (for example a merged pull request) and the only local commits are
        # ledger lines: replay them on top. Only here, after sealing, never before a run.
        if (git status --porcelain) { Write-Log "NOT REBASED: working tree is dirty; ledger commit stays local"; return $false }
        $eap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            # no output may leak into the function's return value (a non-empty array is truthy)
            git rebase -q origin/main 2>$null | Out-Null
            $rebaseCode = $LASTEXITCODE
            if ($rebaseCode -ne 0) { git rebase --abort 2>$null | Out-Null }
        }
        finally { $ErrorActionPreference = $eap }
        if ($rebaseCode -ne 0) {
            Write-Log "REBASE FAILED (aborted cleanly; working tree restored); ledger commit stays local"
            return $false
        }
        Write-Log "ledger rebased onto origin/main"
    }
    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        git push -q origin HEAD:main 2>$null | Out-Null
        $pushCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $eap }
    if ($pushCode -ne 0) { Write-Log "PUSH FAILED: ledger commit stays local; will retry"; return $false }
    Write-Log "ledger pushed"
    return $true
}

# One instance at a time: Task Scheduler's IgnoreNew covers scheduled starts, the lock also
# covers a manual start while the scheduled one runs. The handle is released when the process
# ends, even if it is killed. Share mode Read: a second instance (asking for write access) is
# refused, while the restic backup of registry\ (step 4, read-only) can still read the file.
$lock = $null
try {
    $lock = [System.IO.File]::Open((Join-Path $repo "registry\job.lock"), [System.IO.FileMode]::OpenOrCreate, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::Read)
}
catch [System.IO.IOException] {
    Write-Log "SKIPPED: another registry_job instance holds registry\job.lock"
    exit 0
}

try {
    # A status that failed to run (seen 2026-11-22 under machine-wide memory pressure) must not
    # read as "nothing due": fail visibly instead, and the next start tries again.
    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $raw = uv run ffcast registry-status 2>> (Join-Path $repo "registry\job_run.log")
        $code = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $eap }
    $st = if ($raw) { ($raw | Select-Object -Last 1) | ConvertFrom-Json } else { $null }
    if ($code -ne 0 -or $null -eq $st -or $null -eq $st.PSObject.Properties["due"]) {
        Write-Log "STATUS FAILED (exit $code): registry-status gave no usable answer; see registry\job_run.log; will retry at the next start"
        exit 6
    }
    if (-not $st.due) {
        $pushed = Publish-Ledger
        $released = if ($pushed) { Publish-Releases } else { $true }
        Write-Log "nothing due (enabled=$($st.enabled) preregistered=$($st.preregistered) origin=$($st.origin) done=$($st.done))"
        if ($st.tree_dirty) { Write-Log "WARNING: working tree is dirty; live registry-run will be refused until cleaned" }
        if (-not $pushed) { exit 4 }
        if (-not $released) { exit 7 }
        exit 0
    }
    Write-Log "run due: origin $($st.origin), $($st.days_late) day(s) after the origin day"

    # a live run needs a clean tree: commit a ledger line that is not committed yet (for example
    # line 0, written by registry-init earlier the same day). Never fetch or rebase before a run.
    if (git status --porcelain -- ledger/ledger.jsonl) {
        git add -- ledger/ledger.jsonl
        git commit -q -m "ledger: update" -- ledger/ledger.jsonl
        if ($LASTEXITCODE -ne 0) { Write-Log "COMMIT FAILED before the run"; exit 3 }
        Write-Log "ledger committed before the run"
    }

    # End-of-day cut-off (Amendment 2, item 2.1.3; docs/registry.md): every attempt passes
    # --incomplete-after 23:15 --min-required-share 0.5. registry-run reads the America/Toronto
    # clock when its snapshot stage finishes: from 23:15 on the run day it seals an incomplete
    # snapshot if >= 50% of required downloads succeeded; before 23:15 it seals complete
    # snapshots only and otherwise fails, to be retried by the next start.
    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        uv run ffcast registry-run $st.origin --incomplete-after 23:15 --min-required-share 0.5 *>> (Join-Path $repo "registry\job_run.log")
        $runCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $eap }
    if ($runCode -ne 0) { Write-Log "RUN FAILED (exit $runCode); see registry\job_run.log; will retry at the next start"; exit 1 }
    Write-Log "run sealed: origin $($st.origin)"

    $eap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        uv run ffcast registry-verify *>> (Join-Path $repo "registry\job_run.log")
        $verifyCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $eap }
    if ($verifyCode -ne 0) { Write-Log "VERIFY FAILED after sealing; ledger not pushed"; exit 2 }
    Write-Log "verified"

    $backup = Join-Path $PSScriptRoot "registry_backup.ps1"
    $backupOk = $true
    if (Test-Path $backup) {
        & $backup
        if ($LASTEXITCODE -ne 0) { Write-Log "BACKUP FAILED (exit $LASTEXITCODE)"; $backupOk = $false } else { Write-Log "backup done" }
    } else {
        Write-Log "no backup script (scripts\registry_backup.ps1): backup skipped"
    }

    $pushed = Publish-Ledger
    $released = if ($pushed) { Publish-Releases } else { $true }
    if ($pushed -and $backupOk -and $released) { Write-Log "done: origin $($st.origin)"; exit 0 }
    if (-not $pushed) { exit 4 }
    if (-not $backupOk) { exit 5 }
    exit 7
}
catch {
    Write-Log "JOB ERROR: $($_.Exception.Message)"
    exit 9
}
finally {
    if ($null -ne $lock) { $lock.Dispose() }
}
