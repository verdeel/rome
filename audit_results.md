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
| **M-02** | Open (Bug) | `printer_custom/customutils.cfg` L18–22 | `_USER_START_PRINT_BEFORE_HOMING` contains literal unexpanded slicer placeholders `TARGET=[first_layer_bed_temperature]` and `TARGET=[chamber_temp]`. | Klipper cannot parse bracketed placeholders as floats. |
| **M-03** | Open (Bug) | `printer_custom/customutils.cfg` L64–72 | `_USER_START_PRINT_AFTER_HEATING_EXTRUDER` reads `params.TOOL|default(-2)|int` (`TOOL=-1` crashes `LOAD_TOOL` if slicer sends `INITIAL_TOOL`), and `params.EXTRUDER_TEMP|default(150)|int` evaluates to `0` on comma-separated temps (`250,250`). | Check against active slicer Start G-code and add safe fallback parsing. |
| **M-04** | Open (Bug) | `printer_custom/customutils.cfg` L35–56 | `_USER_START_PRINT_AFTER_HEATING_BED` resets `bed_heat_soak_time = 1200` on every print (undoing `No_Soak`/`Set_Heatsoak` for next print), skips waiting when `chamber_temp <= 45`, and `TEMPERATURE_WAIT ... MAXIMUM={chamber_temp + 18}` on `chamber_heater` can stall if heater core stays hot. | Review desired chamber wait & heatsoak persistence behavior. |
| **M-05** | Open (Bug) | `printer_custom/customutils.cfg` L81, L114, L135–139, L157, L171–178 | `HEAT_AND_WAIT` echoes literal `chamber_temp`; `_START_PRINT_HEAT_CHAMBER` uses invalid `SENSOR=chamber`; `TURN_OFF_HEATERS_CUSTOM` uses `M140 T0 S0` and leaves `chamber`/`Dryer_heater` on; `DELAYED_COOLDOWN` calls undefined `M81`; `gradual_cooldown` has duplicate `if/else` branches and leaves `chamber` hot until bed `<50°C`. | Review and clean up individually. |
| **M-06** | Open (Bug) | `printer_custom/custombeacon.cfg` L5, L8–25, L77–99 | `SETBEACON_PLA` typo (`Contact_050_30_C` vs `Contact_50_30_C`); `SETBEACON_PLA`/`ASA` missing inner quotes (`VALUE='...'` fails literal parse); missing space before `MAXIMUM=` (L5, L18); `Yes/No_Extruder_Soak` & `No_Soak` suffer Jinja read-after-write trap (always print stale value, plus undefined `var_hotend_heat_soak_time`). | Straightforward syntax fixes. |
| **M-07** | Open (Bug) | `printer_custom/customconfig.cfg` L24 | `variable_beacon_scan_compensation_profile: "Contact"` does not exist in `printer.cfg` `SAVE_CONFIG` (only `Contact_50_30_C` and `Contact_110_50_C` exist). | Set default to an existing profile or recreate `"Contact"`. |
| **M-08** | Open (Bug) | `printer_custom/custommacros.cfg` L45–122 | `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION` is shadowed by `rome.cfg` (dead code). `TIP_FORMING` runs `G0 E-80` before `G92 E0`/`M83`, hardcodes `TEMP=250`, duplicates chamber temp, and extrudes `G0 E65` *after* `UNLOAD_TOOL`. | Clean up or remove shadowed macro. |
| **M-09** | **Slicer-Handled (Fallback)** | `RatOS.cfg` L127 vs `klipper_macro/extruder_feeder.cfg` | At boot, `[extruder]` has `pressure_advance: 0.03` while `rome_extruder_1..4` have `0.0`. Normally set by slicer filament G-code (`SET_PA`), but mismatched if a filament profile omits PA G-code. | Add safe default `pressure_advance` / `smooth_time` fallback or call `SET_PA` in `START_PRINT`. |

---

## 3. ROME Python Extra & Macro Integration (`klipper_extra/rome.py`, `klipper_macro/`, `printer_custom/rome.cfg`)

