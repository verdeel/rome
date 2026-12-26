<#
.SYNOPSIS
    Pull host-owned Klipper/Moonraker/RatOS calibration and bootstrap files from the Pi into rome/reference/.

.DESCRIPTION
    Copies host-owned configuration files from ~/printer_data/config/ on the V-Core 3.1 Raspberry Pi
    (default pi@192.168.0.52) into rome/reference/ via scp without touching symlinks:
      - printer.cfg         (required: bootstrap includes + Klipper SAVE_CONFIG calibration blocks)
      - moonraker.conf      (required: [update_manager rome] + local Moonraker settings)
      - ratos-variables.cfg (optional: pulled when present; skipped cleanly on RatOS RC3 installs)

    Each file is staged to a temporary path before replacing rome/reference/<file> so an interrupted
    connection never truncates existing reference snapshots.

.PARAMETER PiHost
    SSH user@host target for the Raspberry Pi. Defaults to "pi@192.168.0.52".

.PARAMETER RemoteConfigDir
    Remote Klipper configuration directory on the Pi. Defaults to "~/printer_data/config".

.PARAMETER DebugPull
    Enable sequential [PULL-DBG-xx] diagnostic trace messages. Can also be toggled persistently via
    $DEBUG_PULL below or $env:DEBUG_PULL = "1".
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$PiHost = "pi@192.168.0.52",

    [Parameter()]
    [string]$RemoteConfigDir = "~/printer_data/config",

    [Parameter()]
    [switch]$DebugPull
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

# Easy-to-toggle in-file debug flag (can also be enabled via -DebugPull or $env:DEBUG_PULL=1)
$DEBUG_PULL = $false
$isDebug = [bool]($DEBUG_PULL -or $DebugPull.IsPresent -or ($env:DEBUG_PULL -in @("1", "true", "TRUE")))

function Write-PullDebug {
    param(
        [Parameter(Mandatory = $true)][int]$Step,
        [Parameter(Mandatory = $true)][string]$Message
    )
    if ($isDebug) {
        $tag = "[PULL-DBG-{0:D2}]" -f $Step
        Write-Host "$tag $Message" -ForegroundColor DarkCyan
    }
}

# Resolve rome/ repository root and rome/reference/ destination directory
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$romeRoot = (Resolve-Path (Join-Path $scriptDir "..")).Path
$referenceDir = Join-Path $romeRoot "reference"

if (-not (Test-Path -LiteralPath $referenceDir)) {
    New-Item -ItemType Directory -Path $referenceDir -Force | Out-Null
}
Write-PullDebug -Step 1 -Message "Resolved repo root '$romeRoot' and reference target '$referenceDir'."

# Verify OpenSSH scp is available
$scpCmd = Get-Command scp -ErrorAction SilentlyContinue
if ($null -eq $scpCmd) {
    Write-Error "PULL ERROR: 'scp' command not found in PATH. Install or enable the Windows OpenSSH Client."
    exit 1
}
Write-PullDebug -Step 2 -Message "Using scp binary '$($scpCmd.Source)' for host '$PiHost'."

