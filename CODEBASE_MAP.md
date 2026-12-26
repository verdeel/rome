# ROME & V-Core 3.1 (400) Codebase Map

High-density architecture reference for the unified `rome/` repository (V-Core 3.1 400 + BTT Octopus v1.1 F446 + Beacon + 4-feeder ROME). Keep synchronized with code, macro, pin, or hook changes per `rome/AGENTS.md`.

---

## 1. Repository vs. Live Printer Layout & Two-Way File Ownership

Default live printer SSH host: `pi@192.168.0.52` (`~/printer_data/config/` and `~/rome/`).
Moonraker tracks `~/rome` (`origin: https://github.com/verdeel/rome.git`, branch `main`, `install_script: install.sh`, `managed_services: klipper`).

### Two-Way Ownership Boundaries
1. **IDE-Owned (`Visual Studio -> GitHub -> Pi via symlinks`):**
   `klipper_extra/rome.py`, `klipper_macro/`, `printer_custom/`, `install.sh`, and `scripts/` (`.gitattributes` enforces LF on `*.sh`). Edited in Visual Studio and deployed to `pi@192.168.0.52` via Mainsail Update Manager or `bash ~/rome/scripts/switch_branch.sh [branch]`. Before replacing any local non-symlink file in `~/printer_data/config/` (or `~/printer_data/config/rome/{extruder_feeder,mmu_splitter}.cfg`), `install.sh` copies it **once** into `~/printer_data/config/pre_git_backup/`.
2. **Host-Owned (`Pi pi@192.168.0.52 -> GitHub via scripts/pull_calibration.ps1`):**
   `printer.cfg`, `ratos-variables.cfg` (optional on RC3, present on RatOS 2.1.0+), and `moonraker.conf`. Kept as regular local files in `~/printer_data/config/` so Klipper `SAVE_CONFIG` and RatOS runtime calibration writes never break symlinks or dirty `~/rome`. Auto-calibrated values (PID, `input_shaper`, Beacon offsets and meshes) stay in `printer.cfg` rather than being duplicated in `printer_custom/`. Pulled into `rome/reference/` from Windows via `.\rome\scripts\pull_calibration.ps1` (default `-PiHost "pi@192.168.0.52"`) and reviewed in Visual Studio Git Changes before committing.
3. **Upstream Reference Snapshots (Read-Only Workspace Baselines):**
   Workspace directories outside `rome/` — `rc3_snapshot_ref/config/` and future `ratos_2_1_ref/` — are strictly read-only baselines for diffing RatOS upgrades.

