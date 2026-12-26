# V-Core 3.1 + ROME Full Read-Only Audit Results

Comprehensive audit of `rome/` (`klipper_extra/`, `klipper_macro/`, `printer_custom/`, `reference/`) and live printer reference configs (`rc3_snapshot_ref/config/`).

Status Legend:
- **Open (Safety / Bug):** Active defect or hazard to review/fix.
- **Resolved:** Fixed in working tree (`rome/`).
- **Slicer-Handled (Fallback Recommended):** Normally handled in slicer profiles, but lacks a safe Klipper fallback.
- **Intentional / By Design:** Confirmed expected behavior on this machine (documented to prevent accidental "fixes").
- **RatOS 2.1.0 Backlog:** Deferred until migrating off RC3 to RatOS 2.1.0 final.

---

## 1. Thermal, Electrical & Hardware Safety

| ID | Status | File & Lines | Finding | Notes / User Context |
| :--- | :--- | :--- | :--- | :--- |
| **S-01** | **Intentional (Hardware-Protected)** | `reference/printer.cfg` L61–86 | `[temperature_sensor chamber_heater]` (`PF6`), `[heater_generic chamber]` (`PF7`, `max_temp: 150`), and `[verify_heater chamber]` (`check_gain_time: 2800`, `hysteresis: 80`). | **Closed by design (no config edits):** Chamber heater block downstream of the 130 mm radial fan has a dedicated physical thermal failsafe protecting the heater even without airflow; current Klipper thresholds operate without tripping it. |
| **S-02** | **Resolved** | `printer_custom/customconfig.cfg` L268–310 | `[tmc2209 stepper_z/z1/z2]` had `stealthchop_threshold: 1` (`1 mm/s`), forcing mid-move StealthChop/SpreadCycle switching. | **Fixed:** Changed `stealthchop_threshold: 1` -> `0` (pure SpreadCycle) on `stepper_z`, `stepper_z1`, and `stepper_z2`. |
| **S-03** | **Resolved** | `printer_custom/customconfig.cfg` L127–135 | `[output_pin _fan_power_supply]` (`PD15`) had `shutdown_value: 1` contradicting `# Turn OFF if the MCU crashes`. | **Fixed:** Kept `shutdown_value: 1` so `Dryer_fan` (`!PD14`, `shutdown_speed: 1.0`) retains rail power during MCU shutdown, and updated comments to match. |
| **S-04** | **Intentional (Closed)** | `printer_custom/customconfig.cfg` L217–248 | `[tmc2209 stepper_x/y]` raised `run_current` to `1.5 A` while keeping `1.1 A` chopper registers (`driver_TBL/TOFF/HEND/HSTRT: 1/3/0/0`). | **Closed/unchanged:** Left XY chopper registers untouched so existing `input_shaper` calibration remains valid. |
| **S-05** | **Intentional** | `reference/printer.cfg` L88–92 | `[idle_timeout] timeout: 21600` (6 hours). | **Confirmed intentional:** used for long heatsoaks and drying bags of desiccant pellets. |
| **S-06** | **Intentional** | `printer_custom/custombeacon.cfg` L1–21 | `SCANBEACON_PLA` / `SCANBEACON_ASA` do not enable a PWM circulation fan. | **Confirmed intentional:** chamber circulation fan is hardwired always-on whenever printer power is on. |
| **S-07** | **Resolved** | `printer_custom/customutils.cfg` L207–265 | `gradual_cooldown` and `stop_gradual` set `extruder` target to `5°C` after `TURN_OFF_HEATERS` to keep controller/Pi cooling fan running. | **Fixed:** Added `[delayed_gcode _pi_cooling_watchdog]` (30 s poll) + `[gcode_macro _PI_COOLING_WATCHDOG]` (`variable_enabled`/`variable_debug`): when idle (`not in ["printing", "paused"]`), sets `extruder=5°C` if Pi `>50.0°C` & all heaters (`extruder`, `heater_bed`, `chamber`, `Dryer_heater`) are `0`, and clears `extruder=0°C` if Pi `<42.0°C` & `extruder==5°C`. |
| **S-08** | **Intentional** | `printer_custom/customconfig.cfg` L22, L682–741 | `hotend_heat_soak_time: 300` soaks extruder at full first-layer temp for 5 min before ROME `LOAD_TOOL`. | **Confirmed intentional:** heatsoaks hotend for Beacon thermal expansion offset; prime blob purges cooked plastic. |

