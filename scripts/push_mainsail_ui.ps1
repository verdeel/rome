<#
.SYNOPSIS
    Restore or non-destructively upsert V-Core 3.1 + ROME RatOS 2.1.3 Mainsail v2.20.0 UI state via Moonraker.

.DESCRIPTION
    Uses Python 3 (`python` on Windows) for all JSON parsing, array normalization, pre-POST verification,
    and Moonraker Database API updates so Windows PowerShell 5.1 never converts empty or single-element
    JSON arrays (`[]`) into JSON objects (`{}`).

    Supports two operating modes:
      1. Full Restore mode (default when `rome/reference/mainsail_ui_state.json` exists and `-GroupsOnly`
         is omitted): restores the complete saved Mainsail UI layout, panel positions, presets, chart colors,
         and macro groups onto a freshly flashed RatOS 2.1.3 SD card while ensuring the 4 tuning macro groups
         from `rome/reference/mainsail_macro_groups.json` and hidden Extruder Pressure Advance / Firmware
         Retraction flags (`view.extruder.showPressureAdvance = false`,
         `view.extruder.showFirmwareRetraction = false`) are applied.
      2. `-GroupsOnly` mode (also used automatically if `rome/reference/mainsail_ui_state.json` has not been
         exported yet): reads live Mainsail state from Moonraker (seeding from RatOS `.theme/default.json`
         only on HTTP 404) and non-destructively upserts the 4 tuning macro groups plus hidden Extruder PA /
         Firmware Retraction flags without moving or unhiding any manually rearranged Dashboard panels.

    Every raw JSON payload string is re-parsed and verified in Python before any HTTP POST is sent.

.PARAMETER PiHost
    Printer IP or hostname (default "192.168.0.52"; also accepts "pi@192.168.0.52" or "http://192.168.0.52").

.PARAMETER GroupsOnly
    Non-destructively upsert only the 4 tuning macro groups and hidden PA/Firmware Retraction UI flags
    without overwriting manual Dashboard panel rearrangements or other user preferences on the Pi.

.PARAMETER DryRun
    Build, normalize, and verify all raw JSON payloads locally without HTTP POSTing to Moonraker.

.PARAMETER DebugPush
    Enable sequential [UI-DBG-xx] trace output (can also be toggled via $DEBUG_PUSH or $env:DEBUG_PUSH=1).
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$PiHost = "192.168.0.52",

    [Parameter()]
    [switch]$GroupsOnly,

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

# Resolve repository paths
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Definition
$romeRoot = (Resolve-Path (Join-Path $scriptDir "..")).Path
$referenceDir = Join-Path $romeRoot "reference"
$groupsJsonPath = Join-Path $referenceDir "mainsail_macro_groups.json"
$uiStateJsonPath = Join-Path $referenceDir "mainsail_ui_state.json"

if (-not (Test-Path -LiteralPath $groupsJsonPath)) {
    Write-Error "UI PUSH ERROR: Static macro group definition not found at '$groupsJsonPath'."
    exit 1
}

# Verify Python 3 (`python` on Windows) is installed and callable (guards against Windows Store stub exit 9009)
$pythonCmd = Get-Command python -ErrorAction SilentlyContinue
if ($null -eq $pythonCmd) {
    Write-Error "UI PUSH ERROR: Python 3 ('python') not found in PATH. Install Python 3 on Windows to run push_mainsail_ui.ps1."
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
    Write-Error "UI PUSH ERROR: 'python' did not execute Python 3 cleanly (exit $pyVerCode): $($pyVerOut -join ' ')"
    exit 1
}
Write-UiDebug -Step 1 -Message "Using Python $(($pyVerOut | Select-Object -First 1).ToString().Trim()) at '$($pythonCmd.Source)'."