| Repository Source (`rome/`) | Live Printer Target (`~/...`) | Ownership & Sync Mode | Notes |
| :--- | :--- | :--- | :--- |
| `klipper_extra/rome.py` | `klipper/klippy/extras/rome.py` | IDE-owned (`ln -sf` symlink) | Klipper `[rome]` Python extra module |
| `printer_custom/customconfig.cfg` | `printer_data/config/customconfig.cfg` | IDE-owned (`ln -sf`, backup once) | RatOS vars, Z-remap, dryer, forked `START_PRINT`/`_START_PRINT_BED_MESH` |
| `printer_custom/custommacros.cfg` | `printer_data/config/custommacros.cfg` | IDE-owned (`ln -sf`, backup once) | `SET_PA` (baseline + filament PA sync), `DUMP_VARIABLES`, `TIP_FORMING` |
| `printer_custom/customutils.cfg` | `printer_data/config/customutils.cfg` | IDE-owned (`ln -sf`, backup once) | `_USER_START_PRINT*`, chamber hooks, `DRYING`, `gradual_cooldown`, `_pi_cooling_watchdog` |
| `printer_custom/custombeacon.cfg` | `printer_data/config/custombeacon.cfg` | IDE-owned (`ln -sf`, backup once) | Beacon scan/profile helpers, `ASA/PLA_PREHEAT`, heatsoak toggles |
| `printer_custom/buttons.cfg` | `printer_data/config/buttons.cfg` | IDE-owned (`ln -sf`, backup once) | Physical `gcode_button` on `!PG15` (`RESUME` when paused, `DRYING` when idle) |
| `printer_custom/rome.cfg` | `printer_data/config/rome.cfg` | IDE-owned (`ln -sf`, backup once) | Active ROME overrides (F1/F2/toolhead sensors, hooks, unload, `[rome]` incl. `wipe_tower_acceleration: 10000`) |
| `printer_custom/crowsnest.conf` | `printer_data/config/crowsnest.conf` | IDE-owned (`ln -sf`, backup once) | Webcam daemon config (`log_level: quiet`, `delete_log: true`); restarts `crowsnest` |
| `klipper_macro/extruder_feeder.cfg` | `printer_data/config/rome/extruder_feeder.cfg` | IDE-owned (`ln -sf`, backup once) | Active 4-feeder setup (`tool_count: 4`, feeders 1–4, F1–F4 sensors) |
| `klipper_macro/mmu_splitter.cfg` | `printer_data/config/rome/mmu_splitter.cfg` | IDE-owned (`ln -sf`, backup once) | Inactive MMU splitter mode (`tool_count: 5`, `rome_setup: 1`) |
| `klipper_macro/base/{config,macros}.cfg` | `printer_data/config/rome/base/` | IDE-owned (`ln -sf` symlink) | `[rome]` base defaults + UI/RatOS/pause/notification macros |
| `klipper_macro/extruder/{base,orbiter_504,orbiter_1004}.cfg` | `printer_data/config/rome/extruder/` | IDE-owned (`ln -sf` symlink) | Toolhead `[extruder]` limits + TMC2209 current |
| `klipper_macro/feeder/feeder_{1,2}_orbiter_{504,1004}.cfg` | `printer_data/config/rome/feeder/` | IDE-owned (`ln -sf` symlink) | Base F1/F2 stepper defs (overridden in `extruder_feeder.cfg`) |
| `klipper_macro/hotends/{chc_pro,rapido_hf,rapido_uhf}.cfg` | `printer_data/config/rome/hotends/` | IDE-owned (`ln -sf` symlink) | Hotend unload sequences & distances |
| `klipper_macro/mmu/{idler,pulley}.cfg` | `printer_data/config/rome/mmu/` | IDE-owned (`ln -sf` symlink) | Unused unless `mmu_splitter.cfg` is enabled |
| `klipper_macro/sensors/{toolhead,f1,f2,y1,y2}.cfg` | `printer_data/config/rome/sensors/` | IDE-owned (`ln -sf` symlink) | Default sensor pins (`toolhead.cfg` overridden by `rome.cfg`) |
| `klipper_macro/rome.cfg` | *(template only — not deployed)* | IDE-owned (not linked) | Reconciled fallback template; live `rome.cfg` comes from `printer_custom/` |
| `install.sh` | `rome/install.sh` | IDE-owned (LF bash) | Backs up non-symlink files once, refreshes symlinks, restarts `klipper`/`crowsnest` |
| `scripts/switch_branch.sh` | `rome/scripts/switch_branch.sh` | IDE-owned (LF bash) | Verifies clean `~/rome`, fetches/checks out branch, fast-forwards, runs `install.sh` |
| `scripts/pull_calibration.ps1` | *(run on Windows workstation)* | IDE-owned (PowerShell) | Pulls host-owned files from `pi@192.168.0.52` into `rome/reference/` via `scp` |
| `reference/printer.cfg` | `printer_data/config/printer.cfg` *(local)* | Host-owned (`scp` pull) | Bootstrap includes + `SAVE_CONFIG`; kept local on Pi so `SAVE_CONFIG` stays writable |
| `reference/moonraker.conf` | `printer_data/config/moonraker.conf` *(local)* | Host-owned (`scp` pull) | `[update_manager rome]`, `enable_object_processing: True`, RFC 1918 LAN CIDRs |
| `reference/ratos-variables.cfg` *(when present)* | `printer_data/config/ratos-variables.cfg` *(local)* | Host-owned (`scp` pull, optional) | RatOS runtime calibration variables (absent on RC3; pulled automatically on 2.1.0+) |

---

## 2. Klipper `[include ...]` Load & Override Chain

Klipper parses sections top-to-bottom; later definitions merge with or overwrite earlier ones.

```text
printer.cfg
├── RatOS.cfg                                     # Generated by RatOS Configurator (BTT Octopus v1.1 + V-Core 3 400 + Beacon)
│   ├── RatOS/boards/rpi/config.cfg
│   ├── RatOS/homing.cfg
│   ├── RatOS/macros.cfg                          # Core RatOS START_PRINT, PAUSE/RESUME (PAUSE_BASE/RESUME_BASE), END_PRINT
│   ├── RatOS/shell-macros.cfg
│   ├── RatOS/printers/v-core-3/{v-core-3,macros,400}.cfg
│   └── RatOS/z-probe/beacon.cfg
├── customconfig.cfg                              # RatOS vars (default Contact_110_50_C), Z-stepper remapping, dryer, forked START_PRINT/_START_PRINT_BED_MESH
│   ├── custommacros.cfg                          # SET_PA, DUMP_VARIABLES, TIP_FORMING (shadowed unload macro commented out)
│   ├── customutils.cfg                           # _USER_START_PRINT*, _START_PRINT_BEFORE_HEATING_BED, _START_PRINT_HEAT_CHAMBER, DRYING, gradual_cooldown, _pi_cooling_watchdog
│   ├── buttons.cfg                               # Physical button on !PG15
│   └── rome.cfg                                  # Local ROME overrides (F1/F2/toolhead sensors, silenced hooks, active unload macro, [rome] distances)
│       ├── rome/extruder_feeder.cfg              # (rome/mmu_splitter.cfg & hotends/* commented out)
│       │   ├── sensors/toolhead.cfg              # Sets switch_pin: ^!PE14 (MUST be overridden by rome.cfg -> ^!PG14)
│       │   ├── base/config.cfg                   # Default [rome] parameters
│       │   ├── base/macros.cfg                   # UI wrappers, _START_PRINT_AFTER_HEATING_EXTRUDER override, _PAUSE_ROME/_RESUME_ROME, hooks
│       │   ├── extruder/orbiter_1004.cfg         # -> includes extruder/base.cfg (max_extrude_only_distance: 1500, run_current: 0.85)
│       │   ├── feeder/feeder_1_orbiter_1004.cfg  # Overridden below in extruder_feeder.cfg (dir_pin: PC1, run_current: 0.7)
│       │   └── feeder/feeder_2_orbiter_1004.cfg  # Overridden below in extruder_feeder.cfg (dir_pin: PF10, run_current: 0.7)
│       └── rome/hotends/rapido_uhf.cfg           # Overridden below in rome.cfg
└── custombeacon.cfg                              # SCANBEACON_*/SETBEACON_*/GETBEACON, ASA/PLA_PREHEAT, heatsoak toggles
```

