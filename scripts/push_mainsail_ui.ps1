<#
.SYNOPSIS
    Upsert V-Core 3.1 + ROME RatOS 2.1.3 tuning macro groups into Mainsail v2.20.0 via Moonraker's Database API.

.DESCRIPTION
    Reads existing Mainsail state from Moonraker (http://$PiHost/server/database/item?namespace=mainsail,
    with automatic fallback to port 7125 and automatic .theme/default.json seeding if the Moonraker DB is
    brand-new/empty), non-destructively upserts the four color-coded tuning macro groups from
    rome/reference/mainsail_macro_groups.json into mainsail.macros and mainsail.dashboard, and preserves
    all other user UI preferences (uiSettings, general, presets, webcam, console, and custom groups).

.PARAMETER PiHost
    Printer IP or hostname (default "192.168.0.52"; also accepts "pi@192.168.0.52" or "http://192.168.0.52").

.PARAMETER DryRun
    Validate and preview the merged Mainsail macro groups locally without HTTP POSTing to Moonraker.

.PARAMETER DebugPush
    Enable sequential [UI-DBG-xx] trace output (can also be toggled via $DEBUG_PUSH or $env:DEBUG_PUSH=1).
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$PiHost = "192.168.0.52",

    [Parameter()]
    [switch]$DryRun,

    [Parameter()]
    [switch]$DebugPush
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$DEBUG_PUSH = $false
$isDebug = [bool]($DEBUG_PUSH -or $DebugPush.IsPresent -or ($env:DEBUG_PUSH -in @("1", "true", "TRUE")))

function Write-UiDebug {
    param(
        [Parameter(Mandatory = $true)][int]$Step,
        [Parameter(Mandatory = $true)][string]$Message
    )
    if ($isDebug) {
        $tag = "[UI-DBG-{0:D2}]" -f $Step
        Write-Host "$tag $Message" -ForegroundColor DarkCyan
    }
}

function ConvertTo-HashtableRecursive {
    param([Parameter(ValueFromPipeline = $true)]$InputObject)
    if ($null -eq $InputObject) {
        return $null
    }
    if ($InputObject -is [System.Collections.IDictionary]) {
        $ht = [ordered]@{}
        foreach ($k in $InputObject.Keys) {
            $ht[$k] = ConvertTo-HashtableRecursive $InputObject[$k]
        }
        return $ht
    }
    if (($InputObject -is [System.Collections.IEnumerable]) -and -not ($InputObject -is [string])) {
        $arr = @()
        foreach ($item in $InputObject) {
            $arr += ,(ConvertTo-HashtableRecursive $item)
        }
        return $arr
    }
    if ($InputObject -is [PSCustomObject]) {
        $ht = [ordered]@{}
        foreach ($prop in $InputObject.PSObject.Properties) {
            $ht[$prop.Name] = ConvertTo-HashtableRecursive $prop.Value
        }
        return $ht
    }
    return $InputObject
}

# Resolve repository paths and load static backup definition
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$romeRoot = (Resolve-Path (Join-Path $scriptDir "..")).Path
$groupsJsonPath = Join-Path (Join-Path $romeRoot "reference") "mainsail_macro_groups.json"

if (-not (Test-Path -LiteralPath $groupsJsonPath)) {
    Write-Error "UI PUSH ERROR: Static macro group definition not found at '$groupsJsonPath'."
    exit 1
}

$desiredPayload = ConvertTo-HashtableRecursive (Get-Content -LiteralPath $groupsJsonPath -Raw -Encoding UTF8 | ConvertFrom-Json)
Write-UiDebug -Step 1 -Message "Loaded $($desiredPayload['macros']['macrogroups'].Count) macro group definitions from '$groupsJsonPath'."

# Normalize host string (strip optional http://, user@, or trailing slash)
$cleanHost = $PiHost.Trim()
$cleanHost = $cleanHost -replace "^https?://", ""
$cleanHost = $cleanHost -replace "^[^@]+@", ""
$cleanHost = $cleanHost.TrimEnd("/")

$candidateBases = @("http://$cleanHost")
if ($cleanHost -notmatch ":\d+$") {
    $candidateBases += "http://${cleanHost}:7125"
}

$activeBaseUrl = $null
$existingMainsail = [ordered]@{}
$seededFromTheme = $false

if ($DryRun.IsPresent) {
    Write-UiDebug -Step 2 -Message "DryRun enabled; skipping live Moonraker HTTP fetch from '$cleanHost'."
} else {
    foreach ($base in $candidateBases) {
        $probeUrl = "$base/server/info"
        Write-UiDebug -Step 2 -Message "Probing Moonraker API at '$probeUrl'..."
        try {
            $null = Invoke-RestMethod -Uri $probeUrl -Method Get -TimeoutSec 5
            $activeBaseUrl = $base
            break
        } catch {
            continue
        }
    }

    if ($null -eq $activeBaseUrl) {
        Write-Error "UI PUSH ERROR: Could not reach Moonraker at $($candidateBases -join ' or '). Verify the Pi is online at '$cleanHost'."
        exit 1
    }
    Write-UiDebug -Step 3 -Message "Connected to Moonraker at '$activeBaseUrl'."

    # Read current mainsail namespace from Moonraker DB
    $dbGetUrl = "$activeBaseUrl/server/database/item?namespace=mainsail"
    try {
        $resp = Invoke-RestMethod -Uri $dbGetUrl -Method Get -TimeoutSec 10
        if ($null -ne $resp -and $null -ne $resp.result -and $null -ne $resp.result.value) {
            $existingMainsail = ConvertTo-HashtableRecursive $resp.result.value
            Write-UiDebug -Step 4 -Message "Fetched existing 'mainsail' DB namespace ($($existingMainsail.Keys.Count) top-level keys)."
        }
    } catch {
        # HTTP 404 is expected on a freshly flashed RatOS card before Mainsail first writes to Moonraker DB.
        # Seed from RatOS .theme/default.json so default RatOS colors/presets/panels are preserved!
        Write-UiDebug -Step 4 -Message "'mainsail' namespace not initialized yet; attempting to seed from RatOS .theme/default.json..."
        try {
            $themeDefault = Invoke-RestMethod -Uri "$activeBaseUrl/server/files/config/.theme/default.json" -Method Get -TimeoutSec 10
            if ($null -ne $themeDefault) {
                $existingMainsail = ConvertTo-HashtableRecursive $themeDefault
                $seededFromTheme = $true
                Write-UiDebug -Step 5 -Message "Seeded initial Mainsail settings from Pi '.theme/default.json'."
            }
        } catch {
            $existingMainsail = [ordered]@{}
        }
    }
}