# Normalize RemoteConfigDir for OpenSSH legacy SCP and OpenSSH 9+ SFTP-mode compatibility:
# Strip leading '~/' to a relative home path ('printer_data/config') so both SFTP-mode and SCP-mode resolve $HOME.
$trimmedDir = $RemoteConfigDir.TrimEnd("/", "\")
if ($trimmedDir -eq "~") {
    $scpBaseDir = "."
    $displayBaseDir = "~"
} elseif ($trimmedDir.StartsWith("~/")) {
    $scpBaseDir = $trimmedDir.Substring(2)
    $displayBaseDir = $trimmedDir
} else {
    $scpBaseDir = $trimmedDir
    $displayBaseDir = $trimmedDir
}

function Invoke-ScpStageFile {
    param(
        [Parameter(Mandatory = $true)][string]$FileName,
        [Parameter(Mandatory = $true)][bool]$Required,
        [Parameter(Mandatory = $true)][int]$DbgPullStep,
        [Parameter(Mandatory = $true)][int]$DbgApplyStep
    )

    $remoteSpec = "${PiHost}:${scpBaseDir}/${FileName}"
    $displayRemote = "${PiHost}:${displayBaseDir}/${FileName}"
    $destPath = Join-Path $referenceDir $FileName
    $stagePath = Join-Path $referenceDir ".${FileName}.pull_tmp"

    if (Test-Path -LiteralPath $stagePath) {
        Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
    }

    Write-PullDebug -Step $DbgPullStep -Message "Running: scp '$remoteSpec' '$stagePath' (required=$Required)"

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $scpOutput = & $scpCmd.Source $remoteSpec $stagePath 2>&1
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }

    $outputText = ($scpOutput | ForEach-Object { $_.ToString() }) -join [Environment]::NewLine

    if ($exitCode -ne 0) {
        if (Test-Path -LiteralPath $stagePath) {
            Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
        }

        $isMissingRemote = $outputText -match "(?i)(no such file|not found|realpath|stat remote)"
        if ((-not $Required) -and $isMissingRemote) {
            Write-PullDebug -Step $DbgApplyStep -Message "Optional file '$displayRemote' is not present on Pi; skipping cleanly."
            return [PSCustomObject]@{
                FileName = $FileName
                Status   = "Skipped (not present on Pi)"
                Bytes    = 0
                Updated  = $false
            }
        }

        $detail = if ([string]::IsNullOrWhiteSpace($outputText)) { "scp exited with code $exitCode" } else { $outputText.Trim() }
        Write-Error "PULL ERROR: Failed to pull '$displayRemote' into '$destPath': $detail"
        exit 1
    }

    if (-not (Test-Path -LiteralPath $stagePath)) {
        Write-Error "PULL ERROR: scp reported success for '$displayRemote', but staged file '$stagePath' was not created."
        exit 1
    }

    Move-Item -LiteralPath $stagePath -Destination $destPath -Force
    $sizeBytes = (Get-Item -LiteralPath $destPath).Length
    Write-PullDebug -Step $DbgApplyStep -Message "Updated '$destPath' ($sizeBytes bytes)."

    return [PSCustomObject]@{
        FileName = $FileName
        Status   = "Updated"
        Bytes    = $sizeBytes
        Updated  = $true
    }
}

Write-Host "Pulling host-owned configs from $PiHost ($displayBaseDir/) -> $referenceDir" -ForegroundColor Cyan

$results = @()
# 1. printer.cfg (required)
$results += Invoke-ScpStageFile -FileName "printer.cfg" -Required $true -DbgPullStep 3 -DbgApplyStep 4
# 2. moonraker.conf (required)
$results += Invoke-ScpStageFile -FileName "moonraker.conf" -Required $true -DbgPullStep 5 -DbgApplyStep 6
# 3. ratos-variables.cfg (optional - absent on RatOS RC3, present on RatOS 2.1.0+)
$results += Invoke-ScpStageFile -FileName "ratos-variables.cfg" -Required $false -DbgPullStep 7 -DbgApplyStep 8

# Non-destructive credential keyword check (AGENTS.md: never commit secrets/tokens/passwords)
$secretPattern = "(?i)^\s*(api_key|bot_token|password|passwd|webhook_url|access_token|secret)\s*[:=]"
$secretWarnings = @()
foreach ($item in ($results | Where-Object { $_.Updated })) {
    $pulledPath = Join-Path $referenceDir $item.FileName
    $lineNo = 0
    foreach ($line in (Get-Content -LiteralPath $pulledPath)) {
        $lineNo++
        if ($line -notmatch "^\s*[#;]" -and $line -match $secretPattern) {
            $secretWarnings += "$($item.FileName):$lineNo matches credential key '$($Matches[1])'"
        }
    }
}
Write-PullDebug -Step 9 -Message "Completed credential hygiene scan across $(($results | Where-Object { $_.Updated }).Count) pulled file(s)."

Write-Host ""
Write-Host "=== Calibration Pull Summary ===" -ForegroundColor Green
foreach ($r in $results) {
    if ($r.Updated) {
        Write-Host ("  [UPDATED] {0,-22} ({1} bytes)" -f $r.FileName, $r.Bytes) -ForegroundColor Green
    } else {
        Write-Host ("  [SKIPPED] {0,-22} ({1})" -f $r.FileName, $r.Status) -ForegroundColor Yellow
    }
}

if ($secretWarnings.Count -gt 0) {
    Write-Host ""
    foreach ($warn in $secretWarnings) {
        Write-Warning "Potential credential detected in reference snapshot: $warn (sanitize before committing!)"
    }
}

Write-Host ""
Write-Host "Next step: Review the updated reference diff in Visual Studio Git Changes before committing." -ForegroundColor Cyan