---

## 2. Custom Printer Macros & Hardware Controls (`printer_custom/`)

| ID | Status | File & Lines | Finding | Notes / Planned Action |
| :--- | :--- | :--- | :--- | :--- |
| **M-01** | **Resolved** | `printer_custom/buttons.cfg` L1–20 | `[gcode_button my_gcode_button_high]` (`!PG15`) checked `state == "printing"` -> `RESUME`, else -> `DRYING`. | **Fixed:** `RESUME` only when `state == "paused"`, `DRYING` only when `standby`/`complete`/`cancelled`, ignored while `printing`/`error`. |
| **M-02** | **Resolved** | `printer_custom/customutils.cfg` L25–39 | `_USER_START_PRINT_BEFORE_HOMING` contained literal unexpanded slicer placeholders `TARGET=[first_layer_bed_temperature]` and `TARGET=[chamber_temp]`. | **Fixed:** Replaced with safe Klipper Jinja lookups (`params.BED_TEMP`, `params.START_CHAMBER_TEMP` / `params.CHAMBER_TEMP`) supporting single values, comma-separated RatOS 2.1.0 arrays, and numeric fallbacks. |
| **M-03** | **Resolved** | `printer_custom/customutils.cfg` L86–122 | `_USER_START_PRINT_AFTER_HEATING_EXTRUDER` read `params.TOOL|default(-2)|int` (`TOOL=-1` failed if slicer sent `INITIAL_TOOL`), and `params.EXTRUDER_TEMP|default(150)|int` failed on comma-separated temps (`250,250`). | **Fixed:** Accepts `params.INITIAL_TOOL` or `params.TOOL` (`0..3` -> ROME `1..4`), guards missing/negative tools so `LOAD_TOOL` is never called with `TOOL=-1`, and parses single or comma-separated `EXTRUDER_TEMP` indexed by active tool (fallback first item, default `150`). |
| **M-04** | **Resolved** | `printer_custom/customutils.cfg` L53–76 | `_USER_START_PRINT_AFTER_HEATING_BED` reset `bed_heat_soak_time = 1200` on every print (undoing `No_Soak`/`Set_Heatsoak`), skipped waiting when `chamber_temp <= 45`, and stalled if `chamber_heater` stayed `> chamber_temp + 18`. | **Fixed:** Removed the `bed_heat_soak_time` reset so `custombeacon.cfg` soak overrides persist, capped pre-probe nozzle preheat to `beacon_contact_true_zero_temp` (`150°C`) when true-zero is active, and wait cleanly on `SENSOR="heater_generic chamber" MINIMUM={chamber_temp - 1}` whenever `chamber_temp > 0`. |
| **M-05** | **Resolved** | `printer_custom/customutils.cfg` L129–256 | `HEAT_AND_WAIT` echoed literal `chamber_temp`; `_START_PRINT_HEAT_CHAMBER` used invalid `SENSOR=chamber`; `TURN_OFF_HEATERS_CUSTOM` used `M140 T0 S0` and left `chamber`/`Dryer_heater` on; `DELAYED_COOLDOWN` called undefined `M81`; `gradual_cooldown` had duplicate `if/else` branches and left `chamber` hot until bed `<50°C`. | **Fixed:** Fixed `HEAT_AND_WAIT` echo; updated `_START_PRINT_HEAT_CHAMBER` to `SENSOR="heater_generic chamber"`; updated `TURN_OFF_HEATERS_CUSTOM` to cancel `gradual_cooldown` and call `TURN_OFF_HEATERS` (with optional `KEEP_DRYER=1`); replaced bare `M81` in `DELAYED_COOLDOWN` with `M18` + `extruder=5°C` (+ guarded `M81` if defined); collapsed duplicate branch in `gradual_cooldown` and stepped active `chamber` target down proportionally (`-0.25°C` / 40 s above `50°C`, `-1.0°C` / 120 s down to `45°C`) without turning `chamber` on when `0°C`. |
| **M-06** | **Resolved** | `printer_custom/custombeacon.cfg` L7–37, L89–119 | `SETBEACON_PLA` typo (`Contact_050_30_C` vs `Contact_50_30_C`); `SETBEACON_PLA`/`ASA` missing outer quotes (`VALUE='...'` failed literal parse); missing space before `MAXIMUM=`; soak macros suffered Jinja read-after-write trap and undefined `var_hotend_heat_soak_time`. | **Fixed:** Updated `SETBEACON_PLA` to `VALUE="'Contact_50_30_C'"` and `SETBEACON_ASA` to `VALUE="'Contact_110_50_C'"`; added space before `MAXIMUM={45}`/`{65}`; updated `Yes/No_Extruder_Soak`, `No_Soak`, `Soak_1hr`, and `Set_Heatsoak` to echo their newly assigned values directly. |
| **M-07** | **Resolved** | `printer_custom/customconfig.cfg` L24–25 | `variable_beacon_scan_compensation_profile: "Contact"` did not exist in `printer.cfg` `SAVE_CONFIG` (only `Contact_50_30_C` and `Contact_110_50_C` exist). | **Fixed:** Updated default `variable_beacon_scan_compensation_profile` to `"Contact_110_50_C"` (matching the saved high-temp mesh in `printer.cfg`; PLA workflows switch to `"Contact_50_30_C"` via `SETBEACON_PLA` / `PLA_PREHEAT`). |
| **M-08** | **Resolved** | `printer_custom/custommacros.cfg` L53–129 | `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION` was shadowed by `rome.cfg`. `TIP_FORMING` ran `G0 E-80` before `G92 E0`/`M83`, hardcoded `TEMP=250`, duplicated chamber temp, and extruded `G0 E65` *after* `UNLOAD_TOOL`. | **Fixed:** Commented out shadowed `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION` with pointer to `printer_custom/rome.cfg`; cleaned up `TIP_FORMING` (`M83` + `G92 E0`, parameterized `TEMP={ext_temp}` on `ROME_LOAD_TOOL` and `UNLOAD_TOOL`, dynamic `MINIMUM`, deduplicated chamber target, removed pre-load `E-80` and post-unload `E65`). |
| **M-09** | **Resolved** | `printer_custom/custommacros.cfg` L10–25; `printer_custom/customutils.cfg` L12–22 | At boot, `[extruder]` had `pressure_advance: 0.03` while `rome_extruder_1..4` had `0.0`, and prints omitting `SET_PA` could inherit stale PA from a prior filament. | **Fixed:** Hardened `SET_PA` defaults (`VALUE=0.03`, `SMOOTH=0.04`, blank-token safe, `SMOOTH_TIME` clamped to `[0.001, 0.200]`) across `extruder` + `rome_extruder_1..4`, and called `SET_PA` in `_USER_START_PRINT` before filament start G-code runs. |

