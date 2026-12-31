<#
.SYNOPSIS
    Pull host-owned Klipper/Moonraker/RatOS calibration files and Mainsail UI state from the Pi into rome/reference/.

.DESCRIPTION
    Copies host-owned configuration files from ~/printer_data/config/ on the V-Core 3.1 Raspberry Pi
    (default pi@192.168.0.52) into rome/reference/ via scp without touching symlinks or restarting services:
      - printer.cfg            (required: bootstrap includes + Klipper SAVE_CONFIG calibration blocks)
      - moonraker.conf         (required: [update_manager rome] + local Moonraker settings)
      - ratos-variables.cfg    (optional: pulled when present; skipped cleanly on RatOS RC3 installs)
      - crowsnest.conf         (optional: pulled when present; host-owned camera device & ustreamer config)
    and exports Moonraker's `namespace=mainsail` UI database + `/server/webcams/list` webcam registry via
    Python 3 into:
      - mainsail_ui_state.json (volatile `console.commandHistory` and `gcodehistory` stripped; deterministically
                                sorted, 2-space indented UTF-8 JSON with strict `[]` array preservation)
      - moonraker_webcams.json (Moonraker `/server/webcams/list` webcam definitions, deterministically sorted)

    When `-AutoPush` is passed and `git status --porcelain` reports changes across the 6 host-owned
    reference files (`reference/printer.cfg`, `reference/moonraker.conf`, `reference/ratos-variables.cfg`,
    `reference/crowsnest.conf`, `reference/mainsail_ui_state.json`, `reference/moonraker_webcams.json`),
    stages and commits ONLY those host-owned files (leaving IDE-owned `reference/mainsail_macro_groups.json`,
    `reference/superslicer_ratos_2_1.md`, and any edits outside `reference/` completely untouched) with
    `"Sync Pi calibration and Mainsail UI state (<timestamp>)"` and pushes to `origin` on the current branch.

.PARAMETER PiHost
    SSH user@host target (or IP/hostname) for the Raspberry Pi. Defaults to "pi@192.168.0.52".

.PARAMETER RemoteConfigDir
    Remote Klipper configuration directory on the Pi. Defaults to "~/printer_data/config".

.PARAMETER AutoPush
    Automatically stage `reference/` only, commit with a timestamped sync message, and `git push` to `origin`
    on the current branch whenever `reference/` has changes.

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
    [switch]$AutoPush,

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

# Verify OpenSSH scp and Python 3 (`python` on Windows) are available
$scpCmd = Get-Command scp -ErrorAction SilentlyContinue
if ($null -eq $scpCmd) {
    Write-Error "PULL ERROR: 'scp' command not found in PATH. Install or enable the Windows OpenSSH Client."
    exit 1
}

$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if ($null -eq $pythonCmd) {
    Write-Error "PULL ERROR: Python 3 ('python') not found in PATH. Install Python 3 on Windows to export Mainsail UI state."
    exit 1
}
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $pyVerOut = & $pythonCmd.Source -B -c "import sys; assert sys.version_info[0] >= 3; print('{0}.{1}.{2}'.format(*sys.version_info[:3]))" 2>&1
    $pyVerCode = $LASTEXITCODE
} finally {
    $ErrorActionPreference = $prevEap
}
if ($pyVerCode -ne 0) {
    Write-Error "PULL ERROR: 'python' did not execute Python 3 cleanly (exit $pyVerCode): $($pyVerOut -join ' ')"
    exit 1
}

# Normalize SSH target and HTTP host (default ssh user 'pi@' if omitted for scp; strip 'user@' for Moonraker HTTP)
$trimmedHost = $PiHost.Trim()
$trimmedHost = $trimmedHost -replace "^https?://", ""
$trimmedHost = $trimmedHost.TrimEnd("/")
$httpHost = $trimmedHost -replace "^[^@]+@", ""
$sshTarget = if ($trimmedHost -match "@") { $trimmedHost } else { "pi@$httpHost" }