* **Orphaned / unincluded in `rc3_snapshot_ref/config/`:** `customhooks.cfg`, `mainsail.cfg`, `timelapse.cfg`.
* **Key Override Precedence (Last Writer Wins):**
  * `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION`: `rapido_uhf.cfg` -> **`rome.cfg` (active: `E-25 / E20 / E-35`; duplicate in `custommacros.cfg` commented out)**.
  * `toolhead_filament_sensor.switch_pin`: `sensors/toolhead.cfg` (`^!PE14`) -> **`rome.cfg` (active: `^!PG14`)**.
  * `[extruder]` / `[tmc2209 extruder]`: `RatOS.cfg` (`200 mm`, `0.707 A`) -> `rome/extruder/base.cfg` + `orbiter_1004.cfg` (`1500 mm`, `0.85 A`) -> **`customconfig.cfg` (active: `2000 mm`, `0.8 A`, `max_temp: 300` inherited from `rome/extruder/base.cfg`)**.
  * `[rome]` config: `base/config.cfg` -> `extruder_feeder.cfg` (`tool_count: 4`, `rome_setup: 0`) -> `rapido_uhf.cfg` -> **`rome.cfg` (active: `wipe_tower_acceleration: 10000`, speeds `5/80/80 mm/s`, distances `15/15/1410/40/35 mm`)**.
  * `START_PRINT` & `_START_PRINT_BED_MESH`: `RatOS/macros.cfg` -> **`customconfig.cfg` (active RC3 fork)**.
  * `_START_PRINT_AFTER_HEATING_EXTRUDER`: `RatOS/macros.cfg` -> **`rome/base/macros.cfg` (active v1 override)**.
  * `_START_PRINT_BEFORE_HEATING_BED` & `_START_PRINT_HEAT_CHAMBER`: `RatOS/macros.cfg` -> **`printer_custom/customutils.cfg` (active)**.
* **`SAVE_CONFIG` Boundary Audit (`printer.cfg` vs. `printer_custom/*.cfg`):**
  * **Current `SAVE_CONFIG` sections in `printer.cfg`:** `[beacon model default]`, `[bed_mesh Contact_50_30_C]`, `[bed_mesh ratos]`, `[bed_mesh Contact_110_50_C]`, `[skew_correction my_skew_profile]`.
  * **Direct overlap:** **None (0 overlaps).** `printer_custom/*.cfg` only defines base `[beacon]`/`[bed_mesh]` settings and macro variable `variable_skew_profile`, never the named `SAVE_CONFIG` sections/options.
  * **Included-file `SAVE_CONFIG` constraint:** `printer_custom/customconfig.cfg` defines `[input_shaper]` (`shaper_freq_x/y`, `shaper_type`) and PID keys for `[extruder]`, `[heater_bed]`, and `[heater_generic Dryer_heater]`. Klipper's `SAVE_CONFIG` cannot comment out keys inside included files, so running `PID_CALIBRATE` (on those 3 heaters) or `SHAPER_CALIBRATE` + `SAVE_CONFIG` will raise an included-value conflict unless updated manually in `customconfig.cfg` (or moved to `printer.cfg`). `[heater_generic chamber]` lives in `printer.cfg` and supports `SAVE_CONFIG` directly.

---

## 3. BTT Octopus v1.1 Hardware Pin & Stepper Allocation

