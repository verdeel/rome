<#
.SYNOPSIS
    Restore, rearrange, or non-destructively upsert V-Core 3.1 + ROME Mainsail v2.20.0 UI & Moonraker webcam state.

.DESCRIPTION
    Uses Python 3 (`python` on Windows) for all JSON parsing, array normalization, canonical Dashboard layout
    rearrangement, pre-POST verification, and Moonraker Database / Webcam API updates so Windows PowerShell 5.1
    never converts empty or single-element JSON arrays (`[]`) into JSON objects (`{}`).

    Supports three operating modes:
      1. Full Restore mode (default when `rome/reference/mainsail_ui_state.json` exists and neither `-GroupsOnly`
         nor `-ApplyLayout` is passed): restores the complete saved Mainsail UI layout, panel positions, presets,
         chart colors, and macro groups onto a freshly flashed RatOS 2.1.3 SD card while ensuring the 4 tuning
         macro groups, hidden Extruder PA/Retraction flags, canonical Dashboard layout, and Moonraker webcam
         registration are applied.
      2. `-ApplyLayout` mode: fetches live Mainsail DB state from Moonraker (preserving live presets and chart
         colors) and applies the canonical V-Core 3.1 Dashboard layout (`webcam` top-right at index 0, `miniconsole`
         immediately below `temperature`, `toolhead-control` + `extruder-control` above the 4 custom calibration
         `macrogroup_*` panels, `miscellaneous` immediately above `toolhead-control` on 2-column mobile/tablet,
         `machine-settings` at the bottom of the `miniconsole` column on desktop & widescreen, expanded
         `nonExpandPanels`, zero duplicate panels per viewport) + macro groups + hidden PA/retraction flags +
         idempotent Moonraker webcam registration in one call.
      3. `-GroupsOnly` mode: non-destructively upserts the 4 tuning macro groups, hidden PA/Firmware Retraction
         flags, and idempotent Moonraker webcam registration without moving manually rearranged Dashboard panels.

    Every raw JSON payload string (Mainsail DB and Moonraker Webcam API) is re-parsed and verified in Python
    before any HTTP POST is sent.

.PARAMETER PiHost
    Printer IP or hostname (default "192.168.0.52"; also accepts "pi@192.168.0.52" or "http://192.168.0.52").

.PARAMETER ApplyLayout
    Rearrange Dashboard columns to the canonical V-Core 3.1 layout, upsert macro groups and hidden Extruder
    PA/Retraction flags, and ensure an enabled Moonraker webcam is registered in one call.

.PARAMETER GroupsOnly
    Non-destructively upsert only the 4 tuning macro groups, hidden PA/Firmware Retraction UI flags, and
    idempotent webcam registration without overwriting manual Dashboard panel rearrangements on the Pi.

.PARAMETER DryRun
    Build, normalize, rearrange, and verify all raw JSON payloads locally without HTTP POSTing to Moonraker.

.PARAMETER DebugPush
    Enable sequential [UI-DBG-xx] trace output (can also be toggled via $DEBUG_PUSH or $env:DEBUG_PUSH=1).
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [string]$PiHost = "192.168.0.52",

    [Parameter()]
    [switch]$ApplyLayout,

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
$webcamsJsonPath = Join-Path $referenceDir "moonraker_webcams.json"
$customCssPath = Join-Path $referenceDir "custom.css"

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