---

## 3. ROME Python Extra & Macro Integration (`klipper_extra/rome.py`, `klipper_macro/`, `printer_custom/rome.cfg`)

| ID | Status | File & Lines | Finding | Notes / Planned Action |
| :--- | :--- | :--- | :--- | :--- |
| **R-01** | **Resolved** | `klipper_macro/extruder_feeder.cfg`; `printer_custom/rome.cfg`; `klipper_extra/rome.py` | `extruder_feeder.cfg` included `rapido_hf.cfg` (`wipe_tower_acceleration: 10000`), and `after_change()` never restored previous `M204`. | **Fixed:** Commented out `rapido_hf.cfg` in `extruder_feeder.cfg`, set `wipe_tower_acceleration: 10000` explicitly in `rome.cfg`, and added `M204` save/restore around toolchanges (`save_and_set_wipe_tower_accel` / `restore_previous_accel`). |
| **R-02** | **Resolved** | `klipper_extra/rome.py`; `printer_custom/customutils.cfg` | `ooze_ex` used hardcoded `wipe_tower_x = 170`, `wipe_tower_width = 60` without parsing `WIPE_TOWER_*` or clamping to bed limits. | **Fixed:** Added `WIPE_TOWER*` parsing (`ROME_INIT_PRINT` / `ROME_SET_WIPE_TOWER` / `ROME_START_PRINT`), axis-bounds clamping, `G90` assertion, and automatic stationary fallback when wipe-tower coordinates are absent or `WIPE_TOWER=0`. |
| **R-03** | **Resolved** | `klipper_extra/rome.py`; `printer_custom/customutils.cfg` | Per-print state (`Filament_Changes`, `exchange_old_position`, `Paused`, `Homed`, `runout_detected`, `infinite_spool`, `Filament_Cache`) persisted across `START_PRINT` / `CANCEL_PRINT`. | **Fixed:** Added `ROME_INIT_PRINT` (with `_armed_by_rome_start_print` one-shot latch so preceding `ROME_START_PRINT` `mode`/cooling-tube/`WIPE_TOWER_*` stay intact, and UI `infinite_spool` is preserved across print start), `ROME_CANCEL_PRINT`, wrapped `CANCEL_PRINT`, `ROME_END_PRINT` reset, and `ROME_STATUS` (`[ROME-DBG-01..12]`). |
| **R-04** | **Resolved** | `klipper_extra/rome.py` | Unbounded `while` loop in `can_home()` and `99,999,999` / `99,999` synchronous `M400` loops in manual load/unload (`tool > tool_count`). | **Fixed:** Capped all polling loops (`MAX_CAN_HOME_CLEAR_STEPS=150`, `MAX_MANUAL_LOAD_STEPS=60`, `MAX_MANUAL_UNLOAD_STEPS=120`, `MAX_Y_SENSOR_CLEAR_STEPS=120`) and added `validate_tool_index()` bounds checks with unwrapped `report_error()` messages. |
| **R-05** | **Resolved** | `klipper_extra/rome.py` | `cmd_UNLOAD_ALL(self)` missing `param` (`TypeError`), undefined `tool` (`NameError`), `select_tool(-1)` simultaneous 4-feeder pull, and ignored `TOOL=` on `cmd_UNLOAD_TOOL`. | **Fixed:** Added `cmd_UNLOAD_ALL(self, param=None)` + sequential `unload_all()` (zero simultaneous 4-feeder motion, zero net shift on non-owning parked feeders) and `TOOL=`/`TEMP=` defaults & validation on `cmd_UNLOAD_TOOL`. |
| **R-06** | **Resolved** | `klipper_extra/rome.py` | `F_INSERT` hijacked motion sync during prints and spun hotend gears `1410 mm`; `infinite_spool` was hardcoded to feeders 1 & 2. | **Fixed:** Guarded `filament_insert()` against `printing` and non-runout/occupied `paused` states, unsynced main `extruder` (`MOTION_QUEUE=''`) in `try/finally` during bowden pre-feed (and `eject_filament`), and extended `_find_infinite_spool_candidate()` across all feeders `1..tool_count`. |
| **R-07** | **Resolved** | `klipper_macro/extruder_feeder.cfg`; `printer_custom/rome.cfg`; `klipper_macro/rome.cfg`; `klipper_extra/rome.py` | `pause_on_runout: True` on all 4 feeder sensors triggered RatOS `PAUSE` on inactive feeder open or before `infinite_spool`. | **Fixed:** Set `pause_on_runout: False` on `feeder_1..4_filament_sensor`; `filament_runout()` ignores inactive feeders without pausing and parks/pauses cleanly via `pause_rome()` on active feeder depletion. |
| **R-08** | **Resolved** | `klipper_extra/rome.py`; `klipper_macro/base/macros.cfg` | Toolchanges overwrote `PAUSE_state`; `_PAUSE_ROME` called `PAUSE_BASE` directly without parking; `heater_timeout_handler` uninitialized and `resume_rome()` unregistered. | **Fixed:** Renamed toolchange slot to `ROME_TOOLCHANGE_state`; aligned `_PAUSE_ROME`/`_RESUME_ROME` with RatOS `PAUSE`/`RESUME`; registered `ROME_RESUME` and wrapped `RESUME` on `klippy:ready` to clear `Paused`, disarm `heater_timeout_handler`, and reheat if timed out. |
| **R-09** | **Resolved** | `klipper_extra/rome.py`; `printer_custom/rome.cfg`; `klipper_macro/rome.cfg`; `klipper_macro/base/macros.cfg` | `uncache_all()` off-by-one (`range(0, tool_count - 1)` skipped Feeder 4); `is_filament_cached(0)` negative-indexed Feeder 4; `_EXTRUDER_ERROR` silenced. | **Fixed:** Updated `uncache_all()` to `range(1, self.tool_count + 1)`, guarded `1 <= filament <= len(Filament_Cache)`, removed duplicate `is_cached`, and enabled unwrapped `RESPOND TYPE=error` in `_EXTRUDER_ERROR`. |

