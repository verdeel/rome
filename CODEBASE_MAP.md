# ROME & V-Core 3.1 (400) Codebase Map (`ratos-2.1` — RatOS 2.1.3)

High-density architecture reference for the unified `rome/` repository on branch `ratos-2.1` (RatOS 2.1.3 + V-Core 3.1 400 + BTT Octopus v1.1 F446 + Beacon + 4-feeder ROME). Keep synchronized with code, macro, pin, or hook changes per `rome/AGENTS.md`.

---

## 1. Repository vs. Live Printer Layout & Two-Way File Ownership

Default live printer SSH host: `pi@192.168.0.52` (`~/printer_data/config/` and `~/rome/`).
Moonraker tracks `~/rome` (`origin: https://github.com/verdeel/rome.git`, `primary_branch: ratos-2.1`, `install_script: install.sh`, `managed_services: klipper`).

### Two-Way Ownership Boundaries
1. **IDE-Owned (`Visual Studio -> GitHub -> Pi via symlinks`):**
   `klipper_extra/{rome,pid_profiles,save_guard}.py`, `klipper_macro/`, `printer_custom/`, `install.sh`, `scripts/` (`.gitattributes` enforces LF on `*.sh` and CRLF on `*.cmd`), `reference/mainsail_macro_groups.json`, and `reference/superslicer_ratos_2_1.md`. Edited in Visual Studio and deployed to `pi@192.168.0.52` via Mainsail Update Manager or `bash ~/rome/scripts/switch_branch.sh ratos-2.1`. Before replacing any local non-symlink file in `~/printer_data/config/` (or `~/printer_data/config/rome/{extruder_feeder,mmu_splitter}.cfg`), `install.sh` copies it **once** into `~/printer_data/config/pre_git_backup/`.
2. **Host-Owned (`Pi pi@192.168.0.52 -> GitHub via scripts/pull_calibration.ps1` or `scripts/sync_from_pi.cmd`):**
   `printer.cfg`, `ratos-variables.cfg`, `moonraker.conf`, `crowsnest.conf`, Moonraker's `mainsail` UI database (`exported to reference/mainsail_ui_state.json`), and Moonraker's webcam registry (`exported to reference/moonraker_webcams.json`). Config files stay as regular local files in `~/printer_data/config/` so Klipper `SAVE_CONFIG`, RatOS 2.1.3 runtime calibration writes, and Pi-specific `/dev/v4l/by-id/*` camera paths never break symlinks or dirty `~/rome`. Auto-calibrated values (`[input_shaper]`, `[extruder]`/`[heater_bed]`/`[heater_generic chamber_heater]` PID, Beacon models, paired `comp_*` meshes, `[skew_correction]`) stay in `printer.cfg` rather than being duplicated in `printer_custom/`. Pulled into `rome/reference/` via `.\rome\scripts\pull_calibration.ps1` (or one-click pulled, committed across strictly the 6 host-owned files in `reference/`, and pushed to `origin` via `rome\scripts\sync_from_pi.cmd`).
3. **Upstream Reference Snapshots (Read-Only Workspace Baselines):**
   `ratos_2_1_ref/config/` (fresh RatOS 2.1.3 SD card baseline) and `rc3_snapshot_ref/config/` (historical RC3 snapshot) are strictly read-only.

### Fresh RatOS 2.1.3 SD Card Bootstrap Snippets
* **`~/printer_data/config/printer.cfg`:** Place `[include customconfig.cfg]` and `[include custombeacon.cfg]` **after** the RatOS Configurator stepper/heater blocks (plus `[input_shaper]`, `[heater_generic chamber_heater]`, `[verify_heater chamber_heater]`, `[temperature_sensor chamber_heater_core]`, and `[idle_timeout] timeout: 21600` — full ready-to-copy baseline in `rome/reference/printer.cfg`):
  ```ini
  [include customconfig.cfg]
  [include custombeacon.cfg]
  ```
* **`~/printer_data/config/moonraker.conf`:** Add `[file_manager] enable_object_processing: True` and `[update_manager rome]` (full baseline in `rome/reference/moonraker.conf`):
  ```ini
  [file_manager]
  enable_object_processing: True

  [update_manager rome]
  type: git_repo
  channel: dev
  primary_branch: ratos-2.1
  path: ~/rome
  origin: https://github.com/verdeel/rome.git
  is_system_service: False
  managed_services: klipper
  install_script: install.sh
  ```