| ID | Status | File & Lines | Finding | Notes / Planned Action |
| :--- | :--- | :--- | :--- | :--- |
| **R-01** | **Resolved** | `klipper_macro/extruder_feeder.cfg`; `printer_custom/rome.cfg`; `klipper_extra/rome.py` | `extruder_feeder.cfg` included `rapido_hf.cfg` (`wipe_tower_acceleration: 10000`), and `after_change()` never restored previous `M204`. | **Fixed:** Commented out `rapido_hf.cfg` in `extruder_feeder.cfg`, set `wipe_tower_acceleration: 10000` explicitly in `rome.cfg`, and added `M204` save/restore around toolchanges (`save_and_set_wipe_tower_accel` / `restore_previous_accel`). |
| **R-02** | **Resolved** | `klipper_extra/rome.py`; `printer_custom/customutils.cfg` | `ooze_ex` used hardcoded `wipe_tower_x = 170`, `wipe_tower_width = 60` without parsing `WIPE_TOWER_*` or clamping to bed limits. | **Fixed:** Added `WIPE_TOWER*` parsing (`ROME_INIT_PRINT` / `ROME_SET_WIPE_TOWER` / `ROME_START_PRINT`), axis-bounds clamping, `G90` assertion, and automatic stationary fallback when wipe-tower coordinates are absent or `WIPE_TOWER=0`. |
| **R-03** | **Resolved** | `klipper_extra/rome.py`; `printer_custom/customutils.cfg` | Per-print state (`Filament_Changes`, `exchange_old_position`, `Paused`, `Homed`, `runout_detected`, `infinite_spool`, `Filament_Cache`) persisted across `START_PRINT` / `CANCEL_PRINT`. | **Fixed:** Added `ROME_INIT_PRINT` (with `_armed_by_rome_start_print` one-shot latch so preceding `ROME_START_PRINT` `mode`/cooling-tube/`WIPE_TOWER_*` stay intact, and UI `infinite_spool` is preserved across print start), `ROME_CANCEL_PRINT`, wrapped `CANCEL_PRINT`, `ROME_END_PRINT` reset, and `ROME_STATUS` (`[ROME-DBG-01..12]`). |
| **R-04** | Open (Bug) | `klipper_extra/rome.py` L364, L716–734, L788 | Unbounded `while` loop in `can_home()` and `99,999,999` / `99,999` synchronous `M400` loops in manual load/unload (`tool > tool_count`) freeze Klipper's G-code queue until `M112` / `FIRMWARE_RESTART`. | Cap loop iterations and fail cleanly into pause/error. |
| **R-05** | Open (Bug) | `klipper_extra/rome.py` L258–304 | `cmd_UNLOAD_ALL(self)` missing `param` (`TypeError` via G-code), undefined `tool` (`NameError` on L284), and `select_tool(-1)` syncs all 4 feeders simultaneously (retracting parked spools 2–4). | Fix signature, variable, and per-feeder handling. |
| **R-06** | Open (Bug) | `klipper_extra/rome.py` L85–97, L406–447, L520–560 | `feeder_3`/`feeder_4` sensors not looked up in `execute_handle_connect` and excluded from `infinite_spool`; `F_INSERT` unconditionally syncs inserted feeder to `extruder` and feeds `1410 mm` (spinning toolhead gears mid-print/pause). | Guard `F_INSERT` against active/paused print states; extend feeder lookup/infinite spool to 1–4. |
| **R-07** | Open (Bug) | `klipper_macro/extruder_feeder.cfg`; `printer_custom/rome.cfg` | `pause_on_runout: True` on all 4 feeder sensors triggers RatOS `PAUSE` *before* `F_RUNOUT`, even when an inactive feeder opens or `infinite_spool` is enabled. | Review `pause_on_runout: False` + controlled pause inside `F_RUNOUT`. |
| **R-08** | Open (Bug) | `klipper_extra/rome.py` L102–118, L857, L881, L1383; `klipper_macro/base/macros.cfg` L75–83 | `PAUSE_state` overwritten on every toolchange; `_PAUSE_ROME` calls `PAUSE_BASE` directly (bypassing RatOS `PAUSE` park/state), while Mainsail/autoload call RatOS `RESUME`; `heater_timeout_handler` uninitialized (`AttributeError` if `disable_heater_timeout` called); `resume_rome()` unregistered. | Align ROME pause/resume with RatOS `PAUSE`/`RESUME` and distinct state name. |
| **R-09** | Open (Bug) | `klipper_extra/rome.py` L2, L4, L1148–1149, L1326–1331; `printer_custom/rome.cfg` L61 | Unused imports (`SSLSocket`, `re.T`); `cache_filament()` never called; `uncache_all()` off-by-one (`range(0, tool_count - 1)` skips Feeder 4); `G0 X...` moves don't assert `G90`; `_EXTRUDER_ERROR` silenced in `rome.cfg`. | Clean up during `rome.py` hardening pass. |