---

## 4. System, Moonraker & Crowsnest

| ID | Status | File & Lines | Finding | Notes / Planned Action |
| :--- | :--- | :--- | :--- | :--- |
| **SYS-01** | **Resolved** | `printer_custom/crowsnest.conf`; `install.sh` | `log_level: verbose` with `delete_log: false` wrote verbose logs continuously to SD card across reboots. | **Fixed:** Added `printer_custom/crowsnest.conf` (`log_level: quiet`, `delete_log: true`) symlinked + backed up once by `install.sh` with `crowsnest` restart. |
| **SYS-02** | **Resolved** | `reference/moonraker.conf` L7–8 | `RatOS/moonraker.conf` sets `enable_object_processing = False` while `customconfig.cfg` sets `bypass_post_processing: True`. | **Fixed in `reference/moonraker.conf`:** Added `[file_manager] enable_object_processing: True` (apply same 2-line block once to live `~/printer_data/config/moonraker.conf` on Pi). |
| **SYS-03** | **Intentional (Closed)** | `reference/moonraker.conf` / `reference/printer.cfg` | `moonraker-timelapse` is installed in Moonraker, while `timelapse.cfg` is not `[include]`d in `printer.cfg`. | **Closed as intentional:** `timelapse.cfg` kept unincluded. |