| Repository Source (`rome/`) | Live Printer Target (`~/...`) | Ownership & Sync Mode | Notes |
| :--- | :--- | :--- | :--- |
| `klipper_extra/rome.py` | `klipper/klippy/extras/rome.py` | IDE-owned (`ln -sf` symlink) | Klipper `[rome]` Python extra module (RatOS 2.1.3 `named_offsets` & `is_printing_gcode` aware) |
| `klipper_extra/pid_profiles.py` | `klipper/klippy/extras/pid_profiles.py` | IDE-owned (`ln -sf` symlink) | Klipper `[pid_profiles]` Python extra (bumpless `ControlPID` switcher, direct `ControlAutoTune`, weighted 4D/3D matcher, `pid_prof_*` storage) |
| `klipper_extra/save_guard.py` | `klipper/klippy/extras/save_guard.py` | IDE-owned (`ln -sf` symlink) | Klipper `[save_guard]` Python extra (post-cooldown pending `SAVE_CONFIG` reminder modal, `Z_OFFSET_APPLY_PROBE`/`CANCEL_PRINT` wrappers, armed one-shot 60 s auto-save with `<50°C` hotend / `<=45°C` bed + dryer/ROME safety guards) |
| `printer_custom/customconfig.cfg` | `printer_data/config/customconfig.cfg` | IDE-owned (`ln -sf`, backup once) | RatOS 2.1.3 vars (`macro_travel_speed: 300`, `macro_travel_accel: 10000`), `[printer]` (`300 mm/s`, `10000 mm/s²`, `minimum_cruise_ratio: 0.5`, `scv: 5.0`), adaptive heat soak, Z-remap, dryer, `!PD12` fan, `[resonance_tester]` |
| `printer_custom/custommacros.cfg` | `printer_data/config/custommacros.cfg` | IDE-owned (`ln -sf`, backup once) | `SET_PA` (5-extruder PA sync), `DUMP_VARIABLES`, `TIP_FORMING`, cold-clickable ROME modal `LOAD_FILAMENT` / `UNLOAD_FILAMENT`, `COLD_PULL` / `ROME_COLD_PULL` |
| `printer_custom/customutils.cfg` | `printer_data/config/customutils.cfg` | IDE-owned (`ln -sf`, backup once) | Native 2.1.3 `_USER_START_PRINT*`/`_USER_END_PRINT*`, `_RECOVER_LEFTOVER_FILAMENT_BEFORE_PROBING`, `_CHAMBER_HEATER_ON` PID, `DRYING`, two-stage `gradual_cooldown` (`STAGE_1_BED -> 45°C`, `STAGE_2_CHAMBER -> 30°C`, `COOLDOWN_STATUS`/`DEBUG`, dryer preservation, watchdog handoff, `SAVE_GUARD_CHECK`), `_pi_cooling_watchdog` |
| `printer_custom/custombeacon.cfg` | `printer_data/config/custombeacon.cfg` | IDE-owned (`ln -sf`, backup once) | Paired `(bed, chamber)` `SELECT_BEACON_COMPENSATION_PROFILE` (`>20°C` warning), clean-nozzle guarded `CALIBRATE_COMP_PLA`/`PETG`/`ASA`, native heatsoak wrappers (`[ratos_homing]` post-endstop XY travel uses `macro_travel_speed: 300`) |
| `printer_custom/customtuning.cfg` | `printer_data/config/customtuning.cfg` | IDE-owned (`ln -sf`, backup once) | `[pid_profiles]`, `[save_guard]`, `AUTO_SAVE_AFTER_PRINT`, `SYSTEM_STATUS`, `CLEAN_NOZZLE_BAKEOUT`, `ROME_BOWDEN_TEST`, `DRY_FILAMENT`/`STOP_FILAMENT_DRYER`/`ENSURE_DRYER_PREHEAT` (`preheat_only` tracking), `CALIBRATE_PID_LADDER`/`CUSTOM`, PID/`TUNE_EXTRUDER_100`, `CALIBRATE_COMP_CUSTOM`, input shaper/belts, skew bypass |
| `printer_custom/buttons.cfg` | `printer_data/config/buttons.cfg` | IDE-owned (`ln -sf`, backup once) | Physical `gcode_button` on `!PG15` (`RESUME` when paused, `DRYING` when idle) |
| `printer_custom/rome.cfg` | `printer_data/config/rome.cfg` | IDE-owned (`ln -sf`, backup once) | Active ROME overrides (F1/F2/toolhead sensors, hooks, live 3-state `T0..T3` bar + idle confirmation popups, ROME-safe `M600`, unload, `[rome]`) |
| `printer_custom/crowsnest.conf` | *(template seeded into `config/crowsnest.conf`)* | IDE-owned template (local copy) | Clean Crowsnest baseline (`log_level: quiet`, `delete_log: true`, `port: 8080`, `640x480@15`); seeded locally so host V4L2 device path stays host-owned |
| `klipper_macro/extruder_feeder.cfg` | `printer_data/config/rome/extruder_feeder.cfg` | IDE-owned (`ln -sf`, backup once) | Active 4-feeder setup (`tool_count: 4`, feeders 1–4, F1–F4 sensors) |
| `klipper_macro/mmu_splitter.cfg` | `printer_data/config/rome/mmu_splitter.cfg` | IDE-owned (`ln -sf`, backup once) | Inactive MMU splitter mode (`tool_count: 5`, `rome_setup: 1`) |
| `klipper_macro/base/{config,macros}.cfg` | `printer_data/config/rome/base/` | IDE-owned (`ln -sf` symlink) | `[rome]` base defaults + UI/pause/notification macros (uses native 2.1.3 `_START_PRINT_AFTER_HEATING_EXTRUDER`) |
| `klipper_macro/extruder/{base,orbiter_504,orbiter_1004}.cfg` | `printer_data/config/rome/extruder/` | IDE-owned (`ln -sf` symlink) | Toolhead `[extruder]` limits + TMC2209 current |
| `klipper_macro/feeder/feeder_{1,2}_orbiter_{504,1004}.cfg` | `printer_data/config/rome/feeder/` | IDE-owned (`ln -sf` symlink) | Base F1/F2 stepper defs (overridden in `extruder_feeder.cfg`) |
| `klipper_macro/hotends/{chc_pro,rapido_hf,rapido_uhf}.cfg` | `printer_data/config/rome/hotends/` | IDE-owned (`ln -sf` symlink) | Hotend unload sequences & distances |
| `klipper_macro/mmu/{idler,pulley}.cfg` | `printer_data/config/rome/mmu/` | IDE-owned (`ln -sf` symlink) | Unused unless `mmu_splitter.cfg` is enabled |
| `klipper_macro/sensors/{toolhead,f1,f2,y1,y2}.cfg` | `printer_data/config/rome/sensors/` | IDE-owned (`ln -sf` symlink) | Default sensor pins (`toolhead.cfg` overridden by `rome.cfg`) |
| `klipper_macro/rome.cfg` | *(template only — not deployed)* | IDE-owned (not linked) | Reconciled fallback template; live `rome.cfg` comes from `printer_custom/` |
| `install.sh` | `rome/install.sh` | IDE-owned (LF bash) | Backs up non-symlink files once, refreshes symlinks, restarts `klipper`/`crowsnest` |
| `scripts/bootstrap_pi_host.sh` | `rome/scripts/bootstrap_pi_host.sh` | IDE-owned (LF bash) | Idempotent fresh-Pi merger for `printer.cfg`, `moonraker.conf`, `.theme/custom.css` (pure LF), `crowsnest.conf` (V4L2 `/dev/v4l/by-id/*` auto-detect + `crowsnest.service` enable), and `ratos-variables.cfg` (`pid_prof_*`, `rome_spool_*`, & `ratos_skew_profile`) |
| `scripts/switch_branch.sh` | `rome/scripts/switch_branch.sh` | IDE-owned (LF bash) | Verifies clean `~/rome`, fetches/checks out branch, fast-forwards, runs `install.sh` |
| `scripts/pull_calibration.ps1` | *(run on Windows workstation)* | IDE-owned (PowerShell + Python 3) | Pulls `printer.cfg`, `moonraker.conf`, `ratos-variables.cfg`, `crowsnest.conf`, `.theme/custom.css` + sorted `mainsail_ui_state.json` & `moonraker_webcams.json`; `-AutoPush` commits strictly the 7 host-synced files in `reference/` |
| `scripts/sync_from_pi.cmd` | *(double-click on Windows)* | IDE-owned (CRLF batch) | One-click wrapper running `pull_calibration.ps1 -AutoPush` (pauses briefly on errors) |
| `scripts/push_mainsail_ui.ps1` | *(run on Windows workstation)* | IDE-owned (PowerShell + Python 3) | Full UI restore (default), `-ApplyLayout`, or `-GroupsOnly`; verifies & uploads `.theme/custom.css` (`[THEME-DBG-01..04]`) via `POST /server/files/upload` and idempotently registers webcam via `POST /server/webcams/item` |
| `reference/custom.css` | `printer_data/config/.theme/custom.css` | Host-synced (pure LF CSS) | Scoped Mainsail v2.20.0 Extruder `T0..T3` stylesheet (hollow rings `<hex6>fe`, solid dots `<hex6>`, full-button active filament colors + contrast text, disabled-while-printing vibrancy override) |
| `reference/mainsail_macro_groups.json` | *(Mainsail tuning groups JSON)* | IDE-owned (JSON) | Static 4-group definition (`SYSTEM_STATUS`, `CLEAN_NOZZLE_BAKEOUT`, `ROME_COLD_PULL`; `hiddenMacros` hides stock `COLD_PULL` while leaving `LOAD/UNLOAD_FILAMENT` on Extruder card) |
| `reference/mainsail_ui_state.json` | `Moonraker DB namespace=mainsail` | Host-owned (HTTP GET pull) | Canonical Mainsail UI layout (`webcam` top-right `[0]`, `temperature` -> `miniconsole`, `toolhead-control` + `extruder-control` -> tuning groups), presets & chart colors |
| `reference/moonraker_webcams.json` | `Moonraker /server/webcams/list` | Host-owned (HTTP GET pull) | Moonraker webcam registry snapshot (used by `push_mainsail_ui.ps1`, with Crowsnest MJPEG-Adaptive `/webcam/?action=stream` fallback) |
| `reference/crowsnest.conf` | `printer_data/config/crowsnest.conf` *(local)* | Host-owned (`scp` pull) | Local Crowsnest camera daemon config (`log_level: quiet`, `delete_log: true`, V4L2 device, `640x480@15`) |
| `reference/superslicer_ratos_2_1.md` | *(Slicer setup reference)* | IDE-owned (Markdown) | 4-feeder ROME SuperSlicer 2.7 `START_PRINT`, toolchange, `M600`/pause, layer, and filament G-code contract |
| `reference/printer.cfg` | `printer_data/config/printer.cfg` *(local)* | Host-owned (`scp` pull) | RatOS 2.1.3 bootstrap includes, `[heater_generic chamber_heater]`, `[input_shaper]`, PID, `SAVE_CONFIG` |
| `reference/moonraker.conf` | `printer_data/config/moonraker.conf` *(local)* | Host-owned (`scp` pull) | `[update_manager rome]` (`primary_branch: ratos-2.1`), `enable_object_processing: True` |
| `reference/ratos-variables.cfg` | `printer_data/config/ratos-variables.cfg` *(local)* | Host-owned (`scp` pull) | RatOS 2.1.3 `[save_variables]` store (`nozzle_expansion_coefficient_t0`, `ratos_skew_profile`, `rome_last_loaded_temp`, `rome_spool_1..4`, `pid_prof_*`) |