# Determine operating mode: Full Restore when mainsail_ui_state.json exists and -GroupsOnly is not set
$hasSavedUiState = Test-Path -LiteralPath $uiStateJsonPath
if ($GroupsOnly.IsPresent) {
    $effectiveMode = "groups_only"
    Write-UiDebug -Step 2 -Message "Mode selected: -GroupsOnly (preserving manual Dashboard panel positions on Pi)."
} elseif ($hasSavedUiState) {
    $effectiveMode = "full_restore"
    Write-UiDebug -Step 2 -Message "Mode selected: Full Restore from '$uiStateJsonPath'."
} else {
    $effectiveMode = "groups_only"
    Write-UiDebug -Step 2 -Message "Saved UI state '$uiStateJsonPath' not present yet; falling back to -GroupsOnly upsert mode."
}

# Normalize host string (strip optional http://, user@, or trailing slash)
$cleanHost = $PiHost.Trim()
$cleanHost = $cleanHost -replace "^https?://", ""
$cleanHost = $cleanHost -replace "^[^@]+@", ""
$cleanHost = $cleanHost.TrimEnd("/")

$pyEngine = @'
import json
import os
import sys
import urllib.error
import urllib.request

REQUIRED_VIEWPORTS = ("mobile", "tablet", "desktop", "widescreen")
VIEWPORT_LAYOUT_GROUPS = (
    ("widescreenLayout3", ("widescreenLayout1", "widescreenLayout2", "widescreenLayout3")),
    ("desktopLayout2", ("desktopLayout1", "desktopLayout2")),
    ("tabletLayout2", ("tabletLayout1", "tabletLayout2")),
    ("mobileLayout", ("mobileLayout",)),
)
VOLATILE_TOP_KEYS = ("gcodehistory",)


def dbg(is_debug, step, msg):
    if is_debug:
        print(f"[UI-DBG-{step:02d}] {msg}")


def fail(msg):
    sys.stderr.write(f"UI PUSH ERROR: {msg}\n")
    sys.exit(1)


def http_get_json(url, timeout_sec=10):
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return 404, None
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} on GET {url}: {body}") from e


def http_post_raw_json(url, raw_json_str, timeout_sec=10):
    payload_bytes = raw_json_str.encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload_bytes,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        _ = resp.read()
        if resp.status not in (200, 201):
            raise RuntimeError(f"Unexpected HTTP status {resp.status} on POST {url}")


def normalize_string_list(val):
    if isinstance(val, list):
        return [x for x in val if isinstance(x, str)]
    if isinstance(val, str):
        return [val]
    return []


def normalize_object_list(val, required_scalar_key):
    if isinstance(val, list):
        return [x for x in val if isinstance(x, dict)]
    if isinstance(val, dict) and required_scalar_key in val:
        # Recover a 1-element list previously scalar-unrolled by PowerShell 5.1
        return [val]
    return []


def strip_volatile_noise(root):
    for k in VOLATILE_TOP_KEYS:
        root.pop(k, None)
    console_sec = root.get("console")
    if isinstance(console_sec, dict):
        console_sec.pop("commandHistory", None)