Write-PullDebug -Step 2 -Message "Using scp '$($scpCmd.Source)' (SSH '$sshTarget') and Python $(($pyVerOut | Select-Object -First 1).ToString().Trim()) (HTTP '$httpHost')."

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

    $remoteSpec = "${sshTarget}:${scpBaseDir}/${FileName}"
    $displayRemote = "${sshTarget}:${displayBaseDir}/${FileName}"
    $destPath = Join-Path $referenceDir $FileName
    $stagePath = Join-Path $referenceDir ".${FileName}.pull_tmp"

    if (Test-Path -LiteralPath $stagePath) {
        Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
    }

    Write-PullDebug -Step $DbgPullStep -Message "Running: scp '$remoteSpec' '$stagePath' (required=$Required)"

    $localPrevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $scpOutput = & $scpCmd.Source $remoteSpec $stagePath 2>&1
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $localPrevEap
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

function Invoke-MainsailUiExport {
    param(
        [Parameter(Mandatory = $true)][int]$DbgFetchStep,
        [Parameter(Mandatory = $true)][int]$DbgSaveStep
    )

    $fileName = "mainsail_ui_state.json"
    $destPath = Join-Path $referenceDir $fileName
    $stagePath = Join-Path $referenceDir ".${fileName}.pull_tmp"

    if (Test-Path -LiteralPath $stagePath) {
        Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
    }

    Write-PullDebug -Step $DbgFetchStep -Message "Exporting Moonraker 'namespace=mainsail' UI state from '$httpHost' via Python..."

    $pyExporter = @'
import json
import os
import sys
import urllib.error
import urllib.request

REQUIRED_VIEWPORTS = ("mobile", "tablet", "desktop", "widescreen")


def normalize_string_list(val):
    if isinstance(val, list):
        return [x for x in val if isinstance(x, str)]
    if isinstance(val, str):
        return [val]
    return []


def normalize_object_list(val, required_key):
    if isinstance(val, list):
        return [x for x in val if isinstance(x, dict)]
    if isinstance(val, dict) and required_key in val:
        return [val]
    return []


def clean_mainsail_state(value):
    if not isinstance(value, dict):
        raise ValueError("Moonraker mainsail namespace value is not a JSON object.")

    # Strip volatile runtime console history noise so typing G-code commands does not churn Git commits
    value.pop("gcodehistory", None)
    console_sec = value.get("console")
    if isinstance(console_sec, dict):
        console_sec.pop("commandHistory", None)

    # Preserve strict JSON arrays [] on Mainsail v2.20.0 dashboard & macro lists
    dash = value.get("dashboard")
    if isinstance(dash, dict):
        old_nep = dash.get("nonExpandPanels")
        norm_nep = {}
        if isinstance(old_nep, dict):
            for vp in REQUIRED_VIEWPORTS:
                norm_nep[vp] = normalize_string_list(old_nep.get(vp))
            for k, v in old_nep.items():
                if k not in norm_nep:
                    norm_nep[k] = normalize_string_list(v)
        else:
            for vp in REQUIRED_VIEWPORTS:
                norm_nep[vp] = []
        dash["nonExpandPanels"] = norm_nep

        for k in list(dash.keys()):
            if "layout" in k.lower():
                dash[k] = normalize_object_list(dash.get(k), "name")

    macros = value.get("macros")
    if isinstance(macros, dict):
        macros["hiddenMacros"] = normalize_string_list(macros.get("hiddenMacros"))
        mgs = macros.get("macrogroups")
        if isinstance(mgs, dict):
            for gid, grp in list(mgs.items()):
                if isinstance(grp, dict):
                    grp["macros"] = normalize_object_list(grp.get("macros"), "name")

    return value


def main():
    http_host = sys.argv[1]
    stage_path = sys.argv[2]
    mock_json_path = os.environ.get("ROME_MOCK_PULL_MAINSAIL_JSON", "").strip()

    raw_envelope = None
    if mock_json_path:
        with open(mock_json_path, "r", encoding="utf-8") as f:
            raw_envelope = json.load(f)
    else:
        candidates = [f"http://{http_host}"]
        if ":" not in http_host.rsplit("]", 1)[-1]:
            candidates.append(f"http://{http_host}:7125")

        last_err = None
        for base in candidates:
            url = f"{base}/server/database/item?namespace=mainsail"
            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw_envelope = json.loads(resp.read().decode("utf-8"))
                    break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    print("__SKIPPED_404__")
                    sys.exit(0)
                last_err = f"HTTP {e.code} from {url}"
                break
            except Exception as e:
                last_err = f"{url}: {e}"
                continue

        if raw_envelope is None:
            sys.stderr.write(f"Failed to GET Moonraker mainsail namespace ({last_err})\n")
            sys.exit(1)

    if (
        isinstance(raw_envelope, dict)
        and isinstance(raw_envelope.get("result"), dict)
        and isinstance(raw_envelope["result"].get("value"), dict)
    ):
        mainsail_val = raw_envelope["result"]["value"]
    elif isinstance(raw_envelope, dict) and "result" not in raw_envelope:
        mainsail_val = raw_envelope
    else:
        print("__SKIPPED_404__")
        sys.exit(0)

    cleaned = clean_mainsail_state(mainsail_val)
    formatted = json.dumps(cleaned, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    with open(stage_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(formatted)

    print("__UPDATED__")


if __name__ == "__main__":
    main()
'@

    $localPrevEap = $ErrorActionPreference
    $prevPyUtf8 = $env:PYTHONUTF8
    $prevPyEnc = $env:PYTHONIOENCODING
    $ErrorActionPreference = "Continue"
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    try {
        $pyOut = $pyExporter | & $pythonCmd.Source -B - $httpHost $stagePath 2>&1
        $pyCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $localPrevEap
        $env:PYTHONUTF8 = $prevPyUtf8
        $env:PYTHONIOENCODING = $prevPyEnc
    }

    $pyText = ($pyOut | ForEach-Object { $_.ToString() }) -join [Environment]::NewLine

    if ($pyCode -ne 0) {
        if (Test-Path -LiteralPath $stagePath) {
            Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
        }
        $detail = if ([string]::IsNullOrWhiteSpace($pyText)) { "python exited with code $pyCode" } else { $pyText.Trim() }
        Write-Error "PULL ERROR: Failed to export Mainsail UI state from '$httpHost': $detail"
        exit 1
    }

    if ($pyText -match "__SKIPPED_404__") {
        if (Test-Path -LiteralPath $stagePath) {
            Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
        }
        Write-PullDebug -Step $DbgSaveStep -Message "Moonraker 'namespace=mainsail' is not initialized yet (HTTP 404); skipping cleanly."
        return [PSCustomObject]@{
            FileName = $fileName
            Status   = "Skipped (mainsail DB not initialized on Pi)"
            Bytes    = 0
            Updated  = $false
        }
    }

    if (-not (Test-Path -LiteralPath $stagePath)) {
        Write-Error "PULL ERROR: Mainsail UI export reported success, but staged file '$stagePath' was not created."
        exit 1
    }

    Move-Item -LiteralPath $stagePath -Destination $destPath -Force
    $sizeBytes = (Get-Item -LiteralPath $destPath).Length
    Write-PullDebug -Step $DbgSaveStep -Message "Exported sorted Mainsail UI snapshot to '$destPath' ($sizeBytes bytes)."

    return [PSCustomObject]@{
        FileName = $fileName
        Status   = "Updated"
        Bytes    = $sizeBytes
        Updated  = $true
    }
}

Write-Host "Pulling host-owned configs ($sshTarget) & Mainsail UI state (http://$httpHost) -> $referenceDir" -ForegroundColor Cyan

$results = @()
if ($env:ROME_SKIP_SCP_FOR_TEST -ne "1") {
    # 1. printer.cfg (required)
    $results += Invoke-ScpStageFile -FileName "printer.cfg" -Required $true -DbgPullStep 3 -DbgApplyStep 4
    # 2. moonraker.conf (required)
    $results += Invoke-ScpStageFile -FileName "moonraker.conf" -Required $true -DbgPullStep 5 -DbgApplyStep 6
    # 3. ratos-variables.cfg (optional - absent on RatOS RC3, present on RatOS 2.1.0+)
    $results += Invoke-ScpStageFile -FileName "ratos-variables.cfg" -Required $false -DbgPullStep 7 -DbgApplyStep 8
    # 4. crowsnest.conf (optional - host-owned camera / ustreamer configuration)
    $results += Invoke-ScpStageFile -FileName "crowsnest.conf" -Required $false -DbgPullStep 9 -DbgApplyStep 10
}
# 5. mainsail_ui_state.json (Moonraker namespace=mainsail snapshot, volatile commandHistory stripped)
$results += Invoke-MainsailUiExport -DbgFetchStep 11 -DbgSaveStep 12

# 6. moonraker_webcams.json (Moonraker GET /server/webcams/list snapshot)
function Invoke-MoonrakerWebcamsExport {
    param(
        [Parameter(Mandatory = $true)][int]$DbgFetchStep,
        [Parameter(Mandatory = $true)][int]$DbgSaveStep
    )

    $fileName = "moonraker_webcams.json"
    $destPath = Join-Path $referenceDir $fileName
    $stagePath = Join-Path $referenceDir ".${fileName}.pull_tmp"

    if (Test-Path -LiteralPath $stagePath) {
        Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
    }

    Write-PullDebug -Step $DbgFetchStep -Message "Exporting Moonraker '/server/webcams/list' registry from '$httpHost' via Python..."

    $pyWebcams = @'
import json
import os
import sys
import urllib.error
import urllib.request


def sanitize_webcam_entry(entry):
    if not isinstance(entry, dict):
        return None
    allowed_keys = (
        "aspect_ratio",
        "enabled",
        "extra_data",
        "flip_horizontal",
        "flip_vertical",
        "icon",
        "location",
        "name",
        "rotation",
        "service",
        "snapshot_url",
        "source",
        "stream_url",
        "target_fps",
        "target_fps_idle",
        "uid",
    )
    cleaned = {}
    for k in allowed_keys:
        if k in entry:
            cleaned[k] = entry[k]
    if "name" not in cleaned or "stream_url" not in cleaned:
        return None
    return cleaned


def main():
    http_host = sys.argv[1]
    stage_path = sys.argv[2]
    mock_path = os.environ.get("ROME_MOCK_PULL_WEBCAMS_JSON", "").strip()

    raw_envelope = None
    if mock_path:
        with open(mock_path, "r", encoding="utf-8") as f:
            raw_envelope = json.load(f)
    else:
        candidates = [f"http://{http_host}"]
        if ":" not in http_host.rsplit("]", 1)[-1]:
            candidates.append(f"http://{http_host}:7125")

        last_err = None
        for base in candidates:
            url = f"{base}/server/webcams/list"
            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw_envelope = json.loads(resp.read().decode("utf-8"))
                    break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    print("__SKIPPED_404__")
                    sys.exit(0)
                last_err = f"HTTP {e.code} from {url}"
                break
            except Exception as e:
                last_err = f"{url}: {e}"
                continue

        if raw_envelope is None:
            sys.stderr.write(f"Failed to GET Moonraker /server/webcams/list ({last_err})\n")
            sys.exit(1)

    if isinstance(raw_envelope, dict) and isinstance(raw_envelope.get("result"), dict):
        raw_list = raw_envelope["result"].get("webcams", [])
    elif isinstance(raw_envelope, dict) and isinstance(raw_envelope.get("webcams"), list):
        raw_list = raw_envelope["webcams"]
    else:
        raw_list = []

    webcams = []
    if isinstance(raw_list, list):
        for item in raw_list:
            san = sanitize_webcam_entry(item)
            if san is not None:
                webcams.append(san)

    webcams.sort(key=lambda w: (str(w.get("name", "")), str(w.get("uid", ""))))
    out_obj = {"webcams": webcams}
    formatted = json.dumps(out_obj, indent=2, sort_keys=True, ensure_ascii=False) + "\n"

    with open(stage_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(formatted)

    print("__UPDATED__")


if __name__ == "__main__":
    main()
'@

    $localPrevEap = $ErrorActionPreference
    $prevPyUtf8 = $env:PYTHONUTF8
    $prevPyEnc = $env:PYTHONIOENCODING
    $ErrorActionPreference = "Continue"
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    try {
        $pyOut = $pyWebcams | & $pythonCmd.Source -B - $httpHost $stagePath 2>&1
        $pyCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $localPrevEap
        $env:PYTHONUTF8 = $prevPyUtf8
        $env:PYTHONIOENCODING = $prevPyEnc
    }

    $pyText = ($pyOut | ForEach-Object { $_.ToString() }) -join [Environment]::NewLine
    if ($pyCode -ne 0) {
        if (Test-Path -LiteralPath $stagePath) {
            Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
        }
        $detail = if ([string]::IsNullOrWhiteSpace($pyText)) { "python exited with code $pyCode" } else { $pyText.Trim() }
        Write-Error "PULL ERROR: Failed to export Moonraker webcams list from '$httpHost': $detail"
        exit 1
    }

    if ($pyText -match "__SKIPPED_404__") {
        if (Test-Path -LiteralPath $stagePath) {
            Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
        }
        Write-PullDebug -Step $DbgSaveStep -Message "Moonraker '/server/webcams/list' returned HTTP 404; skipping cleanly."
        return [PSCustomObject]@{
            FileName = $fileName
            Status   = "Skipped (webcams endpoint unavailable)"
            Bytes    = 0
            Updated  = $false
        }
    }

    Move-Item -LiteralPath $stagePath -Destination $destPath -Force
    $sizeBytes = (Get-Item -LiteralPath $destPath).Length
    Write-PullDebug -Step $DbgSaveStep -Message "Exported Moonraker webcam registry to '$destPath' ($sizeBytes bytes)."
    return [PSCustomObject]@{
        FileName = $fileName
        Status   = "Updated"
        Bytes    = $sizeBytes
        Updated  = $true
    }
}

$results += Invoke-MoonrakerWebcamsExport -DbgFetchStep 13 -DbgSaveStep 14

# 7. custom.css (Moonraker GET /server/files/config/.theme/custom.css -> reference/custom.css, pure LF)
function Invoke-ThemeCustomCssExport {
    param(
        [Parameter(Mandatory = $true)][int]$DbgFetchStep,
        [Parameter(Mandatory = $true)][int]$DbgSaveStep
    )

    $fileName = "custom.css"
    $destPath = Join-Path $referenceDir $fileName
    $stagePath = Join-Path $referenceDir ".${fileName}.pull_tmp"

    if (($env:ROME_SKIP_SCP_FOR_TEST -eq "1") -and [string]::IsNullOrWhiteSpace($env:ROME_MOCK_PULL_CUSTOM_CSS)) {
        return [PSCustomObject]@{
            FileName = $fileName
            Status   = "Skipped (test mode without mock custom.css)"
            Bytes    = 0
            Updated  = $false
        }
    }

    if (Test-Path -LiteralPath $stagePath) {
        Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
    }

    Write-PullDebug -Step $DbgFetchStep -Message "Syncing Mainsail '.theme/custom.css' from '$httpHost' via Python..."

    $pyThemePull = @'
import os
import sys
import urllib.error
import urllib.request


def main():
    http_host = sys.argv[1]
    stage_path = sys.argv[2]
    mock_path = os.environ.get("ROME_MOCK_PULL_CUSTOM_CSS", "").strip()

    raw_text = None
    if mock_path:
        with open(mock_path, "r", encoding="utf-8") as f:
            raw_text = f.read()
    else:
        candidates = [f"http://{http_host}"]
        if ":" not in http_host.rsplit("]", 1)[-1]:
            candidates.append(f"http://{http_host}:7125")

        last_err = None
        for base in candidates:
            url = f"{base}/server/files/config/.theme/custom.css"
            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw_text = resp.read().decode("utf-8")
                    break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    print("__SKIPPED_404__")
                    sys.exit(0)
                last_err = f"HTTP {e.code} from {url}"
                break
            except Exception as e:
                last_err = f"{url}: {e}"
                continue

        if raw_text is None:
            sys.stderr.write(f"Failed to GET Moonraker .theme/custom.css ({last_err})\n")
            sys.exit(1)

    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n") + "\n"
    with open(stage_path, "wb") as f:
        f.write(normalized.encode("utf-8"))
    print("__UPDATED__")


if __name__ == "__main__":
    main()
'@

    $localPrevEap = $ErrorActionPreference
    $prevPyUtf8 = $env:PYTHONUTF8
    $prevPyEnc = $env:PYTHONIOENCODING
    $ErrorActionPreference = "Continue"
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    try {
        $pyOut = $pyThemePull | & $pythonCmd.Source -B - $httpHost $stagePath 2>&1
        $pyCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $localPrevEap
        $env:PYTHONUTF8 = $prevPyUtf8
        $env:PYTHONIOENCODING = $prevPyEnc
    }

    $pyText = ($pyOut | ForEach-Object { $_.ToString() }) -join [Environment]::NewLine
    if ($pyCode -ne 0) {
        if (Test-Path -LiteralPath $stagePath) {
            Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
        }
        $detail = if ([string]::IsNullOrWhiteSpace($pyText)) { "python exited with code $pyCode" } else { $pyText.Trim() }
        Write-Error "PULL ERROR: Failed to pull '.theme/custom.css' from '$httpHost': $detail"
        exit 1
    }

    if ($pyText -match "__SKIPPED_404__") {
        if (Test-Path -LiteralPath $stagePath) {
            Remove-Item -LiteralPath $stagePath -Force -ErrorAction SilentlyContinue
        }
        Write-PullDebug -Step $DbgSaveStep -Message "Moonraker '.theme/custom.css' returned HTTP 404; skipping cleanly."
        return [PSCustomObject]@{
            FileName = $fileName
            Status   = "Skipped (.theme/custom.css not present on Pi)"
            Bytes    = 0
            Updated  = $false
        }
    }

    Move-Item -LiteralPath $stagePath -Destination $destPath -Force
    $sizeBytes = (Get-Item -LiteralPath $destPath).Length
    Write-PullDebug -Step $DbgSaveStep -Message "Synced pure-LF '.theme/custom.css' to '$destPath' ($sizeBytes bytes)."
    return [PSCustomObject]@{
        FileName = $fileName
        Status   = "Updated"
        Bytes    = $sizeBytes
        Updated  = $true
    }
}

$results += Invoke-ThemeCustomCssExport -DbgFetchStep 15 -DbgSaveStep 16

# Non-destructive credential keyword check (AGENTS.md: never commit secrets/tokens/passwords)
$secretPattern = "(?i)^\s*[""']?(api_key|bot_token|password|passwd|webhook_url|access_token|secret)[""']?\s*[:=]"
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
Write-PullDebug -Step 11 -Message "Completed credential hygiene scan across $(@($results | Where-Object { $_.Updated }).Count) pulled file(s)."

Write-Host ""
Write-Host "=== Calibration & Mainsail UI Pull Summary ===" -ForegroundColor Green
foreach ($r in $results) {
    if ($r.Updated) {
        Write-Host ("  [UPDATED] {0,-24} ({1} bytes)" -f $r.FileName, $r.Bytes) -ForegroundColor Green
    } else {
        Write-Host ("  [SKIPPED] {0,-24} ({1})" -f $r.FileName, $r.Status) -ForegroundColor Yellow
    }
}

if ($secretWarnings.Count -gt 0) {
    Write-Host ""
    foreach ($warn in $secretWarnings) {
        Write-Warning "Potential credential detected in reference snapshot: $warn (sanitize before committing!)"
    }
}

if ($AutoPush.IsPresent) {
    if ($secretWarnings.Count -gt 0) {
        Write-Error "PULL AUTOPUSH ABORTED: Potential credential detected in pulled reference files. Sanitize before pushing."
        exit 1
    }

    $gitCmd = Get-Command git -ErrorAction SilentlyContinue
    if ($null -eq $gitCmd) {
        Write-Error "PULL AUTOPUSH ERROR: 'git' command not found in PATH."
        exit 1
    }

    function Invoke-GitChecked {
        param(
            [Parameter(Mandatory = $true)][string[]]$GitArgs,
            [Parameter(Mandatory = $true)][string]$StepLabel
        )
        $gPrevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $gOut = & $gitCmd.Source -C $romeRoot @GitArgs 2>&1
            $gCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $gPrevEap
        }
        $gText = ($gOut | ForEach-Object { $_.ToString() }) -join [Environment]::NewLine
        if ($gCode -ne 0) {
            $detail = if ([string]::IsNullOrWhiteSpace($gText)) { "git exited with code $gCode" } else { $gText.Trim() }
            Write-Error "PULL AUTOPUSH ERROR ($StepLabel): $detail"
            exit 1
        }
        return $gText
    }

    # Scope strictly to the 6 host-owned reference paths so IDE-owned files inside reference/
    # (`mainsail_macro_groups.json`, `superslicer_ratos_2_1.md`) and edits outside reference/ stay untouched (M-17).
    $hostOwnedRefPaths = @(
        "reference/printer.cfg",
        "reference/moonraker.conf",
        "reference/ratos-variables.cfg",
        "reference/crowsnest.conf",
        "reference/mainsail_ui_state.json",
        "reference/moonraker_webcams.json",
        "reference/custom.css"
    )

    $activeHostRefPaths = @()
    foreach ($relPath in $hostOwnedRefPaths) {
        $absPath = Join-Path $romeRoot ($relPath -replace "/", "\")
        if (Test-Path -LiteralPath $absPath) {
            $activeHostRefPaths += $relPath
        } else {
            $trackedOut = (Invoke-GitChecked -GitArgs @("ls-files", "--", $relPath) -StepLabel "git ls-files $relPath").Trim()
            if (-not [string]::IsNullOrWhiteSpace($trackedOut)) {
                $activeHostRefPaths += $relPath
            }
        }
    }

    $refStatus = ""
    if ($activeHostRefPaths.Count -gt 0) {
        $statusArgs = @("status", "--porcelain", "--") + $activeHostRefPaths
        $refStatus = (Invoke-GitChecked -GitArgs $statusArgs -StepLabel "git status host-owned reference files").Trim()
    }
    Write-PullDebug -Step 12 -Message "Checked host-owned reference paths ($($activeHostRefPaths -join ', ')) (hasChanges=$([bool](-not [string]::IsNullOrWhiteSpace($refStatus))))."

    Write-Host ""
    if ([string]::IsNullOrWhiteSpace($refStatus)) {
        Write-Host "AutoPush: No changes detected in host-owned reference files (already synchronized with Git)." -ForegroundColor Cyan
    } else {
        $currentBranch = (Invoke-GitChecked -GitArgs @("rev-parse", "--abbrev-ref", "HEAD") -StepLabel "git rev-parse HEAD").Trim()
        if ([string]::IsNullOrWhiteSpace($currentBranch) -or $currentBranch -eq "HEAD") {
            Write-Error "PULL AUTOPUSH ERROR: Repository '$romeRoot' is on a detached HEAD. Check out a branch (e.g. ratos-2.1) before using -AutoPush."
            exit 1
        }

        $timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
        $commitMsg = "Sync Pi calibration and Mainsail UI state ($timestamp)"

        # Stage ONLY the 4 host-owned reference files and commit with `--only -- <paths>` so any unstaged or
        # pre-staged IDE edits (inside or outside reference/) remain completely untouched.
        Write-PullDebug -Step 13 -Message "Staging and committing host-owned reference files on branch '$currentBranch': $commitMsg"
        $addArgs = @("add", "--all", "--") + $activeHostRefPaths
        $commitArgs = @("commit", "--only", "-m", $commitMsg, "--") + $activeHostRefPaths
        $null = Invoke-GitChecked -GitArgs $addArgs -StepLabel "git add host-owned reference files"
        $null = Invoke-GitChecked -GitArgs $commitArgs -StepLabel "git commit --only host-owned reference files"
        $commitSha = (Invoke-GitChecked -GitArgs @("rev-parse", "--short", "HEAD") -StepLabel "git rev-parse --short HEAD").Trim()

        Write-Host "Committed host-owned reference files [$currentBranch $commitSha]: $commitMsg" -ForegroundColor Green
        Write-PullDebug -Step 14 -Message "Pushing branch '$currentBranch' to 'origin'..."
        $null = Invoke-GitChecked -GitArgs @("push", "origin", $currentBranch) -StepLabel "git push origin $currentBranch"
        Write-Host "Pushed '$currentBranch' ($commitSha) -> origin/$currentBranch." -ForegroundColor Green
    }
} else {
    Write-Host ""
    Write-Host "Next step: Review the updated reference diff in Visual Studio Git Changes (or run sync_from_pi.cmd to auto-commit & push reference/)." -ForegroundColor Cyan
}