---

## 2. Klipper `[include ...]` Load & Override Chain (RatOS 2.1.3)

Klipper parses sections top-to-bottom; later definitions merge with or overwrite earlier ones.

```text
printer.cfg                                       # Host-owned local file (SAVE_CONFIG writable)
├── RatOS.cfg                                     # Generated by RatOS 2.1.3 Configurator (BTT Octopus v1.1 + V-Core 3 400 + Beacon)
│   ├── RatOS/boards/rpi/config.cfg
│   ├── RatOS/homing.cfg                          # [ratos_homing], HOME_X/Y/Z, MAYBE_HOME
│   ├── RatOS/macros.cfg                          # Native 2.1.3 START_PRINT, END_PRINT, PAUSE/RESUME, [include macros/*.cfg]
│   │   └── RatOS/macros/{calibration,chamber_filter,chamber_heater,heatsoaking,led_control,load_filament,mesh,overrides,parking,priming,unload_filament,user-hooks,util}.cfg
│   ├── RatOS/shell-macros.cfg
│   ├── RatOS/printers/v-core-3/{v-core-3,macros,400}.cfg  # -> includes printers/base.cfg ([named_offsets], [fastconfig], [ratos])
│   └── RatOS/z-probe/beacon.cfg                  # [beacon_user_z_offset], [beacon_mesh], [beacon_true_zero_correction], [beacon_adaptive_heat_soak]
├── customconfig.cfg                              # RatOS 2.1.3 vars, adaptive heat soak, EXP/SPI1 Z-stepper remap, dryer, !PD12 controller fan
│   ├── custommacros.cfg                          # SET_PA, DUMP_VARIABLES, TIP_FORMING, ROME-safe LOAD/UNLOAD_FILAMENT, COLD_PULL, ROME_COLD_PULL
│   ├── customutils.cfg                           # _USER_START_PRINT*, _RECOVER_LEFTOVER_FILAMENT_BEFORE_PROBING, _END_PRINT_AFTER_HEATERS_OFF, _CHAMBER_HEATER_ON, DRYING, gradual_cooldown, _pi_cooling_watchdog
│   ├── customtuning.cfg                          # [pid_profiles], SYSTEM_STATUS, CLEAN_NOZZLE_BAKEOUT, ROME_BOWDEN_TEST, CALIBRATE_PID_*, TUNE_*, CALIBRATE_COMP_CUSTOM, SKEW_*
│   ├── buttons.cfg                               # Physical button on !PG15
│   └── rome.cfg                                  # Local ROME overrides (F1/F2/toolhead sensors, hooks, T1..T3 no-ops, M600, active unload macro, [rome] distances)
│       ├── rome/extruder_feeder.cfg              # Active 4-feeder ROME setup (tool_count: 4, rome_setup: 0)
│       │   ├── sensors/toolhead.cfg              # Sets switch_pin: ^!PE14 (overridden by rome.cfg -> ^!PG14)
│       │   ├── base/config.cfg                   # Default [rome] parameters
│       │   ├── base/macros.cfg                   # UI wrappers, _PAUSE_ROME (PAUSE RUNOUT=True) / _RESUME_ROME, hooks
│       │   ├── extruder/orbiter_1004.cfg         # -> includes extruder/base.cfg (max_extrude_only_distance: 1500, run_current: 0.85)
│       │   ├── feeder/feeder_1_orbiter_1004.cfg  # Overridden below in extruder_feeder.cfg (dir_pin: PC1, run_current: 0.7)
│       │   └── feeder/feeder_2_orbiter_1004.cfg  # Overridden below in extruder_feeder.cfg (dir_pin: PF10, run_current: 0.7)
│       └── rome/hotends/rapido_uhf.cfg           # Overridden below in rome.cfg
└── custombeacon.cfg                              # SELECT_BEACON_COMPENSATION_PROFILE, CALIBRATE_COMP_PLA/PETG/ASA, preheats, native heatsoak wrappers
```

* **Key Override Precedence (Last Writer Wins):**
  * `START_PRINT`, `_START_PRINT_BED_MESH`, `_START_PRINT_BEFORE_HEATING_BED`, `_START_PRINT_AFTER_HEATING_BED`, `_START_PRINT_AFTER_HEATING_EXTRUDER`: **100% Native RatOS 2.1.3** (all custom startup behavior routes through `_USER_START_PRINT*` hooks).
  * `_CHAMBER_HEATER_ON`: `RatOS/macros/chamber_heater.cfg` -> **`printer_custom/customutils.cfg` (active: direct closed-loop PID on `[heater_generic chamber_heater]` `PF7`, zero `+25°C` offset overshoot, preserves active bed target)**.
  * `_LOAD_RATOS_SKEW_PROFILE`: `RatOS/macros/util.cfg` -> **`printer_custom/customtuning.cfg` (active: honors one-shot `_SKEW_CTL.bypass_next_print` for zero-skew calibration prints and falls back cleanly before initial skew save)**.
  * `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION`: `rapido_uhf.cfg` -> **`printer_custom/rome.cfg` (active: `E-25 / E20 / E-35`)**.
  * `toolhead_filament_sensor.switch_pin`: `sensors/toolhead.cfg` (`^!PE14`) -> **`printer_custom/rome.cfg` (active: `^!PG14`)**.
  * `[extruder]` / `[tmc2209 extruder]`: `RatOS.cfg` -> `rome/extruder/base.cfg` + `orbiter_1004.cfg` -> **`customconfig.cfg` (`nozzle_diameter: 0.4`, `2000 mm`, `0.8 A`, `max_temp: 300`)** + **`printer.cfg` (PID)**.
  * `LOAD_FILAMENT`, `UNLOAD_FILAMENT`, `COLD_PULL`, `M600`, `T0..T3`: `RatOS.cfg` & `RatOS/macros/{load,unload}_filament.cfg` -> **`custommacros.cfg` & `rome.cfg` (active: cold-clickable Extruder card `LOAD_FILAMENT`/`UNLOAD_FILAMENT` modals referencing `printer.extruder.can_extrude`, rear-feeder unsync before `ROME_COLD_PULL`, front-park `M600`, live 3-state `T0..T3` certainty bar with idle confirmation popups and silent mid-print no-op)**.
  * `_END_PRINT_AFTER_HEATERS_OFF`: `RatOS/macros.cfg` -> **`customutils.cfg` (active: skips E-retraction when `toolhead_filament_sensor` is empty and prevents `E--2` when `end_print_retract_filament: 0`)**.
  * `[controller_fan controller_fan]`: `RatOS.cfg` (`PD12`) -> **`customconfig.cfg` (active: `!PD12`, `cycle_time: 0.00004` for 4-pin digital PWM)**.
* **`SAVE_CONFIG` Boundary (`printer.cfg` vs. `printer_custom/*.cfg`):**
  * **Zero overlaps and zero included-file locks:** `[input_shaper]` and PID keys for `[extruder]`, `[heater_bed]`, and `[heater_generic chamber_heater]` live in host-owned `printer.cfg` (only `[heater_generic Dryer_heater]` PID lives in `customconfig.cfg`), so `SHAPER_CALIBRATE`, `PID_CALIBRATE`, `BEACON_RATOS_CALIBRATE`, and `CALIBRATE_COMP_*` + `SAVE_CONFIG` all succeed natively.