---

## 4. System, Moonraker & Crowsnest

| ID | Status | File & Lines | Finding | Notes / Planned Action |
| :--- | :--- | :--- | :--- | :--- |
| **SYS-01** | **Resolved** | `printer_custom/crowsnest.conf`; `install.sh` | `log_level: verbose` with `delete_log: false` wrote verbose logs continuously to SD card across reboots. | **Fixed:** Added `printer_custom/crowsnest.conf` (`log_level: quiet`, `delete_log: true`) symlinked + backed up once by `install.sh` with `crowsnest` restart. |
| **SYS-02** | **Resolved** | `reference/moonraker.conf` L7–8 | `RatOS/moonraker.conf` sets `enable_object_processing = False` while `customconfig.cfg` sets `bypass_post_processing: True`. | **Fixed in `reference/moonraker.conf`:** Added `[file_manager] enable_object_processing: True` (apply same 2-line block once to live `~/printer_data/config/moonraker.conf` on Pi). |
| **SYS-03** | **Intentional (Closed)** | `reference/moonraker.conf` / `reference/printer.cfg` | `moonraker-timelapse` is installed in Moonraker, while `timelapse.cfg` is not `[include]`d in `printer.cfg`. | **Closed as intentional:** `timelapse.cfg` kept unincluded. |

---

## 5. Remaining Open RC3 Ticket Queue (Suggested Small Batches)

* **Batch 2 — `START_PRINT` Hooks, Beacon Macros & PA Fallback (`M-02`..`M-09`):**
  * `M-02`: Fix unexpanded `[first_layer_bed_temperature]` / `[chamber_temp]` tokens in `_USER_START_PRINT_BEFORE_HOMING`.
  * `M-03`: Harden `TOOL` / `INITIAL_TOOL` and comma-separated `EXTRUDER_TEMP` parsing in `_USER_START_PRINT_AFTER_HEATING_EXTRUDER`.
  * `M-04`: Stop clobbering `bed_heat_soak_time` in `_USER_START_PRINT_AFTER_HEATING_BED` and review chamber wait threshold (`>45°C`) / `chamber_heater` max wait.
  * `M-05`: Fix `HEAT_AND_WAIT` echo, `SENSOR="heater_generic chamber"`, `TURN_OFF_HEATERS_CUSTOM`, undefined `M81`, and `gradual_cooldown` chamber step-down.
  * `M-06` & `M-07`: Fix `SETBEACON_PLA` `'Contact_050_30_C'` typo & inner quotes, `MAXIMUM=` spacing, Jinja read-after-write echo in `custombeacon.cfg`, and default `beacon_scan_compensation_profile` in `customconfig.cfg`.
  * `M-08`: Remove shadowed `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION` in `custommacros.cfg` and fix `TIP_FORMING`.
  * `M-09`: Add boot/print-start PA fallback across `extruder` + `rome_extruder_1..4`.
* **Batch 3 — `rome.py` & Sensor Hardening (`R-04`..`R-09`):**
  * `R-04`: Replace unbounded / multi-hour synchronous `M400` loops in `can_home()` and manual load/unload (`tool > tool_count`) with bounded timeouts.
  * `R-05`: Fix `cmd_UNLOAD_ALL(self, param)` signature, undefined `tool`, and all-feeder `select_tool(-1)` retraction.
  * `R-06` & `R-07`: Guard `F_INSERT` against active/paused prints, extend `infinite_spool` to feeders 1–4, and fix `pause_on_runout: True` pausing on inactive feeder runout.
  * `R-08`: Separate toolchange `SAVE_GCODE_STATE` name from `PAUSE_state` and align `_PAUSE_ROME`/`_RESUME_ROME` with RatOS `PAUSE`/`RESUME`.
  * `R-09`: Fix `uncache_all()` off-by-one (`tool_count - 1`) and re-enable `_EXTRUDER_ERROR` console visibility in `rome.cfg`.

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