| Function / Object | Octopus Slot / Bus | Pins (`step` / `dir` / `en` / `uart` or I/O) | Defined In | Conflict / Coupling Notes |
| :--- | :--- | :--- | :--- | :--- |
| `stepper_x` | MOTOR 0 | `PF13` / `!PF12` (`!x_dir_pin`) / `!PF14` / `PC4`; endstop `PG6` | `RatOS.cfg`, `customconfig.cfg` | `run_current: 1.5` in `customconfig.cfg` |
| `stepper_y` | MOTOR 1 | `PG0` / `!PG1` (`!y_dir_pin`) / `!PF15` / `PD11`; endstop `PG9` | `RatOS.cfg`, `customconfig.cfg` | `run_current: 1.5` in `customconfig.cfg` |
| `extruder` (Toolhead Orbiter 2) | MOTOR 2 | `PF11` / `!PG3` (`!e_dir_pin`) / `!PG5` / `PC6` | `RatOS.cfg`, `customconfig.cfg` | `run_current: 0.8`, `max_extrude_only_distance: 2000` |
| `rome_extruder_1` (Feeder 1) | MOTOR 3 | `PG4` / `PC1` / `!PA0` / `PC7` | `extruder_feeder.cfg` | `run_current: 0.7`; overrides `!PC1` / `0.85` from `feeder_1_orbiter_1004.cfg` |
| `rome_extruder_2` (Feeder 2) | MOTOR 4 | `PF9` / `PF10` / `!PG2` / `PF2` | `extruder_feeder.cfg` | `run_current: 0.7`; overrides `!PF10` / `0.85` from `feeder_2_orbiter_1004.cfg` |
| `rome_extruder_3` (Feeder 3) | MOTOR 5 (`z0_*`) | `PC13` / `PF0` / `!PF1` / `PE4` | `extruder_feeder.cfg` | **Reuses RatOS default `stepper_z` slot**; requires `customconfig.cfg` Z remap |
| `rome_extruder_4` (Feeder 4) | MOTOR 6 (`z1_*`) | `PE2` / `PE3` / `!PD4` / `PE1` | `extruder_feeder.cfg` | **Reuses RatOS default `stepper_z1` slot**; requires `customconfig.cfg` Z remap |
| *(Unused)* | MOTOR 7 (`z2_*`) | `PE6` / `PA14` / `PE0` / `PD3` | Freed by `customconfig.cfg` | RatOS default `stepper_z2` slot (overridden) |
| `stepper_z` (Remapped) | EXP / SPI1 | `PA7` / `PB2` / `!PC15` / `PE13`; `probe:z_virtual_endstop` | `customconfig.cfg` | **`PA7` is `stepper_spi_mosi_pin`**; blocks SPI1 TMC drivers |
| `stepper_z1` (Remapped) | EXP | `PB1` / `PA4` / `!PE15` / `PE10` | `customconfig.cfg` | **`PA4` collides with unused `rome/sensors/f2.cfg`** |
| `stepper_z2` (Remapped) | EXP / SPI1 | `PA6` / `PA5` / `!PE14` / `PE7` | `customconfig.cfg` | **`PA6/PA5` are SPI1 MISO/SCLK**; **`PA5` collides with `f1.cfg`**; **`PE14` collides with `sensors/toolhead.cfg`** unless overridden by `rome.cfg` |
| `feeder_3_filament_sensor` | MOTOR 2 diag (`e_diag`) | `^!PG10` | `extruder_feeder.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=3` |
| `feeder_4_filament_sensor` | MOTOR 3 diag | `^!PG11` | `extruder_feeder.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=4` |
| `feeder_1_filament_sensor` | MOTOR 4 diag | `^!PG12` | `extruder_feeder.cfg`, `rome.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=1` |
| `feeder_2_filament_sensor` | MOTOR 5 diag (`z0_diag`) | `^!PG13` | `extruder_feeder.cfg`, `rome.cfg` | `pause_on_runout: False`, `event_delay: 1.0`, `F_RUNOUT/F_INSERT TOOL=2` |
| `toolhead_filament_sensor` | MOTOR 6 diag (`z1_diag`) | `^!PG14` | `rome.cfg` (overrides `^!PE14`) | `pause_on_runout: False`, `event_delay: 0.1`; required by `rome.py` |
| `gcode_button my_gcode_button_high` | MOTOR 7 diag (`z2_diag`) | `!PG15` | `buttons.cfg` | Triggers `RESUME` or `DRYING` |
| `extruder` heater / thermistor | `HE0` / `T0` | `PA2` / `PF4` (`ATC Semitec 104GT-2`) | `RatOS.cfg` | `max_temp: 300` (`rome/extruder/base.cfg`), `min_extrude_temp: 170` |
| `heater_bed` heater / thermistor | `BED_OUT` / `TB` | `PA1` / `PF3` | `RatOS.cfg`, `customconfig.cfg` | PID overridden in `customconfig.cfg` |
| `heater_generic chamber` | `HE3` / `T3` | `PB11` / `PF7` (`ATC Semitec 104NT`) | `printer.cfg` | `gcode_id: chamber`, `max_power: 0.4`, `max_temp: 150`; heater block downstream of 130 mm radial fan has dedicated physical thermal failsafe |
| `temperature_sensor chamber_heater` | `T2` | `PF6` (`ATC Semitec 104NT`) | `printer.cfg` | Heater-element monitoring for `customutils`/`custombeacon` (hardware thermal cutout protects block even without airflow) |
| `heater_generic Dryer_heater` | `FAN3` / `T1` | `PD13` / `PF5` (`Generic 3950`) | `customconfig.cfg` | `gcode_id: C`, `max_power: 0.20`, `max_temp: 75` |
| `fan` (Part cooling) | `FAN0` + enable | `!PA8` (`!fan_part_cooling_pin`), `enable_pin: PA3` | `RatOS.cfg`, `customconfig.cfg` | `cycle_time: 0.001`, `off_below: 0.20` |
| `heater_fan toolhead_cooling_fan` | `FAN1` | `PE5` | `RatOS.cfg` | Tied to `extruder` |
| `controller_fan controller_fan` | `FAN2` | `!PD12` | `RatOS.cfg` | `cycle_time: 0.00004` |
| `heater_fan Dryer_fan` | `FAN4` | `!PD14` (`hardware_pwm: True`, 25 kHz) | `customconfig.cfg` | Tied to `Dryer_heater` (`heater_temp: 30.0`) |
| `output_pin _fan_power_supply` | `FAN5` | `PD15` (`value: 1`, `shutdown_value: 1`) | `customconfig.cfg` | Always-on power rail; `shutdown_value: 1` keeps `Dryer_fan` powered during MCU shutdown |
| `output_pin caselight` | `HE2` | `PB10` (`PWM:True`, `value: 0.02`) | `customconfig.cfg` | Raised to `0.50` by `_USER_START_PRINT` |
| `adxl345 controlboard` | `SPI3` | `cs_pin: PA15`, `spi_bus: spi3` (`PC10/11/12`) | `RatOS.cfg` | Resonance tester actually uses `beacon` (`accel_chip_x/y: beacon`) |

