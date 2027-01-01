# ROME & V-Core 3.1 Workspace Rules (`ratos-2.1` Branch — RatOS 2.1.3)

## 1. Folder Boundaries & Two-Way File Ownership

Default live printer SSH host: `pi@192.168.0.52` (`~/printer_data/config/` and `~/rome/`, branch `ratos-2.1`).

### A. IDE-Owned Files (Visual Studio -> GitHub -> Pi via Symlinks)
Edited in Visual Studio, committed to GitHub (`ratos-2.1`), and deployed to the Pi (`pi@192.168.0.52`) via Mainsail Update Manager or `bash ~/rome/scripts/switch_branch.sh ratos-2.1`:
- `rome/klipper_extra/` — Klipper Python extras (`rome.py`, `pid_profiles.py`, `save_guard.py`), symlinked into `~/klipper/klippy/extras/`.
- `rome/klipper_macro/` — ROME base, feeder, hotend, sensor, and MMU configs, symlinked into `~/printer_data/config/rome/`.
- `rome/printer_custom/` — Active V-Core 3.1 RatOS 2.1.3 printer, tuning, & service overrides (`customconfig.cfg`, `custommacros.cfg`, `customutils.cfg`, `custombeacon.cfg`, `customtuning.cfg`, `buttons.cfg`, `rome.cfg`), symlinked into `~/printer_data/config/` by `install.sh` after backing up any existing local non-symlink files once into `~/printer_data/config/pre_git_backup/`, plus `crowsnest.conf` baseline template seeded as a local host-owned file so Pi-specific `/dev/v4l/by-id/*` camera paths never dirty `~/rome`.
- `rome/install.sh` & `rome/scripts/` — Symlink installer (`install.sh`), fresh-Pi host config, `.theme/custom.css` & Crowsnest webcam bootstrapper (`scripts/bootstrap_pi_host.sh`), Pi branch-switch utility (`scripts/switch_branch.sh`), Windows calibration, webcam, theme CSS & Mainsail UI pull utility (`scripts/pull_calibration.ps1` with optional `-AutoPush`), one-click Windows sync launcher (`scripts/sync_from_pi.cmd`), and Python-backed Mainsail v2.20.0 UI + `.theme/custom.css` + Moonraker webcam restorer/upserter (`scripts/push_mainsail_ui.ps1`, supporting full restore from `reference/mainsail_ui_state.json`, `-ApplyLayout`, and `-GroupsOnly`). All `*.sh` and `*.css` files must retain Unix LF line endings and `*.cmd` files retain Windows CRLF line endings (`.gitattributes`).