---

## 3. BTT Octopus v1.1 Hardware Pin & Stepper Allocation

| Function / Object | Octopus Slot / Bus | Pins (`step` / `dir` / `en` / `uart` or I/O) | Defined In | Conflict / Coupling Notes |
| :--- | :--- | :--- | :--- | :--- |
| `stepper_x` | MOTOR 0 | `PF13` / `!PF12` (`!x_dir_pin`) / `!PF14` / `PC4`; endstop `PG6` | `RatOS.cfg`, `customconfig.cfg` | `run_current: 1.5`, `stealthchop_threshold: 0` |
| `stepper_y` | MOTOR 1 | `PG0` / `!PG1` (`!y_dir_pin`) / `!PF15` / `PD11`; endstop `PG9` | `RatOS.cfg`, `customconfig.cfg` | `run_current: 1.5`, `stealthchop_threshold: 0` |
| `extruder` (Toolhead Orbiter 2) | MOTOR 2 | `PF11` / `!PG3` (`!e_dir_pin`) / `!PG5` / `PC6` | `RatOS.cfg`, `customconfig.cfg` | `nozzle_diameter: 0.4` (Rapido UHF CHT), `run_current: 0.8`, `max_extrude_only_distance: 2000` |
| `rome_extruder_1` (Feeder 1) | MOTOR 3 | `PG4` / `PC1` / `!PA0` / `PC7` | `extruder_feeder.cfg` | `run_current: 0.7` |
| `rome_extruder_2` (Feeder 2) | MOTOR 4 | `PF9` / `PF10` / `!PG2` / `PF2` | `extruder_feeder.cfg` | `run_current: 0.7` |
| `rome_extruder_3` (Feeder 3) | MOTOR 5 (`z0_*`) | `PC13` / `PF0` / `!PF1` / `PE4` | `extruder_feeder.cfg` | Reuses RatOS default `stepper_z` slot; requires `customconfig.cfg` Z remap |
| `rome_extruder_4` (Feeder 4) | MOTOR 6 (`z1_*`) | `PE2` / `PE3` / `!PD4` / `PE1` | `extruder_feeder.cfg` | Reuses RatOS default `stepper_z1` slot; requires `customconfig.cfg` Z remap |
| *(Unused)* | MOTOR 7 (`z2_*`) | `PE6` / `PA14` / `PE0` / `PD3` | Freed by `customconfig.cfg` | RatOS default `stepper_z2` slot |
| `stepper_z` (Remapped) | EXP / SPI1 | `PA7` / `PB2` / `!PC15` / `PE13`; `probe:z_virtual_endstop` | `customconfig.cfg` | `stealthchop_threshold: 0`; `PA7` is `stepper_spi_mosi_pin` |
| `stepper_z1` (Remapped) | EXP | `PB1` / `PA4` / `!PE15` / `PE10` | `customconfig.cfg` | `stealthchop_threshold: 0` |
| `stepper_z2` (Remapped) | EXP / SPI1 | `PA6` / `PA5` / `!PE14` / `PE7` | `customconfig.cfg` | `stealthchop_threshold: 0`; `PE14` requires `rome.cfg` override on `toolhead_filament_sensor` |
| `feeder_3_filament_sensor` | MOTOR 2 diag (`e_diag`) | `^!PG10` | `extruder_feeder.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=3` |
| `feeder_4_filament_sensor` | MOTOR 3 diag | `^!PG11` | `extruder_feeder.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=4` |
| `feeder_1_filament_sensor` | MOTOR 4 diag | `^!PG12` | `extruder_feeder.cfg`, `rome.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=1` |
| `feeder_2_filament_sensor` | MOTOR 5 diag (`z0_diag`) | `^!PG13` | `extruder_feeder.cfg`, `rome.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=2` |
| `toolhead_filament_sensor` | MOTOR 6 diag (`z1_diag`) | `^!PG14` | `rome.cfg` (overrides `^!PE14`) | `pause_on_runout: False`, `event_delay: 0.1`; distinct from RatOS `toolhead_filament_sensor_t0` |
| `gcode_button my_gcode_button_high` | MOTOR 7 diag (`z2_diag`) | `!PG15` | `buttons.cfg` | `RESUME` when `paused`, `DRYING` when `standby`/`complete`/`cancelled` |
| `extruder` heater / thermistor | `HE0` / `T0` | `PA2` / `PF4` (`ATC Semitec 104GT-2`) | `RatOS.cfg`, `printer.cfg` | `max_temp: 300`, `min_extrude_temp: 170` |
| `heater_bed` heater / thermistor | `BED_OUT` / `TB` | `PA1` / `PF3` | `RatOS.cfg`, `printer.cfg` | PID stored in `printer.cfg` |
| `heater_generic chamber_heater` | `HE3` / `T3` | `PB11` / `PF7` (`ATC Semitec 104NT`) | `printer.cfg` | RatOS 2.1.3 aligned name; `gcode_id: chamber`, `max_power: 0.4`, `max_temp: 150`, direct chamber-air PID |
| `temperature_sensor chamber_heater_core` | `T2` | `PF6` (`ATC Semitec 104NT`) | `printer.cfg` | Heater block downstream of 130 mm radial fan (physical thermal cutout `S-01`) |
| `heater_generic Dryer_heater` | `FAN3` / `T1` | `PD13` / `PF5` (`Generic 3950`) | `customconfig.cfg` | `gcode_id: C`, `max_power: 0.20`, `max_temp: 75` |
| `fan` (Part cooling) | `FAN0` + enable | `!PA8` (`!fan_part_cooling_pin`), `enable_pin: PA3` | `RatOS.cfg`, `customconfig.cfg` | `cycle_time: 0.001`, `off_below: 0.20` |
| `heater_fan toolhead_cooling_fan` | `FAN1` | `PE5` | `RatOS.cfg` | Tied to `extruder` (`shutdown_speed: 1`) |
| `controller_fan controller_fan` | `FAN2` | `!PD12` (`cycle_time: 0.00004`) | `customconfig.cfg` | 4-pin digital PWM override (prevents inverted polarity from 2-pin `RatOS.cfg` default) |
| `heater_fan Dryer_fan` | `FAN4` | `!PD14` (`hardware_pwm: True`, 25 kHz) | `customconfig.cfg` | Tied to `Dryer_heater` (`heater_temp: 30.0`, `shutdown_speed: 1.0`) |
| `output_pin _fan_power_supply` | `FAN5` | `PD15` (`value: 1`, `shutdown_value: 1`) | `customconfig.cfg` | Always-on power rail; `shutdown_value: 1` powers `Dryer_fan` on MCU shutdown |
| `output_pin caselight` | `HE2` | `PB10` (`PWM: True`, `cycle_time: 0.010`, `value: 0.02`) | `customconfig.cfg` | 100 Hz flicker-free soft-PWM (10x lower MCU interrupt rate than 1 kHz); raised to `0.50` by `_USER_START_PRINT` |
| `resonance_tester` | Beacon USB | `accel_chip_x/y: beacon`, `200,200,20` | `customconfig.cfg` | Overrides missing `resonance_tester` on fresh `RatOS.cfg` |

---

## 4. `klipper_extra/rome.py` Module Map

Entry point: `load_config(config)` -> instantiates `class ROME(config)` for Klipper section `[rome]`.