---

## 4. `klipper_extra/rome.py` Module Map

Entry point: `load_config(config)` -> instantiates `class ROME(config)` for Klipper section `[rome]`.

### State Attributes & Config Parameters
* **Diagnostic flags:** `DEBUG_STATE`, `DEBUG_ACCEL`, `DEBUG_OOZE_EX`, `DEBUG_LOAD`, `DEBUG_SYNC`, `DEBUG_RUNOUT` (emit `[ROME-DBG-01..20]` via `gcode.respond_info`; all fault responses unwrapped via `report_error`).
* **Bounded loop caps:** `MAX_CAN_HOME_CLEAR_STEPS` (150), `MAX_MANUAL_LOAD_STEPS` (60), `MAX_MANUAL_UNLOAD_STEPS` (120), `MAX_Y_SENSOR_CLEAR_STEPS` (120).
* **Object lookups:** `toolhead_filament_sensor` (`__init__`, mandatory); `toolhead`, `extruder`, `pheaters`, `heater`, `print_stats`, `pause_resume`, `idler_stepper` (only if `rome_setup == 1`), `feeder_sensors` (`f1..f4`), `y1/y2/z_filament_sensor` (`execute_handle_connect`).
* **Config (`load_settings`):** `rome_setup` (0), `tool_count` (4), `idle_timeout` (3600), `heater_timeout` (6000.0), `unload_filament_after_print` (1), `wipe_tower_acceleration` (10000.0), `use_ooze_ex` (1), `use_filament_caching` (True), `extruder_push_and_pull_test` (True), `nozzle_loading_speed_mms` (5), `filament_homing_speed_mms` (80), `filament_parking_speed_mms` (80), `parking_position_to_nozzle_mm` (15), `toolhead_sensor_to_bowden_cache_mm` (15), `toolhead_sensor_to_bowden_parking_mm` (1410), `extruder_gear_to_parking_position_mm` (40), `toolhead_sensor_to_extruder_gear_mm` (35).
* **Runtime state:** `Homed` (`False`), `Paused` (`False`), `Selected_Filament` (`-1`), `Filament_Cache` (`[False]*tool_count`), `mode` (`"native"`/`"slicer"`), `cmd_origin` (`"rome"`/`"gcode"`), `_armed_by_rome_start_print` (`False`), `cooling_tube_retraction` (`0.0`), `cooling_tube_length` (`0.0`), `parking_pos_retraction` (`0.0`), `extra_loading_move` (`0.0`), `Filament_Changes` (`0`), `ooze_move_x` (`0`), `exchange_old_position` (`None`), `prev_max_accel` (`None`), `wipe_tower_configured` (`False`), `wipe_tower_enabled` (`False`), `wipe_tower_{x,y,width,rotation_angle}` (`0.0, 0.0, 0.0, 0.0`), `runout_detected` (`False`), `infinite_spool` (`False`), `busy` (`False`), `heater_timeout_handler` (`None`), `heater_timed_out` (`False`), `saved_pause_extruder_temp` (`0.0`).

### Event Handlers & Reactor Timers
* `klippy:connect` -> `execute_handle_connect()`: Resolves `toolhead`, `extruder`, `heaters`, `print_stats`, `pause_resume`, optional `idler_stepper`, and filament sensors (`f1..f4/y1/y2/z`).
* `klippy:ready` -> `execute_handle_ready()`: Transparently wraps both `CANCEL_PRINT` (resets ROME per-print state after RatOS `CANCEL_PRINT`) and `RESUME` (clears ROME pause flags, disarms `heater_timeout`, reheats if timed out, and delegates to RatOS `RESUME`).
* `enable_heater_timeout()` / `disable_heater_timeout()` / `execute_heater_timeout(eventtime)`: One-shot reactor timer (updated in-place without leaking timers) turning off the extruder heater if `self.Paused` persists past `heater_timeout` s; `saved_pause_extruder_temp` is restored automatically on `RESUME`.

### Registered G-Code Commands (21)