### B. Host-Owned Files (Pi `pi@192.168.0.52` -> GitHub via `scripts/pull_calibration.ps1` / `scripts/sync_from_pi.cmd`)
Kept as regular local (non-symlinked) files or Moonraker DB state on the Pi and pulled into `rome/reference/` from Windows using `rome/scripts/pull_calibration.ps1` (or double-clicking `rome/scripts/sync_from_pi.cmd` to pull, commit strictly the 7 host-synced files in `reference/`, and push to `origin` in one click):
- `printer.cfg` — Bootstrap `[include customconfig.cfg]` + `[include custombeacon.cfg]`, `[heater_generic chamber_heater]` (`PB11`/`PF7`), `[temperature_sensor chamber_heater_core]` (`PF6`), `[input_shaper]`, `[extruder]`/`[heater_bed]` PID, `[idle_timeout]`, and Klipper `SAVE_CONFIG` block (`[beacon model default]`, paired `comp_*` meshes, `[skew_correction]`).
- `ratos-variables.cfg` — RatOS 2.1.3 runtime calibration/state variables file (`nozzle_expansion_coefficient_t0`, `ratos_skew_profile`, `rome_last_loaded_temp`, `rome_spool_1..4` persistent Printer-Master feeder color/material/temp tags, and `pid_prof_*` multi-profile runtime hotend PID records; missing `pid_prof_*`, `rome_spool_*`, and `ratos_skew_profile` records are seeded from `reference/ratos-variables.cfg` on fresh cards by `scripts/bootstrap_pi_host.sh` without overwriting local probe/IDEX offsets).
- `moonraker.conf` — Local Moonraker service config, `[file_manager] enable_object_processing: True`, and `[update_manager rome]` (`primary_branch: ratos-2.1`).
- `crowsnest.conf` — Local Crowsnest camera daemon config (`log_level: quiet`, `delete_log: true`, `[cam 1]` port `8080`, V4L2 device auto-detected on bootstrap via `/dev/v4l/by-id/*` or `/sys/class/video4linux/*`).
- `mainsail_ui_state.json` — Exported from Moonraker `http://192.168.0.52/server/database/item?namespace=mainsail` with volatile console history (`console.commandHistory` / `gcodehistory`) stripped and deterministically sorted 2-space JSON for full Mainsail UI layout restoration on fresh cards.
- `moonraker_webcams.json` — Exported from Moonraker `http://192.168.0.52/server/webcams/list` (sorted 2-space JSON) and used by `scripts/push_mainsail_ui.ps1` to idempotently register/enable the Crowsnest webcam via `POST /server/webcams/item`.
- `custom.css` — High-specificity (`.v-application ._btn-group`) scoped Mainsail `.theme/custom.css` stylesheet (pure LF) rendering 3-state ROME `T0..T3` colored hollow rings (`<hex6>fe` when rear sensor is empty), solid dots (`<hex6>` when rear sensor is active), full-button active filament colors with paired `#111827` / `#ffffff` contrast text when loaded in `toolhead_filament_sensor`, and vibrant disabled-while-printing overrides; auto-synced to `.theme/custom.css` by `klipper_extra/rome.py` (`--skip-worktree`), `install.sh`, `bootstrap_pi_host.sh`, `push_mainsail_ui.ps1`, and `pull_calibration.ps1`.
- Keeping these files local on the Pi ensures Klipper `SAVE_CONFIG` and RatOS runtime calibration writes work without breaking symlinks or marking `~/rome` dirty. Auto-calibrated sections (PID, `input_shaper`, Beacon offsets and meshes) belong in `printer.cfg` rather than being duplicated in `printer_custom/`. Never commit passwords, API keys, tokens, webhooks, or private credentials.

### C. Upstream Reference Snapshots (Strictly Read-Only Workspace Folders)
- Workspace folders outside `rome/` — `rc3_snapshot_ref/` (historical RatOS RC3 backup) and `ratos_2_1_ref/` (fresh RatOS 2.1.3 SD card baseline) — are strictly read-only baselines used for diffing RatOS upgrades. Do not edit, rename, or delete any file inside `rc3_snapshot_ref/`, `ratos_2_1_ref/`, or future `*_ref/` folders.

## 2. Shared Macros, `SAVE_CONFIG` Boundaries & Non-Breaking Changes
- Several macros, variables, pins, and hooks in `rome/printer_custom/` (`custom*.cfg`, `buttons.cfg`, `rome.cfg`) and live `printer.cfg` are shared between ROME and unrelated printer features.
- Before editing, moving, or refactoring any macro, G-code command, variable, or RatOS hook, search across `rome/klipper_extra/`, `rome/klipper_macro/`, `rome/printer_custom/`, and `ratos_2_1_ref/config/` for every caller.
- Keep existing macro names, G-code command names, and variable names unchanged unless explicitly asked to rename them.
- Never duplicate sections or keys managed by Klipper's `SAVE_CONFIG` block (`[beacon model default]`, saved `[bed_mesh ...]` profiles, `[skew_correction ...]` profiles, `[input_shaper]`, or heater PID keys) inside `rome/printer_custom/*.cfg`.

## 3. Workflow & Agent Discipline
- Make one focused change at a time. Present findings or a concise plan and wait for user approval before applying multi-file edits.
- Do not spawn subagents or perform silent bulk rewrites.
- Keep `rome/CODEBASE_MAP.md` synchronized whenever files, commands, macros, pins, or dependencies change.

## 4. Commenting & Documentation Standards
- Comment every Python class, method, reactor callback, and G-code handler in `klipper_extra/rome.py`, `klipper_extra/pid_profiles.py`, and `klipper_extra/save_guard.py` with its purpose, expected machine state, parameters, and side effects.
- Comment every G-code macro and variable block edited in `klipper_macro/` and `printer_custom/` clearly, noting external callers if shared outside ROME.