# Determine operating mode (-ApplyLayout takes precedence over -GroupsOnly)
$hasSavedUiState = Test-Path -LiteralPath $uiStateJsonPath
if ($ApplyLayout.IsPresent) {
    $effectiveMode = "apply_layout"
    Write-UiDebug -Step 2 -Message "Mode selected: -ApplyLayout (canonical Dashboard layout + macro groups + PA/retraction flags + webcam)."
} elseif ($GroupsOnly.IsPresent) {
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

# Toggleable in-helper Python debug flags (also enabled automatically when PowerShell passes is_debug="1")
DEBUG_mainsail_layout = False
DEBUG_mainsail_presets = False
DEBUG_mainsail_control = False
DEBUG_mainsail_theme = False

THEME_PALETTE_SPECS = (
    ("White", "f8fafc", (248, 250, 252), "dark", "#111827", ""),
    ("Natural", "e2e8f0", (226, 232, 240), "dark", "#111827", ""),
    ("Silver", "9ca3af", (156, 163, 175), "dark", "#111827", ""),
    ("Yellow", "facc15", (250, 204, 21), "dark", "#111827", ""),
    ("Amber", "f59e0b", (245, 158, 11), "dark", "#111827", ""),
    ("RatRig Lime", "84cc16", (132, 204, 22), "dark", "#111827", ""),
    ("Cyan", "06b6d4", (6, 182, 212), "dark", "#111827", ""),
    ("Black", "18181b", (24, 24, 27), "light", "#ffffff", "#52525b"),
    ("Charcoal", "4b5563", (75, 85, 99), "light", "#ffffff", "#52525b"),
    ("Red", "dc2626", (220, 38, 38), "light", "#ffffff", ""),
    ("Orange", "ea580c", (234, 88, 12), "light", "#ffffff", ""),
    ("Green", "16a34a", (22, 163, 74), "light", "#ffffff", ""),
    ("Blue", "2563eb", (37, 99, 235), "light", "#ffffff", ""),
    ("Navy", "1e3a8a", (30, 58, 138), "light", "#ffffff", "#52525b"),
    ("Purple", "9333ea", (147, 51, 234), "light", "#ffffff", ""),
    ("Magenta", "db2777", (219, 39, 119), "light", "#ffffff", ""),
    ("Brown", "92400e", (146, 64, 14), "light", "#ffffff", ""),
)

REQUIRED_VIEWPORTS = ("mobile", "tablet", "desktop", "widescreen")
VIEWPORT_LAYOUT_GROUPS = (
    ("widescreenLayout3", ("widescreenLayout1", "widescreenLayout2", "widescreenLayout3")),
    ("desktopLayout2", ("desktopLayout1", "desktopLayout2")),
    ("tabletLayout2", ("tabletLayout1", "tabletLayout2")),
    ("mobileLayout", ("mobileLayout",)),
)
CUSTOM_TUNING_GROUP_IDS = (
    "b2130001-5643-4f52-8213-000000000001",
    "b2130002-5643-4f52-8213-000000000002",
    "b2130003-5643-4f52-8213-000000000003",
    "b2130004-5643-4f52-8213-000000000004",
)
CUSTOM_TUNING_PANELS = tuple(f"macrogroup_{gid}" for gid in CUSTOM_TUNING_GROUP_IDS)
EXPAND_REQUIRED_PANELS = (
    "webcam",
    "miniconsole",
    "toolhead-control",
    "miscellaneous",
    "machine-settings",
    "macrogroup_b2130001-5643-4f52-8213-000000000001",
    "macrogroup_b2130003-5643-4f52-8213-000000000003",
)
OBSOLETE_LEGACY_PANELS = ("control", "tools")
STALE_MACRO_BUTTON_NAMES = {
    "CALIBRATE_COMP_55_30",
    "CALIBRATE_COMP_80_40",
    "CALIBRATE_COMP_110_55",
    "TUNE_EXTRUDER_100MM",
}
VOLATILE_TOP_KEYS = ("gcodehistory",)

CANONICAL_MAINSAIL_PRESETS = {
    "cooldownGcode": "UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=0\nSTOP_FILAMENT_DRYER\nTURN_OFF_HEATERS\nM107",
    "presets": {
        "b213a001-5643-4f52-8213-000000000001": {
            "name": "ASA / ABS",
            "gcode": "UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=0\nENSURE_DRYER_PREHEAT TEMP=40",
            "values": {
                "chamber_heater": {"bool": True, "type": "heater", "value": "55"},
                "extruder": {"bool": False, "type": "heater", "value": "0"},
                "heater_bed": {"bool": True, "type": "heater", "value": "110"},
            },
        },
        "b213a002-5643-4f52-8213-000000000002": {
            "name": "PETG",
            "gcode": "UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=0\nENSURE_DRYER_PREHEAT TEMP=40",
            "values": {
                "chamber_heater": {"bool": True, "type": "heater", "value": "40"},
                "extruder": {"bool": False, "type": "heater", "value": "0"},
                "heater_bed": {"bool": True, "type": "heater", "value": "85"},
            },
        },
        "b213a003-5643-4f52-8213-000000000003": {
            "name": "PLA",
            "gcode": "UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=0\nENSURE_DRYER_PREHEAT TEMP=40",
            "values": {
                "chamber_heater": {"bool": True, "type": "heater", "value": "30"},
                "extruder": {"bool": False, "type": "heater", "value": "0"},
                "heater_bed": {"bool": True, "type": "heater", "value": "50"},
            },
        },
    },
}

DEFAULT_WEBCAM_SPEC = {
    "name": "Webcam",
    "location": "printer",
    "service": "mjpegstreamer-adaptive",
    "enabled": True,
    "icon": "mdiWebcam",
    "target_fps": 15,
    "target_fps_idle": 5,
    "stream_url": "/webcam/?action=stream",
    "snapshot_url": "/webcam/?action=snapshot",
    "flip_horizontal": False,
    "flip_vertical": False,
    "rotation": 0,
    "aspect_ratio": "4:3",
}


def dbg(step, msg):
    if DEBUG_mainsail_layout:
        print(f"[UI-DBG-{step:02d}] {msg}")


def dbg_preset(step, msg):
    if DEBUG_mainsail_presets:
        print(f"[PRESET-DBG-{step:02d}] {msg}")


def dbg_ctrl(step, msg):
    if DEBUG_mainsail_control:
        print(f"[CTRL-DBG-{step:02d}] {msg}")


def dbg_theme(step, msg):
    if DEBUG_mainsail_theme:
        print(f"[THEME-DBG-{step:02d}] {msg}")


def dump_theme_palette_summary(css_text):
    """Return an inspectable multi-line summary of `.theme/custom.css` swatch coverage,
    contrast pairings, hollow-ring mask, and Vuetify `.v-application` disabled-while-printing overrides."""
    dark_text_swatches = [n for (n, h, _, c, _, _) in THEME_PALETTE_SPECS if c == "dark" and f"#{h}" in css_text]
    light_text_swatches = [n for (n, h, _, c, _, _) in THEME_PALETTE_SPECS if c == "light" and f"#{h}" in css_text]
    bordered_dark = [n for (n, h, _, _, _, b) in THEME_PALETTE_SPECS if b and f"#{h}" in css_text]
    has_ring_mask = "radial-gradient(" in css_text and 'style*="rgba("' in css_text
    has_vapp_scope = ".v-application ._btn-group" in css_text
    has_disabled_override = ".v-application ._btn-group .theme--dark.v-btn.v-btn--disabled.v-btn--has-bg" in css_text
    has_border_active = '._extruderColorState[style*="border-color"]' in css_text
    has_orange_fallback = "rgb(34, 197, 94)" in css_text and "#f97316" in css_text
    lines = [
        f"  total_swatches={len(dark_text_swatches) + len(light_text_swatches)}/{len(THEME_PALETTE_SPECS)} "
        f"| v_app_specificity={has_vapp_scope} | ring_mask={has_ring_mask} "
        f"| disabled_print_override={has_disabled_override} | border_active_fallback={has_border_active} "
        f"| untagged_orange_fallback={has_orange_fallback}",
        f"  dark_text (#111827) [{len(dark_text_swatches)}]: {', '.join(dark_text_swatches)}",
        f"  light_text (#ffffff) [{len(light_text_swatches)}]: {', '.join(light_text_swatches)}",
        f"  dark_card_border (#52525b) [{len(bordered_dark)}]: {', '.join(bordered_dark)}",
    ]
    return "\n".join(lines)


def dump_control_summary(control_obj):
    """Return a concise summary of Mainsail `control` settings (including combined XY homing,
    style, jog steps, and extruder feedrate/amount) for console verification."""
    if not isinstance(control_obj, dict):
        return "  (invalid control object)"
    parts = [f"enableXYHoming={control_obj.get('enableXYHoming')}"]
    for k in sorted(control_obj.keys()):
        if k == "enableXYHoming":
            continue
        parts.append(f"{k}={control_obj[k]!r}")
    return "  " + " | ".join(parts)


def dump_presets_summary(presets_obj):
    """Return a concise multi-line summary of Mainsail `presets` (cooldownGcode + each preset's
    enabled/disabled heater targets and custom G-code) for console inspection."""
    lines = []
    cd_gcode = str(presets_obj.get("cooldownGcode", "")).replace("\n", " ; ")
    lines.append(f"  cooldownGcode: {cd_gcode}")
    p_map = presets_obj.get("presets", {})
    if isinstance(p_map, dict):
        for pid in sorted(p_map.keys()):
            p = p_map[pid]
            if not isinstance(p, dict):
                continue
            vals = p.get("values", {})
            val_parts = []
            for h_key in sorted(vals.keys()):
                hv = vals[h_key]
                state = f"{hv.get('value')}C" if hv.get("bool") else "off"
                val_parts.append(f"{h_key}={state}")
            g_str = str(p.get("gcode", "")).replace("\n", " ; ")
            has_dryer_guard = "ENSURE_DRYER_PREHEAT TEMP=40" in str(p.get("gcode", ""))
            static_dryer = any("dryer_heater" in k.lower() and bool(vals[k].get("bool")) for k in vals)
            lines.append(
                f"  - {p.get('name', pid):<10} | {', '.join(val_parts)} | dryer_guard={has_dryer_guard} "
                f"| static_dryer_enabled={static_dryer} | gcode='{g_str}'"
            )
    return "\n".join(lines)


def dump_layout_columns(dashboard_sec):
    """Return a concise multi-line dump of ordered panel names per column and viewport."""
    ordered_viewports = (
        ("desktop", ("desktopLayout1", "desktopLayout2")),
        ("widescreen", ("widescreenLayout1", "widescreenLayout2", "widescreenLayout3")),
        ("tablet", ("tabletLayout1", "tabletLayout2")),
        ("mobile", ("mobileLayout",)),
    )
    lines = []
    for vp_name, cols in ordered_viewports:
        col_parts = []
        for col in cols:
            entries = dashboard_sec.get(col) if isinstance(dashboard_sec, dict) else []
            names = [
                f"{e.get('name')}{'' if e.get('visible', True) else '(hidden)'}"
                for e in (entries if isinstance(entries, list) else [])
                if isinstance(e, dict)
            ]
            col_parts.append(f"{col}={names}")
        lines.append(f"  {vp_name:<10}: " + " | ".join(col_parts))
    return "\n".join(lines)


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
        raw_resp = resp.read().decode("utf-8", errors="replace")
        if resp.status not in (200, 201):
            raise RuntimeError(f"Unexpected HTTP status {resp.status} on POST {url}: {raw_resp}")
        return raw_resp


def http_upload_config_file(active_base, rel_dir, filename, content_bytes, content_type="text/css", timeout_sec=10):
    """Upload a file into Moonraker `root=config` (e.g. `path=.theme`, `custom.css`) via RFC 7578 multipart POST."""
    boundary = "----VCoreRomeThemeBoundary7MA4YWxkTrZu0gW"
    crlf = b"\r\n"
    parts = [
        b"--" + boundary.encode("ascii"),
        b'Content-Disposition: form-data; name="root"',
        b"",
        b"config",
        b"--" + boundary.encode("ascii"),
        b'Content-Disposition: form-data; name="path"',
        b"",
        rel_dir.encode("utf-8"),
        b"--" + boundary.encode("ascii"),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"'.encode("utf-8"),
        f"Content-Type: {content_type}".encode("utf-8"),
        b"",
        content_bytes,
        b"--" + boundary.encode("ascii") + b"--",
        b"",
    ]
    body = crlf.join(parts)
    req = urllib.request.Request(
        f"{active_base}/server/files/upload",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
        raw_resp = resp.read().decode("utf-8", errors="replace")
        if resp.status not in (200, 201):
            raise RuntimeError(f"Unexpected HTTP status {resp.status} uploading {rel_dir}/{filename}: {raw_resp}")
        return raw_resp


def verify_and_upload_custom_css(active_base, custom_css_path, is_dry_run):
    """Verify `reference/custom.css` pure-LF line endings, scoping, hollow-ring mask, Vuetify disabled override,
    and full palette coverage before uploading to Moonraker `config/.theme/custom.css`."""
    if not custom_css_path or not os.path.isfile(custom_css_path):
        fail(f"Mainsail theme stylesheet not found at '{custom_css_path}'.")

    raw_bytes = open(custom_css_path, "rb").read()
    if b"\r\n" in raw_bytes:
        fail(f"CRLF bytes detected in '{custom_css_path}' (must remain pure Unix LF).")
    css_text = raw_bytes.decode("utf-8")
    dbg_theme(1, f"Loaded '{custom_css_path}' ({len(raw_bytes)} bytes, pure LF).")

    if ".consoleScrollContainer" not in css_text:
        fail("custom.css is missing preserved '.consoleScrollContainer' console font rule.")
    if "._btn-group" not in css_text or "._extruderColorState" not in css_text:
        fail("custom.css must be scoped to '._btn-group' and '._extruderColorState'.")
    if ".v-application ._btn-group" not in css_text:
        fail("custom.css must use '.v-application ._btn-group' specificity to override Vuetify disabled rules.")
    if 'style*="rgba("' not in css_text or "radial-gradient(" not in css_text:
        fail("custom.css is missing hollow-ring rgba(...) radial-gradient mask rule.")
    if ".v-application ._btn-group .theme--dark.v-btn.v-btn--disabled.v-btn--has-bg" not in css_text:
        fail("custom.css is missing Vuetify '.v-application ._btn-group .theme--dark.v-btn.v-btn--disabled.v-btn--has-bg' printing override.")
    if ".v-btn__content" not in css_text or '._extruderColorState[style*="border-color"]' not in css_text:
        fail("custom.css is missing '.v-btn__content' contrast inheritance or dot border-color active selector.")
    if "rgb(34, 197, 94)" not in css_text or "#f97316" not in css_text:
        fail("custom.css is missing default orange active-button fallback for untagged #22c55e.")

    for sw_name, hex6, (r, g, b), _, text_hex, border_hex in THEME_PALETTE_SPECS:
        rgb_tok = f"rgb({r}, {g}, {b})"
        rgba_tok = f"rgba({r}, {g}, {b},"
        if f"#{hex6}" not in css_text or rgb_tok not in css_text or rgba_tok not in css_text:
            fail(f"custom.css is missing active/dot/ring rules for palette swatch '{sw_name}' (#{hex6}).")
        if text_hex not in css_text:
            fail(f"custom.css is missing contrast text color '{text_hex}' for '{sw_name}'.")
        if border_hex and border_hex not in css_text:
            fail(f"custom.css is missing dark-card border '{border_hex}' for '{sw_name}'.")

    if DEBUG_mainsail_theme:
        dbg_theme(2, "Verified custom.css palette & scoping:\n" + dump_theme_palette_summary(css_text))

    if not is_dry_run and active_base:
        dbg_theme(3, f"Uploading '{custom_css_path}' -> POST {active_base}/server/files/upload (root=config, path=.theme)...")
        try:
            http_upload_config_file(active_base, ".theme", "custom.css", raw_bytes, content_type="text/css", timeout_sec=10)
            dbg_theme(4, f"Uploaded .theme/custom.css ({len(raw_bytes)} bytes) to '{active_base}'.")
            return f"uploaded .theme/custom.css ({len(raw_bytes)} bytes, {len(THEME_PALETTE_SPECS)} swatches)"
        except urllib.error.HTTPError as e:
            if e.code != 403:
                raise
            # RatOS 2.1.3 registers ~/printer_data/config/.theme under [update_manager RatOSTheme] (permissions="r" over HTTP);
            # check live GET /server/files/config/.theme/custom.css (auto-synced on Pi by ROME klipper_extra/rome.py & install.sh).
            live_match = False
            try:
                req_get = urllib.request.Request(f"{active_base}/server/files/config/.theme/custom.css", method="GET")
                with urllib.request.urlopen(req_get, timeout=10) as g_resp:
                    live_bytes = g_resp.read().replace(b"\r\n", b"\n")
                    live_match = (live_bytes == raw_bytes)
            except Exception:
                live_match = False
            if live_match:
                dbg_theme(4, f"HTTP 403 (RatOSTheme read-only over HTTP), verified live .theme/custom.css already matches ({len(raw_bytes)} bytes).")
                return f"already synced on Pi ({len(raw_bytes)} bytes, {len(THEME_PALETTE_SPECS)} swatches; RatOSTheme HTTP-protected)"
            dbg_theme(4, "HTTP 403 (RatOSTheme git_repo read-only over HTTP); .theme/custom.css will sync on ROME update / Klipper startup.")
            return f"verified ({len(raw_bytes)} bytes, {len(THEME_PALETTE_SPECS)} swatches; RatOSTheme HTTP 403 -> syncs via ROME update)"

    dbg_theme(3, f"DryRun verified .theme/custom.css ({len(raw_bytes)} bytes, {len(THEME_PALETTE_SPECS)} swatches).")
    return f"verified dry-run .theme/custom.css ({len(raw_bytes)} bytes, {len(THEME_PALETTE_SPECS)} swatches)"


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
        return [val]
    return []


def strip_volatile_noise(root):
    for k in VOLATILE_TOP_KEYS:
        root.pop(k, None)
    console_sec = root.get("console")
    if isinstance(console_sec, dict):
        console_sec.pop("commandHistory", None)


def resolve_macrogroup_panel_by_name(macrogroups, target_display_name):
    """Resolve a Mainsail `macrogroup_<uuid>` panel ID by case-insensitive display name."""
    needle = target_display_name.strip().lower()
    if not isinstance(macrogroups, dict):
        return None
    for gid in sorted(macrogroups.keys()):
        grp = macrogroups[gid]
        if isinstance(grp, dict) and str(grp.get("name", "")).strip().lower() == needle:
            return f"macrogroup_{gid}"
    return None


def apply_canonical_dashboard_layout(dashboard_sec, macrogroups):
    """Rearrange Mainsail v2.20.0 Dashboard columns deterministically across all 4 viewports:
      - `webcam` (`visible: true`) at index 0 (top) of rightmost column (`desktopLayout2`,
        `widescreenLayout3`, `tabletLayout2`) and top of `mobileLayout`.
      - `miniconsole` (`visible: true`) immediately below `temperature` (`visible: true`) in the same column.
      - PC Browser Column 2 (`widescreenLayout2`, `desktopLayout2`): `Beacon & Heat Soak` (`visible: true`)
        placed directly between `miniconsole` and `machine-settings` (index -1).
      - PC Browser Column 1 (`widescreenLayout1`, `desktopLayout1`): `Input Shaper & Tuning` (if present) and
        `Input Shaper & Belts` (`visible: true`) placed directly between `Calibration` and `Debug` in that order.
      - PC Browser `toolhead-control` + `extruder-control`: above remaining tuning groups (`Thermal & Extruder Tuning`,
        `Skew Calibration`).
      - Mobile / Tablet (`tabletLayout1..2`, `mobileLayout`): preserved unchanged (`miscellaneous` immediately above
        `toolhead-control`, all 4 tuning groups below `extruder-control`).
      - Un-collapse required panels in `dashboard.nonExpandPanels` and guarantee zero duplicate panels per viewport."""
    valid_macrogroup_ids = set(macrogroups.keys()) if isinstance(macrogroups, dict) else set()
    if DEBUG_mainsail_layout and isinstance(macrogroups, dict):
        mg_lines = [
            f"  macrogroup_{gid} -> '{macrogroups[gid].get('name', '')}'"
            for gid in sorted(macrogroups.keys())
            if isinstance(macrogroups[gid], dict)
        ]
        dbg(7, f"Resolved {len(mg_lines)} macrogroup(s):\n" + "\n".join(mg_lines))

    beacon_panel = resolve_macrogroup_panel_by_name(macrogroups, "Beacon & Heat Soak") or CUSTOM_TUNING_PANELS[0]
    thermal_panel = resolve_macrogroup_panel_by_name(macrogroups, "Thermal & Extruder Tuning") or CUSTOM_TUNING_PANELS[1]
    shaper_tuning_panel = resolve_macrogroup_panel_by_name(macrogroups, "Input Shaper & Tuning")
    shaper_belts_panel = resolve_macrogroup_panel_by_name(macrogroups, "Input Shaper & Belts") or CUSTOM_TUNING_PANELS[2]
    skew_panel = resolve_macrogroup_panel_by_name(macrogroups, "Skew Calibration") or CUSTOM_TUNING_PANELS[3]
    cal_panel = resolve_macrogroup_panel_by_name(macrogroups, "Calibration")
    debug_panel = resolve_macrogroup_panel_by_name(macrogroups, "Debug")

    if DEBUG_mainsail_layout and shaper_tuning_panel is None:
        dbg(
            8,
            "Note: 'Input Shaper & Tuning' macrogroup does not exist (only 'Thermal & Extruder Tuning' "
            f"[{thermal_panel}] and 'Input Shaper & Belts' [{shaper_belts_panel}] exist); placing 'Input Shaper & Belts' "
            f"between 'Calibration' [{cal_panel}] and 'Debug' [{debug_panel}] in PC Column 1.",
        )

    # Collect existing visibility preferences for non-mandatory secondary panels (e.g. Chamber visible=false)
    vis_map = {}
    extra_panels = []
    seen_extra = set()
    valid_mg_panels = {f"macrogroup_{gid}" for gid in valid_macrogroup_ids}

    all_layout_keys = (
        "desktopLayout1",
        "desktopLayout2",
        "widescreenLayout1",
        "widescreenLayout2",
        "widescreenLayout3",
        "tabletLayout1",
        "tabletLayout2",
        "mobileLayout",
    )
    pc_col1_between_panels = [p for p in (shaper_tuning_panel, shaper_belts_panel) if p]
    core_placed = {
        "webcam",
        "temperature",
        "miniconsole",
        "zoffset",
        "toolhead-control",
        "extruder-control",
        "printsettings",
        "machine-settings",
        "miscellaneous",
        *CUSTOM_TUNING_PANELS,
        *pc_col1_between_panels,
        *OBSOLETE_LEGACY_PANELS,
    }

    for l_key in all_layout_keys:
        for entry in normalize_object_list(dashboard_sec.get(l_key), "name"):
            p_name = str(entry.get("name", "")).strip()
            if not p_name or p_name in OBSOLETE_LEGACY_PANELS:
                continue
            if p_name.startswith("macrogroup_") and valid_mg_panels and p_name not in valid_mg_panels:
                continue
            if p_name not in vis_map and isinstance(entry.get("visible"), bool):
                vis_map[p_name] = entry["visible"]
            if p_name not in core_placed and p_name not in seen_extra:
                seen_extra.add(p_name)
                extra_panels.append(p_name)

    # Also ensure any remaining valid macrogroup_* from macros.macrogroups is preserved once
    for mg_panel in sorted(valid_mg_panels):
        if mg_panel not in core_placed and mg_panel not in seen_extra:
            seen_extra.add(mg_panel)
            extra_panels.append(mg_panel)

    def p_item(name, force_visible=None):
        if force_visible is not None:
            vis = bool(force_visible)
        else:
            vis = bool(vis_map.get(name, True))
        return {"name": name, "visible": vis}

    tuning_entries_all = [p_item(tp, True) for tp in CUSTOM_TUNING_PANELS]
    pc_remaining_tuning = [
        p_item(tp, True)
        for tp in (thermal_panel, skew_panel)
        if tp and tp != beacon_panel and tp not in pc_col1_between_panels
    ]
    extra_entries = [p_item(ep) for ep in extra_panels]

    # Build PC Column 1 secondary list with [Input Shaper & Tuning (if present), Input Shaper & Belts]
    # placed directly between Calibration and Debug in that exact order.
    pc_col1_extras = []
    between_entries = [p_item(bp, True) for bp in pc_col1_between_panels]
    if cal_panel and debug_panel and cal_panel in extra_panels and debug_panel in extra_panels:
        for ep in extra_panels:
            if ep == debug_panel:
                continue
            pc_col1_extras.append(p_item(ep))
            if ep == cal_panel:
                pc_col1_extras.extend(dict(x) for x in between_entries)
                pc_col1_extras.append(p_item(debug_panel))
    elif cal_panel and cal_panel in extra_panels:
        for ep in extra_panels:
            pc_col1_extras.append(p_item(ep))
            if ep == cal_panel:
                pc_col1_extras.extend(dict(x) for x in between_entries)
    elif debug_panel and debug_panel in extra_panels:
        for ep in extra_panels:
            if ep == debug_panel:
                pc_col1_extras.extend(dict(x) for x in between_entries)
            pc_col1_extras.append(p_item(ep))
    else:
        pc_col1_extras = [dict(x) for x in extra_entries] + [dict(x) for x in between_entries]

    # 1. Desktop (2 columns: desktopLayout1 [Col 1], desktopLayout2 [Col 2])
    #    - Col 2: miniconsole -> Beacon & Heat Soak -> machine-settings (bottom)
    #    - Col 1: Calibration -> [Input Shaper & Tuning,] Input Shaper & Belts -> Debug
    dashboard_sec["desktopLayout1"] = [
        p_item("zoffset", True),
        p_item("toolhead-control", True),
        p_item("extruder-control", True),
        *[dict(x) for x in pc_remaining_tuning],
        p_item("printsettings"),
        p_item("miscellaneous"),
        *[dict(x) for x in pc_col1_extras],
    ]
    dashboard_sec["desktopLayout2"] = [
        p_item("webcam", True),
        p_item("temperature", True),
        p_item("miniconsole", True),
        p_item(beacon_panel, True),
        p_item("machine-settings", True),
    ]

    # 2. Widescreen (3 columns: widescreenLayout1 [Col 1], widescreenLayout2 [Col 2], widescreenLayout3 [Col 3])
    #    - Col 1: Calibration -> [Input Shaper & Tuning,] Input Shaper & Belts -> Debug
    #    - Col 2: temperature -> miniconsole -> Beacon & Heat Soak -> machine-settings (bottom)
    #    - Col 3: webcam -> toolhead-control -> extruder-control -> remaining tuning groups
    dashboard_sec["widescreenLayout1"] = [
        p_item("zoffset", True),
        p_item("printsettings"),
        p_item("miscellaneous"),
        *[dict(x) for x in pc_col1_extras],
    ]
    dashboard_sec["widescreenLayout2"] = [
        p_item("temperature", True),
        p_item("miniconsole", True),
        p_item(beacon_panel, True),
        p_item("machine-settings", True),
    ]
    dashboard_sec["widescreenLayout3"] = [
        p_item("webcam", True),
        p_item("toolhead-control", True),
        p_item("extruder-control", True),
        *[dict(x) for x in pc_remaining_tuning],
    ]

    # 3. Tablet / Mobile 2-Column (preserved unchanged)
    dashboard_sec["tabletLayout1"] = [
        p_item("zoffset", True),
        p_item("miscellaneous", True),
        p_item("toolhead-control", True),
        p_item("extruder-control", True),
        *[dict(x) for x in tuning_entries_all],
        p_item("printsettings"),
        p_item("machine-settings"),
    ]
    dashboard_sec["tabletLayout2"] = [
        p_item("webcam", True),
        p_item("temperature", True),
        p_item("miniconsole", True),
        *[dict(x) for x in extra_entries],
    ]

    # 4. Mobile 1-Column (preserved unchanged)
    dashboard_sec["mobileLayout"] = [
        p_item("webcam", True),
        p_item("temperature", True),
        p_item("miniconsole", True),
        p_item("zoffset", True),
        p_item("miscellaneous", True),
        p_item("toolhead-control", True),
        p_item("extruder-control", True),
        *[dict(x) for x in tuning_entries_all],
        p_item("printsettings"),
        p_item("machine-settings"),
        *[dict(x) for x in extra_entries],
    ]

    # Un-collapse required panels in dashboard.nonExpandPanels
    expand_set = set(EXPAND_REQUIRED_PANELS) | {beacon_panel} | set(pc_col1_between_panels)
    nep = dashboard_sec.get("nonExpandPanels")
    if isinstance(nep, dict):
        for vp in list(nep.keys()):
            nep[vp] = [x for x in normalize_string_list(nep.get(vp)) if x not in expand_set]

    if DEBUG_mainsail_layout:
        dbg(9, "Final ordered Dashboard columns:\n" + dump_layout_columns(dashboard_sec))


def apply_groups_and_normalize(root, desired_payload, apply_layout=False):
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
    # Keep LOAD_FILAMENT / UNLOAD_FILAMENT out of hiddenMacros so ExtruderControlPanel renders them cold-clickable
    existing_hidden = [h for h in existing_hidden if h not in ("LOAD_FILAMENT", "UNLOAD_FILAMENT")]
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

    for gid, grp in list(macrogroups.items()):
        if not isinstance(grp, dict):
            macrogroups.pop(gid, None)
            continue
        cleaned_macros = [
            m for m in normalize_object_list(grp.get("macros"), "name")
            if str(m.get("name", "")).strip() not in STALE_MACRO_BUTTON_NAMES
        ]
        grp["macros"] = cleaned_macros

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
        for vp in REQUIRED_VIEWPORTS:
            norm_non_expand[vp] = []
    dashboard_sec["nonExpandPanels"] = norm_non_expand

    for d_key in list(dashboard_sec.keys()):
        if "layout" in d_key.lower():
            dashboard_sec[d_key] = normalize_object_list(dashboard_sec.get(d_key), "name")

    if apply_layout:
        apply_canonical_dashboard_layout(dashboard_sec, macrogroups)
    else:
        # -GroupsOnly mode: preserve manual Dashboard panel positions; append only if absent across viewport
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
                                break
                    if present_in_viewport:
                        break

                if not present_in_viewport:
                    dashboard_sec[default_col].append({"name": panel_name, "visible": True})

    # 3. Hide Pressure Advance and Firmware Retraction widgets on Mainsail's Extruder panel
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

    # 4. Upsert canonical Bed + Chamber Preheat Presets and cooldownGcode (replacing stock PLA/PETG/ABS)
    prev_presets = root.get("presets", {})
    prev_count = len(prev_presets.get("presets", {})) if isinstance(prev_presets, dict) and isinstance(prev_presets.get("presets"), dict) else 0
    root["presets"] = json.loads(json.dumps(CANONICAL_MAINSAIL_PRESETS))
    if DEBUG_mainsail_presets:
        dbg_preset(1, f"Replaced {prev_count} existing preset(s) with {len(CANONICAL_MAINSAIL_PRESETS['presets'])} canonical bed+chamber preset(s).")
        dbg_preset(2, "Canonical Mainsail presets summary:\n" + dump_presets_summary(root["presets"]))

    # 5. Upsert Mainsail combined XY homing (`control.enableXYHoming = True`) while preserving jog/feedrate prefs
    control_sec = root.get("control")
    if not isinstance(control_sec, dict):
        control_sec = {}
        root["control"] = control_sec
    prev_xy = control_sec.get("enableXYHoming")
    control_sec["enableXYHoming"] = True
    if DEBUG_mainsail_control:
        dbg_ctrl(1, f"Set control.enableXYHoming=True (was {prev_xy!r}), preserving {len(control_sec) - 1} existing control key(s).")
        dbg_ctrl(2, "Mainsail control summary:\n" + dump_control_summary(control_sec))

    return root, summaries


def verify_canonical_dashboard_layout(val, macrogroups=None):
    """Strictly verify all viewport uniqueness and relative panel ordering invariants."""
    beacon_panel = resolve_macrogroup_panel_by_name(macrogroups, "Beacon & Heat Soak") or CUSTOM_TUNING_PANELS[0]
    thermal_panel = resolve_macrogroup_panel_by_name(macrogroups, "Thermal & Extruder Tuning") or CUSTOM_TUNING_PANELS[1]
    shaper_tuning_panel = resolve_macrogroup_panel_by_name(macrogroups, "Input Shaper & Tuning")
    shaper_belts_panel = resolve_macrogroup_panel_by_name(macrogroups, "Input Shaper & Belts") or CUSTOM_TUNING_PANELS[2]
    skew_panel = resolve_macrogroup_panel_by_name(macrogroups, "Skew Calibration") or CUSTOM_TUNING_PANELS[3]
    cal_panel = resolve_macrogroup_panel_by_name(macrogroups, "Calibration")
    debug_panel = resolve_macrogroup_panel_by_name(macrogroups, "Debug")

    pc_col1_between = [p for p in (shaper_tuning_panel, shaper_belts_panel) if p]
    req_expanded = set(EXPAND_REQUIRED_PANELS) | {beacon_panel} | set(pc_col1_between)

    nep = val.get("nonExpandPanels", {})
    for vp, items in nep.items():
        for panel in req_expanded:
            if panel in items:
                fail(f"Panel '{panel}' must not be collapsed in dashboard.nonExpandPanels.{vp}.")

    viewport_columns = {
        "desktop": ("desktopLayout1", "desktopLayout2"),
        "widescreen": ("widescreenLayout1", "widescreenLayout2", "widescreenLayout3"),
        "tablet": ("tabletLayout1", "tabletLayout2"),
        "mobile": ("mobileLayout",),
    }

    for vp_name, cols in viewport_columns.items():
        seen_in_vp = set()
        for col in cols:
            entries = val.get(col)
            if not isinstance(entries, list):
                fail(f"Missing layout array dashboard.{col} for viewport '{vp_name}'.")
            for entry in entries:
                p_name = entry.get("name")
                if p_name in OBSOLETE_LEGACY_PANELS:
                    fail(f"Obsolete Mainsail panel '{p_name}' still present in dashboard.{col}.")
                if p_name in seen_in_vp:
                    fail(f"Duplicate panel '{p_name}' across columns in viewport '{vp_name}'.")
                seen_in_vp.add(p_name)

        # 1. Top-right webcam at index 0 of rightmost column (and index 0 of mobileLayout)
        right_col = cols[-1]
        right_entries = val[right_col]
        if not right_entries or right_entries[0].get("name") != "webcam" or right_entries[0].get("visible") is not True:
            fail(f"dashboard.{right_col}[0] must be visible 'webcam' (found {right_entries[:1]}).")

        # 2. miniconsole immediately below temperature in the same column
        temp_loc = None
        for col in cols:
            names = [e.get("name") for e in val[col]]
            if "temperature" in names:
                t_idx = names.index("temperature")
                if val[col][t_idx].get("visible") is not True:
                    fail(f"'temperature' must be visible in dashboard.{col}.")
                if t_idx + 1 >= len(names) or names[t_idx + 1] != "miniconsole":
                    fail(f"'miniconsole' must be immediately below 'temperature' in dashboard.{col} (found {names}).")
                if val[col][t_idx + 1].get("visible") is not True:
                    fail(f"'miniconsole' must be visible in dashboard.{col}.")
                temp_loc = (col, t_idx)
                break
        if temp_loc is None:
            fail(f"'temperature' panel missing in viewport '{vp_name}'.")

        # 3. toolhead-control (+ extruder-control alongside) above tuning panels in its column
        th_loc = None
        expected_th_tuning = CUSTOM_TUNING_PANELS if vp_name in ("tablet", "mobile") else (thermal_panel, skew_panel)
        for col in cols:
            names = [e.get("name") for e in val[col]]
            if "toolhead-control" in names:
                th_idx = names.index("toolhead-control")
                if val[col][th_idx].get("visible") is not True:
                    fail(f"'toolhead-control' must be visible in dashboard.{col}.")
                if th_idx + 1 >= len(names) or names[th_idx + 1] != "extruder-control":
                    fail(f"'extruder-control' must sit right alongside 'toolhead-control' in dashboard.{col}.")
                if val[col][th_idx + 1].get("visible") is not True:
                    fail(f"'extruder-control' must be visible in dashboard.{col}.")
                for tp in expected_th_tuning:
                    if tp not in names:
                        fail(f"Custom calibration panel '{tp}' must share column dashboard.{col} with 'toolhead-control'.")
                    tp_idx = names.index(tp)
                    if tp_idx <= th_idx + 1:
                        fail(f"'{tp}' (idx {tp_idx}) must appear below 'toolhead-control'/'extruder-control' (idx {th_idx}) in {col}.")
                th_loc = (col, th_idx)
                break
        if th_loc is None:
            fail(f"'toolhead-control' panel missing in viewport '{vp_name}'.")

        # 4. Mobile 2-column (tabletLayout): miscellaneous immediately above toolhead-control in same column
        if vp_name == "tablet":
            th_col, th_idx = th_loc
            th_names = [e.get("name") for e in val[th_col]]
            if "miscellaneous" not in th_names:
                fail(f"'miscellaneous' must share column dashboard.{th_col} with 'toolhead-control'.")
            misc_idx = th_names.index("miscellaneous")
            if misc_idx != th_idx - 1:
                fail(
                    f"tabletLayout: 'miscellaneous' (idx {misc_idx}) must be immediately above "
                    f"'toolhead-control' (idx {th_idx}) in dashboard.{th_col}."
                )
            if val[th_col][misc_idx].get("visible") is not True:
                fail(f"tabletLayout: 'miscellaneous' must be visible in dashboard.{th_col}.")

        # 5. Desktop & Widescreen:
        #    - Col 2 (miniconsole col): miniconsole -> Beacon & Heat Soak -> machine-settings (index -1)
        #    - Col 1: Calibration -> [Input Shaper & Tuning,] Input Shaper & Belts -> Debug
        if vp_name in ("desktop", "widescreen"):
            mc_col = temp_loc[0]
            mc_entries = val[mc_col]
            mc_names = [e.get("name") for e in mc_entries]
            mc_idx = mc_names.index("miniconsole")
            if mc_idx + 2 >= len(mc_entries) or mc_names[mc_idx + 1] != beacon_panel or mc_names[mc_idx + 2] != "machine-settings":
                fail(
                    f"{vp_name}: '{beacon_panel}' must sit directly between 'miniconsole' and 'machine-settings' "
                    f"in dashboard.{mc_col} (found {mc_names})."
                )
            if mc_entries[mc_idx + 1].get("visible") is not True:
                fail(f"{vp_name}: '{beacon_panel}' must be visible in dashboard.{mc_col}.")
            if mc_entries[-1].get("name") != "machine-settings" or mc_entries[-1].get("visible") is not True:
                fail(f"{vp_name}: 'machine-settings' must be visible at index -1 of dashboard.{mc_col}.")

            col1 = cols[0]
            col1_entries = val[col1]
            col1_names = [e.get("name") for e in col1_entries]
            if cal_panel and debug_panel and cal_panel in col1_names and debug_panel in col1_names:
                c_idx = col1_names.index(cal_panel)
                d_idx = col1_names.index(debug_panel)
                actual_between = col1_names[c_idx + 1 : d_idx]
                if actual_between != pc_col1_between:
                    fail(
                        f"{vp_name}: expected {pc_col1_between} directly between Calibration and Debug "
                        f"in dashboard.{col1} (found {actual_between}; full col={col1_names})."
                    )
                for bp in pc_col1_between:
                    bp_idx = col1_names.index(bp)
                    if col1_entries[bp_idx].get("visible") is not True:
                        fail(f"{vp_name}: '{bp}' must be visible in dashboard.{col1}.")


def build_and_verify_raw_payload(root, top_key, verify_canonical_layout=False):
    if top_key not in root:
        fail(f"Top-level key '{top_key}' missing from normalized Mainsail root.")

    envelope = {
        "namespace": "mainsail",
        "key": top_key,
        "value": root[top_key],
    }
    raw_json = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
    macrogroups = root.get("macros", {}).get("macrogroups") if isinstance(root.get("macros"), dict) else None
    verify_raw_post_payload(raw_json, top_key, verify_canonical_layout=verify_canonical_layout, macrogroups=macrogroups)
    return raw_json


def verify_raw_post_payload(raw_json, expected_key, verify_canonical_layout=False, macrogroups=None):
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
        if verify_canonical_layout:
            verify_canonical_dashboard_layout(val, macrogroups=macrogroups)

    elif expected_key == "macros":
        if not isinstance(val, dict):
            fail("macros value must be a JSON object.")
        if not isinstance(val.get("hiddenMacros"), list):
            fail("macros.hiddenMacros is not a JSON array [].")
        if '"hiddenMacros":[' not in raw_json or '"hiddenMacros":{}' in raw_json:
            fail("Raw JSON verification failed for macros.hiddenMacros.")
        hidden_set = set(val.get("hiddenMacros", []))
        if "COLD_PULL" not in hidden_set:
            fail("Missing COLD_PULL in macros.hiddenMacros.")
        if "LOAD_FILAMENT" in hidden_set or "UNLOAD_FILAMENT" in hidden_set:
            fail("LOAD_FILAMENT / UNLOAD_FILAMENT must not be in macros.hiddenMacros (needed by ExtruderControlPanel).")
        mgs = val.get("macrogroups")
        if not isinstance(mgs, dict):
            fail("macros.macrogroups is not a JSON object.")
        if '"macros":{}' in raw_json:
            fail("Raw JSON contains '\"macros\":{}' instead of JSON array [].")
        for gid, grp in mgs.items():
            if not isinstance(grp, dict) or not isinstance(grp.get("macros"), list):
                fail(f"macros.macrogroups.{gid}.macros is not a JSON array [].")
            for m in grp["macros"]:
                if isinstance(m, dict) and str(m.get("name", "")).strip() in STALE_MACRO_BUTTON_NAMES:
                    fail(f"Stale macro button '{m.get('name')}' still present in macrogroup '{gid}'.")
        beacon_grp = mgs.get("b2130001-5643-4f52-8213-000000000001")
        if isinstance(beacon_grp, dict):
            b_names = {m.get("name") for m in beacon_grp.get("macros", []) if isinstance(m, dict)}
            req_beacon = {
                "SYSTEM_STATUS",
                "CALIBRATE_COMP_PLA",
                "CALIBRATE_COMP_PETG",
                "CALIBRATE_COMP_ASA",
                "AUTO_SAVE_AFTER_PRINT",
            }
            missing_b = sorted(req_beacon - b_names)
            if missing_b:
                fail(f"Missing required button(s) in Beacon & Heat Soak: {', '.join(missing_b)}")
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
                "TUNE_EXTRUDER_100",
                "DRY_FILAMENT",
                "ROME_SPOOL_MANAGER",
            }
            missing_btns = sorted(required_thermal_btns - names)
            if missing_btns:
                fail(f"Missing required button(s) in Thermal & Extruder Tuning: {', '.join(missing_btns)}")

    elif expected_key == "presets":
        if not isinstance(val, dict):
            fail("presets value must be a JSON object.")
        expected_cd = "UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=0\nSTOP_FILAMENT_DRYER\nTURN_OFF_HEATERS\nM107"
        if val.get("cooldownGcode") != expected_cd:
            fail(f"presets.cooldownGcode mismatch: {val.get('cooldownGcode')!r}")
        p_map = val.get("presets")
        if not isinstance(p_map, dict) or len(p_map) != 3:
            fail(f"presets.presets must contain exactly 3 presets (found {len(p_map) if isinstance(p_map, dict) else type(p_map)}).")
        expected_specs = {
            "ASA / ABS": ("110", "55"),
            "PETG": ("85", "40"),
            "PLA": ("50", "30"),
        }
        expected_preset_gcode = "UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=0\nENSURE_DRYER_PREHEAT TEMP=40"
        seen_names = []
        for pid in sorted(p_map.keys()):
            p = p_map[pid]
            if not isinstance(p, dict):
                fail(f"Preset '{pid}' is not a JSON object.")
            p_name = p.get("name")
            seen_names.append(p_name)
            if p_name not in expected_specs:
                fail(f"Unexpected preset name '{p_name}'.")
            if p.get("gcode") != expected_preset_gcode:
                fail(f"Preset '{p_name}' gcode must cancel gradual_cooldown and call ENSURE_DRYER_PREHEAT TEMP=40 (got {p.get('gcode')!r}).")
            vals = p.get("values")
            if not isinstance(vals, dict):
                fail(f"Preset '{p_name}' values must be a JSON object.")
            for h_key, h_obj in vals.items():
                if " " in h_key or h_key.startswith("heater_generic"):
                    fail(f"Preset '{p_name}' contains invalid prefixed heater key '{h_key}' (must be short name 'chamber_heater').")
                if "dryer_heater" in h_key.lower() and isinstance(h_obj, dict) and h_obj.get("bool") is True:
                    fail(f"Preset '{p_name}' must NOT enable static '{h_key}' in values (would clobber active drying runs).")
            exp_bed, exp_chm = expected_specs[p_name]
            if vals.get("heater_bed") != {"bool": True, "type": "heater", "value": exp_bed}:
                fail(f"Preset '{p_name}' heater_bed mismatch: {vals.get('heater_bed')}")
            if vals.get("chamber_heater") != {"bool": True, "type": "heater", "value": exp_chm}:
                fail(f"Preset '{p_name}' chamber_heater mismatch: {vals.get('chamber_heater')}")
            ext_v = vals.get("extruder")
            if not isinstance(ext_v, dict) or ext_v.get("bool") is not False:
                fail(f"Preset '{p_name}' extruder must be disabled (bool=false), got {ext_v}.")
        if seen_names != ["ASA / ABS", "PETG", "PLA"]:
            fail(f"Preset order mismatch: expected ['ASA / ABS', 'PETG', 'PLA'], got {seen_names}.")
        dbg_preset(3, f"Pre-POST raw JSON verification passed for presets ({', '.join(seen_names)} + cooldownGcode).")
        dbg_preset(4, "Verified ENSURE_DRYER_PREHEAT TEMP=40 in all 3 presets and zero static Dryer_heater entries in values.")

    elif expected_key == "control":
        if not isinstance(val, dict):
            fail("control value must be a JSON object.")
        if val.get("enableXYHoming") is not True:
            fail(f"control.enableXYHoming must be true (got {val.get('enableXYHoming')!r}).")
        if '"enableXYHoming":true' not in raw_json:
            fail("Raw JSON verification failed for control.enableXYHoming.")
        dbg_ctrl(3, "Pre-POST raw JSON verification passed for control (enableXYHoming=true).")

    elif expected_key == "view":
        if not isinstance(val, dict):
            fail("view value must be a JSON object.")
        ext = val.get("extruder")
        if not isinstance(ext, dict):
            fail("view.extruder must be a JSON object.")
        if ext.get("showPressureAdvance") is not False or ext.get("showFirmwareRetraction") is not False:
            fail("view.extruder PA / Firmware Retraction visibility flags were not set to false.")


def load_desired_webcam_spec(webcams_json_path):
    """Load primary webcam definition from reference/moonraker_webcams.json if present,
    falling back to sensible Crowsnest MJPEG-Adaptive defaults."""
    if os.path.isfile(webcams_json_path):
        try:
            with open(webcams_json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            entries = []
            if isinstance(data, dict) and isinstance(data.get("webcams"), list):
                entries = [w for w in data["webcams"] if isinstance(w, dict)]
            elif isinstance(data, list):
                entries = [w for w in data if isinstance(w, dict)]
            if entries:
                enabled_entries = [w for w in entries if w.get("enabled") is True]
                chosen = dict(enabled_entries[0] if enabled_entries else entries[0])
                chosen["enabled"] = True
                return chosen, "reference/moonraker_webcams.json"
        except Exception as e:
            fail(f"Failed parsing '{webcams_json_path}': {e}")
    return dict(DEFAULT_WEBCAM_SPEC), "Crowsnest MJPEG-Adaptive defaults"


def build_and_verify_webcam_post_payload(desired_spec, existing_uid=None):
    post_fields = (
        "name",
        "location",
        "service",
        "enabled",
        "icon",
        "target_fps",
        "target_fps_idle",
        "stream_url",
        "snapshot_url",
        "flip_horizontal",
        "flip_vertical",
        "rotation",
        "aspect_ratio",
        "extra_data",
    )
    payload = {}
    for k in post_fields:
        if k in desired_spec:
            payload[k] = desired_spec[k]
        elif k in DEFAULT_WEBCAM_SPEC:
            payload[k] = DEFAULT_WEBCAM_SPEC[k]
    payload["enabled"] = True
    if existing_uid:
        payload["uid"] = str(existing_uid)

    raw_json = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    parsed = json.loads(raw_json)
    if parsed.get("enabled") is not True:
        fail("Webcam POST payload must have enabled=true.")
    if not str(parsed.get("stream_url", "")).strip() or not str(parsed.get("snapshot_url", "")).strip():
        fail("Webcam POST payload is missing stream_url or snapshot_url.")
    return raw_json, parsed


def ensure_moonraker_webcam(active_base, webcams_json_path, is_dry_run):
    """Query GET /server/webcams/list and idempotently register/upsert an enabled webcam via
    POST /server/webcams/item whenever no enabled webcam exists."""
    desired_spec, spec_source = load_desired_webcam_spec(webcams_json_path)
    mock_webcams_path = os.environ.get("ROME_MOCK_WEBCAMS_JSON", "").strip()

    existing_list = []
    if mock_webcams_path:
        with open(mock_webcams_path, "r", encoding="utf-8") as f:
            m_data = json.load(f)
        if isinstance(m_data, dict) and isinstance(m_data.get("result"), dict):
            existing_list = m_data["result"].get("webcams", [])
        elif isinstance(m_data, dict) and isinstance(m_data.get("webcams"), list):
            existing_list = m_data["webcams"]
        dbg(12, f"Loaded {len(existing_list)} mock Moonraker webcam(s) from '{mock_webcams_path}'.")
    elif not is_dry_run and active_base:
        w_status, w_resp = http_get_json(f"{active_base}/server/webcams/list", timeout_sec=10)
        if w_status == 200 and isinstance(w_resp, dict) and isinstance(w_resp.get("result"), dict):
            existing_list = w_resp["result"].get("webcams", [])
        dbg(12, f"Fetched {len(existing_list)} existing webcam(s) from '{active_base}/server/webcams/list'.")
    else:
        dbg(12, "DryRun webcam check (simulating 0 enabled webcams to verify POST payload).")

    enabled_cams = [w for w in existing_list if isinstance(w, dict) and w.get("enabled") is True]
    if enabled_cams:
        cam_names = ", ".join(str(w.get("name", "webcam")) for w in enabled_cams)
        dbg(13, f"Enabled webcam already present ({cam_names}); skipping POST /server/webcams/item.")
        return f"already enabled ({cam_names})"

    # Reuse uid if a disabled database-backed entry matches name or stream_url
    reuse_uid = None
    for w in existing_list:
        if not isinstance(w, dict) or w.get("source") == "config":
            continue
        if w.get("uid") and (
            str(w.get("name", "")).lower() == str(desired_spec.get("name", "")).lower()
            or str(w.get("stream_url", "")) == str(desired_spec.get("stream_url", ""))
        ):
            reuse_uid = str(w["uid"])
            break

    raw_webcam_json, verified_cam = build_and_verify_webcam_post_payload(desired_spec, existing_uid=reuse_uid)
    dbg(
        13,
        f"Verified webcam POST payload from {spec_source} (name='{verified_cam['name']}', "
        f"stream='{verified_cam['stream_url']}', uid={reuse_uid or 'new'}).",
    )

    if os.environ.get("ROME_DUMP_VERIFIED_JSON") == "1":
        print(f"__WEBCAM_PAYLOAD__={raw_webcam_json}")

    if not is_dry_run and active_base:
        http_post_raw_json(f"{active_base}/server/webcams/item", raw_webcam_json, timeout_sec=10)
        dbg(14, f"Registered/upserted webcam '{verified_cam['name']}' via POST {active_base}/server/webcams/item.")
        return f"registered '{verified_cam['name']}' ({verified_cam['stream_url']}) [{spec_source}]"

    return f"verified dry-run upsert '{verified_cam['name']}' ({verified_cam['stream_url']}) [{spec_source}]"


def main():
    global DEBUG_mainsail_layout, DEBUG_mainsail_presets, DEBUG_mainsail_control, DEBUG_mainsail_theme
    clean_host = sys.argv[1]
    mode = sys.argv[2]
    is_dry_run = sys.argv[3] == "1"
    if sys.argv[4] == "1":
        DEBUG_mainsail_layout = True
        DEBUG_mainsail_presets = True
        DEBUG_mainsail_control = True
        DEBUG_mainsail_theme = True
    groups_json_path = sys.argv[5]
    ui_state_json_path = sys.argv[6]
    webcams_json_path = sys.argv[7]
    custom_css_path = sys.argv[8] if len(sys.argv) > 8 else ""

    with open(groups_json_path, "r", encoding="utf-8") as f:
        desired_payload = json.load(f)

    dbg(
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
            dbg(4, f"Probing Moonraker API at '{probe_url}'...")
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
        dbg(5, f"Connected to Moonraker at '{active_base}'.")
    else:
        dbg(4, f"DryRun enabled; skipping live Moonraker HTTP requests to '{clean_host}'.")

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
        dbg(6, f"Loaded full Mainsail UI snapshot ({len(existing_root)} top-level keys) from '{ui_state_json_path}'.")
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
            dbg(6, f"Loaded mock Moonraker DB state from '{mock_db_path}'.")
        elif not is_dry_run:
            status, db_resp = http_get_json(f"{active_base}/server/database/item?namespace=mainsail", timeout_sec=10)
            if (
                status == 200
                and isinstance(db_resp, dict)
                and isinstance(db_resp.get("result"), dict)
                and isinstance(db_resp["result"].get("value"), dict)
            ):
                existing_root = db_resp["result"]["value"]
                dbg(6, f"Fetched live 'mainsail' DB namespace ({len(existing_root)} top-level keys).")
            elif status == 404:
                dbg(6, "'mainsail' namespace returned HTTP 404; seeding from RatOS .theme/default.json...")
                t_status, t_resp = http_get_json(
                    f"{active_base}/server/files/config/.theme/default.json", timeout_sec=10
                )
                if t_status == 200 and isinstance(t_resp, dict):
                    existing_root = t_resp
                    seeded_from_theme = True
                    dbg(6, f"Seeded initial settings from Pi '.theme/default.json' ({len(existing_root)} keys).")
        elif mode == "apply_layout" and os.path.isfile(ui_state_json_path):
            with open(ui_state_json_path, "r", encoding="utf-8") as f:
                loaded_state = json.load(f)
            if isinstance(loaded_state, dict):
                existing_root = loaded_state.get("result", {}).get("value", loaded_state)
            dbg(6, f"Seeded DryRun -ApplyLayout preview from '{ui_state_json_path}'.")

    should_apply_layout = mode in ("full_restore", "apply_layout")
    normalized_root, summaries = apply_groups_and_normalize(
        existing_root,
        desired_payload,
        apply_layout=should_apply_layout,
    )

    # Optional offline helper mode used to rewrite reference/mainsail_ui_state.json deterministically
    write_snapshot_target = os.environ.get("ROME_WRITE_NORMALIZED_UI_STATE_PATH", "").strip()
    if write_snapshot_target:
        formatted_state = json.dumps(normalized_root, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
        with open(write_snapshot_target, "w", encoding="utf-8", newline="\n") as wf:
            wf.write(formatted_state)
        dbg(15, f"Wrote sorted normalized UI state snapshot to '{write_snapshot_target}'.")

    if mode == "full_restore" or seeded_from_theme:
        keys_to_write = list(normalized_root.keys())
    else:
        keys_to_write = ["macros", "dashboard", "view", "presets", "control"]

    verified_payloads = []
    for top_key in keys_to_write:
        raw_payload = build_and_verify_raw_payload(
            normalized_root,
            top_key,
            verify_canonical_layout=should_apply_layout,
        )
        verified_payloads.append((top_key, raw_payload))

    dbg(
        10,
        f"Pre-POST raw JSON verification passed for {len(verified_payloads)} key(s): {', '.join(keys_to_write)}.",
    )

    if os.environ.get("ROME_DUMP_VERIFIED_JSON") == "1":
        for top_key, raw_payload in verified_payloads:
            print(f"__PAYLOAD__{top_key}={raw_payload}")

    if not is_dry_run:
        post_url = f"{active_base}/server/database/item"
        for top_key, raw_payload in verified_payloads:
            http_post_raw_json(post_url, raw_payload, timeout_sec=10)
        dbg(11, f"Committed verified keys ({', '.join(keys_to_write)}) to '{post_url}'.")

    webcam_status = ensure_moonraker_webcam(
        active_base=active_base,
        webcams_json_path=webcams_json_path,
        is_dry_run=is_dry_run,
    )
    theme_status = verify_and_upload_custom_css(
        active_base=active_base,
        custom_css_path=custom_css_path,
        is_dry_run=is_dry_run,
    )

    if mode == "full_restore":
        mode_banner = "Full UI State Restore"
    elif mode == "apply_layout":
        mode_banner = "Canonical Dashboard Layout + Groups + Webcam (-ApplyLayout)"
    else:
        mode_banner = "Groups, Extruder Flags & Webcam Upsert (-GroupsOnly)"

    target_banner = "Preview (DryRun - Raw JSON Verified)" if is_dry_run else f"Pushed to {active_base}"
    print("")
    print(f"=== Mainsail UI [{mode_banner}] - {target_banner} ===")
    for item in summaries:
        print(f"  [{item['color']}] {item['name']:<28} ({item['count']:>2} buttons)")
    print("  [extruder] showPressureAdvance=false, showFirmwareRetraction=false")
    print("  [presets]  ASA / ABS (110/55C) | PETG (85/40C) | PLA (50/30C) | extruder=off | ENSURE_DRYER_PREHEAT TEMP=40 | STOP_FILAMENT_DRYER cooldown")
    print("  [control]  enableXYHoming=true (combined XY home button enabled; jog/feedrates preserved)")
    if should_apply_layout:
        print(
            "  [layout]   webcam top-right [0] | temperature -> miniconsole | toolhead+extruder -> tuning groups | "
            "tablet: misc above toolhead | pc: machine-settings bottom of miniconsole col"
        )
    print(f"  [webcam]   {webcam_status}")
    print(f"  [theme]    {theme_status}")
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
    $pyEngine | & $pythonCmd.Source -B - $cleanHost $effectiveMode $dryRunArg $debugArg $groupsJsonPath $uiStateJsonPath $webcamsJsonPath $customCssPath
    $pyExit = $LASTEXITCODE
} finally {
    $env:PYTHONUTF8 = $prevPyUtf8
    $env:PYTHONIOENCODING = $prevPyEnc
}

if ($pyExit -ne 0) {
    exit $pyExit
}