| Command | Handler | Parameters | Summary / Notes |
| :--- | :--- | :--- | :--- |
| `HOME_ROME` | `cmd_HOME_ROME` | *(none)* | Resets `Homed=False` and runs `home()` -> `can_home()` (bounded `MAX_CAN_HOME_CLEAR_STEPS` recovery). |
| `LOAD_TOOL` | `cmd_LOAD_TOOL` | `TOOL` (`1..tool_count`, or manual `..+3`), `TEMP` (opt) | Validated 1-indexed tool; bounded `MAX_MANUAL_LOAD_STEPS` for manual tools; calls `_EXTRUDER_ERROR` + `pause_rome()` on fault. |
| `SELECT_TOOL` | `cmd_SELECT_TOOL` | `TOOL` (`-1`, `0`, or `1..tool_count`) | Validated tool sync (`0` = none, `-1` = all, `1..4` = single feeder) to `MOTION_QUEUE=extruder`. |
| `UNLOAD_TOOL` | `cmd_UNLOAD_TOOL` | `TOOL` (opt `-1` or `1..tool_count`), `TEMP` (opt) | Heats if `TEMP>0`, selects `TOOL` when idle/unselected, and unloads active toolhead filament safely. |
| `EJECT_TOOL` | `cmd_EJECT_TOOL` | `TOOL` (`1..tool_count`) | Validated 1-indexed eject; detaches main `extruder` stepper once toolhead sensor is clear. |
| `CHANGE_TOOL` | `cmd_CHANGE_TOOL` | `TOOL` (`0..tool_count-1`, or manual) | Validated 0-indexed slicer toolchange (`ROME_TOOLCHANGE_state` + `M204` save/restore). |
| `ROME_START_PRINT` | `cmd_ROME_START_PRINT` | `COOLING_TUBE_*`, `PARKING_POS_RETRACTION`, `EXTRA_LOADING_MOVE`, `WIPE_TOWER*` | Resets per-print counters (preserving `infinite_spool`), configures `mode`/`WIPE_TOWER_*`, arms `_armed_by_rome_start_print`, runs `G28`. |
| `ROME_END_PRINT` | `cmd_ROME_END_PRINT` | *(none)* | Runs `_END_PRINT_BEFORE_HEATERS_OFF`, `_END_PRINT_PARK`, unloads & uncaches `1..tool_count`, starts `gradual_cooldown`. |
| `ROME_INSERT_GCODE` | `cmd_ROME_INSERT_GCODE` | *(none)* | Stub (`respond("Insert_gcode")`). |
| `ROME_RUNOUT_GCODE` | `cmd_ROME_RUNOUT_GCODE` | *(none)* | Stub (`respond("Runout_gcode")`). |
| `LOAD_FILAMENTS` | `cmd_LOAD_FILAMENTS` | *(none)* | Homes ROME if needed, then `home_filaments()` across `1..tool_count`. |
| `Z_HOME_TEST` | `cmd_Z_HOME_TEST` | *(none)* | Duplicate of `cmd_LOAD_FILAMENTS`. |
| `F_RUNOUT` | `cmd_F_RUNOUT` | `TOOL` (`1..tool_count`) | Ignores inactive feeder runout without pausing; on active feeder runout, parks via `pause_rome()`, unloads/ejects, and swaps across `1..tool_count` if `infinite_spool`. |
| `F_INSERT` | `cmd_F_INSERT` | `TOOL` (`1..tool_count`) | Blocked during active/non-runout-paused prints; unsyncs main `extruder` (`try/finally`) during bowden pre-feed so hotend gears never spin. |
| `UNLOAD_ALL` | `cmd_UNLOAD_ALL` | `TEMP` (optional) | Sequential single-feeder unload/probe + 4-feeder `uncache_all()` (no simultaneous `select_tool(-1)` motion). |
| `_SET_INFINITE_SPOOL` | `cmd_SET_INFINITE_SPOOL` | *(none)* | Toggles `self.infinite_spool`. |
| `ROME_INIT_PRINT` | `cmd_ROME_INIT_PRINT` | Optional `WIPE_TOWER*`, `COOLING_TUBE_*`, `PARKING_POS_RETRACTION`, `EXTRA_LOADING_MOVE` | Called from `_USER_START_PRINT`; if armed by `ROME_START_PRINT`, preserves `mode`/cooling-tube/`WIPE_TOWER_*` unless overridden on `START_PRINT`; else resets per-print state (preserving `infinite_spool`). |
| `ROME_CANCEL_PRINT` | `cmd_ROME_CANCEL_PRINT` | *(none)* | Explicitly resets ROME per-print state (`cancel=True`, clears `infinite_spool`/`Homed`, restores `M204`); also runs via wrapped `CANCEL_PRINT`. |
| `ROME_SET_WIPE_TOWER` | `cmd_ROME_SET_WIPE_TOWER` | `WIPE_TOWER`/`ENABLE`, `WIPE_TOWER_X`/`X`, `WIPE_TOWER_Y`/`Y`, `WIPE_TOWER_WIDTH`/`WIDTH`, `WIPE_TOWER_ROTATION_ANGLE`/`ANGLE` | Updates wipe-tower coordinates for `ooze_ex` on demand. |
| `ROME_RESUME` | `cmd_ROME_RESUME` | *(none)* | Invokes `resume_rome()` -> `_RESUME_ROME` -> wrapped RatOS `RESUME` (called by UI `RESUME_ROME`). |
| `ROME_STATUS` | `cmd_ROME_STATUS` | *(none)* | Prints full internal state (incl. `print_state`, `armed_by_rome_start_print`, `heater_timed_out`, `cooling_tube`) and live sensor status. |

### Outbound G-Code Hooks Called by `rome.py`
* **ROME macros:** `_SELECT_EXTRUDER`, `_EXTRUDER_SELECTED`, `_EXTRUDER_ERROR`, `_CONTINUE_PRINTING`, `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION`, `_PAUSE_ROME`, `_RESUME_ROME`, `_AUTOLOAD_RESUME_AFTER_INSERT`, `_INFINITE_RESUME_AFTER_SWAP`.
* **RatOS / Printer macros:** `_END_PRINT_BEFORE_HEATERS_OFF`, `_END_PRINT_PARK`, `UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=1` (plus `PAUSE` / `RESUME` via `_PAUSE_ROME` / `_RESUME_ROME`).
* **Klipper primitives:** `SYNC_EXTRUDER_MOTION EXTRUDER=rome_extruder_<i>|extruder MOTION_QUEUE=...`, `SAVE_GCODE_STATE NAME=ROME_TOOLCHANGE_state`, `G28`, `G90`, `G92`, `G0`, `G4`, `M117`, `M204`, `M400`.