def apply_groups_and_normalize(root, desired_payload, preserve_existing_panel_positions=True):
    if not isinstance(root, dict):
        root = {}

    strip_volatile_noise(root)

    desired_macros_sec = desired_payload.get("macros")
    desired_groups = desired_macros_sec.get("macrogroups") if isinstance(desired_macros_sec, dict) else None
    if not isinstance(desired_groups, dict) or not desired_groups:
        fail("Static macro groups JSON is missing 'macros.macrogroups'.")

    # 1. Normalize mainsail.macros and upsert the 4 tuning macro groups
    macros_sec = root.get("macros")
    if not isinstance(macros_sec, dict):
        macros_sec = {}
        root["macros"] = macros_sec

    macros_sec["mode"] = "expert"
    existing_hidden = normalize_string_list(macros_sec.get("hiddenMacros"))
    desired_hidden = normalize_string_list(desired_macros_sec.get("hiddenMacros"))
    for hm in desired_hidden:
        if hm not in existing_hidden:
            existing_hidden.append(hm)
    macros_sec["hiddenMacros"] = existing_hidden

    macrogroups = macros_sec.get("macrogroups")
    if not isinstance(macrogroups, dict):
        macrogroups = {}
        macros_sec["macrogroups"] = macrogroups

    upserted_ids = []
    summaries = []

    for group_id, desired_grp in desired_groups.items():
        if not isinstance(desired_grp, dict):
            continue
        grp_copy = json.loads(json.dumps(desired_grp))
        desired_name = str(grp_copy.get("name", ""))

        # Remove duplicate UUIDs carrying the exact same macrogroup name
        dup_ids = [
            existing_id
            for existing_id, existing_grp in macrogroups.items()
            if existing_id != group_id
            and isinstance(existing_grp, dict)
            and str(existing_grp.get("name", "")) == desired_name
        ]
        for dup_id in dup_ids:
            macrogroups.pop(dup_id, None)

        macrogroups[group_id] = grp_copy
        upserted_ids.append(group_id)

    # Normalize macros.macrogroups.*.macros across ALL groups (RatOS, custom user, and upserted)
    for gid, grp in list(macrogroups.items()):
        if not isinstance(grp, dict):
            macrogroups.pop(gid, None)
            continue
        grp["macros"] = normalize_object_list(grp.get("macros"), "name")

    for gid in upserted_ids:
        grp = macrogroups[gid]
        summaries.append(
            {
                "id": gid,
                "name": str(grp.get("name", gid)),
                "color": str(grp.get("colorCustom", "group")),
                "count": len(grp["macros"]),
            }
        )

    # 2. Normalize mainsail.dashboard (nonExpandPanels and all *Layout* lists)
    dashboard_sec = root.get("dashboard")
    if not isinstance(dashboard_sec, dict):
        dashboard_sec = {}
        root["dashboard"] = dashboard_sec

    old_non_expand = dashboard_sec.get("nonExpandPanels")
    norm_non_expand = {}
    if isinstance(old_non_expand, dict):
        for vp in REQUIRED_VIEWPORTS:
            norm_non_expand[vp] = normalize_string_list(old_non_expand.get(vp))
        for extra_vp, extra_val in old_non_expand.items():
            if extra_vp not in norm_non_expand:
                norm_non_expand[extra_vp] = normalize_string_list(extra_val)
    else:
        # Handles missing key, null, or RatOS .theme/default.json legacy `"nonExpandPanels": []`
        for vp in REQUIRED_VIEWPORTS:
            norm_non_expand[vp] = []
    dashboard_sec["nonExpandPanels"] = norm_non_expand

    for d_key in list(dashboard_sec.keys()):
        if "layout" in d_key.lower():
            dashboard_sec[d_key] = normalize_object_list(dashboard_sec.get(d_key), "name")

    # Place macrogroup panels without overwriting manual Dashboard panel rearrangements:
    # If macrogroup_<gid> already exists in ANY column of a viewport, preserve its column, order, and visibility.
    for default_col, viewport_cols in VIEWPORT_LAYOUT_GROUPS:
        if default_col not in dashboard_sec or not isinstance(dashboard_sec[default_col], list):
            dashboard_sec[default_col] = []

        for gid in upserted_ids:
            panel_name = f"macrogroup_{gid}"
            present_in_viewport = False
            for col_key in viewport_cols:
                col_list = dashboard_sec.get(col_key)
                if isinstance(col_list, list):
                    for entry in col_list:
                        if isinstance(entry, dict) and entry.get("name") == panel_name:
                            present_in_viewport = True
                            if not preserve_existing_panel_positions:
                                entry["visible"] = True
                            break
                if present_in_viewport:
                    break

            if not present_in_viewport:
                dashboard_sec[default_col].append({"name": panel_name, "visible": True})

    # 3. Hide Pressure Advance and Firmware Retraction widgets on Mainsail's Extruder panel
    # while leaving Klipper's [firmware_retraction] and SuperSlicer's SET_PA macro active.
    view_sec = root.get("view")
    if not isinstance(view_sec, dict):
        view_sec = {}
        root["view"] = view_sec

    extruder_view = view_sec.get("extruder")
    if not isinstance(extruder_view, dict):
        extruder_view = {}
        view_sec["extruder"] = extruder_view

    extruder_view["showPressureAdvance"] = False
    extruder_view["showFirmwareRetraction"] = False

    return root, summaries