# Ensure macros.mode = "expert" and macros.macrogroups dictionary exist
if (-not $existingMainsail.Contains("macros") -or -not ($existingMainsail["macros"] -is [System.Collections.IDictionary])) {
    $existingMainsail["macros"] = [ordered]@{}
}
$macrosSection = $existingMainsail["macros"]
$macrosSection["mode"] = "expert"
if (-not $macrosSection.Contains("macrogroups") -or -not ($macrosSection["macrogroups"] -is [System.Collections.IDictionary])) {
    $macrosSection["macrogroups"] = [ordered]@{}
}
$macroGroups = $macrosSection["macrogroups"]

# Upsert each desired macro group (matching by UUID or replacing an existing group with the identical name)
$upsertedIds = @()
foreach ($groupId in $desiredPayload["macros"]["macrogroups"].Keys) {
    $desiredGroup = $desiredPayload["macros"]["macrogroups"][$groupId]
    $desiredName = [string]$desiredGroup["name"]

    $duplicateIds = @()
    foreach ($existingId in $macroGroups.Keys) {
        if (($existingId -ne $groupId) -and ($macroGroups[$existingId] -is [System.Collections.IDictionary]) -and ([string]$macroGroups[$existingId]["name"] -eq $desiredName)) {
            $duplicateIds += $existingId
        }
    }
    foreach ($dup in $duplicateIds) {
        $macroGroups.Remove($dup)
    }

    $macroGroups[$groupId] = $desiredGroup
    $upsertedIds += $groupId
}
Write-UiDebug -Step 6 -Message "Upserted $($upsertedIds.Count) tuning macro groups into mainsail.macros.macrogroups."

# Ensure dashboard layouts display the 4 macrogroup panels (visible = true) without removing existing panels
if (-not $existingMainsail.Contains("dashboard") -or -not ($existingMainsail["dashboard"] -is [System.Collections.IDictionary])) {
    $existingMainsail["dashboard"] = [ordered]@{}
}
$dashboardSection = $existingMainsail["dashboard"]
$layoutKeys = @("widescreenLayout3", "desktopLayout2", "tabletLayout2", "mobileLayout")

foreach ($lKey in $layoutKeys) {
    $currentList = @()
    if ($dashboardSection.Contains($lKey) -and ($null -ne $dashboardSection[$lKey])) {
        $currentList = @($dashboardSection[$lKey])
    }

    foreach ($gid in $upsertedIds) {
        $panelName = "macrogroup_$gid"
        $found = $false
        foreach ($entry in $currentList) {
            if (($entry -is [System.Collections.IDictionary]) -and ([string]$entry["name"] -eq $panelName)) {
                $entry["visible"] = $true
                $found = $true
                break
            }
        }
        if (-not $found) {
            $currentList += ,([ordered]@{
                name    = $panelName
                visible = $true
            })
        }
    }
    $dashboardSection[$lKey] = $currentList
}
Write-UiDebug -Step 7 -Message "Verified dashboard panel visibility across $($layoutKeys -join ', ')."

# Push updated keys back to Moonraker DB
if (-not $DryRun.IsPresent) {
    $postUrl = "$activeBaseUrl/server/database/item"
    $keysToWrite = if ($seededFromTheme) { @($existingMainsail.Keys) } else { @("macros", "dashboard") }

    foreach ($topKey in $keysToWrite) {
        $bodyObj = [ordered]@{
            namespace = "mainsail"
            key       = $topKey
            value     = $existingMainsail[$topKey]
        }
        $bodyJson = $bodyObj | ConvertTo-Json -Depth 20 -Compress
        $bodyBytes = [System.Text.Encoding]::UTF8.GetBytes($bodyJson)
        $null = Invoke-RestMethod -Uri $postUrl -Method Post -ContentType "application/json; charset=utf-8" -Body $bodyBytes -TimeoutSec 10
    }
    Write-UiDebug -Step 8 -Message "Committed keys ($($keysToWrite -join ', ')) to '$postUrl'."
}

Write-Host ""
Write-Host ("=== Mainsail Macro Groups {0} ===" -f ($(if ($DryRun.IsPresent) { "Preview (DryRun)" } else { "Pushed to $activeBaseUrl" }))) -ForegroundColor Green
foreach ($gid in $upsertedIds) {
    $grp = $macroGroups[$gid]
    $btnCount = @($grp["macros"]).Count
    Write-Host ("  [{0}] {1,-28} ({2,2} buttons)" -f $grp["colorCustom"], $grp["name"], $btnCount) -ForegroundColor Cyan
}
Write-Host ""
Write-Host "Static backup JSON: $groupsJsonPath"
if (-not $DryRun.IsPresent) {
    Write-Host "Reload your Mainsail browser tab (Ctrl+F5) to display the updated dashboard panels." -ForegroundColor Yellow
}

