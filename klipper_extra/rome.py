import time
from math import fabs
import logging

# -----------------------------------------------------------------------------------------------------------------------------
# Diagnostic Flags (toggle off to silence non-error [ROME-DBG-xx] console output)
# -----------------------------------------------------------------------------------------------------------------------------
DEBUG_STATE = True
DEBUG_ACCEL = True
DEBUG_OOZE_EX = True


class ROME:
    """Klipper [rome] extra managing 4-feeder multi-extruder synchronization,
    toolhead filament sensing, toolchange unload/load sequences, and ooze_ex."""

    # -----------------------------------------------------------------------------------------------------------------------------
    # Initialize
    # -----------------------------------------------------------------------------------------------------------------------------
    def __init__(self, config):
        """Initialize ROME object from [rome] config section and register G-code/events."""
        self.config = config
        self.printer = self.config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        self.toolhead = None
        self.extruder = None
        self.pheaters = None
        self.heater = None
        self.heater_timeout_handler = None
        self._orig_cancel_print_handler = None
        self.toolhead_filament_sensor = self.printer.lookup_object("filament_switch_sensor toolhead_filament_sensor")
        self.f1_filament_sensor = None
        self.f2_filament_sensor = None
        self.f3_filament_sensor = None
        self.f4_filament_sensor = None
        self.y1_filament_sensor = None
        self.y2_filament_sensor = None
        self.z_filament_sensor = None

        self.load_settings()
        self.register_commands()
        self.register_handle_connect()

    def load_settings(self):
        """Read [rome] configuration parameters and initialize default runtime state."""
        self.idler_stepper = None

        self.rome_setup = self.config.getint('rome_setup', 0)

        self.Filament_Cache = []
        self.tool_count = self.config.getint('tool_count', 2)
        for i in range(1, self.tool_count + 1):
            self.Filament_Cache.append(False)

        self.idle_timeout = self.config.getint('idle_timeout', 3600)
        self.heater_timeout = self.config.getfloat('heater_timeout', 600.0)
        self.unload_filament_after_print = self.config.getfloat('unload_filament_after_print', 1)
        self.wipe_tower_acceleration = self.config.getfloat('wipe_tower_acceleration', 5000.0)
        self.use_ooze_ex = self.config.getfloat('use_ooze_ex', 1)

        self.runout_detected = False
        self.infinite_spool = False
        self.busy = False
        self.prev_max_accel = None
        self._armed_by_rome_start_print = False
        self.cooling_tube_retraction = 0.0
        self.cooling_tube_length = 0.0
        self.parking_pos_retraction = 0.0
        self.extra_loading_move = 0.0
        self.wipe_tower_configured = False
        self.wipe_tower_enabled = False
        self.wipe_tower_x = 0.0
        self.wipe_tower_y = 0.0
        self.wipe_tower_width = 0.0
        self.wipe_tower_rotation_angle = 0.0

        if self.config.getfloat('use_filament_caching', 1) == 1:
            self.use_filament_caching = True
        else:
            self.use_filament_caching = False

        if self.config.getfloat('extruder_push_and_pull_test', 1) == 1:
            self.extruder_push_and_pull_test = True
        else:
            self.extruder_push_and_pull_test = False

        self.nozzle_loading_speed_mms = self.config.getfloat('nozzle_loading_speed_mms', 10.0)
        self.filament_homing_speed_mms = self.config.getfloat('filament_homing_speed_mms', 75.0)
        self.filament_parking_speed_mms = self.config.getfloat('filament_parking_speed_mms', 50.0)

        self.toolhead_sensor_to_bowden_cache_mm = self.config.getfloat('toolhead_sensor_to_bowden_cache_mm', 100.0)
        self.toolhead_sensor_to_bowden_parking_mm = self.config.getfloat('toolhead_sensor_to_bowden_parking_mm', 100.0)
        self.toolhead_sensor_to_extruder_gear_mm = self.config.getfloat('toolhead_sensor_to_extruder_gear_mm', 45.0)
        self.extruder_gear_to_parking_position_mm = self.config.getfloat('extruder_gear_to_parking_position_mm', 40.0)
        self.parking_position_to_nozzle_mm = self.config.getfloat('parking_position_to_nozzle_mm', 65.0)

    def register_handle_connect(self):
        """Subscribe to Klipper lifecycle events for object lookup and macro wrapping."""
        self.printer.register_event_handler("klippy:connect", self.execute_handle_connect)
        self.printer.register_event_handler("klippy:ready", self.execute_handle_ready)

    def execute_handle_connect(self):
        """Resolve printer motion, heater, optional MMU stepper, and filament sensor objects."""
        self.toolhead = self.printer.lookup_object('toolhead')
        self.extruder = self.printer.lookup_object('extruder')
        self.pheaters = self.printer.lookup_object('heaters')
        self.heater = self.extruder.get_heater()

        if self.rome_setup == 1:
            for manual_stepper in self.printer.lookup_objects('manual_stepper'):
                rail_name = manual_stepper[1].get_steppers()[0].get_name()
                if rail_name == 'manual_stepper idler_stepper':
                    self.idler_stepper = manual_stepper[1]
            if self.idler_stepper is None:
                raise self.config.error("Idler Stepper not found!")

        for filament_sensor in self.printer.lookup_objects('filament_switch_sensor'):
            sensor_name = filament_sensor[1].runout_helper.name
            if sensor_name == 'feeder_1_filament_sensor':
                self.f1_filament_sensor = filament_sensor[1]
            if sensor_name == 'feeder_2_filament_sensor':
                self.f2_filament_sensor = filament_sensor[1]
            if sensor_name == 'feeder_3_filament_sensor':
                self.f3_filament_sensor = filament_sensor[1]
            if sensor_name == 'feeder_4_filament_sensor':
                self.f4_filament_sensor = filament_sensor[1]
            if sensor_name == 'y1_filament_sensor':
                self.y1_filament_sensor = filament_sensor[1]
            if sensor_name == 'y2_filament_sensor':
                self.y2_filament_sensor = filament_sensor[1]
            if sensor_name == 'z_filament_sensor':
                self.z_filament_sensor = filament_sensor[1]

    def execute_handle_ready(self):
        """Wrap CANCEL_PRINT once Klipper is ready so cancelled prints reset ROME state
        without creating a rename_existing conflict with RatOS's CANCEL_PRINT macro."""
        if self._orig_cancel_print_handler is not None:
            return
        prev_desc = self.gcode.gcode_help.get('CANCEL_PRINT', 'Cancel the current print')
        orig_handler = self.gcode.register_command('CANCEL_PRINT', None)
        if orig_handler is not None:
            self._orig_cancel_print_handler = orig_handler
            self.gcode.register_command(
                'CANCEL_PRINT', self._handle_wrapped_cancel_print, desc=prev_desc
            )
            if DEBUG_STATE:
                self.gcode.respond_info("[ROME-DBG-04] Wrapped CANCEL_PRINT with ROME state reset hook")

    def _handle_wrapped_cancel_print(self, param):
        """Invoke RatOS's native CANCEL_PRINT handler, then clean up ROME per-print state."""
        try:
            if self._orig_cancel_print_handler is not None:
                self._orig_cancel_print_handler(param)
        finally:
            self.reset_print_state(cancel=True, origin="CANCEL_PRINT")

    # -----------------------------------------------------------------------------------------------------------------------------
    # Per-Print State & Wipe-Tower Management
    # -----------------------------------------------------------------------------------------------------------------------------
    def reset_print_state(self, cancel=False, reset_infinite_spool=False, origin="init"):
        """Reset per-print counters, flags, cache, wipe-tower bounds, and pending M204 override.
        Preserves self.infinite_spool across print start (unless cancel=True or
        reset_infinite_spool=True) so enabling SET_INFINITE_SPOOL in Mainsail before starting
        a print remains active. When cancel=True, also restores any active M204 override,
        clears Homed, and disables the toolhead runout sensor."""
        if cancel and self.toolhead is not None:
            self.restore_previous_accel()
        else:
            self.prev_max_accel = None

        self._armed_by_rome_start_print = False
        self.mode = "native"
        self.cooling_tube_retraction = 0.0
        self.cooling_tube_length = 0.0
        self.parking_pos_retraction = 0.0
        self.extra_loading_move = 0.0
        if cancel or reset_infinite_spool:
            self.infinite_spool = False
        self.runout_detected = False
        self.Paused = False
        self.Filament_Changes = 0
        self.ooze_move_x = 0
        self.exchange_old_position = None
        self.Filament_Cache = [False] * self.tool_count

        self.wipe_tower_configured = False
        self.wipe_tower_enabled = False
        self.wipe_tower_x = 0.0
        self.wipe_tower_y = 0.0
        self.wipe_tower_width = 0.0
        self.wipe_tower_rotation_angle = 0.0

        if cancel:
            self.Homed = False
            if self.toolhead_filament_sensor is not None:
                self.disable_toolhead_filament_sensor()

        if DEBUG_STATE:
            self.gcode.respond_info(
                "[ROME-DBG-01] Reset per-print state (origin=%s, cancel=%s, homed=%s, infinite_spool=%s)"
                % (origin, cancel, self.Homed, self.infinite_spool)
            )

    def configure_wipe_tower_from_params(self, param, allow_short_aliases=False, preserve_existing=False):
        """Parse optional slicer wipe-tower and mode parameters from ROME_START_PRINT / ROME_INIT_PRINT.
        Parameters (all optional):
          WIPE_TOWER: 1/0 or true/false (plus ENABLE when allow_short_aliases=True)
          WIPE_TOWER_X, WIPE_TOWER_Y, WIPE_TOWER_WIDTH, WIPE_TOWER_ROTATION_ANGLE
            (plus X, Y, WIDTH, ANGLE aliases only when allow_short_aliases=True)
          COOLING_TUBE_RETRACTION, COOLING_TUBE_LENGTH, PARKING_POS_RETRACTION, EXTRA_LOADING_MOVE
        When preserve_existing=True (armed by prior ROME_START_PRINT), existing mode/cooling-tube
        and wipe-tower values are kept unless explicitly passed again on START_PRINT."""
        ct_keys = (
            'COOLING_TUBE_RETRACTION',
            'COOLING_TUBE_LENGTH',
            'PARKING_POS_RETRACTION',
            'EXTRA_LOADING_MOVE',
        )
        has_ct_params = any(param.get(k, None) is not None for k in ct_keys)
        if not preserve_existing or has_ct_params:
            self.cooling_tube_retraction = param.get_float(
                'COOLING_TUBE_RETRACTION',
                self.cooling_tube_retraction if preserve_existing else 0.0,
            )
            self.cooling_tube_length = param.get_float(
                'COOLING_TUBE_LENGTH',
                self.cooling_tube_length if preserve_existing else 0.0,
            )
            self.parking_pos_retraction = param.get_float(
                'PARKING_POS_RETRACTION',
                self.parking_pos_retraction if preserve_existing else 0.0,
            )
            self.extra_loading_move = param.get_float(
                'EXTRA_LOADING_MOVE',
                self.extra_loading_move if preserve_existing else 0.0,
            )
            if (
                self.cooling_tube_retraction == 0.0
                and self.cooling_tube_length == 0.0
                and self.parking_pos_retraction == 0.0
                and self.extra_loading_move == 0.0
            ):
                self.mode = "native"
            else:
                self.mode = "slicer"

        wt_keys = (
            'WIPE_TOWER',
            'WIPE_TOWER_X',
            'WIPE_TOWER_Y',
            'WIPE_TOWER_WIDTH',
            'WIPE_TOWER_ROTATION_ANGLE',
        ) + (('ENABLE', 'X', 'Y', 'WIDTH', 'ANGLE') if allow_short_aliases else ())
        has_wt_params = any(param.get(k, None) is not None for k in wt_keys)

        if preserve_existing and not has_wt_params:
            if DEBUG_OOZE_EX:
                self.gcode.respond_info(
                    "[ROME-DBG-11] Preserved ROME_START_PRINT wipe-tower state (configured=%s, enabled=%s, x=%.2f, width=%.2f)"
                    % (self.wipe_tower_configured, self.wipe_tower_enabled, self.wipe_tower_x, self.wipe_tower_width)
                )
            return

        raw_wt = param.get('WIPE_TOWER', param.get('ENABLE', None) if allow_short_aliases else None)
        wt_explicitly_disabled = False
        if raw_wt is not None:
            wt_str = str(raw_wt).strip().lower()
            if wt_str in ('0', 'false', 'no', 'off'):
                wt_explicitly_disabled = True

        default_x = self.wipe_tower_x if (preserve_existing and self.wipe_tower_configured) else None
        default_y = self.wipe_tower_y if preserve_existing else 0.0
        default_w = self.wipe_tower_width if (preserve_existing and self.wipe_tower_configured) else None
        default_angle = self.wipe_tower_rotation_angle if preserve_existing else 0.0

        wt_x = param.get_float('WIPE_TOWER_X', param.get_float('X', default_x) if allow_short_aliases else default_x)
        wt_y = param.get_float('WIPE_TOWER_Y', param.get_float('Y', default_y) if allow_short_aliases else default_y)
        wt_w = param.get_float('WIPE_TOWER_WIDTH', param.get_float('WIDTH', default_w) if allow_short_aliases else default_w)
        wt_angle = param.get_float('WIPE_TOWER_ROTATION_ANGLE', param.get_float('ANGLE', default_angle) if allow_short_aliases else default_angle)

        if not wt_explicitly_disabled and wt_x is not None and wt_w is not None and wt_w > 0.0:
            self.wipe_tower_x = wt_x
            self.wipe_tower_y = wt_y if wt_y is not None else 0.0
            self.wipe_tower_width = wt_w
            self.wipe_tower_rotation_angle = wt_angle if wt_angle is not None else 0.0
            self.wipe_tower_enabled = True
            self.wipe_tower_configured = True
            if DEBUG_OOZE_EX:
                self.gcode.respond_info(
                    "[ROME-DBG-02] Wipe tower configured for ooze_ex (x=%.2f, y=%.2f, width=%.2f, angle=%.2f)"
                    % (self.wipe_tower_x, self.wipe_tower_y, self.wipe_tower_width, self.wipe_tower_rotation_angle)
                )
        else:
            self.wipe_tower_enabled = False
            self.wipe_tower_configured = False
            if DEBUG_OOZE_EX:
                self.gcode.respond_info(
                    "[ROME-DBG-03] Wipe tower coordinates not active (WIPE_TOWER=%s, X=%s, WIDTH=%s); ooze_ex X-moves skipped for this print"
                    % (raw_wt, wt_x, wt_w)
                )

    def is_ooze_ex_active(self):
        """Return True only when an active slicer toolchange has valid wipe-tower bounds for ooze_ex."""
        return (
            self.cmd_origin == "rome"
            and self.exchange_old_position is not None
            and self.use_ooze_ex != 0
            and self.wipe_tower_configured
            and self.wipe_tower_enabled
            and self.wipe_tower_width > 0.0
        )

    def save_and_set_wipe_tower_accel(self):
        """Cache active toolhead max_accel and apply wipe_tower_acceleration via M204."""
        th_status = self.toolhead.get_status(self.reactor.monotonic())
        self.prev_max_accel = float(th_status['max_accel'])
        self.gcode.run_script_from_command('M204 S' + str(self.wipe_tower_acceleration))
        if DEBUG_ACCEL:
            self.gcode.respond_info(
                "[ROME-DBG-05] Saved max_accel=%.1f and set wipe_tower_acceleration=%.1f"
                % (self.prev_max_accel, self.wipe_tower_acceleration)
            )

    def restore_previous_accel(self):
        """Restore the pre-toolchange max_accel via M204 if one was saved."""
        if self.prev_max_accel is not None:
            restored = self.prev_max_accel
            self.prev_max_accel = None
            self.gcode.run_script_from_command('M204 S' + str(restored))
            if DEBUG_ACCEL:
                self.gcode.respond_info(
                    "[ROME-DBG-06] Restored max_accel=%.1f after toolchange" % (restored,)
                )

    # -----------------------------------------------------------------------------------------------------------------------------
    # Heater Timeout Handler
    # -----------------------------------------------------------------------------------------------------------------------------
    def enable_heater_timeout(self):
        waketime = self.reactor.NEVER
        if self.heater_timeout:
            waketime = self.reactor.monotonic() + self.heater_timeout
        self.heater_timeout_handler = self.reactor.register_timer(self.execute_heater_timeout, waketime)

    def disable_heater_timeout(self):
        if self.heater_timeout_handler:
            self.reactor.update_timer(self.heater_timeout_handler, self.reactor.NEVER)

    def execute_heater_timeout(self, eventtime):
        if self.Paused:
            self.respond("Heater timeout detected!")
            self.extruder_set_temperature(0, False)
        nextwake = self.reactor.NEVER
        return nextwake

    # -----------------------------------------------------------------------------------------------------------------------------
    # G-Code Registration
    # -----------------------------------------------------------------------------------------------------------------------------
    def register_commands(self):
        self.gcode.register_command('HOME_ROME', self.cmd_HOME_ROME, desc=("HOME_ROME"))
        self.gcode.register_command('LOAD_TOOL', self.cmd_LOAD_TOOL, desc=("LOAD_TOOL"))
        self.gcode.register_command('SELECT_TOOL', self.cmd_SELECT_TOOL, desc=("SELECT_TOOL"))
        self.gcode.register_command('UNLOAD_TOOL', self.cmd_UNLOAD_TOOL, desc=("UNLOAD_TOOL"))
        self.gcode.register_command('EJECT_TOOL', self.cmd_EJECT_TOOL, desc=("EJECT_TOOL"))
        self.gcode.register_command('CHANGE_TOOL', self.cmd_CHANGE_TOOL, desc=("CHANGE_TOOL"))
        self.gcode.register_command('ROME_END_PRINT', self.cmd_ROME_END_PRINT, desc=("ROME_END_PRINT"))
        self.gcode.register_command('ROME_START_PRINT', self.cmd_ROME_START_PRINT, desc=("ROME_START_PRINT"))
        self.gcode.register_command('ROME_INSERT_GCODE', self.cmd_ROME_INSERT_GCODE, desc=("ROME_INSERT_GCODE"))
        self.gcode.register_command('ROME_RUNOUT_GCODE', self.cmd_ROME_RUNOUT_GCODE, desc=("ROME_RUNOUT_GCODE"))
        self.gcode.register_command('LOAD_FILAMENTS', self.cmd_LOAD_FILAMENTS, desc=("LOAD_FILAMENTS"))
        self.gcode.register_command('Z_HOME_TEST', self.cmd_Z_HOME_TEST, desc=("Z_HOME_TEST"))
        self.gcode.register_command('F_RUNOUT', self.cmd_F_RUNOUT, desc=("F_RUNOUT"))
        self.gcode.register_command('F_INSERT', self.cmd_F_INSERT, desc=("F_INSERT"))
        self.gcode.register_command('UNLOAD_ALL', self.cmd_UNLOAD_ALL, desc=("UNLOAD_ALL"))
        self.gcode.register_command('_SET_INFINITE_SPOOL', self.cmd_SET_INFINITE_SPOOL, desc=("SET_INFINITE_SPOOL"))
        self.gcode.register_command('ROME_INIT_PRINT', self.cmd_ROME_INIT_PRINT, desc=("Reset ROME per-print state and configure optional wipe-tower bounds"))
        self.gcode.register_command('ROME_CANCEL_PRINT', self.cmd_ROME_CANCEL_PRINT, desc=("Reset ROME state after a cancelled print"))
        self.gcode.register_command('ROME_SET_WIPE_TOWER', self.cmd_ROME_SET_WIPE_TOWER, desc=("Configure wipe-tower coordinates for ooze_ex"))
        self.gcode.register_command('ROME_STATUS', self.cmd_ROME_STATUS, desc=("Display current ROME internal state and sensor status"))

    def cmd_SELECT_TOOL(self, param):
        tool = param.get_int('TOOL', None, minval=-1, maxval=self.tool_count+2)
        self.select_tool(tool)

    def cmd_LOAD_TOOL(self, param):
        self.cmd_origin = "gcode"
        tool = param.get_int('TOOL', None, minval=0, maxval=self.tool_count+3)
        temp = param.get_int('TEMP', None, minval=-1, maxval=self.heater.max_temp)
        
        self.respond("Load: " + str(tool))
        
        # load tool
        if not self.load_tool(tool, temp, True):

            self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
            self.respond("#pause_rome activated, error drnhg load tl")
            self.pause_rome()
            return
        
        return
    
    def cmd_UNLOAD_TOOL(self, param):
        self.cmd_origin = "gcode"
        #tool = param.get_int('TOOL', None, minval=-1, maxval=self.tool_count+3)
        temp = param.get_int('TEMP', None, minval=-1, maxval=self.heater.max_temp)

        # set hotend temperature
        if temp > 0:
            self.extruder_set_temperature(temp, True)

        #self.respond("Unload - selected filament: " + str(self.Selected_Filament))
        
        if self.toolhead_filament_sensor_triggered():
            self.respond("Something is in there...")
            self.unload_tool(-1, False)

    def cmd_EJECT_TOOL(self, param):
        tool = param.get_int('TOOL', None, minval=-1, maxval=self.tool_count+3)
        self.eject_filament(tool)

    def cmd_HOME_ROME(self, param):
        self.Homed = False
        if not self.home():
            self.respond("Can not home ROME!")

    def cmd_CHANGE_TOOL(self, param):
        tool = param.get_int('TOOL', None, minval=0, maxval=self.tool_count+3)
        #self.respond("#cmd_CHANGE_TOOL")
        if not self.change_tool(tool):
            self.respond("#pause_rome activated")
            self.pause_rome()

    def cmd_ROME_END_PRINT(self, param):
        self.cmd_origin = "gcode"
        self.infinite_spool = False
        self.gcode.run_script_from_command("_END_PRINT_BEFORE_HEATERS_OFF")
        self.gcode.run_script_from_command("_END_PRINT_PARK")

        if self.unload_filament_after_print == 1:
            if self.toolhead_filament_sensor_triggered():
                self.unload_tool(-1, False)
            if self.use_filament_caching:
                self.uncache_all()
            
        self.Homed = False
        self.reset_print_state(cancel=False, reset_infinite_spool=True, origin="ROME_END_PRINT")

        #self.respond("start gradual bed cooling")
        self.gcode.run_script_from_command("UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=1")

    def cmd_ROME_START_PRINT(self, param):
        """Slicer start-print command (runs before RatOS START_PRINT in SuperSlicer).
        Resets per-print counters while preserving UI infinite_spool, configures mode/cooling-tube
        and wipe-tower bounds, arms the one-shot latch so ROME_INIT_PRINT will not clobber them,
        and runs G28."""
        self.cmd_origin = "rome"
        self.reset_print_state(cancel=False, reset_infinite_spool=False, origin="ROME_START_PRINT")
        self.configure_wipe_tower_from_params(param, allow_short_aliases=False, preserve_existing=False)
        self._armed_by_rome_start_print = True
        if DEBUG_STATE:
            self.gcode.respond_info(
                "[ROME-DBG-09] Armed _armed_by_rome_start_print=True (mode=%s, wipe_tower_configured=%s, infinite_spool=%s)"
                % (self.mode, self.wipe_tower_configured, self.infinite_spool)
            )
        self.gcode.run_script_from_command("G28")

    def cmd_ROME_INIT_PRINT(self, param):
        """Per-print initialization hook called from RatOS _USER_START_PRINT without running G28.
        If armed by a preceding ROME_START_PRINT, consumes the one-shot latch and preserves mode,
        cooling-tube, and WIPE_TOWER_* settings unless explicitly passed again on START_PRINT.
        Otherwise performs a clean per-print state reset (while preserving UI infinite_spool)."""
        if self._armed_by_rome_start_print:
            self._armed_by_rome_start_print = False
            if DEBUG_STATE:
                self.gcode.respond_info(
                    "[ROME-DBG-10] Consumed _armed_by_rome_start_print latch; skipping reset_print_state and preserving mode=%s, wipe_tower_configured=%s, infinite_spool=%s"
                    % (self.mode, self.wipe_tower_configured, self.infinite_spool)
                )
            self.configure_wipe_tower_from_params(param, allow_short_aliases=False, preserve_existing=True)
        else:
            self.reset_print_state(cancel=False, reset_infinite_spool=False, origin="ROME_INIT_PRINT")
            self.configure_wipe_tower_from_params(param, allow_short_aliases=False, preserve_existing=False)

    def cmd_ROME_CANCEL_PRINT(self, param):
        """Explicit G-code command to reset ROME state after print cancellation."""
        self.reset_print_state(cancel=True, reset_infinite_spool=True, origin="ROME_CANCEL_PRINT")

    def cmd_ROME_SET_WIPE_TOWER(self, param):
        """Update wipe-tower bounds on demand (accepts WIPE_TOWER_X/X, WIPE_TOWER_WIDTH/WIDTH, etc.)."""
        self.configure_wipe_tower_from_params(param, allow_short_aliases=True, preserve_existing=False)

    def cmd_ROME_STATUS(self, param):
        """Inspectable diagnostic command reporting ROME internal state and sensor flags to Mainsail."""
        th_trig = self.toolhead_filament_sensor_triggered() if self.toolhead_filament_sensor else None
        f_states = []
        for idx, sensor in enumerate(
            [self.f1_filament_sensor, self.f2_filament_sensor, self.f3_filament_sensor, self.f4_filament_sensor],
            start=1,
        ):
            if sensor is not None:
                f_states.append("F%d=%s" % (idx, bool(sensor.runout_helper.filament_present)))
            else:
                f_states.append("F%d=unregistered" % (idx,))
        lines = [
            "=== ROME_STATUS ===",
            "homed=%s | paused=%s | selected_filament=%s | tool_count=%d | rome_setup=%d"
            % (self.Homed, self.Paused, self.Selected_Filament, self.tool_count, self.rome_setup),
            "mode=%s | cmd_origin=%s | armed_by_rome_start_print=%s | filament_changes=%d | infinite_spool=%s | runout_detected=%s"
            % (self.mode, self.cmd_origin, self._armed_by_rome_start_print, self.Filament_Changes, self.infinite_spool, self.runout_detected),
            "cooling_tube=(retract=%.2f, length=%.2f, park_retract=%.2f, extra_load=%.2f)"
            % (self.cooling_tube_retraction, self.cooling_tube_length, self.parking_pos_retraction, self.extra_loading_move),
            "use_ooze_ex=%s | wipe_tower_configured=%s | wipe_tower_enabled=%s | ooze_ex_active=%s"
            % (self.use_ooze_ex, self.wipe_tower_configured, self.wipe_tower_enabled, self.is_ooze_ex_active()),
            "wipe_tower=(x=%.2f, y=%.2f, width=%.2f, angle=%.2f) | ooze_move_x=%.2f"
            % (self.wipe_tower_x, self.wipe_tower_y, self.wipe_tower_width, self.wipe_tower_rotation_angle, self.ooze_move_x),
            "wipe_tower_accel=%.1f | prev_max_accel=%s | exchange_old_pos=%s"
            % (self.wipe_tower_acceleration, self.prev_max_accel, self.exchange_old_position),
            "filament_cache=%s | toolhead_sensor=%s | feeders=[%s]"
            % (self.Filament_Cache, th_trig, ", ".join(f_states)),
        ]
        self.gcode.respond_info("\n".join(lines))

    ##########################################################################        
    ####################################################################################################
    def cmd_ROME_INSERT_GCODE(self, param):
        self.insert_gcode()

    def cmd_ROME_RUNOUT_GCODE(self, param):
        self.runout_gcode()

    def cmd_LOAD_FILAMENTS(self, param):
        if not self.Homed:
            if not self.home():
                return False
        if not self.home_filaments():
            return False
        return True

    def cmd_Z_HOME_TEST(self, param):
        if not self.Homed:
            if not self.home():
                return False
        if not self.home_filaments():
            return False
        return True

    def cmd_F_INSERT(self, param):
        tool = param.get_int('TOOL', None, minval=0, maxval=self.tool_count)
        if self.filament_insert(tool):
            self.gcode.run_script_from_command('_AUTOLOAD_RESUME_AFTER_INSERT TOOL=' + str(tool))

    def cmd_F_RUNOUT(self, param):
        self.cmd_origin = "gcode"
        tool = param.get_int('TOOL', None, minval=0, maxval=self.tool_count)
        if self.filament_runout(tool):
            self.gcode.run_script_from_command('_INFINITE_RESUME_AFTER_SWAP TOOL=' + str(tool))

    def cmd_SET_INFINITE_SPOOL(self, param):
        """Toggle infinite_spool mode from Mainsail UI; preserved across ROME_START_PRINT / ROME_INIT_PRINT."""
        self.infinite_spool = not self.infinite_spool
        if DEBUG_STATE:
            self.gcode.respond_info("[ROME-DBG-12] Infinite spool toggled: infinite_spool=%s" % (self.infinite_spool,))

    def cmd_UNLOAD_ALL(self):
        self.respond("cmd_UNLOAD_ALL")
        # check hotend temperature
        if not self.extruder_can_extrude():
            self.respond("Hotend too cold!")
            #self.respond("Heating up nozzle to " + str(self.heater.min_extrude_temp+10))
            self.extruder_set_temperature(self.heater.min_extrude_temp+25, True)
        
        #self.respond("PRESELECT")
        self.select_tool(-1)

        if self.mode != "slicer":
            #self.respond("unload all not slicer!")
            if not self.unload_filament_from_nozzle_to_parking_position():
                #self.respond("unload_filament_from_nozzle_to_parking_position false")
                return False
        if not self.unload_filament_from_parking_position_to_toolhead_sensor():
            #self.respond("unload_filament_from_parking_position_to_toolhead_sensor false")
            return False
        if not self.unload_filament_from_toolhead_sensor(-1, -1):
            #self.respond("unload_filament_from_toolhead_sensor false")
            return False

        #test if filament has been unloaded behind the y-sensor
        
        if self.y_filament_sensor_triggered():
            self.respond("Unload not completed, doing manual!")
            self.select_tool(tool)
            
            self.respond("&&& unload_tool if")   
            #self.gcode.run_script_from_command("TEST3")
            # exact positioning
            accuracy_in_mm = 1
            max_step_count = 99999
            
            # find toolhead sensor
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E-' + str(55) + ' F' + str(5 * 60))
            self.gcode.run_script_from_command('M400')
            
            for n in range(max_step_count):
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E-' + str(accuracy_in_mm) + ' F' + str(1 * 60))
                self.gcode.run_script_from_command('M400')
                if not self.toolhead_filament_sensor_triggered():
                    break
        # success
        return True

    # -----------------------------------------------------------------------------------------------------------------------------
    # Home
    # -----------------------------------------------------------------------------------------------------------------------------
    Homed = False

    def home(self):

        # homing rome
        self.Homed = False
        self.Paused = False
        
        # precheck
        if not self.can_home():
            self.respond("Can't Home...")
            return False
        
        # home extruder feeder
        if not self.home_extruder_feeder():
            self.respond("Couldn't Home")
            return False
            
        # success
        self.Homed = True
        self.Selected_Filament = -1
        
        return True


    def can_home(self):
    
        self.respond("***** CAN_HOME START")
 
        
        # check hotend temperature
        if not self.extruder_can_extrude():
            self.respond("Preheat Nozzle to " + str(self.heater.min_extrude_temp + 30))
            self.extruder_set_temperature(self.heater.min_extrude_temp + 30, True)

        # check extruder
        if self.toolhead_filament_sensor_triggered():
            
            #self.respond("***** CAN_HOME BBBB")
            #self.gcode.run_script_from_command("TEST3") 
            #self.respond("Triggered!")

            # unload filament from nozzle
            if self.toolhead_filament_sensor_triggered():
            
                #self.respond("***** CAN_HOME CCCC")
                #self.gcode.run_script_from_command("TEST3") 
                #self.respond("Triggered!")
            
                if not self.unload_tool(-1, False):
                    self.respond("Can not unload from nozzle!")
                    #self.respond("Triggered!")
                    #self.respond("***** CAN_HOME DDDD")
                    #self.gcode.run_script_from_command("TEST3") 
               
                    while self.toolhead_filament_sensor_triggered(): 
                        #self.respond("Triggered!")
                        #self.respond("***** CAN_HOME EEEE")
                        self.gcode.run_script_from_command('G92 E0')
                        self.gcode.run_script_from_command('G0 E-1 F600')
                        self.gcode.run_script_from_command('M400')                   
                   
            # turn off hotend heater
            #self.extruder_set_temperature(0, False)

            # check
            if self.toolhead_filament_sensor_triggered():
                self.respond("Filament stuck in extruder!")
                return False
        # success
        
        #self.gcode.run_script_from_command("TEST3")
        #self.respond("***** CAN_HOME END")
              
        
        return True

    def home_filaments(self):
     
        # home filaments
        if not self.home_extruder_filaments():
            return False

        # success
        return True

    # -----------------------------------------------------------------------------------------------------------------------------
    # Home Extruder Feeder
    # -----------------------------------------------------------------------------------------------------------------------------

    def home_extruder_feeder(self):
    
        # success
        return True

    def home_extruder_filaments(self):
         
        # home all filaments
        for i in range(1, self.tool_count + 1):
            if not self.home_extruder_filament(i):
                return False

        # success
        return True

    def home_extruder_filament(self, filament):
        self.respond("home_extruder_filament " + str(filament))
        # select tool
        self.select_tool(filament)

        # home filament
        if not self.load_filament_from_reverse_bowden_to_toolhead_sensor(False):
            self.respond("Filament " + str(filament) + " cant be loaded into the toolhead sensor!")
            return False
        if not self.unload_filament_from_toolhead_sensor(-1, -1):
            self.respond("Filament " + str(filament) + " cant be unloaded from the toolhead sensor!")
            return False

        # success
        return True


    # -----------------------------------------------------------------------------------------------------------------------------
    # Autoload
    # -----------------------------------------------------------------------------------------------------------------------------

    def filament_insert(self, tool):
        if self.rome_setup == 0: 
            self.respond("Filament inserted...")
            # check hotend temperature
            if not self.extruder_can_extrude():
                #self.respond("Hotend cold! simultaneous heat nozzle and move filament")
                self.respond("Heating up nozzle to 225") #+ str(self.heater.min_extrude_temp+10))
                self.extruder_set_temperature(225, True)

            # select filament
            self.select_tool(tool)
        
            # move filament to the caching position
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E50 F1000')
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E' + str((self.toolhead_sensor_to_bowden_parking_mm - 50)/6) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('M400')
            self.gcode.run_script_from_command('G0 E' + str((self.toolhead_sensor_to_bowden_parking_mm - 50)/6) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('M400')
            self.gcode.run_script_from_command('G0 E' + str((self.toolhead_sensor_to_bowden_parking_mm - 50)/6) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('M400')
            self.gcode.run_script_from_command('G0 E' + str((self.toolhead_sensor_to_bowden_parking_mm - 50)/6) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('M400')
            self.gcode.run_script_from_command('G0 E' + str((self.toolhead_sensor_to_bowden_parking_mm - 50)/6) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('M400')
            self.gcode.run_script_from_command('G0 E' + str((self.toolhead_sensor_to_bowden_parking_mm - 50)/6) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('M400')


            # load filament to nozzle
            if self.runout_detected == True:
                self.runout_detected = False
                self.cmd_origin = "gcode"

                # load tool
                if not self.load_tool(tool, -1, True):
                    # send notification
                    self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
                    self.respond("Autoload failed, please insert filament " + str(tool) + " and resume the print.")
                    return False

                return True
        return False

    def eject_filament(self, tool):
        #logging.info("eject filament " + str(tool))
        self.respond("Ejecting filament " + str(tool))
        #temptarget = self.extruder.target
        #self.respond(temptarget)
        
        

        # check hotend temperature
        if not self.extruder_can_extrude():
            self.respond("Hotend too cold!")
            self.respond("Heating up nozzle to 225") #str(self.heater.min_extrude_temp+10))
            self.extruder_set_temperature(225, True)
        
        self.respond("Selecting Tool")
        self.select_tool(tool)
        
        #temptarget = printer[printer.toolhead.extruder].target
        #self.respond(temptarget)

        # eject filament
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-' + str((self.toolhead_sensor_to_bowden_parking_mm + 250)/10) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('M400')
        
        # success
        return True

    def filament_runout(self, tool):
        logging.info("Runout detected filament " + str(tool))
        self.respond("Runout detected filament " + str(tool))

        # unload tool
        if self.Selected_Filament == tool:
            self.runout_detected = True

            if not self.unload_tool(-1, False):
                self.respond("Could not unload tool! (1)")
                return False

            self.eject_filament(tool)
        
        if self.infinite_spool == True:

            if tool == 1:
                tool = 2
            elif tool == 2:
                tool = 1
        
            self.select_tool(tool)

            # load tool
            if not self.load_tool(tool, -1, True):
                # send notification
                self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
                self.respond("Autoload failed, please insert filament " + str(tool) + " and resume the print.")
                return False

            return True
            
        self.respond("<<< Runout detected filament " + str(tool))    
        return False

    # -----------------------------------------------------------------------------------------------------------------------------
    # Change Tool
    # -----------------------------------------------------------------------------------------------------------------------------
    mode = "native"
    cmd_origin = "rome"

    Filament_Changes = 0
    ooze_move_x = 0
    exchange_old_position = None

    def change_tool(self, tool):
        """Execute a slicer toolchange (0-indexed tool -> 1-indexed feeder), preserving print M204."""
        self.respond("&&&&&&& change_tool : " + str(tool + 1))
        self.cmd_origin = "rome"

        # change tool
        self.before_change()

        self.respond("PRE LOAD_TOOL")

        if not self.load_tool(tool + 1, -1, self.use_filament_caching):
            self.restore_previous_accel()
            # send notification
            self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
            return False

        self.after_change()

        self.Filament_Changes = self.Filament_Changes + 1
        self.respond("&&&&&&& Change_tool done: " + str(tool + 1))
        # success
        return True

    def load_tool(self, tool, temp, cache):
        self.respond("LOAD_TOOL (S): " + str(tool))
        #self.respond('mode: ' + self.cmd_origin)    
        #self.respond("Temperature: " + str(temp))
   
        # send notification
        self.gcode.run_script_from_command('_SELECT_EXTRUDER EXTRUDER=' + str(tool))

        # set hotend temperature
        if temp > 0:
            self.set_hotend_temperature(temp)

        # home if not homed yet
        if not self.Homed:
            if not self.home():
                return False

        # set temp if configured and wait for it
        #if temp > 0:
        #    self.extruder_set_temperature(temp - 10, True)
      
        # check hotend temperature
        if not self.extruder_can_extrude():
            #self.respond("Hotend too cold!")
            #self.respond("Heat up nozzle to " + str(self.heater.min_extrude_temp + 15))
            self.extruder_set_temperature(self.heater.min_extrude_temp + 25, True)
            
        # enable filament sensor
        self.enable_toolhead_filament_sensor()
        # load filament
        if self.toolhead_filament_sensor_triggered():
            if not self.unload_tool(tool, cache):
                self.respond("Could not unload tool! (2) .. trying again")    
                
                # eject filament
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E-75 F3600')
                self.gcode.run_script_from_command('G0 E75 F3600')
                self.gcode.run_script_from_command('G0 E-75 F3600')
                self.gcode.run_script_from_command('M400')
                
                if self.toolhead_filament_sensor_triggered():
                     # eject filament
                    self.gcode.run_script_from_command('G92 E0')
                    self.gcode.run_script_from_command('G0 E-75 F3600')
                    self.gcode.run_script_from_command('G0 E75 F3600')
                    self.gcode.run_script_from_command('G0 E-75 F3600')
                    self.gcode.run_script_from_command('M400')
                
                    if self.toolhead_filament_sensor_triggered():
                        #self.respond("Could not unload tool! (2A)")
                        if self.toolhead_filament_sensor_triggered():
                            # eject filament
                            self.gcode.run_script_from_command('G92 E0')
                            self.gcode.run_script_from_command('G0 E-75 F3600')
                            self.gcode.run_script_from_command('G0 E75 F3600')
                            self.gcode.run_script_from_command('G0 E-75 F3600')
                            self.gcode.run_script_from_command('M400')
                
                            if self.toolhead_filament_sensor_triggered():
                                self.respond("Could not unload tool! (2B)")
                                
                                self.respond("NEED TO UNLOAD CURRENT AND LOAD_TOOL (S): " + str(tool))
                                return False
                    
            #else:
            #    self.respond("Unload Successfull")
        else:
            if self.cmd_origin == "rome":
                #self.respond("Possible sensor failure!")
                self.respond("Filament sensor should be triggered but it isnt!")
                return False
                
        #self.extruder_set_temperature(temp, True)
                
        #self.respond("SELECT_TOOL: " + str(tool))
        #self.respond('mode: ' + self.cmd_origin)         
        self.select_tool(tool)
        
        if tool > self.tool_count:
            #load manual filament    
           
            self.gcode.run_script_from_command('M117 LOAD FILAMENT' + str(self.Selected_Filament))
            
            # exact positioning
            accuracy_in_mm = 1
            max_step_count = 99999999

            # find toolhead sensor
            for n in range(max_step_count):
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E' + str(accuracy_in_mm) + ' F' + str(1 * 60))
                self.gcode.run_script_from_command('M400')
                if self.toolhead_filament_sensor_triggered():
                    self.gcode.run_script_from_command('G92 E0')
                    self.gcode.run_script_from_command('G4 P3000')
                    
                    self.gcode.run_script_from_command('G0 E' + str(5) + ' F' + str(1 * 60))
                    self.gcode.run_script_from_command('G0 E' + str(38) + ' F' + str(5 * 60))
                    self.gcode.run_script_from_command('G0 E' + str(10) + ' F' + str(2 * 60))
                    self.gcode.run_script_from_command('M400')
                    break

            # check positioning success
            if not self.toolhead_filament_sensor_triggered():
                return False
            
        else:
            self.respond("...LOAD FILAMENT AUTOMATIC...")
            #self.respond('mode: ' + self.cmd_origin) 
            #load automatic filament
            if not self.load_filament_from_reverse_bowden_to_toolhead_sensor():
                #self.respond("Could not load tool to sensor! (still need to move to parking and nozzle)")
                
                self.respond("STILL NEED TO LOAD_TOOL: " + str(tool))
                
                self.gcode.run_script_from_command('M117')
                return False
            if not self.load_filament_from_toolhead_sensor_to_parking_position():
                if not self.load_filament_from_toolhead_sensor_to_parking_position():
                    self.respond("Could not load into parking position, tried twice, pausing...!")
                    self.gcode.run_script_from_command('M117')
                    return False
            if self.mode != "slicer" or self.Filament_Changes == 0:
                if not self.load_filament_from_parking_position_to_nozzle():
                    self.respond("Could not load into nozzle!")
                    self.gcode.run_script_from_command('M117')
                    return False

        # success
        
        self.respond("Tool " + str(tool) + " loaded")

        # send notification
        self.gcode.run_script_from_command('_EXTRUDER_SELECTED EXTRUDER=' + str(tool))
        
        self.gcode.run_script_from_command('M117')

        return True

    def unload_tool(self, new_filament, cache):
       
        self.respond("UNLOAD_TOOL (new fil): " + str(new_filament))
        #self.respond('mode: ' + self.cmd_origin)    
         
        if self.Selected_Filament == -1:
            #self.respond("PRE UNLOAD_ALL") 
            self.cmd_UNLOAD_ALL()
        
        elif self.Selected_Filament > self.tool_count:
            #self.respond("UNLOAD_TOOL ELIF") 
            #self.gcode.run_script_from_command("TEST3")
            # exact positioning
            accuracy_in_mm = 1
            max_step_count = 99999
            
            # find toolhead sensor
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E-' + str(75) + ' F' + str(5 * 60))
            self.gcode.run_script_from_command('M400')
            
            #self.gcode.run_script_from_command('M117 UNLOAD FILAMENT')
            
            for n in range(max_step_count):
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E-' + str(accuracy_in_mm) + ' F' + str(1 * 60))
                self.gcode.run_script_from_command('M400')
                if not self.toolhead_filament_sensor_triggered():
                    break
             
            # unload manual filament
            # for loop with break when toolhead sensor no longer detects
             
        else:
            # unload tool AUTO
            #self.respond("UNLOAD_TOOL ELSE (new fil): " + str(new_filament))
            #self.respond('mode: ' + self.cmd_origin)    
            
            if self.mode != "slicer":
                self.respond("unload tool not slicer!")
                if not self.unload_filament_from_nozzle_to_parking_position():
                    self.respond("unload_filament_from_nozzle_to_parking_position false")
                    return False
            if not self.unload_filament_from_parking_position_to_toolhead_sensor():
                self.respond("unload_filament_from_parking_position_to_toolhead_sensor false")
                return False
            if not self.unload_filament_from_toolhead_sensor(new_filament, cache):
                self.respond("unload_filament_from_toolhead_sensor false")
                return False

        #self.respond("&&& UNLOAD_TOOL BBBB") 
        self.gcode.run_script_from_command('G92 E0')

        # test if filament has been unloaded behind the y-sensor
        if not cache:
            if self.y_filament_sensor_triggered():
                self.respond("Unload not completed!")
                
                
                return False

        #self.respond("&&& UNLOAD_TOOL CCCC") 
        # success
        
        self.gcode.run_script_from_command('M117')
        return True

    def before_change(self):
        """Prepare toolhead state, ooze_ex target, and wipe-tower acceleration before tool swap."""
        if self.mode == "native":
            self.before_change_rome_native()
        elif self.mode == "slicer":
            self.before_change_rome_slicer()

    def after_change(self):
        """Restore pre-toolchange M204 acceleration, disable toolhead runout sensor, and notify."""
        self.restore_previous_accel()
        self.disable_toolhead_filament_sensor()

        # send notification
        self.gcode.run_script_from_command('_CONTINUE_PRINTING EXTRUDER=' + str(self.Selected_Filament))

    # -----------------------------------------------------------------------------------------------------------------------------
    # Rome Native
    # -----------------------------------------------------------------------------------------------------------------------------

    def before_change_rome_native(self):
        """Save position, compute clamped wipe-tower ooze_ex X target if configured, set M204, and retract 2 mm."""
        self.gcode.run_script_from_command('SAVE_GCODE_STATE NAME=PAUSE_state')
        self.exchange_old_position = self.toolhead.get_position()

        if self.is_ooze_ex_active():
            th_status = self.toolhead.get_status(self.reactor.monotonic())
            x_min = float(th_status['axis_minimum'][0])
            x_max = float(th_status['axis_maximum'][0])
            cur_x = float(self.exchange_old_position[0])

            x_offset = abs(cur_x - self.wipe_tower_x)
            if x_offset < 10.0:
                candidate_x = self.wipe_tower_x + self.wipe_tower_width
                if candidate_x > x_max or candidate_x < x_min:
                    candidate_x = cur_x - self.wipe_tower_width
            else:
                candidate_x = cur_x - self.wipe_tower_width
                if candidate_x < x_min or candidate_x > x_max:
                    candidate_x = self.wipe_tower_x + self.wipe_tower_width

            self.ooze_move_x = max(x_min, min(x_max, candidate_x))
            if DEBUG_OOZE_EX:
                self.gcode.respond_info(
                    "[ROME-DBG-07] Computed ooze_move_x=%.2f from cur_x=%.2f (tower_x=%.2f, width=%.2f, bounds=[%.1f, %.1f])"
                    % (self.ooze_move_x, cur_x, self.wipe_tower_x, self.wipe_tower_width, x_min, x_max)
                )
        else:
            self.ooze_move_x = float(self.exchange_old_position[0])
            if DEBUG_OOZE_EX:
                self.gcode.respond_info(
                    "[ROME-DBG-08] ooze_ex X-move inactive for this toolchange; unloading/loading stationary at X=%.2f"
                    % (self.ooze_move_x,)
                )

        self.save_and_set_wipe_tower_accel()
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-2 F3600')
        self.gcode.run_script_from_command('M400')

    # -----------------------------------------------------------------------------------------------------------------------------
    # Rome Slicer
    # -----------------------------------------------------------------------------------------------------------------------------

    def before_change_rome_slicer(self):
        """Save position and apply wipe-tower M204 acceleration for classic slicer-managed toolchange."""
        self.gcode.run_script_from_command('SAVE_GCODE_STATE NAME=PAUSE_state')
        self.exchange_old_position = self.toolhead.get_position()
        self.save_and_set_wipe_tower_accel()
        
    # -----------------------------------------------------------------------------------------------------------------------------
    # Select Tool
    # -----------------------------------------------------------------------------------------------------------------------------
    Selected_Filament = -1

    def select_tool(self, tool=-1):
        if tool == 0:
            self.respond("*** Unselecting tools")
        elif tool == -1:
            self.respond("*** Selecting all tools")
        #else:
        #    self.respond("*** Selecting tool " + str(tool))
            
        self.unselect_tool()
        self.select_tool_extruder_feeder(tool)
        
        self.Selected_Filament = tool
        #self.respond("Filament: " + str(self.Selected_Filament))

    def select_tool_extruder_feeder(self, tool):
        if tool != 0:
            for i in range(1, self.tool_count + 1):
                if tool == i or tool == -1:
                    self.gcode.run_script_from_command('SYNC_EXTRUDER_MOTION EXTRUDER=rome_extruder_' + str(i) + ' MOTION_QUEUE=extruder')

    def unselect_tool(self):
        self.unselect_tool_extruder_feeder()


    def unselect_tool_extruder_feeder(self):
        self.Selected_Filament = -1
        #self.respond("Unselect extr. feeder - filament: " + str(self.Selected_Filament))
        for i in range(1, self.tool_count + 1):
            self.gcode.run_script_from_command('SYNC_EXTRUDER_MOTION EXTRUDER=rome_extruder_' + str(i) + ' MOTION_QUEUE=')

     # -----------------------------------------------------------------------------------------------------------------------------
    # Load Filament
    # -----------------------------------------------------------------------------------------------------------------------------
    def load_filament_from_reverse_bowden_to_toolhead_sensor(self, exact_positioning=True):
        self.respond("load_filament_from_reverse_bowden_to_toolhead_sensor")

        # set load distance
        load_distance = self.toolhead_sensor_to_bowden_cache_mm

        # filament caching
        is_cached = False
        if self.use_filament_caching == True:
            if self.tool_count > 2:
                if self.is_filament_cached(self.Selected_Filament):
                    is_cached = False
                    self.respond("Filament " + str(self.Selected_Filament) + " is cached!")
                    load_distance = self.toolhead_sensor_to_bowden_cache_mm
                else:
                    demanded_filament = self.Selected_Filament
                    blocked_filament = self.is_cache_blocked(demanded_filament)
                    if blocked_filament >= 0:
                        self.respond("Filament " + str(demanded_filament) + " is blocked by filament " + str(blocked_filament))
                        if not self.unload_filament_from_caching_position_to_reverse_bowden(blocked_filament):
                            self.respond("#pause_rome activated, load fil from rv bow 2 ths")
                            self.pause_rome()
                        else:
                            self.select_tool(demanded_filament)

        # initial move
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E' + str(load_distance/6) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G0 E' + str(load_distance/6) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G0 E' + str(load_distance/6) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G0 E' + str(load_distance/6) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G0 E' + str(load_distance/6) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('G0 E' + str(load_distance/6) + ' F' + str(self.filament_homing_speed_mms * 60))
        
        self.gcode.run_script_from_command('M400')

        # try to find the sensor
        #self.respond("Try to find the sensor...")
        step_distance = 10
        max_step_count = 250
        if not self.toolhead_filament_sensor_triggered():
            for i in range(max_step_count):
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E' + str(step_distance) + ' F' + str(self.filament_homing_speed_mms * 60))
                self.gcode.run_script_from_command('M400')
                if self.toolhead_filament_sensor_triggered():
                    self.gcode.run_script_from_command('G0 E1 F' + str(self.filament_homing_speed_mms * 60))
                    break

        # check if sensor was found
        #self.respond("Check if sensor was found...")
        if not self.toolhead_filament_sensor_triggered():
            self.respond("Could not find filament sensor!")
            

            return False

        # exact positioning
        if exact_positioning == True:
            if not self.filament_positioning():
                self.respond("Could not position the filament in the filament sensor!")
                return False

        # success
        return True

    def load_filament_from_toolhead_sensor_to_parking_position(self):
        self.respond("load_filament_from_toolhead_sensor_to_parking_position")
        # move filament to parking position
        self.gcode.run_script_from_command('G92 E0')
        self.respond("MOVING : move filament to parking position ")
        #self.respond("### " + str(self.toolhead_sensor_to_extruder_gear_mm + self.extruder_gear_to_parking_position_mm))
        #self.respond("### " + str(self.toolhead_sensor_to_extruder_gear_mm))
        #self.respond("### " + str(self.extruder_gear_to_parking_position_mm))
        self.gcode.run_script_from_command('G0 E' + str(self.toolhead_sensor_to_extruder_gear_mm + self.extruder_gear_to_parking_position_mm) + ' F' + str(self.filament_parking_speed_mms * 60))

        self.gcode.run_script_from_command('M400')

        # extruder push and pull test
        if self.extruder_push_and_pull_test:
            push_and_pull_offset = 10
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E-' + str(self.toolhead_sensor_to_extruder_gear_mm + self.extruder_gear_to_parking_position_mm - push_and_pull_offset) + ' F' + str(self.filament_parking_speed_mms * 60))
            self.gcode.run_script_from_command('M400')
            if not self.toolhead_filament_sensor_triggered():
                self.respond("could not load filament into extruder!")
                return False
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E' + str(self.toolhead_sensor_to_extruder_gear_mm + self.extruder_gear_to_parking_position_mm - push_and_pull_offset) + ' F' + str(self.filament_parking_speed_mms * 60))
            self.gcode.run_script_from_command('M400')

        # success
        #self.respond("$$$$$$$$$$$$$$$$$  END TRUE load_filament_from_toolhead_sensor_to_parking_position")
        return True

    def load_filament_from_parking_position_to_nozzle(self):
        self.respond("&&&& LOAD_filament_from_parking_position_TO_NOZZLE")
        #self.respond("self.cmd_origin: " + self.cmd_origin)
        #self.respond("self.cmd_origin: " + self.cmd_origin)

        # load filament into nozzle
        self.gcode.run_script_from_command('G92 E0')
        
        if not self.is_ooze_ex_active():
            self.respond("### ### LOAD_filament_from_parking_position_to_nozzle IF NO OOZE_EX")
            self.gcode.run_script_from_command('G0 E' + str(self.parking_position_to_nozzle_mm) + ' F' + str(self.nozzle_loading_speed_mms * 60))
        else:
            self.respond("*** ### *** ### LOAD_filament_from_parking_position_to_nozzle ELSE WITH OOZE_EX #*#*")
            self.gcode.run_script_from_command('G90')
            self.gcode.run_script_from_command('G0 E' + str(self.parking_position_to_nozzle_mm / 2) + ' X' + str(self.ooze_move_x) + ' F' + str((self.nozzle_loading_speed_mms + 15) * 60))
            self.gcode.run_script_from_command('G0 E' + str(self.parking_position_to_nozzle_mm / 2) + ' X' + str(self.exchange_old_position[0]) + ' F' + str((self.nozzle_loading_speed_mms + 15) * 60))

        self.gcode.run_script_from_command('M400')
        self.gcode.run_script_from_command('G92 E0')

        # success
        return True

    # -----------------------------------------------------------------------------------------------------------------------------
    # Unload Filament
    # -----------------------------------------------------------------------------------------------------------------------------

    def unload_filament_from_nozzle_to_parking_position(self):
        """Retract filament from meltzone into parking zone, streaking across wipe tower if ooze_ex is active."""
        self.respond("unload_filament_from_nozzle_to_parking_position")

        # unload filament to parking position
        if not self.is_ooze_ex_active():
            self.gcode.run_script_from_command('_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION PAUSE=3000')
        else:
            self.gcode.run_script_from_command('_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION PAUSE=1')
            self.gcode.run_script_from_command('G90')
            self.gcode.run_script_from_command('G0 X' + str(self.ooze_move_x) + ' F1000')
        # success
        return True

    def unload_filament_from_parking_position_to_toolhead_sensor(self):
        """Retract filament from parking zone back to toolhead sensor, returning to exchange X if ooze_ex is active."""
        self.respond("unload_filament_from_parking_position_to_toolhead_sensor")

        # unload filament to toolhead sensor
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('M400')

        if not self.is_ooze_ex_active():
            self.gcode.run_script_from_command('G0 E-' + str(self.extruder_gear_to_parking_position_mm + self.toolhead_sensor_to_extruder_gear_mm) + ' F' + str(self.filament_parking_speed_mms * 60))
        else:
            self.gcode.run_script_from_command('G90')
            self.gcode.run_script_from_command('G0 E-' + str(self.extruder_gear_to_parking_position_mm + self.toolhead_sensor_to_extruder_gear_mm) + ' X' + str(self.exchange_old_position[0]) + ' F' + str(self.filament_parking_speed_mms * 60))

        self.gcode.run_script_from_command('M400')

        # success
        return True

    def unload_filament_from_toolhead_sensor(self, new_filament, cache):
        self.respond("unload_filament_from_toolhead_sensor")
        self.respond("New_filament : " + str(new_filament))

        # set unload distance
        unload_distance = self.toolhead_sensor_to_bowden_parking_mm
        if self.rome_setup == 0:
            unload_distance = self.toolhead_sensor_to_bowden_cache_mm

        # filament caching
        is_cached = False
        is_cached = False

        # eject filament
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-' + str(unload_distance) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('M400')

        # check if filament is ejected from toolhead
        if self.toolhead_filament_sensor_triggered():
            return False

        # park filament
        if self.rome_setup == 1:
            if not is_cached:
                if not self.park_filament():
                    return False

        # uncache filament
        if not is_cached:
            self.uncache_filament(self.Selected_Filament)

        # success
        return True

    def unload_filament_from_caching_position_to_reverse_bowden(self, filament):
        self.respond("unload_filament_from_caching_position_to_reverse_bowden")
        
        # select filament
        self.select_tool(filament)

        # eject filament
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-' + str(self.toolhead_sensor_to_bowden_parking_mm - self.toolhead_sensor_to_bowden_cache_mm) + ' F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('M400')

        # check if filament is ejected
        if self.toolhead_filament_sensor_triggered():
            return False

        # park filament
        if self.rome_setup == 1:
            if not self.park_filament():
                return False

        # uncache filament
        self.uncache_filament(self.Selected_Filament)

        # success
        return True

    # -----------------------------------------------------------------------------------------------------------------------------
    # Parking Parking
    # -----------------------------------------------------------------------------------------------------------------------------
    def park_filament(self):
    
        # try to find the y sensor
        self.respond("...finding sensor...")
        step_distance = 20
        max_step_count = 50
        if self.y_filament_sensor_triggered():
            for i in range(max_step_count):
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E-' + str(step_distance) + ' F' + str(self.filament_homing_speed_mms * 60))
                self.gcode.run_script_from_command('M400')
                if not self.y_filament_sensor_triggered():
                    break

        # check if y sensor was found
        #self.respond("Check if y sensor was found...")
        if self.y_filament_sensor_triggered():
            self.respond("Y sensor should not be triggered!")
            return False

        # parking
        if not self.filament_parking():
            self.respond("Could not park the filament in the parking sensor!")
            return False

        # parking filament in final parking position
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-48 F' + str(self.filament_homing_speed_mms * 60))
        self.gcode.run_script_from_command('M400')

        # success
        return True

    def filament_parking(self):

        # fast parking
        if not self.fast_parking():
            return False

        # exact parking
        if not self.exact_parking():
            if not self.fast_parking():
                return False
            if not self.exact_parking():
                return False

        # success
        return True

    def fast_parking(self):

        # fast parking
        accuracy_in_mm = 4
        max_step_count = 20

        # find parking sensor
        for i in range(max_step_count):
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E' + str(accuracy_in_mm) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('M400')
            if self.y_filament_sensor_triggered():
                break

        # check parking success
        if not self.y_filament_sensor_triggered():
            return False

        # success
        return True
    
    def exact_parking(self):

        # exact parking
        accuracy_in_mm = 1
        max_step_count = 20

        # find parking sensor
        for n in range(max_step_count):
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E-' + str(accuracy_in_mm) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('M400')
            if not self.y_filament_sensor_triggered():
                break

        # check parking success
        if self.y_filament_sensor_triggered():
            return False

        # success
        return True

    # -----------------------------------------------------------------------------------------------------------------------------
    # Filament Positioning
    # -----------------------------------------------------------------------------------------------------------------------------
    def filament_positioning(self):

        # fast positioning
        if not self.fast_positioning():
            if not self.exact_positioning():
                return False

        # exact positioning
        if not self.exact_positioning():
            if not self.fast_positioning():
                return False
            if not self.exact_positioning():
                return False

        # success
        return True

    def fast_positioning(self):

        # fast positioning
        accuracy_in_mm = 4
        max_step_count = 20

        # find toolhead sensor
        for i in range(max_step_count):
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E-' + str(accuracy_in_mm) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('M400')
            if not self.toolhead_filament_sensor_triggered():
                break

        # check positioning success
        if self.toolhead_filament_sensor_triggered():
            return False

        # success
        return True
    
    def exact_positioning(self):

        # exact positioning
        accuracy_in_mm = 1
        max_step_count = 20

        # find toolhead sensor
        for n in range(max_step_count):
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E' + str(accuracy_in_mm) + ' F' + str(self.filament_homing_speed_mms * 60))
            self.gcode.run_script_from_command('M400')
            if self.toolhead_filament_sensor_triggered():
                break

        # check positioning success
        if not self.toolhead_filament_sensor_triggered():
            return False

        # success
        return True

    # -----------------------------------------------------------------------------------------------------------------------------
    # Filament Caching
    # -----------------------------------------------------------------------------------------------------------------------------
    #Filament_Groups = [[1,2],[4,5]]

    def cache_filament(self, filament):
        self.Filament_Cache[filament - 1] = True

    def uncache_all(self):
        #self.respond("Uncache_all " + str(self.Filament_Cache))
        for i in range(0, self.tool_count - 1):
            if self.Filament_Cache[i] == True:
                self.select_tool(i + 1)
                self.unload_filament_from_caching_position_to_reverse_bowden(i + 1)

    def uncache_filament(self, filament):
        self.Filament_Cache[filament - 1] = False

    def is_filament_cached(self, filament):
        if filament >= 0:
            return self.Filament_Cache[filament - 1]
        return False

    def is_cache_blocked(self, filament):
        #filament_group = self.get_filament_group(filament)
        #if filament_group >= 0:
        #    for f in range(0, len(self.Filament_Groups[filament_group])):
        #        if self.Filament_Groups[filament_group][f] != filament:
        #            if self.is_filament_cached(self.Filament_Groups[filament_group][f]):
        #                return self.Filament_Groups[filament_group][f]
        return -1

    #def is_in_same_filament_group(self, new_filament, old_filament):
    #    return self.get_filament_group(new_filament) == self.get_filament_group(old_filament)

    #def get_filament_group(self, filament):
    #    for g in range(0, len(self.Filament_Groups)):
    #        for f in range(0, len(self.Filament_Groups[g])):
    #            if self.Filament_Groups[g][f] == filament:
    #                return g
    #    return -1

    # -----------------------------------------------------------------------------------------------------------------------------
    # Filament Sensor
    # -----------------------------------------------------------------------------------------------------------------------------
    def insert_gcode(self):
        self.respond("Insert_gcode")

    def runout_gcode(self):
        self.respond("Runout_gcode")

    # -----------------------------------------------------------------------------------------------------------------------------
    # Pause
    # -----------------------------------------------------------------------------------------------------------------------------
    Paused = False

    def pause_rome(self):
        self.Paused = True

        # enable heater timeout
        #if self.heater_timeout > 0:
        #    self.enable_heater_timeout()

        # call pause macro 
        self.gcode.run_script_from_command("_PAUSE_ROME IDLE_TIMEOUT=" + str(self.idle_timeout))

    def resume_rome(self):
        self.Paused = False

        # disable heater timeout
        if self.heater_timeout > 0:
            self.disable_heater_timeout()

        # go to last position
        if self.exchange_old_position != None:
            self.gcode.run_script_from_command('G0 Z' + str(self.exchange_old_position[2] + 2) + ' F3600')
            self.gcode.run_script_from_command('G0 X' + str(self.exchange_old_position[0]) + ' Y' + str(self.exchange_old_position[1]) + ' F3600')
            self.gcode.run_script_from_command('M400')

        # disable filament sensor
        self.disable_toolhead_filament_sensor()

        # resume print
        self.gcode.run_script_from_command("_RESUME_ROME")

    # -----------------------------------------------------------------------------------------------------------------------------
    # Helper
    # -----------------------------------------------------------------------------------------------------------------------------
    def stepper_move(self, stepper, dist, wait, speed, accel):
        stepper.do_move(dist, speed, accel, True)
        if wait:
            self.toolhead.wait_moves()      

    def stepper_homing_move(self, stepper, dist, wait, speed, accel, homing_move):
        stepper.do_homing_move(dist, speed, accel, homing_move > 0, abs(homing_move) == 1)
        if wait:
            self.toolhead.wait_moves()      

    def stepper_endstop_triggered(self, manual_stepper):
        endstop = manual_stepper.rail.get_endstops()[0][0]
        state = endstop.query_endstop(self.toolhead.get_last_move_time())
        return bool(state)

    def stepper_driver_status(self, stepper_name):
        driver_config = self.printer.lookup_object("tmc2209 manual_stepper " + stepper_name)
        return driver_config.get_status()

    def set_hotend_temperature(self, temp):
        #self.respond("====" + str(temp))
        # set hotend temperature
        if temp < self.heater.min_temp:
            self.respond("Selected temperature " + str(temp) + " too low, must be above " + str(self.heater.min_temp))
            return False
        if temp > self.heater.max_temp:
            self.respond("Selected temperature " + str(temp) + "too high, must be below " + str(self.heater.max_temp))
            return False
        if temp < self.heater.min_extrude_temp:
            self.respond("Selected temperature " + str(temp) + " below minimum extrusion temperature " + str(self.heater.min_extrude_temp))
            return False

        # start heating
        #self.respond("==== Heat up nozzle to " + str(temp))
        self.extruder_set_temperature(temp, False)

        # success
        return True

    def respond(self, message):
        self.gcode.respond_raw(message)

    def toolhead_filament_sensor_triggered(self):
        return bool(self.toolhead_filament_sensor.runout_helper.filament_present)

    def y_filament_sensor_triggered(self):
        if self.Selected_Filament < 3:
            if self.y1_filament_sensor != None:
                return bool(self.y1_filament_sensor.runout_helper.filament_present)
        else:
            if self.y2_filament_sensor != None:
                return bool(self.y2_filament_sensor.runout_helper.filament_present)
        return False

    def enable_toolhead_filament_sensor(self):
        self.toolhead_filament_sensor.runout_helper.sensor_enabled = True

    def disable_toolhead_filament_sensor(self):
        self.toolhead_filament_sensor.runout_helper.sensor_enabled = False

    def extruder_set_temperature(self, temperature, wait):
        self.pheaters.set_temperature(self.heater, temperature, wait)

    def extruder_can_extrude(self):
        status = self.extruder.get_status(self.toolhead.get_last_move_time())
        result = status['can_extrude'] 
        return result

# -----------------------------------------------------------------------------------------------------------------------------
# Entry Point
# -----------------------------------------------------------------------------------------------------------------------------
def load_config(config):
    return ROME(config)

