# ROME & V-Core 3.1 Workspace Rules (`ratos-2.1` Branch — RatOS 2.1.3)

## 1. Folder Boundaries & Two-Way File Ownership

Default live printer SSH host: `pi@192.168.0.52` (`~/printer_data/config/` and `~/rome/`, branch `ratos-2.1`).

### A. IDE-Owned Files (Visual Studio -> GitHub -> Pi via Symlinks)
Edited in Visual Studio, committed to GitHub (`ratos-2.1`), and deployed to the Pi (`pi@192.168.0.52`) via Mainsail Update Manager or `bash ~/rome/scripts/switch_branch.sh ratos-2.1`:
- `rome/klipper_extra/` — Klipper Python extra (`rome.py`), symlinked into `~/klipper/klippy/extras/`.
- `rome/klipper_macro/` — ROME base, feeder, hotend, sensor, and MMU configs, symlinked into `~/printer_data/config/rome/`.
- `rome/printer_custom/` — Active V-Core 3.1 RatOS 2.1.3 printer, tuning, & service overrides (`customconfig.cfg`, `custommacros.cfg`, `customutils.cfg`, `custombeacon.cfg`, `customtuning.cfg`, `buttons.cfg`, `rome.cfg`, `crowsnest.conf`), symlinked into `~/printer_data/config/` by `install.sh` after backing up any existing local non-symlink files once into `~/printer_data/config/pre_git_backup/`.
- `rome/install.sh` & `rome/scripts/` — Symlink installer (`install.sh`), fresh-Pi host config bootstrapper (`scripts/bootstrap_pi_host.sh`), Pi branch-switch utility (`scripts/switch_branch.sh`), Windows calibration pull utility (`scripts/pull_calibration.ps1`), and Mainsail v2.20.0 macro-group deployer (`scripts/push_mainsail_ui.ps1`). All `*.sh` files must retain Unix LF line endings (`.gitattributes`).

### B. Host-Owned Files (Pi `pi@192.168.0.52` -> GitHub via `scripts/pull_calibration.ps1`)
Kept as regular local (non-symlinked) files in `~/printer_data/config/` on the Pi and pulled into `rome/reference/` from Windows using `rome/scripts/pull_calibration.ps1`:
- `printer.cfg` — Bootstrap `[include customconfig.cfg]` + `[include custombeacon.cfg]`, `[heater_generic chamber_heater]` (`PB11`/`PF7`), `[temperature_sensor chamber_heater_core]` (`PF6`), `[input_shaper]`, `[extruder]`/`[heater_bed]` PID, `[idle_timeout]`, and Klipper `SAVE_CONFIG` block (`[beacon model default]`, paired `comp_*` meshes, `[skew_correction]`).
- `ratos-variables.cfg` — RatOS 2.1.3 runtime calibration/state variables file (`nozzle_expansion_coefficient_t0`).
- `moonraker.conf` — Local Moonraker service config, `[file_manager] enable_object_processing: True`, and `[update_manager rome]` (`primary_branch: ratos-2.1`).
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
- Comment every Python class, method, reactor callback, and G-code handler in `klipper_extra/rome.py` with its purpose, expected machine state, parameters, and side effects.
- Comment every G-code macro and variable block edited in `klipper_macro/` and `printer_custom/` clearly, noting external callers if shared outside ROME.

## 5. Python Diagnostic Output (`klipper_extra/rome.py`)
- Wrap non-error diagnostic console/log messages in easy-to-disable boolean flags (for example `if DEBUG_LOAD:` or `if DEBUG_SYNC:`) using sequential numbered prefixes (such as `[ROME-DBG-01] ...`) via `self.gcode.respond_info(...)` so execution order and payloads can be verified and toggled off cleanly.
- Provide or maintain an inspectable G-code status/debug helper command so current internal state variables can be queried from the Mainsail console on demand.
- Leave error and fault messages unwrapped so failures remain visible.

## 6. SuperSlicer 2.7 4-Feeder `START_PRINT` Contract (RatOS 2.1.3)
- Full slicer G-code reference lives in `rome/reference/superslicer_ratos_2_1.md`. Use this single-line `START_PRINT` call in 4-extruder SuperSlicer 2.7 profiles (with `Emit temperature commands automatically` **unchecked**):
  ```gcode
  START_PRINT EXTRUDER_TEMP={first_layer_temperature[0]},{first_layer_temperature[1]},{first_layer_temperature[2]},{first_layer_temperature[3]} EXTRUDER_OTHER_LAYER_TEMP={temperature[0]},{temperature[1]},{temperature[2]},{temperature[3]} BED_TEMP={first_layer_bed_temperature[initial_tool]} START_CHAMBER_TEMP={chamber_temperature[initial_tool]} CHAMBER_TEMP={chamber_temperature[initial_tool]} INITIAL_TOOL={initial_tool} TOTAL_LAYER_COUNT={total_layer_count} X0={first_layer_print_min[0]} Y0={first_layer_print_min[1]} X1={first_layer_print_max[0]} Y1={first_layer_print_max[1]} WIPE_TOWER={has_wipe_tower} WIPE_TOWER_X={wipe_tower_x} WIPE_TOWER_Y={wipe_tower_y} WIPE_TOWER_WIDTH={wipe_tower_width} WIPE_TOWER_ROTATION_ANGLE={wipe_tower_rotation_angle}
  ```