## 5. Python Diagnostic Output (`klipper_extra/*.py`)
- Wrap non-error diagnostic console/log messages in easy-to-disable boolean flags (for example `if DEBUG_LOAD:` in `rome.py`, `if self.debug_enabled:` / `DEBUG_pid_profiles` in `pid_profiles.py`, or `if self.debug_enabled:` / `DEBUG_save_guard` in `save_guard.py`) using sequential numbered prefixes (such as `[ROME-DBG-01] ...`, `[PID-DBG-01] ...`, or `[SAVE-DBG-01] ...`) via `self.gcode.respond_info(...)` so execution order and payloads can be verified and toggled off cleanly.
- Provide or maintain an inspectable G-code status/debug helper command (`ROME_STATUS`, `ROME_UI_STATUS`, `ROME_UI_DEBUG`, `ROME_SPOOL_STATUS`, `ROME_SPOOL_DEBUG`, `ROME_PREFLIGHT_STATUS`, `ROME_PREFLIGHT_DEBUG`, `PID_PROFILE_STATUS`, `PID_PROFILE_DEBUG`, `SAVE_GUARD_STATUS`, `SAVE_GUARD_DEBUG`, `COOLDOWN_STATUS`, `COOLDOWN_DEBUG`, `COOLING_WATCHDOG_STATUS`, `COOLING_WATCHDOG_DEBUG`, `DRYER_STATUS`, `DRYER_DEBUG`, `SYSTEM_STATUS`) so current internal state variables can be queried from the Mainsail console on demand.
- Leave error and fault messages unwrapped so failures remain visible.

## 6. SuperSlicer 2.7 4-Feeder `START_PRINT` Contract (RatOS 2.1.3)
- Full slicer G-code reference lives in `rome/reference/superslicer_ratos_2_1.md`. Use this single-line `START_PRINT` call in 4-extruder SuperSlicer 2.7 profiles (with `Emit temperature commands automatically` **unchecked**):
  ```gcode
  START_PRINT EXTRUDER_TEMP={first_layer_temperature[0]},{first_layer_temperature[1]},{first_layer_temperature[2]},{first_layer_temperature[3]} EXTRUDER_OTHER_LAYER_TEMP={temperature[0]},{temperature[1]},{temperature[2]},{temperature[3]} FAN_PCT={if fan_always_on[0]}{default_fan_speed[0]}{else}0{endif},{if fan_always_on[1]}{default_fan_speed[1]}{else}0{endif},{if fan_always_on[2]}{default_fan_speed[2]}{else}0{endif},{if fan_always_on[3]}{default_fan_speed[3]}{else}0{endif} BED_TEMP={first_layer_bed_temperature[initial_tool]} START_CHAMBER_TEMP={chamber_temperature[initial_tool]} CHAMBER_TEMP={chamber_temperature[initial_tool]} INITIAL_TOOL={initial_tool} TOOLS_USED={is_extruder_used[0]},{is_extruder_used[1]},{is_extruder_used[2]},{is_extruder_used[3]} FILAMENT_TYPE={filament_type[0]},{filament_type[1]},{filament_type[2]},{filament_type[3]} TOTAL_LAYER_COUNT={total_layer_count} X0={first_layer_print_min[0]} Y0={first_layer_print_min[1]} X1={first_layer_print_max[0]} Y1={first_layer_print_max[1]} WIPE_TOWER={has_wipe_tower} WIPE_TOWER_X={wipe_tower_x} WIPE_TOWER_Y={wipe_tower_y} WIPE_TOWER_WIDTH={wipe_tower_width} WIPE_TOWER_ROTATION_ANGLE={wipe_tower_rotation_angle} TOOL_COLORS={if extruder_colour[0] != ""}{extruder_colour[0]}{else}{filament_colour[0]}{endif},{if extruder_colour[1] != ""}{extruder_colour[1]}{else}{filament_colour[1]}{endif},{if extruder_colour[2] != ""}{extruder_colour[2]}{else}{filament_colour[2]}{endif},{if extruder_colour[3] != ""}{extruder_colour[3]}{else}{filament_colour[3]}{endif}
  ```
- **4028 Part-Cooling Blower & Runtime PID Ladder (`CALIBRATE_PID_LADDER`):** Cap PLA part-cooling fan speeds at `50%` max in SuperSlicer cooling profiles to match the 4-point monotonic runtime PID ladder (`PLA 215/50% [M106 S128] -> PETG 245/40% -> ASA 265/0% -> ASA 265/25%`).
