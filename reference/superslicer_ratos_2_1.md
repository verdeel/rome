# SuperSlicer 2.7 Configuration for 4-Feeder ROME on RatOS 2.1.3

Reference slicer G-code configuration for **V-Core 3.1 (400) + Beacon + 4-Feeder ROME** (`ratos-2.1` branch).

---

## 1. Required SuperSlicer 2.7 Printer Settings
1. **Printer Settings -> General -> Capabilities -> Extruders:** `4` (`Single extruder multi material` enabled if using SuperSlicer wipe tower, or ROME Native mode).
2. **Printer Settings -> General -> Firmware -> G-code flavor:** `Klipper`.
3. **Printer Settings -> Custom G-code -> Options:**
   - **UNCHECK** `Emit temperature commands automatically` (prevents SuperSlicer from injecting `M104`/`M109`/`M140`/`M190` before `START_PRINT`).
   - **CHECK** `Only custom Start G-code`.
   - **Relative E distances:** `Enabled` (`M83`, required by ROME).

---

## 2. Start G-code (4-Feeder ROME Native Mode — Recommended)

Copy into **Printer Settings -> Custom G-code -> Start G-code** (must keep `START_PRINT ...` on a single line):

```gcode
START_PRINT EXTRUDER_TEMP={first_layer_temperature[0]},{first_layer_temperature[1]},{first_layer_temperature[2]},{first_layer_temperature[3]} EXTRUDER_OTHER_LAYER_TEMP={temperature[0]},{temperature[1]},{temperature[2]},{temperature[3]} FAN_PCT={if fan_always_on[0]}{default_fan_speed[0]}{else}0{endif},{if fan_always_on[1]}{default_fan_speed[1]}{else}0{endif},{if fan_always_on[2]}{default_fan_speed[2]}{else}0{endif},{if fan_always_on[3]}{default_fan_speed[3]}{else}0{endif} BED_TEMP={first_layer_bed_temperature[initial_tool]} START_CHAMBER_TEMP={chamber_temperature[initial_tool]} CHAMBER_TEMP={chamber_temperature[initial_tool]} INITIAL_TOOL={initial_tool} TOTAL_LAYER_COUNT={total_layer_count} X0={first_layer_print_min[0]} Y0={first_layer_print_min[1]} X1={first_layer_print_max[0]} Y1={first_layer_print_max[1]} WIPE_TOWER={has_wipe_tower} WIPE_TOWER_X={wipe_tower_x} WIPE_TOWER_Y={wipe_tower_y} WIPE_TOWER_WIDTH={wipe_tower_width} WIPE_TOWER_ROTATION_ANGLE={wipe_tower_rotation_angle}
```

### Why Each Token Uses This Exact 4-Extruder Syntax
* `EXTRUDER_TEMP={first_layer_temperature[0]},...,{first_layer_temperature[3]}` & `EXTRUDER_OTHER_LAYER_TEMP={temperature[0]},...,{temperature[3]}`: RatOS 2.1.3 `START_PRINT` indexes `extruder_first_layer_temp[initial_tool]` (`0..3`) and enforces mandatory parameter checks on both keys.
* `FAN_PCT={if fan_always_on[0]}{default_fan_speed[0]}{else}0{endif},...,{if fan_always_on[3]}{default_fan_speed[3]}{else}0{endif}`: SuperSlicer 2.7 uses `default_fan_speed[0..3]` (rather than PrusaSlicer's `min_fan_speed`) for steady-state part cooling, and guarding with `fan_always_on[i]` ensures profiles with `Keep fan always on` unchecked (such as 0%-fan ABS/PC profiles that retain a greyed-out `default_fan_speed` number) pass `0` cleanly. Consumed by `[pid_profiles]` (`klipper_extra/pid_profiles.py`) to select the closest 4D `(FAN_PCT, EXTRUDER_OTHER_LAYER_TEMP, CHAMBER_TEMP, BED_TEMP)` hotend PID profile after `PRIME_BLOB` and across multi-material toolchanges (older G-code files omitting `FAN_PCT` automatically fall back to 3D thermal matching).
* `BED_TEMP={first_layer_bed_temperature[initial_tool]}` & `CHAMBER_TEMP={chamber_temperature[initial_tool]}`: In a 4-extruder SuperSlicer profile, unindexed `[first_layer_bed_temperature]` expands to a 4-element comma list (`110,110,110,110`) which fails `params.BED_TEMP|float` in native RatOS `START_PRINT`. Indexing by `[initial_tool]` passes a clean scalar temperature.
* `INITIAL_TOOL={initial_tool}`: Passes the 0-based active initial extruder (`0..3`), which `_USER_START_PRINT_AFTER_HEATING_EXTRUDER` maps to 1-based ROME feeder `1..4` (`LOAD_TOOL TOOL={initial_tool + 1}`).
* `WIPE_TOWER*`: Captured by `ROME_INIT_PRINT` inside `_USER_START_PRINT` so ROME's `ooze_ex` streaks strictly within the active wipe-tower bounds (and automatically disables X-streaking on single-color prints where `WIPE_TOWER=0`).

*(Optional Slicer Tip-Forming Mode: If a profile uses `ROME_START_PRINT COOLING_TUBE_RETRACTION=...` on the line before `START_PRINT`, `rome.py`'s `_armed_by_rome_start_print` latch automatically preserves those mode and wipe-tower parameters through `START_PRINT`.)*

---

## 3. Tool Change, Layer Change, End & Filament G-code

* **Tool Change G-code (`Printer Settings -> Custom G-code -> Tool change G-code`):**
  ```gcode
  {if layer_num >= 0}CHANGE_TOOL TOOL=[next_extruder]{endif}
  ```
  *(Note: Standalone `T0..T3` commands automatically emitted by SuperSlicer in 4-extruder mode are handled safely as quiet no-ops by `[gcode_macro T0..T3]` so `CHANGE_TOOL` never double-triggers.)*
* **Pause Print G-code (`Printer Settings -> Custom G-code -> Pause print G-code`):**
  ```gcode
  PAUSE
  ```
* **Color Change G-code (`Printer Settings -> Custom G-code -> Color change G-code`):**
  ```gcode
  M600
  ```
  *(Note: `M600` is overridden in `rome.cfg` to pause and park safely at the front via `_PAUSE_ROME` without running stock RatOS's 165 mm `UNLOAD_FILAMENT` bowden yank. Use `ROME_UNLOAD_TOOL` / `ROME_LOAD_TOOL TOOL=1..4` in Mainsail before clicking `RESUME`.)*
* **After Layer Change G-code (`Printer Settings -> Custom G-code -> After layer change G-code`):**
  ```gcode
  _ON_LAYER_CHANGE LAYER={layer_num + 1}
  ```
* **End G-code (`Printer Settings -> Custom G-code -> End G-code`):**
  ```gcode
  ROME_END_PRINT
  ```
* **Filament Start G-code (`Filament Settings -> Custom G-code -> Start G-code`):**
  ```gcode
  SET_PA VALUE=0.03 SMOOTH=0.04
  ```
  *(If a filament profile omits `SET_PA`, `_USER_START_PRINT` automatically resets `extruder` and `rome_extruder_1..4` to `0.03` / `0.04` at print start so stale PA from a prior material is never inherited.)*