def build_and_verify_raw_payload(root, top_key):
    if top_key not in root:
        fail(f"Top-level key '{top_key}' missing from normalized Mainsail root.")

    envelope = {
        "namespace": "mainsail",
        "key": top_key,
        "value": root[top_key],
    }
    raw_json = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
    verify_raw_post_payload(raw_json, top_key)
    return raw_json


def verify_raw_post_payload(raw_json, expected_key):
    if not isinstance(raw_json, str) or not raw_json.strip():
        fail(f"Serialized JSON payload for '{expected_key}' is empty.")

    parsed = json.loads(raw_json)
    if not isinstance(parsed, dict):
        fail(f"Payload for '{expected_key}' did not parse to a JSON object.")
    if parsed.get("namespace") != "mainsail" or parsed.get("key") != expected_key:
        fail(f"Payload envelope mismatch for '{expected_key}'.")

    val = parsed.get("value")
    if expected_key == "dashboard":
        if not isinstance(val, dict):
            fail("dashboard value must be a JSON object.")
        if '"nonExpandPanels":[]' in raw_json or '"nonExpandPanels":{}' in raw_json:
            fail("dashboard.nonExpandPanels serialized as empty [] or {} instead of viewport map.")
        nep = val.get("nonExpandPanels")
        if not isinstance(nep, dict):
            fail("dashboard.nonExpandPanels is not a JSON object.")
        for vp in REQUIRED_VIEWPORTS:
            if vp not in nep or not isinstance(nep[vp], list):
                fail(f"dashboard.nonExpandPanels.{vp} is not a JSON array [].")
            if f'"{vp}":[' not in raw_json or f'"{vp}":{{}}' in raw_json:
                fail(f"Raw JSON verification failed for dashboard.nonExpandPanels.{vp}.")
        for k, v in nep.items():
            if not isinstance(v, list):
                fail(f"dashboard.nonExpandPanels.{k} is not a JSON array [].")
        for default_col, _ in VIEWPORT_LAYOUT_GROUPS:
            if default_col not in val or not isinstance(val[default_col], list):
                fail(f"dashboard.{default_col} is missing or not a JSON array [].")
        for k, v in val.items():
            if "layout" in k.lower():
                if not isinstance(v, list):
                    fail(f"dashboard.{k} is not a JSON array [].")
                if f'"{k}":[' not in raw_json or f'"{k}":{{}}' in raw_json:
                    fail(f"Raw JSON verification failed for dashboard.{k}.")

    elif expected_key == "macros":
        if not isinstance(val, dict):
            fail("macros value must be a JSON object.")
        if not isinstance(val.get("hiddenMacros"), list):
            fail("macros.hiddenMacros is not a JSON array [].")
        if '"hiddenMacros":[' not in raw_json or '"hiddenMacros":{}' in raw_json:
            fail("Raw JSON verification failed for macros.hiddenMacros.")
        hidden_set = set(val.get("hiddenMacros", []))
        required_hidden = {"COLD_PULL", "LOAD_FILAMENT", "UNLOAD_FILAMENT"}
        missing_hidden = sorted(required_hidden - hidden_set)
        if missing_hidden:
            fail(f"Missing required ROME-hidden stock macro(s) in macros.hiddenMacros: {', '.join(missing_hidden)}")
        mgs = val.get("macrogroups")
        if not isinstance(mgs, dict):
            fail("macros.macrogroups is not a JSON object.")
        if '"macros":{}' in raw_json:
            fail("Raw JSON contains '\"macros\":{}' instead of JSON array [].")
        for gid, grp in mgs.items():
            if not isinstance(grp, dict) or not isinstance(grp.get("macros"), list):
                fail(f"macros.macrogroups.{gid}.macros is not a JSON array [].")
        beacon_grp = mgs.get("b2130001-5643-4f52-8213-000000000001")
        if isinstance(beacon_grp, dict):
            b_names = {m.get("name") for m in beacon_grp.get("macros", []) if isinstance(m, dict)}
            if "SYSTEM_STATUS" not in b_names:
                fail("Missing SYSTEM_STATUS button in Beacon & Heat Soak.")
        thermal_grp = mgs.get("b2130002-5643-4f52-8213-000000000002")
        if isinstance(thermal_grp, dict):
            names = {m.get("name") for m in thermal_grp.get("macros", []) if isinstance(m, dict)}
            if "SET_PA" in names or "INITIALIZE_PA_TUNING" in names:
                fail("SET_PA or INITIALIZE_PA_TUNING is still present in Thermal & Extruder Tuning.")
            required_thermal_btns = {
                "CALIBRATE_PID_LADDER",
                "CALIBRATE_PID_CUSTOM",
                "LIST_PID_PROFILES",
                "PID_PROFILE_STATUS",
                "CLEAN_NOZZLE_BAKEOUT",
                "ROME_COLD_PULL",
            }
            missing_btns = sorted(required_thermal_btns - names)
            if missing_btns:
                fail(f"Missing required button(s) in Thermal & Extruder Tuning: {', '.join(missing_btns)}")

    elif expected_key == "view":
        if not isinstance(val, dict):
            fail("view value must be a JSON object.")
        ext = val.get("extruder")
        if not isinstance(ext, dict):
            fail("view.extruder must be a JSON object.")
        if ext.get("showPressureAdvance") is not False or ext.get("showFirmwareRetraction") is not False:
            fail("view.extruder PA / Firmware Retraction visibility flags were not set to false.")