---

## 5. Remaining Open RC3 Ticket Queue

* **None — All RC3 Audit Tickets Closed (`S-01`..`S-08`, `M-01`..`M-09`, `R-01`..`R-09`, `SYS-01`..`SYS-03`).**
  All active RC3 bugs/hazards have been resolved in the `rome/` working tree (or confirmed intentional/hardware-protected by design). Only the deferred RatOS 2.1.0 upgrade items in Section 6 remain for the future `ratos-2.1` migration branch.

---

## 6. RatOS 2.1.0 Migration Backlog (Deferred Until Upgrade)

1. Remove legacy `_START_PRINT_AFTER_HEATING_EXTRUDER` override in `rome/klipper_macro/base/macros.cfg` (drops `X0/X1/Y0/Y1/INITIAL_TOOLHEAD/BOTH_TOOLHEADS/IDEX_MODE` from `PRIME_BLOB`/`PRIME_LINE`).
2. Retire forked RC3 `START_PRINT` & `_START_PRINT_BED_MESH` in `rome/printer_custom/customconfig.cfg` (move customizations strictly into `_USER_START_PRINT_*` hooks).
3. Reconcile `[heater_generic chamber]` vs RatOS 2.1.0's expected `[heater_generic chamber_heater]`.
4. Regenerate RC3 `16x16` Beacon Scan Compensation meshes for RatOS 2.1.0 final (`15,15` / `"auto"` or `"Contact"`).
5. Evaluate re-enabling `[ratos]` post-processor (`bypass_post_processing`) with ROME G-code.
6. Preserve `customconfig.cfg` EXP/SPI1 Z-stepper remap across RatOS 2.1.0 Configurator regenerations (prevents M5/M6 collision with `rome_extruder_3`/`4`).
7. Keep ROME sensor names distinct from RatOS 2.1.0 `toolhead_filament_sensor_t0` / `bowden_filament_sensor_t0`.
8. Delete orphaned `customhooks.cfg` on the Pi.