---

## 5. Macro & Variable Cross-Reference

Tags: **`ROME-Only`** (used strictly by ROME), **`Shared`** (crosses ROME and printer/RatOS features), **`Printer-Only`** (unrelated to ROME).

| Symbol / Variable | Tag | Defined / Overridden In | Callers / Consumers |
| :--- | :--- | :--- | :--- |
| `ROME_LOAD_TOOL`, `ROME_UNLOAD_TOOL`, `ROME_UNLOAD_ALL`, `ROME_SELECT_TOOL`, `ROME_EJECT_TOOL`, `PAUSE_ROME`, `RESUME_ROME`, `LOAD_ALL_FILAMENTS`, `SET_INFINITE_SPOOL` | `ROME-Only` | `rome/base/macros.cfg` | Mainsail UI; `ROME_LOAD_TOOL` also called by `custommacros.cfg` (`TIP_FORMING`) |
| `_SELECT_EXTRUDER`, `_EXTRUDER_SELECTED`, `_CONTINUE_PRINTING` | `ROME-Only` | `rome/base/macros.cfg` -> overridden (silenced) in `rome.cfg` | `rome.py` (`load_tool`, `after_change`) |
| `_EXTRUDER_ERROR` | `ROME-Only` | `rome/base/macros.cfg`, `printer_custom/rome.cfg` (active unwrapped `RESPOND TYPE=error`) | `rome.py` (`cmd_LOAD_TOOL`, `change_tool`, `filament_insert`, `filament_runout`) |
| `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION` | `ROME-Only` | `rapido_uhf.cfg` -> `rome.cfg` (active; `custommacros.cfg` duplicate commented out) | `rome.py` (`unload_filament_from_nozzle_to_parking_position`) |
| `_PAUSE_ROME`, `_RESUME_ROME` | `Shared` | `rome/base/macros.cfg` | `rome.py` (`pause_rome`, `resume_rome`), UI `PAUSE_ROME`/`RESUME_ROME`; delegates to RatOS `PAUSE` / `RESUME` |
| `_AUTOLOAD_RESUME_AFTER_INSERT`, `_INFINITE_RESUME_AFTER_SWAP` | `Shared` | `rome/base/macros.cfg` | `rome.py` (`cmd_F_INSERT`, `cmd_F_RUNOUT`); calls RatOS `RESUME` |
| `_START_PRINT_AFTER_HEATING_EXTRUDER` | `Shared` | `RatOS/macros.cfg` -> **overridden by `rome/base/macros.cfg`** | `customconfig.cfg` (`START_PRINT`); reads `RatOS.nozzle_priming`, `RatOS.skew_profile`; calls `LOAD_TOOL`, `PRIME_LINE`, `PRIME_BLOB`, `SKEW_PROFILE` |
| `_USER_START_PRINT` | `Shared` | `printer_custom/customutils.cfg` | `START_PRINT`; cancels `gradual_cooldown`, sets `caselight=0.50`, calls `SET_PA` (`0.03`/`0.04` baseline), sets `RatOS.relative_extrusion="True"`, calls `ROME_INIT_PRINT { rawparams }` |
| `_USER_START_PRINT_AFTER_HEATING_EXTRUDER` | `Shared` | `printer_custom/customutils.cfg` | `START_PRINT`; parses `INITIAL_TOOL` or `TOOL` (`0..3` -> `1..4`) and single/comma-separated `EXTRUDER_TEMP`, guards missing/negative tool, calls `rome.py` `LOAD_TOOL` |
| `[delayed_gcode gradual_cooldown]` / `DELAYED_COOLDOWN` / `stop_gradual` | `Shared` | `printer_custom/customutils.cfg` | **Started by `rome.py` (`cmd_ROME_END_PRINT`)** & `DELAYED_COOLDOWN` (steps down bed & active chamber smoothly); cancelled by `_USER_START_PRINT`, `DRYING`, `TURN_OFF_HEATERS_CUSTOM`, `ASA_PREHEAT`, `PLA_PREHEAT`, `stop_gradual` |
| `SET_PA` | `Shared` | `printer_custom/custommacros.cfg` | `_USER_START_PRINT` (print-start baseline reset) & slicer filament start G-code/UI; applies PA (`0.03` / `0.04` defaults, clamped) across `extruder` + `rome_extruder_1..4` |
| `TIP_FORMING` | `Shared` | `printer_custom/custommacros.cfg` | User/manual calibration; heats bed/chamber/extruder, calls `ROME_LOAD_TOOL` & `UNLOAD_TOOL` (`TOOL`/`TEMP` parameterized) |
| `my_gcode_button_high` (`!PG15`) | `Shared` | `printer_custom/buttons.cfg` | Physical button; calls `RESUME` (only if `paused`), `DRYING` (only if `standby`/`complete`/`cancelled`), ignored otherwise |
| `START_PRINT`, `_START_PRINT_BED_MESH` | `Shared` | `RatOS/macros.cfg` -> **forked in `customconfig.cfg`** | Slicer start G-code; invokes all `_USER_START_PRINT*` and `_START_PRINT_*` hooks |
| `RatOS.relative_extrusion`, `nozzle_priming`, `skew_profile`, `custom_initial_tool` | `Shared` | `printer.cfg`, `customconfig.cfg` | Read/written by `rome/base/macros.cfg`, `customutils.cfg`, `START_PRINT` |
| `DUMP_VARIABLES` | `Printer-Only` | `custommacros.cfg` | Manual console diagnostics |
| `_USER_START_PRINT_BEFORE_HOMING`, `_START_PRINT_BEFORE_HEATING_BED`, `_USER_START_PRINT_AFTER_HEATING_BED`, `_START_PRINT_HEAT_CHAMBER`, `HEAT_AND_WAIT`, `DRYING`, `TURN_OFF_HEATERS_CUSTOM` | `Printer-Only` | `printer_custom/customutils.cfg` | `START_PRINT`, `buttons.cfg` (`DRYING`), user/slicer |
| `_PI_COOLING_WATCHDOG`, `[delayed_gcode _pi_cooling_watchdog]` | `Printer-Only` | `printer_custom/customutils.cfg` | Self-scheduling 30 s idle timer (`initial_duration: 30`); sets `extruder=5°C` when Pi `>50°C` & all heaters off, clears `extruder=0°C` when Pi `<42°C` & `extruder==5°C` |
| `SCANBEACON_PLA/ASA`, `SETBEACON_PLA/ASA`, `GETBEACON`, `ASA_PREHEAT`, `PLA_PREHEAT`, `Yes/No_Extruder_Soak`, `No_Soak`, `Soak_1hr`, `Set_Heatsoak` | `Printer-Only` | `custombeacon.cfg` | User/UI; modifies `RatOS.beacon_scan_compensation_profile`, `bed_heat_soak_time`, `hotend_heat_soak_time` |
| `customhooks.cfg` (`_SLICER_HOOK`, `_USER_START_PRINT_*`) | `Printer-Only` | `customhooks.cfg` *(unincluded)* | None (orphaned) |