def main():
    clean_host = sys.argv[1]
    mode = sys.argv[2]
    is_dry_run = sys.argv[3] == "1"
    is_debug = sys.argv[4] == "1"
    groups_json_path = sys.argv[5]
    ui_state_json_path = sys.argv[6]

    with open(groups_json_path, "r", encoding="utf-8") as f:
        desired_payload = json.load(f)

    dbg(
        is_debug,
        3,
        f"Loaded {len(desired_payload.get('macros', {}).get('macrogroups', {}))} macro groups from '{groups_json_path}'.",
    )

    candidate_bases = [f"http://{clean_host}"]
    if ":" not in clean_host.rsplit("]", 1)[-1]:
        candidate_bases.append(f"http://{clean_host}:7125")

    active_base = None
    if not is_dry_run:
        for base in candidate_bases:
            probe_url = f"{base}/server/info"
            dbg(is_debug, 4, f"Probing Moonraker API at '{probe_url}'...")
            try:
                status, _ = http_get_json(probe_url, timeout_sec=5)
                if status == 200:
                    active_base = base
                    break
            except Exception:
                continue
        if active_base is None:
            fail(
                f"Could not reach Moonraker at {' or '.join(candidate_bases)}. Verify the Pi is online at '{clean_host}'."
            )
        dbg(is_debug, 5, f"Connected to Moonraker at '{active_base}'.")
    else:
        dbg(is_debug, 4, f"DryRun enabled; skipping live Moonraker HTTP requests to '{clean_host}'.")

    seeded_from_theme = False
    mock_db_path = os.environ.get("ROME_MOCK_MAINSAIL_JSON", "").strip()

    if mode == "full_restore":
        with open(ui_state_json_path, "r", encoding="utf-8") as f:
            loaded_state = json.load(f)
        if (
            isinstance(loaded_state, dict)
            and "result" in loaded_state
            and isinstance(loaded_state.get("result"), dict)
            and isinstance(loaded_state["result"].get("value"), dict)
        ):
            existing_root = loaded_state["result"]["value"]
        elif isinstance(loaded_state, dict):
            existing_root = loaded_state
        else:
            fail(f"Saved UI state at '{ui_state_json_path}' is not a JSON object.")
        dbg(is_debug, 6, f"Loaded full Mainsail UI snapshot ({len(existing_root)} top-level keys) from '{ui_state_json_path}'.")
    else:
        existing_root = {}
        if mock_db_path:
            with open(mock_db_path, "r", encoding="utf-8") as f:
                mock_data = json.load(f)
            if (
                isinstance(mock_data, dict)
                and "result" in mock_data
                and isinstance(mock_data.get("result"), dict)
                and isinstance(mock_data["result"].get("value"), dict)
            ):
                existing_root = mock_data["result"]["value"]
            elif isinstance(mock_data, dict):
                existing_root = mock_data
            dbg(is_debug, 6, f"Loaded mock Moonraker DB state from '{mock_db_path}'.")
        elif not is_dry_run:
            status, db_resp = http_get_json(f"{active_base}/server/database/item?namespace=mainsail", timeout_sec=10)
            if (
                status == 200
                and isinstance(db_resp, dict)
                and isinstance(db_resp.get("result"), dict)
                and isinstance(db_resp["result"].get("value"), dict)
            ):
                existing_root = db_resp["result"]["value"]
                dbg(is_debug, 6, f"Fetched live 'mainsail' DB namespace ({len(existing_root)} top-level keys).")
            elif status == 404:
                dbg(is_debug, 6, "'mainsail' namespace returned HTTP 404; seeding from RatOS .theme/default.json...")
                t_status, t_resp = http_get_json(
                    f"{active_base}/server/files/config/.theme/default.json", timeout_sec=10
                )
                if t_status == 200 and isinstance(t_resp, dict):
                    existing_root = t_resp
                    seeded_from_theme = True
                    dbg(is_debug, 6, f"Seeded initial settings from Pi '.theme/default.json' ({len(existing_root)} keys).")

    normalized_root, summaries = apply_groups_and_normalize(
        existing_root,
        desired_payload,
        preserve_existing_panel_positions=True,
    )

    if mode == "full_restore" or seeded_from_theme:
        keys_to_write = list(normalized_root.keys())
    else:
        keys_to_write = ["macros", "dashboard", "view"]

    verified_payloads = []
    for top_key in keys_to_write:
        raw_payload = build_and_verify_raw_payload(normalized_root, top_key)
        verified_payloads.append((top_key, raw_payload))

    dbg(
        is_debug,
        7,
        f"Pre-POST raw JSON verification passed for {len(verified_payloads)} key(s): {', '.join(keys_to_write)}.",
    )

    if os.environ.get("ROME_DUMP_VERIFIED_JSON") == "1":
        for top_key, raw_payload in verified_payloads:
            print(f"__PAYLOAD__{top_key}={raw_payload}")

    if not is_dry_run:
        post_url = f"{active_base}/server/database/item"
        for top_key, raw_payload in verified_payloads:
            http_post_raw_json(post_url, raw_payload, timeout_sec=10)
        dbg(is_debug, 8, f"Committed verified keys ({', '.join(keys_to_write)}) to '{post_url}'.")

    mode_banner = "Full UI State Restore" if mode == "full_restore" else "Groups & Extruder Flags Upsert (-GroupsOnly)"
    target_banner = "Preview (DryRun - Raw JSON Verified)" if is_dry_run else f"Pushed to {active_base}"
    print("")
    print(f"=== Mainsail UI [{mode_banner}] - {target_banner} ===")
    for item in summaries:
        print(f"  [{item['color']}] {item['name']:<28} ({item['count']:>2} buttons)")
    print("  [extruder] showPressureAdvance=false, showFirmwareRetraction=false")
    print(f"  [keys]     {', '.join(keys_to_write)}")
    print("")
    print(f"Macro groups JSON: {groups_json_path}")
    if mode == "full_restore":
        print(f"Full UI snapshot:  {ui_state_json_path}")
    if not is_dry_run:
        print("Reload your Mainsail browser tab (Ctrl+F5) to display the updated UI state.")


if __name__ == "__main__":
    main()
'@

$dryRunArg = if ($DryRun.IsPresent) { "1" } else { "0" }
$debugArg = if ($isDebug) { "1" } else { "0" }

$prevPyUtf8 = $env:PYTHONUTF8
$prevPyEnc = $env:PYTHONIOENCODING
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
try {
    $pyEngine | & $pythonCmd.Source -B - $cleanHost $effectiveMode $dryRunArg $debugArg $groupsJsonPath $uiStateJsonPath
    $pyExit = $LASTEXITCODE
} finally {
    $env:PYTHONUTF8 = $prevPyUtf8
    $env:PYTHONIOENCODING = $prevPyEnc
}

if ($pyExit -ne 0) {
    exit $pyExit
}