* **Diagnostic flags:** `DEBUG_STATE`, `DEBUG_ACCEL`, `DEBUG_OOZE_EX`, `DEBUG_LOAD`, `DEBUG_SYNC`, `DEBUG_RUNOUT`, `DEBUG_UI` (`self.debug_ui`, toggleable via `ROME_UI_DEBUG ENABLE=0|1`, `[ROME-DBG-01..42]`), `DEBUG_SPOOL` & `DEBUG_PREFLIGHT` (`self.DEBUG_SPOOL` / `self.DEBUG_PREFLIGHT`, toggleable via `ROME_SPOOL_DEBUG ENABLE=0|1`, `[ROME-SPOOL-DBG-01..14]`); all faults unwrapped via `report_error`.
* **Adaptive Heat Soak `fork+exec` Deadlock Guard (`_install_adaptive_heat_soak_fork_guard()`):** Patches RatOS `beacon_adaptive_heat_soak.ThresholdPredictor.predict_threshold` in memory on `klippy:connect` (`[ROME-DBG-42]`) to use an in-memory `(csv_mtime, z, p)` cache + isolated `subprocess.Popen` (`fork+exec`, `OPENBLAS_NUM_THREADS=1`, 45 s bounded timeout, `printer.is_shutdown()` check) instead of raw `multiprocessing.Process` (`os.fork()` with unclosed `child_conn` + unbounded `parent_conn.recv()`), preventing main-reactor deadlocks without modifying RatOS git files.
* **Persistent Printer-Master Spool Palette & 3-State `T0..T3` UI Bar (`SPOOL_COLOR_PALETTE`, `compute_t_macro_visuals()`, `refresh_ui_tool_status()`):**
  * Curated 17-swatch filament palette with perceptual RGB snapping (`snap_color_to_palette()`), contrast text pairings (`#111827` dark text on White, Natural, Silver, Yellow, Amber, RatRig Lime, Cyan; `#ffffff` light text on Black, Charcoal, Red, Orange, Green, Blue, Navy, Purple, Magenta, Brown; `#52525b` border on Black/Charcoal/Navy), and `rome_spool_1..4` (`color_hex`, `color_name`, `material`, `temp`) persisted in `ratos-variables.cfg` and loaded on `klippy:ready`.
  * `UNKNOWN` (`toolhead_filament_sensor` triggered & `Selected_Filament <= 0`): `active = False` on `T0..T3`; `"ef4444"` red fault dots on populated lanes (`"f59e0b"` on empty lanes) without overwriting saved `rome_spool_1..4`, offering `Safe Lockstep Unload & Re-Park`.
  * `EMPTY` or `KNOWN` non-active lanes: `active = False`; tagged & rear sensor empty -> hollow-ring `<hex6>fe` (`rgba(...)` masked in `.theme/custom.css`); tagged & rear sensor triggered -> solid-dot `<hex6>`; untagged & rear sensor triggered -> `"22c55e"`; untagged & rear sensor empty -> `""` (`"f59e0b"` if manually motor-synced).
  * `KNOWN` active lane (`Selected_Filament` in `1..4` & `toolhead_filament_sensor` triggered): `T{Selected_Filament - 1}` sets `active = True` with `<hex6>` solid dot when rear sensor is triggered, `<hex6>fe` hollow ring if rear sensor ran out mid-bowden, or `"22c55e"` (orange full-button fallback in `.theme/custom.css`) when untagged.
  * Updated copy-on-write directly in Python memory on `klippy:ready` (+1.0 s / +3.0 s drift repair), all 5 filament switch callbacks, spool tag updates, and load/unload/select/home/change/reset transitions.
* **Interactive Insert/Load Modals, All-4-Lane Slicer Color Sync & Deadlock-Free `START_PRINT` Preflight Gate:**
  * `[rome]` options `auto_prompt_on_insert: 1` (opens non-blocking color/material/1-click-load modal after idle `F_INSERT`), `sync_all_slicer_colors: 1` (syncs & persists all 4 SuperSlicer filament colors and `FILAMENT_TYPE` across `rome_spool_1..4` from `EXTRUDER_COLORS`, `TOOL_COLORS`, SD header, or `.gcode` footer `; extruder_colour` / `; filament_colour` comments without color-mismatch popups), and `auto_adopt_untagged: 1` (snaps slicer `TOOL_COLORS[i]` & `FILAMENT_TYPE[i]` onto untagged used lanes when `sync_all_slicer_colors: 0`).
  * `ROME_PREFLIGHT_CHECK` runs first in `_USER_START_PRINT` **before** homing, bed heating, or chamber soaking; checks only used feeders (`TOOLS_USED` or `INITIAL_TOOL`) for missing filament (`filament_detected == False`) or polymer/temp (`>= 25°C`) mismatch (plus color mismatch only when `sync_all_slicer_colors: 0`), opening a Mainsail resolution modal (`Continue Anyway`, `Update Feeder Tag to Slicer & Start`, `Re-check Sensors & Start`, `Cancel / Open Spool Manager`) and aborting via `gcmd.error(...)` (`virtual_sdcard` stops and releases `gcode.mutex` cleanly).
* **Jinja / Moonraker `get_status()`:** Exposes `certainty`, `homed`, `paused`, `selected_filament`, `synced_feeders`, `tool_count`, `infinite_spool`, `runout_detected`, `heater_timed_out`, `saved_pause_extruder_temp`, `last_loaded_temp`, `configured_idle_timeout`, `mode`, `filament_changes`, `ooze_ex_active`, `preflight_paused`, `preflight_bypass_filename`, `auto_prompt_on_insert`, `auto_adopt_untagged`, `sync_all_slicer_colors`, `spools`, `t_macros`, `live_t_macros`, and `debug` (`printer.rome`).
* **Bounded loop caps:** `MAX_CAN_HOME_CLEAR_STEPS` (150), `MAX_MANUAL_LOAD_STEPS` (60), `MAX_MANUAL_UNLOAD_STEPS` (120), `MAX_Y_SENSOR_CLEAR_STEPS` (120).
* **Event Handlers, Timers & State Safety:**
  * `klippy:connect` -> `execute_handle_connect()` (loads persisted `rome_last_loaded_temp` from `ratos-variables.cfg` and `configured_idle_timeout = 21600`)
  * `klippy:ready` -> `execute_handle_ready()`: wraps `CANCEL_PRINT` (resets ROME print state & restores `SET_IDLE_TIMEOUT`) and `RESUME` (clears `Paused`, disarms `heater_timeout`, restores `SET_IDLE_TIMEOUT`, reheats to `saved_pause_extruder_temp` whenever `cur_target < restore_temp`, delegates to RatOS `RESUME`).
  * `enable_heater_timeout()` / `disable_heater_timeout()` / `execute_heater_timeout()` / `_resolve_active_extrude_temp()`: preserves high-temp print targets (e.g. `265°C` ASA) across pause timeout, `F_INSERT`, `load_tool`, and `RESUME`, and persists `rome_last_loaded_temp`.
  * `_restore_toolchange_gcode_state()`: restores `ROME_TOOLCHANGE_state` (`MOVE=0`) + `G92 E0` after `change_tool` so user `M220` speed-factor overrides survive `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION`'s `M220 S100`.