---

## 6. Active Bugs vs. RatOS 2.1.0 Migration Backlog

Kept strictly separate so RC3 fixes do not break the running printer prior to a RatOS 2.1.0 upgrade.

### A. Active Bugs (Current RC3 Setup)
* **None — All RC3 Audit Tickets Closed (`S-01`..`S-08`, `M-01`..`M-09`, `R-01`..`R-09`, `SYS-01`..`SYS-03`).**
  See `rome/audit_results.md` for the per-ticket resolution log and intentional hardware/design notes.

### B. RatOS 2.1.0 Migration Backlog (Deferred Until Upgrade)
1. **Eliminate `_START_PRINT_AFTER_HEATING_EXTRUDER` override in `rome/base/macros.cfg`**: Legacy RatOS v1 override drops `X0/X1/Y0/Y1/INITIAL_TOOLHEAD/BOTH_TOOLHEADS/IDEX_MODE` from `PRIME_BLOB`/`PRIME_LINE`, breaking RatOS 2.1.0 adaptive priming and Beacon Contact prime probing.
2. **Retire forked `START_PRINT` & `_START_PRINT_BED_MESH` in `customconfig.cfg`**: Move custom chamber/heatsoak/tool-load behavior exclusively into RatOS 2.1.0 `_USER_START_PRINT_*` hooks and remove leftover debug `CACHE_TOOLHEAD_SETTINGS` calls.
3. **Reconcile chamber heater naming**: RatOS 2.1.0 `_CHAMBER_HEATER_ON` expects `[heater_generic chamber_heater]`, whereas `printer.cfg` defines `[heater_generic chamber]` and `[temperature_sensor chamber_heater]`.
4. **Regenerate Beacon Scan Compensation meshes**: RC3 `16x16` `Contact_*` meshes are incompatible with RatOS 2.1.0 final; recreate with `BEACON_CREATE_SCAN_COMPENSATION_MESH` (2.1.0 default `15,15` / `"auto"` or `"Contact"`).
5. **Decide on `[ratos] bypass_post_processing`**: RatOS 2.1.0 relies on its post-processor for adaptive mesh bounds and layer/toolshift stats; verify ROME slicer output compatibility before re-enabling.
6. **Preserve Z-stepper remapping vs. RatOS Configurator regeneration**: Keep `customconfig.cfg` Z-stepper pin overrides (`PA7/PB1/PA6` etc.) isolated from `RatOS.cfg` so re-running the RatOS 2.1.0 Configurator does not collide `stepper_z`/`z1` with `rome_extruder_3`/`4` on MOTOR 5/6.
7. **Sensor namespace separation**: Keep ROME's `toolhead_filament_sensor` & `feeder_1..4_filament_sensor` distinct from RatOS 2.1.0's `toolhead_filament_sensor_t0` / `bowden_filament_sensor_t0` (and remove/keep disabled `RatOS/filament-sensors.cfg` hooks so RatOS does not abort `START_PRINT` before ROME loads filament).
8. **Remove orphaned `customhooks.cfg`**: Prevents accidental inclusion of its `230°C` pre-probing hotend soak before Beacon Contact true-zero.

