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
START_PRINT EXTRUDER_TEMP={first_layer_temperature[0]},{first_layer_temperature[1]},{first_layer_temperature[2]},{first_layer_temperature[3]} EXTRUDER_OTHER_LAYER_TEMP={temperature[0]},{temperature[1]},{temperature[2]},{temperature[3]} FAN_PCT={if fan_always_on[0]}{default_fan_speed[0]}{else}0{endif},{if fan_always_on[1]}{default_fan_speed[1]}{else}0{endif},{if fan_always_on[2]}{default_fan_speed[2]}{else}0{endif},{if fan_always_on[3]}{default_fan_speed[3]}{else}0{endif} BED_TEMP={first_layer_bed_temperature[initial_tool]} START_CHAMBER_TEMP={chamber_temperature[initial_tool]} CHAMBER_TEMP={chamber_temperature[initial_tool]} INITIAL_TOOL={initial_tool} TOOLS_USED={is_extruder_used[0]},{is_extruder_used[1]},{is_extruder_used[2]},{is_extruder_used[3]} FILAMENT_TYPE={filament_type[0]},{filament_type[1]},{filament_type[2]},{filament_type[3]} TOTAL_LAYER_COUNT={total_layer_count} X0={first_layer_print_min[0]} Y0={first_layer_print_min[1]} X1={first_layer_print_max[0]} Y1={first_layer_print_max[1]} WIPE_TOWER={has_wipe_tower} WIPE_TOWER_X={wipe_tower_x} WIPE_TOWER_Y={wipe_tower_y} WIPE_TOWER_WIDTH={wipe_tower_width} WIPE_TOWER_ROTATION_ANGLE={wipe_tower_rotation_angle} TOOL_COLORS={if extruder_colour[0] != ""}{extruder_colour[0]}{else}{filament_colour[0]}{endif},{if extruder_colour[1] != ""}{extruder_colour[1]}{else}{filament_colour[1]}{endif},{if extruder_colour[2] != ""}{extruder_colour[2]}{else}{filament_colour[2]}{endif},{if extruder_colour[3] != ""}{extruder_colour[3]}{else}{filament_colour[3]}{endif}
```

### Why Each Token Uses This Exact 4-Extruder Syntax
* `EXTRUDER_TEMP={first_layer_temperature[0]},...,{first_layer_temperature[3]}` & `EXTRUDER_OTHER_LAYER_TEMP={temperature[0]},...,{temperature[3]}`: RatOS 2.1.3 `START_PRINT` indexes `extruder_first_layer_temp[initial_tool]` (`0..3`) and enforces mandatory parameter checks on both keys.
* `FAN_PCT={if fan_always_on[0]}{default_fan_speed[0]}{else}0{endif},...,{if fan_always_on[3]}{default_fan_speed[3]}{else}0{endif}`: SuperSlicer 2.7 uses `default_fan_speed[0..3]` (rather than PrusaSlicer's `min_fan_speed`) for steady-state part cooling, and guarding with `fan_always_on[i]` ensures profiles with `Keep fan always on` unchecked (such as 0%-fan ABS/PC profiles that retain a greyed-out `default_fan_speed` number) pass `0` cleanly. Consumed by `[pid_profiles]` (`klipper_extra/pid_profiles.py`) to select the closest 4D `(FAN_PCT, EXTRUDER_OTHER_LAYER_TEMP, CHAMBER_TEMP, BED_TEMP)` hotend PID profile after `PRIME_BLOB` and across multi-material toolchanges (older G-code files omitting `FAN_PCT` automatically fall back to 3D thermal matching).
  * **4028 Blower PLA Fan Cap:** Cap PLA part-cooling fan speed at **`50%` max** in **Filament Settings -> Cooling** (`default_fan_speed` / `max_fan_speed` <= `50%`) to match the 4-point runtime PID ladder (`PLA 215 °C / 55 °C bed / 30 °C chamber / 50% fan [M106 S128]`, `PETG 245 °C / 80 °C / 40 °C / 40%`, `ASA 265 °C / 110 °C / 55 °C / 0%`, `ASA 265 °C / 110 °C / 55 °C / 25%`).
* `BED_TEMP={first_layer_bed_temperature[initial_tool]}` & `CHAMBER_TEMP={chamber_temperature[initial_tool]}`: In a 4-extruder SuperSlicer profile, unindexed `[first_layer_bed_temperature]` expands to a 4-element comma list (`110,110,110,110`) which fails `params.BED_TEMP|float` in native RatOS `START_PRINT`. Indexing by `[initial_tool]` passes a clean scalar temperature.
* `INITIAL_TOOL={initial_tool}`: Passes the 0-based active initial extruder (`0..3`), which `_USER_START_PRINT_AFTER_HEATING_EXTRUDER` maps to 1-based ROME feeder `1..4` (`LOAD_TOOL TOOL={initial_tool + 1}`).
* `TOOLS_USED={is_extruder_used[0]},...,{is_extruder_used[3]}`, `FILAMENT_TYPE={filament_type[0]},...,{filament_type[3]}`, & trailing `TOOL_COLORS=...` (plus optional `EXTRUDER_COLORS=...`): Consumed by `ROME_PREFLIGHT_CHECK` / `ROME_INIT_PRINT` at the very top of `_USER_START_PRINT` **before** homing, bed heating, or chamber soaking:
  * **All 4 Filament Colors Synced (`sync_all_slicer_colors: 1`, default):** Syncs and persists (`SAVE_VARIABLE` -> `rome_spool_1..4`) the colors (and `FILAMENT_TYPE`) for **all 4 lanes (`T0..T3`)**, even on single-filament prints where `TOOLS_USED` only uses one feeder (e.g. `TOOLS_USED=false,true,false,false` / `T1`), without triggering color-mismatch abort popups when SuperSlicer slot colors change. Every populated rear feeder (`filament_detected == True`) displays a solid colored circle (`<hex6>`), empty feeders display a hollow colored ring (`<hex6>fe`), and once loaded into `toolhead_filament_sensor`, the active tool (`T{N-1}`) fills its **entire button background** with that filament's color and paired contrast text.
  * **Automatic `.gcode` Footer Fallback for Existing Files:** When `TOOL_COLORS` is omitted on older `.gcode` files on the Pi, `rome.py` automatically parses `; extruder_colour = ...`, `; filament_colour = ...`, `; filament_type = ...`, and `; first_layer_temperature = ...` from the last 64 KB of `virtual_sdcard`'s active `.gcode` file so existing files display all 4 filament colors too.
  * **Empty Unused Feeders Never Block:** Physical `filament_detected == True` preflight checks (and cross-polymer safety checks against manually saved tags) are restricted strictly to `TOOLS_USED` (falling back cleanly to `INITIAL_TOOL` when `TOOLS_USED` is omitted), so an empty unused feeder never blocks a print. (Set `sync_all_slicer_colors: 0` under `[rome]` if you want strict Printer-Master color-mismatch popups on used lanes.)
  * **Deadlock-Free Resolution Modal:** If any used feeder is missing filament (`filament_detected == False`) or has a conflicting polymer/temperature (`>= 25 °C` delta), `START_PRINT` aborts cleanly via `gcmd.error(...)` (releasing `gcode.mutex` immediately with zero `PAUSE_BASE` deadlock) and opens an interactive Mainsail modal (`Continue Anyway (Keep Printer Tags)`, `Update Feeder Tag to Slicer & Start`, `Re-check Sensors & Start`, `Cancel / Open Spool Manager`).
  * **Why `TOOL_COLORS` Sits at the End of `START_PRINT`:** SuperSlicer emits `#RRGGBB` hex tokens with a leading `#`, and standard Klipper `extended_r` treats `#` as an inline comment delimiter. Keeping `TOOL_COLORS` as the final parameter protects all preceding arguments while `rome.py` automatically recovers `#RRGGBB` tokens from the active SD G-code header (first 64 KB, past `400x300` thumbnails) and footer.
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

---

## 4. Exclude Object, Thumbnails & Moonraker Direct Upload

1. **Exclude Object & Adaptive Bed Meshing (`Print Settings -> Output options`):**
   - Set **Label objects** to **`OctoPrint comments`** (or **`Firmware-specific`** / Klipper `EXCLUDE_OBJECT_DEFINE` comments).
   - Moonraker's `[file_manager] enable_object_processing: True` and Klipper's `[exclude_object]` automatically parse object bounds on upload so you can cancel individual failed parts mid-print in Mainsail and keep RatOS adaptive meshing accurate.
2. **Mainsail G-code Thumbnails (`Printer Settings -> General -> Firmware`):**
   - **G-code thumbnails:** `32x32, 400x300`
   - **Format of G-code thumbnails:** `PNG`
3. **Direct Moonraker Upload (`Physical Printer` gear icon next to Printer preset):**
   - **Host Type:** `OctoPrint` (or `Moonraker` in SuperSlicer 2.7)
   - **Hostname, IP or URL:** `http://192.168.0.52`
   - **API Key / Password:** *(leave blank on trusted LAN)*
   - Click **Test** to verify Moonraker connectivity, then use **Upload and Print** directly from SuperSlicer.