* **RatOS 2.1.3 `cmd_ROME_END_PRINT` Integration:**
  * Clears `START_PRINT.is_printing_gcode = False` first (so `SET_HEATER_TEMPERATURE HEATER=extruder TARGET=5` after `M18` never triggers RatOS 2.1.3's `_BEACON_SET_NOZZLE_TEMP_OFFSET` `MOVE=1` on unhomed steppers), runs `_END_PRINT_BEFORE_HEATERS_OFF`, lifts Z by up to `20 mm`, parks via `_END_PRINT_PARK`, unloads & uncaches `1..tool_count`, runs `M107`, resets `_CHAMBER_HEATER_ON.chamber_temp = 0`, `SET_SKEW CLEAR=1`, `RESET_NAMED_OFFSET EVENT="end_print"`, restores `"start_print"` toolhead limits if cached, and starts `gradual_cooldown`.
* **Registered G-Code Commands (41):** `HOME_ROME`, `LOAD_TOOL`, `SELECT_TOOL` (blocks `TOOL=-1` unless `ALL=1`), `UNLOAD_TOOL`, `EJECT_TOOL`, `CHANGE_TOOL`, `ROME_START_PRINT`, `ROME_END_PRINT`, `ROME_INSERT_GCODE`, `ROME_RUNOUT_GCODE`, `LOAD_FILAMENTS`, `Z_HOME_TEST`, `F_RUNOUT`, `F_INSERT`, `UNLOAD_ALL`, `_SET_INFINITE_SPOOL`, `ROME_INIT_PRINT`, `ROME_CANCEL_PRINT`, `ROME_SET_WIPE_TOWER`, `ROME_RESUME`, `ROME_STATUS`, `_ROME_BOWDEN_TEST` (`ROME_BOWDEN_TEST`), `ROME_UI_CLICK_TOOL`, `ROME_UI_LOAD_PROMPT`, `ROME_UI_UNLOAD_PROMPT`, `ROME_UI_CLOSE_PROMPT`, `_ROME_UI_EXEC`, `ROME_INSERT_FILAMENT`, `ROME_UI_DEBUG`, `ROME_UI_STATUS`, `ROME_SET_SPOOL`, `ROME_CLEAR_SPOOL`, `ROME_SPOOL_MANAGER`, `ROME_SPOOL_STATUS`, `ROME_SPOOL_DEBUG`, `_ROME_SPOOL_PROMPT_ACTION`, `_ROME_SPOOL_TAG_PROMPT`, `ROME_PREFLIGHT_CHECK`, `ROME_PREFLIGHT_RECHECK`, `ROME_PREFLIGHT_DEBUG`, `ROME_PREFLIGHT_STATUS`.

### 4B. `klipper_extra/pid_profiles.py` Module Map

Entry point: `load_config(config)` -> instantiates `class PIDProfiles(config)` for Klipper section `[pid_profiles]` (`customtuning.cfg`).

* **Diagnostic flag:** `DEBUG_pid_profiles` (`self.debug_enabled`, live-toggleable via `PID_PROFILE_DEBUG ENABLE=0|1`; `[PID-DBG-01..13]` via `gcode.respond_info`; faults unwrapped via `report_error`).
* **Jinja / Moonraker `get_status()`:** Exposes `active_profile`, `kp`, `ki`, `kd`, `baseline_pid`, `profile_count`, `toolchange_armed`, `switch_on_toolchange`, and `debug_enabled` (`printer.pid_profiles`).
* **Bumpless `ControlPID` Switcher & Direct `ControlAutoTune`:**
  * Verifies `heater.control` is `ControlPID` and mutates `Kp`, `Ki`, `Kd`, `temp_integ_max`, and rescaled `prev_temp_integ = clamp(old_i_pwm / new_Ki, 0, temp_integ_max)` strictly under `with heater.lock:`.
  * Runs `pid_calibrate.ControlAutoTune` directly at `(200, 200, Z=5.0 mm)` after plateau-guarded bed + chamber stabilization (`CHAMBER_TOLERANCE=2.0`, `CHAMBER_MAX_WAIT=2700`), persisting `%`-free `pid_prof_<slug>` lines atomically to `ratos-variables.cfg` without dirtying Klipper `SAVE_CONFIG`.
* **Weighted 4D/3D Matcher & Toolchange Gate:**
  * Distance across `(F_eff, T_ext, T_chm, T_bed)` (`weights: 1.00, 0.85, 0.35, 0.15`; `scales: 25%, 20C, 15C, 30C`), clamping `0 < fan < 20%` to `0%` (`[fan] off_below: 0.20`) and projecting to 3D (`w_fan = 0.0`) when `FAN_PCT` is omitted.
  * `toolchange_armed` stays `False` from `PID_PROFILE_INIT_PRINT` (`_USER_START_PRINT`) until `PID_PROFILE_APPLY_TOOL ARM=1` (`_USER_END_START_PRINT`), preventing premature switches during `150°C` Beacon probing or pre-prime `LOAD_TOOL`.
* **Registered G-Code Commands:** `CALIBRATE_PID_PROFILE`, `SELECT_PID_PROFILE`, `PID_PROFILE_INIT_PRINT`, `PID_PROFILE_APPLY_TOOL`, `PID_PROFILE_RESET`, `_LIST_PID_PROFILES` (`LIST_PID_PROFILES`), `_PID_PROFILE_STATUS` (`PID_PROFILE_STATUS`), `PID_PROFILE_DEBUG`, `SAVE_PID_PROFILE`, `DELETE_PID_PROFILE`.

### 4C. `klipper_extra/save_guard.py` Module Map

Entry point: `load_config(config)` -> instantiates `class SaveGuard(config)` for Klipper section `[save_guard]` (`customtuning.cfg`).

* **Diagnostic flag:** `DEBUG_save_guard` (`self.debug_enabled`, live-toggleable via `SAVE_GUARD_DEBUG ENABLE=0|1`; `[SAVE-DBG-01..12]` via `gcode.respond_info`; faults unwrapped via `report_error`).
* **Jinja / Moonraker `get_status()`:** Exposes `state`, `auto_save_armed`, `is_cancelling`, `last_print_cancelled`, `cooldown_active`, `countdown_remaining`, `meaningful_pending`, `transient_pending`, `meaningful_count`, and `debug_enabled` (`printer.save_guard`).
* **Python `klippy:ready` Command Wrappers & Transient Filter:**
  * Wraps `Z_OFFSET_APPLY_PROBE` (delegates to `[beacon_user_z_offset]` first so `CLEAR=1` works without `rename_existing` collisions, then opens mid-print `Auto-Save After Cooldown` modal) and `CANCEL_PRINT` (disarms `auto_save_armed` before/after RatOS `END_PRINT`, preserves active manual/timed `Dryer_heater`, and warns on unsaved cancelled changes).
  * Ignores per-print transients (`bed_mesh ratos` and `START_PRINT`-generated `beacon model default`) while catching real changes (`beacon_user_z_offset`, `beacon`, heater PID, `input_shaper`, `skew_correction *`, `bed_mesh comp_*`, or idle-calibrated `beacon model default`).
* **Non-Blocking Thermal Wait, Safety Guards & 60 s Countdown:**
  * Polls via non-blocking 15 s reactor timer until `extruder.temperature < 50.0°C` and `heater_bed.temperature <= 45.0°C` so `SAVE_CONFIG` never resets the MCU while `PE5` (`toolhead_cooling_fan`) is cooling the Rapido UHF heatbreak.
  * Blocks auto-save (falling back to persistent `CONSOLE_ECHO` + manual reminder modal) if busy, cancelled, `Dryer_heater.target > 0` / `_DRYER_CTL.active`, print heaters active, or `toolhead_filament_sensor` triggered; strips transient `BED_MESH_PROFILE REMOVE="ratos"` right before `SAVE_CONFIG`.
* **Registered G-Code Commands:** `_AUTO_SAVE_AFTER_PRINT` (`AUTO_SAVE_AFTER_PRINT`), `SAVE_GUARD_CHECK`, `SAVE_GUARD_INIT_PRINT`, `SAVE_GUARD_NOTE_END`, `_SAVE_GUARD_EXEC`, `SAVE_GUARD_STATUS`, `SAVE_GUARD_DEBUG`.

---

## 5. Macro & Variable Cross-Reference

Tags: **`ROME-Only`**, **`Shared`**, **`Printer-Only`**.

| Symbol / Variable | Tag | Defined / Overridden In | Callers / Consumers |
| :--- | :--- | :--- | :--- |
| `ROME_LOAD_TOOL`, `ROME_UNLOAD_TOOL`, `ROME_UNLOAD_ALL`, `ROME_SELECT_TOOL` (`TOOL=0`), `ROME_EJECT_TOOL` (`TOOL=1`), `PAUSE_ROME`, `RESUME_ROME`, `LOAD_ALL_FILAMENTS`, `SET_INFINITE_SPOOL` | `ROME-Only` | `rome/base/macros.cfg` | Mainsail UI; `ROME_LOAD_TOOL` called by `TIP_FORMING`; `ROME_UNLOAD_ALL` called by `_USER_END_PRINT_BEFORE_HEATERS_OFF`, `_RECOVER_LEFTOVER_FILAMENT_BEFORE_PROBING`, `CLEAN_NOZZLE_BAKEOUT`, `UNLOAD_FILAMENT` |
| `T0`, `T1`, `T2`, `T3`, `M600` | `Shared` | `printer_custom/rome.cfg` (and template `klipper_macro/rome.cfg`) | Live 3-state ROME `T0..T3` status pills (`variable_active`, `variable_color`); silent no-op while `START_PRINT.is_printing_gcode` is True, opens `ROME_UI_CLICK_TOOL` confirmation modal when idle/paused; `M600` parks via `_PAUSE_ROME` |
| `LOAD_FILAMENT`, `UNLOAD_FILAMENT`, `COLD_PULL`, `ROME_COLD_PULL`, `_ROME_COLD_PULL_EXEC` | `Shared` | `printer_custom/custommacros.cfg` | Extruder panel `LOAD_FILAMENT`/`UNLOAD_FILAMENT` reference `printer.extruder.can_extrude` (clickable cold -> `ROME_UI_LOAD_PROMPT` / `ROME_UI_UNLOAD_PROMPT`); `ROME_COLD_PULL` unsyncs `SELECT_TOOL TOOL=0` & checks `motion_queue` |
| `_SELECT_EXTRUDER`, `_EXTRUDER_SELECTED`, `_CONTINUE_PRINTING`, `_EXTRUDER_ERROR` | `Shared` / `ROME-Only` | `rome/base/macros.cfg` -> `printer_custom/rome.cfg` | `rome.py`; `_EXTRUDER_SELECTED` calls `PID_PROFILE_APPLY_TOOL FEEDER=... FROM_TOOLCHANGE=1` when `toolchange_armed` |
| `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION` | `ROME-Only` | `rapido_uhf.cfg` -> `printer_custom/rome.cfg` (active) | `rome.py` (`unload_filament_from_nozzle_to_parking_position`) |
| `_PAUSE_ROME`, `_RESUME_ROME`, `_AUTOLOAD_RESUME_AFTER_INSERT`, `_INFINITE_RESUME_AFTER_SWAP` | `Shared` | `rome/base/macros.cfg` | `rome.py`, UI buttons; delegates to RatOS 2.1.3 `PAUSE RUNOUT=True` / `RESUME` |
| `_USER_START_PRINT` | `Shared` | `printer_custom/customutils.cfg` | RatOS 2.1.3 `START_PRINT`; runs deadlock-free `ROME_PREFLIGHT_CHECK` FIRST before homing/heating, cancels `gradual_cooldown`, `SAVE_GUARD_INIT_PRINT`, `SET_PA`, `RatOS.relative_extrusion=True`, `ROME_INIT_PRINT`, `PID_PROFILE_INIT_PRINT`, quiet preflight `SELECT_BEACON_COMPENSATION_PROFILE` |
| `_USER_START_PRINT_BEFORE_HOMING` | `Shared` | `printer_custom/customutils.cfg` | RatOS 2.1.3 `START_PRINT`; reconciles `T0..T3` (`ROME_SPOOL_STATUS QUIET=1`), runs `SELECT_BEACON_COMPENSATION_PROFILE` (console log), and preheats `extruder=5`, `heater_bed`, `chamber_heater` |
| `_USER_START_PRINT_AFTER_HEATING_BED`, `_RECOVER_LEFTOVER_FILAMENT_BEFORE_PROBING`, `_VERIFY_TOOLHEAD_CLEAR_BEFORE_PROBING` | `Shared` | `printer_custom/customutils.cfg` | RatOS 2.1.3 `START_PRINT` (post-`MAYBE_HOME`, pre-`150°C` Beacon True-Zero); auto-unloads leftover cold-cancelled filament at `max(first_layer_temp, rome_last_loaded_temp, 245)` and cools back to `150°C`, then verifies `chamber_heater` |
| `SYSTEM_STATUS`, `CLEAN_NOZZLE_BAKEOUT`, `ROME_BOWDEN_TEST`, `AUTO_SAVE_AFTER_PRINT` | `Shared` / `Printer-Only` | `printer_custom/customtuning.cfg` | Mainsail `Beacon & Heat Soak` (`SYSTEM_STATUS`, `AUTO_SAVE_AFTER_PRINT`), `Thermal & Extruder Tuning` (`CLEAN_NOZZLE_BAKEOUT`), and console/ROME cold 4-feeder bowden-to-sensor travel check (`ROME_BOWDEN_TEST`) |
| `_USER_START_PRINT_AFTER_HEATING_EXTRUDER` | `Shared` | `printer_custom/customutils.cfg` | RatOS 2.1.3 `START_PRINT`; parses `INITIAL_TOOL`/`TOOL` & `EXTRUDER_TEMP`, calls `LOAD_TOOL` before native `_PRIME` (`PRIME_BLOB`) |
| `_USER_END_START_PRINT`, `_USER_END_PRINT_FINISHED` | `Shared` | `printer_custom/customutils.cfg` | RatOS 2.1.3 `START_PRINT` / `END_PRINT`; `_SKEW_ON_START_PRINT_END` + `PID_PROFILE_APPLY_TOOL ARM=1` at start end; `_SKEW_RESET_BYPASS_AFTER_PRINT` + `PID_PROFILE_RESET QUIET=1` at print end |
| `CALIBRATE_PID_LADDER`, `CALIBRATE_PID_CUSTOM`, `LIST_PID_PROFILES`, `PID_PROFILE_STATUS` | `Printer-Only` | `printer_custom/customtuning.cfg` | Mainsail `Thermal & Extruder Tuning` panel; 4-point monotonic upward `PLA 215/50% -> PETG 245/40% -> ASA 265/0% -> ASA 265/25%` runtime PID ladder (50% PLA cap for 4028 blower), single-point custom autotune, and live `ControlPID` inspection |
| `_USER_END_PRINT_BEFORE_HEATERS_OFF` | `Shared` | `printer_custom/customutils.cfg` | RatOS 2.1.3 `END_PRINT`; unloads active ROME filament via `ROME_UNLOAD_ALL` if native `END_PRINT` is used |
| `TUNE_PID_HOTEND`, `TUNE_PID_BED`, `TUNE_PID_CHAMBER`, `TUNE_EXTRUDER_100` | `Shared` / `Printer-Only` | `printer_custom/customtuning.cfg` | Mainsail `Thermal & Extruder Tuning` panel; `TUNE_EXTRUDER_100` supports `FEEDER=0` (toolhead-only) or `FEEDER=1..4` ROME sync |
| `CALIBRATE_COMP_CUSTOM`, `TUNE_BEACON_INITIAL`, `TUNE_NOZZLE_EXPANSION`, `LIST_COMP_PROFILES` | `Printer-Only` | `printer_custom/customtuning.cfg` | Mainsail `Beacon & Heat Soak` panel; custom paired `comp_<bed>_<chamber>` builder, clean-nozzle guarded initial/expansion calibration, nearest-neighbor preview |
| `TUNE_INPUT_SHAPER`, `APPLY_INPUT_SHAPER`, `TUNE_BELT_TENSION` | `Printer-Only` | `printer_custom/customtuning.cfg` | Mainsail `Input Shaper & Belts` panel; wraps `GENERATE_SHAPER_GRAPHS`, `SHAPER_CALIBRATE` + `SAVE_CONFIG`, and `MEASURE_COREXY_BELT_TENSION` |
| `SKEW_BYPASS_NEXT_PRINT`, `SKEW_RESTORE`, `SKEW_STATUS`, `SKEW_SAVE_MEASURED`, `_LOAD_RATOS_SKEW_PROFILE`, `_SKEW_CTL`, `_SKEW_INIT` | `Shared` / `Printer-Only` | `printer_custom/customtuning.cfg` | Mainsail `Skew Calibration` panel + `START_PRINT`/`END_PRINT`/`CANCEL_PRINT`/`ROME_END_PRINT`; one-shot zero-skew calibration bypass & `AC/BD/AD` profile saver |
| `_CHAMBER_HEATER_ON` | `Printer-Only` | `RatOS/macros/chamber_heater.cfg` -> `printer_custom/customutils.cfg` | `START_PRINT`, `BEACON_CREATE_SCAN_COMPENSATION_MESH`, `BEACON_FINAL_CALIBRATION`, `CHAMBER_HEATER_ON`; direct closed-loop PID on `chamber_heater` |
| `SELECT_BEACON_COMPENSATION_PROFILE` | `Printer-Only` | `printer_custom/custombeacon.cfg` | `_USER_START_PRINT`, `_USER_START_PRINT_BEFORE_HOMING`, `ASA/PLA_PREHEAT`, `SETBEACON_AUTO`; nearest-neighbor `(bed, chamber)` selector with fresh-card empty-mesh guard |
| `CALIBRATE_COMP_PLA`, `CALIBRATE_COMP_PETG`, `CALIBRATE_COMP_ASA`, `_CALIBRATE_BEACON_COMP_PAIR` | `Printer-Only` | `printer_custom/custombeacon.cfg` | One-click Mainsail calibration buttons (`USE_ADAPTIVE_HEATSOAK` + `BEACON_CREATE_SCAN_COMPENSATION_MESH` -> `comp_55_30`, `comp_80_40`, `comp_110_55`) |
| `Adaptive_Soak`, `Reset_Heatsoak`, `No_Soak`, `Soak_60`, `Set_Heatsoak`, `Yes/No_Extruder_Soak` | `Printer-Only` | `printer_custom/custombeacon.cfg` | Wraps RatOS 2.1.3 native `USE_ADAPTIVE_HEATSOAK`, `RESET_HEATSOAK_SETTINGS`, `USE_NO_HEATSOAK`, `USE_FIXED_HEATSOAK`, `HEATSOAK_SETTINGS` |
| `SETBEACON_PLA/PETG/ASA/AUTO`, `GETBEACON`, `SCANBEACON_PLA/ASA`, `ASA_PREHEAT`, `PLA_PREHEAT` | `Printer-Only` | `printer_custom/custombeacon.cfg` | Manual profile selection, inspection, and preheat presets (`chamber_heater`) |
| `SET_PA`, `TIP_FORMING`, `DUMP_VARIABLES` | `Shared` / `Printer-Only` | `printer_custom/custommacros.cfg` | `_USER_START_PRINT` & slicer (`SET_PA`), manual tip tuning (`TIP_FORMING` with `chamber_heater`), console debug |
| `[delayed_gcode gradual_cooldown]`, `DELAYED_COOLDOWN`, `stop_gradual`, `COOLDOWN_STATUS`, `COOLDOWN_DEBUG`, `_COOLDOWN_SHUTDOWN_PRINT_HEATERS`, `DRYING`, `HEAT_AND_WAIT`, `TURN_OFF_HEATERS_CUSTOM` | `Shared` / `Printer-Only` | `printer_custom/customutils.cfg` | `ROME_END_PRINT`, `CALIBRATE_PID_PROFILE`, `buttons.cfg` (`!PG15` -> `DRYING`), UI; two-stage sequential cooldown (`STAGE_1_BED` cools bed `-> 45°C` while holding `chamber_heater`, `STAGE_2_CHAMBER` cools chamber `-> 30°C` at `0.5°C/40s` and zeroes bed once `next_chm <= 45°C`), preserves manual/timed `Dryer_heater`, sets `_PI_COOLING_WATCHDOG.keepalive_active=True`, and triggers `SAVE_GUARD_CHECK` |
| `_PI_COOLING_WATCHDOG`, `[delayed_gcode _pi_cooling_watchdog]`, `COOLING_WATCHDOG_STATUS`, `COOLING_WATCHDOG_DEBUG` | `Printer-Only` | `printer_custom/customutils.cfg` | 20 s idle-only dual-sensor watchdog (`raspberry_pi` + `Octopus_V1.1_F446`); triggers `extruder=5°C` (`keepalive_active=True`) when either `>50°C`, clears `0°C` only when both `<40°C`, clean handoff when busy or target != `5°C` |

---

## 6. Post-Deploy Calibration Checklist (Fresh RatOS 2.1.3 SD Card)

1. **Bootstrap Pi (`pi@192.168.0.52`):**
   - Clone `~/rome` on branch `ratos-2.1` and run `bash ~/rome/scripts/bootstrap_pi_host.sh` once (creates timestamped `.bak` backups of local `printer.cfg` & `moonraker.conf`, merges `[include customconfig.cfg]`, `[include custombeacon.cfg]`, `[input_shaper]`, PID, `[heater_generic chamber_heater]`, `[idle_timeout]`, `[file_manager]`, and `[update_manager rome]`, and runs `install.sh`).
   - From Windows PowerShell, run `.\rome\scripts\push_mainsail_ui.ps1 -PiHost "192.168.0.52"` to restore the full saved Mainsail UI layout when `reference/mainsail_ui_state.json` exists (or add `-GroupsOnly` on an already-arranged Pi to non-destructively update only the 4 tuning macro groups and hide Extruder PA / Firmware Retraction controls).
2. **Initial Beacon Contact & Thermal Expansion Calibration (Clean Cold Nozzle, Unloaded):**
   - Run `BEACON_RATOS_CALIBRATE BED_TEMP=85 CHAMBER_TEMP=0` to create `[beacon model default]`, verify `BEACON_POKE_TEST`, and store `nozzle_expansion_coefficient_t0` in `ratos-variables.cfg`.
3. **Build Paired Bed + Chamber Compensation Library (One-Click Mainsail Buttons):**
   - Run `CALIBRATE_COMP_PLA` (PLA / TPU: `55°C` bed, `30°C` chamber -> saves `comp_55_30`).
   - Run `CALIBRATE_COMP_PETG` (PETG / Nylon: `80°C` bed, `40°C` chamber -> saves `comp_80_40`).
   - Run `CALIBRATE_COMP_ASA` (ABS / ASA / PC: `110°C` bed, `55°C` chamber -> saves `comp_110_55`).
4. **Build Multi-Profile Hotend PID Ladder & Optional Skew / Resonance Verification:**
   - Unload filament (`ROME_UNLOAD_ALL`) and click `CALIBRATE_PID_LADDER` in Mainsail (`PLA 215/50% -> PETG 245/40% -> ASA 265/0% -> ASA 265/25%`, 50% PLA fan cap for the 4028 part-cooling blower, saved directly to `ratos-variables.cfg` with zero Klipper restarts).
   - Re-verify or save `[skew_correction vcore_skew]` (`SKEW_BYPASS_NEXT_PRINT` + `SKEW_SAVE_MEASURED`) and `APPLY_INPUT_SHAPER` if mechanics changed.
5. **Sync Calibration & Mainsail UI State Back to Git:**
   - Double-click `rome\scripts\sync_from_pi.cmd` (or run `.\rome\scripts\pull_calibration.ps1 -AutoPush`) to pull `printer.cfg`, `moonraker.conf`, `ratos-variables.cfg`, and cleaned `mainsail_ui_state.json`, commit `reference/` only, and push straight to GitHub (`origin/ratos-2.1`).
