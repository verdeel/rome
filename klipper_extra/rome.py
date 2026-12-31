import time
from math import fabs
import logging

# -----------------------------------------------------------------------------------------------------------------------------
# Diagnostic Flags (toggle off to silence non-error [ROME-DBG-xx] console output)
# -----------------------------------------------------------------------------------------------------------------------------
DEBUG_STATE = True
DEBUG_ACCEL = True
DEBUG_OOZE_EX = True
DEBUG_LOAD = True
DEBUG_SYNC = True
DEBUG_RUNOUT = True
DEBUG_UI = True
DEBUG_PREFLIGHT = True

# Standard material presets for per-feeder spool tagging (all strings strictly '%' free for ConfigParser)
SPOOL_MATERIAL_PRESETS = (
    ("PLA", 220, "PLA 220C"),
    ("PETG", 245, "PETG 245C"),
    ("ASA", 265, "ASA/ABS 265C"),
    ("PC", 280, "PC/PA 280C"),
)

# Normalized polymer family map for preflight material mismatch checks
POLYMER_FAMILY_MAP = {
    "PLA": "PLA",
    "PLA+": "PLA",
    "PLA-CF": "PLA",
    "PETG": "PETG",
    "PET": "PETG",
    "PETG-CF": "PETG",
    "ASA": "STYRENE",
    "ABS": "STYRENE",
    "ABS+": "STYRENE",
    "ASA-CF": "STYRENE",
    "ABS-CF": "STYRENE",
    "ASA/ABS": "STYRENE",
    "PC": "PC",
    "PC-CF": "PC",
    "PC/PA": "PC_PA",
    "PA": "PA",
    "PA6": "PA",
    "PA12": "PA",
    "PA-CF": "PA",
    "NYLON": "PA",
    "TPU": "TPU",
    "TPE": "TPU",
}

# Safe iteration / distance caps for synchronous M400 sensor polling loops (R-04)
MAX_CAN_HOME_CLEAR_STEPS = 150    # 150 x 1 mm @ F600 (15 s / 150 mm max hotend clear)
MAX_MANUAL_LOAD_STEPS = 60        # 60 x 1 mm @ F60  (60 s / 60 mm max manual feed window)
MAX_MANUAL_UNLOAD_STEPS = 120     # 120 x 1 mm @ F60 (120 mm after initial 75 mm retract)
MAX_Y_SENSOR_CLEAR_STEPS = 120    # 120 x 1 mm @ F60 (120 mm after initial 55 mm retract)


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
        self.print_stats = None
        self.pause_resume = None
        self.heater_timeout_handler = None
        self.heater_timed_out = False
        self.saved_pause_extruder_temp = 0.0
        self.last_loaded_temp = 0.0
        self.configured_idle_timeout = 21600
        self._idle_timeout_overridden = False
        self._toolchange_state_saved = False
        self.debug_ui = DEBUG_UI
        self.debug_preflight = DEBUG_PREFLIGHT
        self.spools = {}
        self._preflight_paused = False
        self._preflight_required_feeders = []
        self._preflight_empty_feeders = []
        self._preflight_warnings = []
        self._preflight_start_rawparams = ""
        self._synced_feeders = set()
        self._last_ui_snapshot = None
        self._ui_sync_timers = []
        self._sensor_hooks_installed = False
        self._suppress_ui_log = False
        self._orig_cancel_print_handler = None
        self._orig_resume_handler = None
        self.toolhead_filament_sensor = self.printer.lookup_object("filament_switch_sensor toolhead_filament_sensor")
        self.f1_filament_sensor = None
        self.f2_filament_sensor = None
        self.f3_filament_sensor = None
        self.f4_filament_sensor = None
        self.feeder_sensors = {}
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
        if self.config.has_section('idle_timeout'):
            idle_sec = self.config.getsection('idle_timeout')
            self.configured_idle_timeout = int(round(idle_sec.getfloat('timeout', 21600.0)))
        else:
            self.configured_idle_timeout = 21600
        self.heater_timeout = self.config.getfloat('heater_timeout', 600.0)
        self.unload_filament_after_print = self.config.getfloat('unload_filament_after_print', 1)
        self.wipe_tower_acceleration = self.config.getfloat('wipe_tower_acceleration', 5000.0)
        self.use_ooze_ex = self.config.getfloat('use_ooze_ex', 1)
        self.debug_ui = self.config.getboolean('debug_ui', DEBUG_UI)
        self.debug_preflight = self.config.getboolean('debug_preflight', DEBUG_PREFLIGHT)
        self.spools = {idx: None for idx in range(1, self.tool_count + 1)}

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
        """Subscribe to Klipper lifecycle events for object lookup, macro wrapping, and timer cleanup."""
        self.printer.register_event_handler("klippy:connect", self.execute_handle_connect)
        self.printer.register_event_handler("klippy:ready", self.execute_handle_ready)
        self.printer.register_event_handler("klippy:disconnect", self.execute_handle_disconnect)
        self.printer.register_event_handler("klippy:shutdown", self.execute_handle_disconnect)

    def execute_handle_connect(self):
        """Resolve printer motion, heater, print_stats, pause_resume, optional MMU stepper, and sensors."""
        self.toolhead = self.printer.lookup_object('toolhead')
        self.extruder = self.printer.lookup_object('extruder')
        self.pheaters = self.printer.lookup_object('heaters')
        self.heater = self.extruder.get_heater()
        self.print_stats = self.printer.lookup_object('print_stats', None)
        self.pause_resume = self.printer.lookup_object('pause_resume', None)

        cfg_obj = self.printer.lookup_object('configfile', None)
        if cfg_obj is not None:
            idle_cfg = getattr(cfg_obj, 'settings', {}).get('idle_timeout', {})
            if isinstance(idle_cfg, dict) and 'timeout' in idle_cfg:
                try:
                    self.configured_idle_timeout = int(round(float(idle_cfg['timeout'])))
                except (TypeError, ValueError):
                    pass

        save_vars = self.printer.lookup_object('save_variables', None)
        if save_vars is not None:
            all_sv = getattr(save_vars, 'allVariables', None) or {}
            raw_last_temp = all_sv.get('rome_last_loaded_temp', None)
            if raw_last_temp is not None:
                try:
                    self.last_loaded_temp = float(raw_last_temp)
                except (TypeError, ValueError):
                    self.last_loaded_temp = 0.0
            self._load_spools_from_save_variables(all_sv)

        if self.rome_setup == 1:
            for manual_stepper in self.printer.lookup_objects('manual_stepper'):
                rail_name = manual_stepper[1].get_steppers()[0].get_name()
                if rail_name == 'manual_stepper idler_stepper':
                    self.idler_stepper = manual_stepper[1]
            if self.idler_stepper is None:
                raise self.config.error("Idler Stepper not found!")

        self.feeder_sensors = {}
        for filament_sensor in self.printer.lookup_objects('filament_switch_sensor'):
            sensor_name = filament_sensor[1].runout_helper.name
            if sensor_name == 'feeder_1_filament_sensor':
                self.f1_filament_sensor = filament_sensor[1]
                self.feeder_sensors[1] = filament_sensor[1]
            elif sensor_name == 'feeder_2_filament_sensor':
                self.f2_filament_sensor = filament_sensor[1]
                self.feeder_sensors[2] = filament_sensor[1]
            elif sensor_name == 'feeder_3_filament_sensor':
                self.f3_filament_sensor = filament_sensor[1]
                self.feeder_sensors[3] = filament_sensor[1]
            elif sensor_name == 'feeder_4_filament_sensor':
                self.f4_filament_sensor = filament_sensor[1]
                self.feeder_sensors[4] = filament_sensor[1]
            elif sensor_name.startswith('feeder_') and sensor_name.endswith('_filament_sensor'):
                mid = sensor_name[len('feeder_'):-len('_filament_sensor')]
                if mid.isdigit():
                    self.feeder_sensors[int(mid)] = filament_sensor[1]
            if sensor_name == 'y1_filament_sensor':
                self.y1_filament_sensor = filament_sensor[1]
            if sensor_name == 'y2_filament_sensor':
                self.y2_filament_sensor = filament_sensor[1]
            if sensor_name == 'z_filament_sensor':
                self.z_filament_sensor = filament_sensor[1]

    def execute_handle_ready(self):
        """Wrap CANCEL_PRINT and RESUME once Klipper is ready so cancelled/resumed prints
        synchronize ROME state cleanly without rename_existing conflicts with RatOS macros."""
        if self._orig_cancel_print_handler is None:
            prev_desc = self.gcode.gcode_help.get('CANCEL_PRINT', 'Cancel the current print')
            orig_handler = self.gcode.register_command('CANCEL_PRINT', None)
            if orig_handler is not None:
                self._orig_cancel_print_handler = orig_handler
                self.gcode.register_command(
                    'CANCEL_PRINT', self._handle_wrapped_cancel_print, desc=prev_desc
                )
                if DEBUG_STATE:
                    self.gcode.respond_info("[ROME-DBG-04] Wrapped CANCEL_PRINT with ROME state reset hook")

        if self.printer.lookup_object("gcode_macro ROME_BOWDEN_TEST", None) is None:
            self.gcode.register_command(
                "ROME_BOWDEN_TEST",
                self.cmd_ROME_BOWDEN_TEST,
                desc="Cold-test ROME feeder bowden travel to toolhead_filament_sensor and re-park at hub",
            )

        if self._orig_resume_handler is None:
            prev_resume_desc = self.gcode.gcode_help.get('RESUME', 'Resume the current print')
            orig_resume = self.gcode.register_command('RESUME', None)
            if orig_resume is not None:
                self._orig_resume_handler = orig_resume
                self.gcode.register_command(
                    'RESUME', self._handle_wrapped_resume, desc=prev_resume_desc
                )
                if DEBUG_STATE:
                    self.gcode.respond_info("[ROME-DBG-19] Wrapped RESUME with ROME pause-cleanup hook")

        self._install_reactive_sensor_hooks()
        self.refresh_ui_tool_status(reason="klippy:ready", force=True)
        self._schedule_post_ready_ui_sync()

    def execute_handle_disconnect(self):
        """Cancel any pending post-ready UI sync reactor timers on Klipper disconnect or shutdown."""
        self._cancel_post_ready_ui_sync_timers()

    def _cancel_post_ready_ui_sync_timers(self):
        """Unregister all active post-ready UI sync reactor timers cleanly."""
        if not self._ui_sync_timers:
            return
        for timer_handle in list(self._ui_sync_timers):
            try:
                self.reactor.unregister_timer(timer_handle)
            except Exception:
                pass
        self._ui_sync_timers = []

    def _schedule_post_ready_ui_sync(self, delays=(1.0, 3.0)):
        """Schedule lightweight one-shot reactor timers after `klippy:ready` (default +1.0 s and +3.0 s)
        so `T0..T3` dot colors are reconciled after RatOS's `initial_duration` startup macros
        (`[delayed_gcode RATOS_INIT]` -> `INITIAL_FRONTEND_UPDATE` writing `"FFFF00"` onto `T0`, and
        `[delayed_gcode RATOS_LOGO]` at +2.0 s) finish executing.
        Expected machine state: `klippy:ready` event callback.
        Parameters: delays (tuple[float, ...]): Seconds after ready to run follow-up checks.
        Side effects: Registers one-shot reactor timers tracked in `self._ui_sync_timers`."""
        self._cancel_post_ready_ui_sync_timers()
        now = self.reactor.monotonic()
        for delay_s in delays:
            holder = {"timer": None}

            def _make_cb(d_sec, h_ref):
                def _on_timer(eventtime):
                    t_handle = h_ref.get("timer")
                    if t_handle in self._ui_sync_timers:
                        self._ui_sync_timers.remove(t_handle)
                    if not self.printer.is_shutdown():
                        try:
                            self.refresh_ui_tool_status(reason="post_ready:+%.1fs" % (d_sec,))
                        except Exception:
                            logging.exception("ROME: Post-ready UI sync timer error (+%.1fs)", d_sec)
                    return self.reactor.NEVER
                return _on_timer

            t_handle = self.reactor.register_timer(_make_cb(float(delay_s), holder), now + float(delay_s))
            holder["timer"] = t_handle
            self._ui_sync_timers.append(t_handle)

    # -----------------------------------------------------------------------------------------------------------------------------
    # 3-State Filament Certainty (`EMPTY` / `KNOWN` / `UNKNOWN`), Live `T0..T3` Status & Mainsail Confirmation Prompts
    # -----------------------------------------------------------------------------------------------------------------------------
    def _dbg_ui(self, step_num, message):
        """Emit sequentially numbered `[ROME-DBG-30..38]` UI/certainty/spool diagnostic line when `self.debug_ui` is True."""
        if self.debug_ui:
            self.gcode.respond_info("[ROME-DBG-%02d] %s" % (int(step_num), str(message)))

    def _dbg_preflight(self, step_num, message):
        """Emit sequentially numbered `[ROME-DBG-39..41]` preflight diagnostic line when `self.debug_preflight` is True."""
        if self.debug_preflight:
            self.gcode.respond_info("[ROME-DBG-%02d] %s" % (int(step_num), str(message)))

    def _set_display_text(self, message):
        """Update Klipper `[display_status]` status banner safely without failing if display_status is absent."""
        if self.printer.lookup_object("display_status", None) is not None or "SET_DISPLAY_TEXT" in getattr(self.gcode, "gcode_help", {}):
            clean = str(message or "").replace('"', "'").replace("\n", " ").strip()
            self.gcode.run_script_from_command('SET_DISPLAY_TEXT MSG="%s"' % (clean,))

    # -----------------------------------------------------------------------------------------------------------------------------
    # Per-Feeder Spool Material Tags (`rome_spool_1..4`)
    # -----------------------------------------------------------------------------------------------------------------------------
    def _default_temp_for_material(self, material_str):
        """Return default nozzle temperature (int C) for a standard material label."""
        mat = str(material_str or "").strip().upper()
        for preset_mat, preset_temp, _ in SPOOL_MATERIAL_PRESETS:
            if mat == preset_mat:
                return int(preset_temp)
        if mat in ("ABS", "ABS+", "ASA/ABS", "ASA-CF", "ABS-CF"):
            return 265
        if mat in ("PA", "PA6", "PA12", "PA-CF", "NYLON", "PC/PA", "PC-CF"):
            return 280
        if mat in ("TPU", "TPE"):
            return 225
        if mat.startswith("PLA"):
            return 220
        if mat.startswith("PET"):
            return 245
        return 220

    def _normalize_polymer_family(self, material_str):
        """Normalize polymer names (e.g. ASA/ABS -> STYRENE, PLA+ -> PLA) for preflight comparison."""
        raw = str(material_str or "").strip().upper()
        if not raw:
            return ""
        if raw in POLYMER_FAMILY_MAP:
            return POLYMER_FAMILY_MAP[raw]
        for token in raw.replace("-", " ").replace("/", " ").split():
            if token in POLYMER_FAMILY_MAP:
                return POLYMER_FAMILY_MAP[token]
        return raw

    def _load_spools_from_save_variables(self, all_sv):
        """Load persisted `rome_spool_1..4` metadata dicts from `save_variables.allVariables`."""
        self.spools = {idx: None for idx in range(1, self.tool_count + 1)}
        if not isinstance(all_sv, dict):
            return
        for idx in range(1, self.tool_count + 1):
            rec = all_sv.get("rome_spool_%d" % (idx,))
            if isinstance(rec, dict):
                mat = str(rec.get("material", "")).strip().upper()
                try:
                    tmp = int(round(float(rec.get("temp", 0))))
                except (TypeError, ValueError):
                    tmp = 0
                if mat and tmp > 0:
                    self.spools[idx] = {"material": mat, "temp": tmp}

    def get_spool_tag(self, tool):
        """Return `{'material': str, 'temp': int}` for 1-indexed feeder `tool`, or `None` if untagged."""
        return self.spools.get(int(tool))

    def _format_spool_badge(self, tool, show_untagged=False):
        """Format `[ASA 265C]` badge for Mainsail modal labels (or ` [untagged]` when requested)."""
        tag = self.get_spool_tag(tool)
        if tag is not None:
            return " [%s %dC]" % (tag["material"], int(tag["temp"]))
        return " [untagged]" if show_untagged else ""

    def _persist_spool_tag(self, tool, tag_dict):
        """Persist `rome_spool_{tool}` via `SAVE_VARIABLE` using `%`-free dict literal formatting."""
        idx = int(tool)
        if tag_dict is None:
            self.spools[idx] = None
            payload = {"material": "", "temp": 0}
        else:
            clean_mat = str(tag_dict["material"]).replace("%", "").replace('"', "").replace("'", "").strip().upper()
            clean_temp = int(round(float(tag_dict["temp"])))
            self.spools[idx] = {"material": clean_mat, "temp": clean_temp}
            payload = {"material": clean_mat, "temp": clean_temp}
        if self.printer.lookup_object("save_variables", None) is not None:
            self.gcode.run_script_from_command(
                'SAVE_VARIABLE VARIABLE=rome_spool_%d VALUE="%s"' % (idx, repr(payload))
            )
        self._dbg_ui(38, "Persisted rome_spool_%d = %s" % (idx, payload))

    def cmd_ROME_SET_SPOOL(self, param):
        """G-code `ROME_SET_SPOOL TOOL=1..4 MATERIAL=PLA|PETG|ASA|PC|... [TEMP=<C>]`:
        assign persistent material tag and default nozzle temp to a ROME feeder."""
        from_ui = param.get_int("FROM_UI", 0) != 0
        reopen = str(param.get("REOPEN", "")).strip().lower()
        if from_ui:
            self._close_ui_prompt()
        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="ROME_SET_SPOOL"):
            return
        mat = str(param.get("MATERIAL", "")).strip().upper()
        if not mat:
            self.report_error("ROME_SET_SPOOL requires MATERIAL=<name> (e.g. PLA, PETG, ASA, PC).")
            return
        default_t = self._default_temp_for_material(mat)
        max_t = int(getattr(self.heater, "max_temp", 300.0)) if self.heater is not None else 300
        temp = param.get_int("TEMP", default_t, minval=150, maxval=max_t)
        self._persist_spool_tag(tool, {"material": mat, "temp": temp})
        self.gcode.respond_info("ROME: Tagged Feeder %d (T%d) as %s (%dC)." % (tool, tool - 1, mat, temp))
        if reopen == "manager":
            self.cmd_ROME_SPOOL_MANAGER(param)

    def cmd_ROME_CLEAR_SPOOL(self, param):
        """G-code `ROME_CLEAR_SPOOL TOOL=1..4`: clear persistent material tag on a ROME feeder."""
        from_ui = param.get_int("FROM_UI", 0) != 0
        reopen = str(param.get("REOPEN", "")).strip().lower()
        if from_ui:
            self._close_ui_prompt()
        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="ROME_CLEAR_SPOOL"):
            return
        self._persist_spool_tag(tool, None)
        self.gcode.respond_info("ROME: Cleared material tag on Feeder %d (T%d)." % (tool, tool - 1))
        if reopen == "manager":
            self.cmd_ROME_SPOOL_MANAGER(param)

    def cmd_ROME_SPOOL_TAG_PROMPT(self, param):
        """G-code `_ROME_SPOOL_TAG_PROMPT TOOL=1..4`: open material tag picker modal for a feeder."""
        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="_ROME_SPOOL_TAG_PROMPT"):
            return
        reopen = str(param.get("REOPEN", "")).strip().lower()
        reopen_arg = (" REOPEN=" + reopen) if reopen else ""
        cur_tag = self.get_spool_tag(tool)
        cur_desc = ("%s (%dC)" % (cur_tag["material"], cur_tag["temp"])) if cur_tag else "unassigned"
        mat_btns = [
            (
                lbl,
                "ROME_SET_SPOOL TOOL=%d MATERIAL=%s TEMP=%d FROM_UI=1%s" % (tool, mat, tmp, reopen_arg),
                "success" if (cur_tag and cur_tag["material"] == mat) else "primary",
            )
            for (mat, tmp, lbl) in SPOOL_MATERIAL_PRESETS
        ]
        clear_btns = [
            ("Clear Tag", "ROME_CLEAR_SPOOL TOOL=%d FROM_UI=1%s" % (tool, reopen_arg), "warning"),
        ]
        footer = [("Back to Spool Manager", "ROME_SPOOL_MANAGER", "secondary")] if reopen == "manager" else [("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")]
        self._emit_ui_prompt(
            title="Tag Spool — Feeder %d (T%d)" % (tool, tool - 1),
            text_lines=[
                "Current tag: %s (rear sensor F%d: %s)." % (cur_desc, tool, "PRESENT" if self.feeder_filament_present(tool) else "empty"),
                "Choose a material preset to save in ratos-variables.cfg (rome_spool_%d):" % (tool,),
            ],
            button_groups=[mat_btns, clear_btns],
            footer_buttons=footer,
        )

    def cmd_ROME_SPOOL_MANAGER(self, param):
        """G-code `ROME_SPOOL_MANAGER`: open 4-feeder spool overview modal with sensor states and quick-edit tag buttons."""
        certainty = self.get_filament_certainty_state()
        status_lines = ["Toolhead certainty: %s. Click a feeder below to set or clear its material tag:" % (certainty,)]
        edit_btns = []
        for idx in range(1, self.tool_count + 1):
            present = self.feeder_filament_present(idx)
            is_act = (certainty == "KNOWN" and self.Selected_Filament == idx)
            s_state = "ACTIVE" if is_act else ("PRESENT" if present else "empty")
            badge = self._format_spool_badge(idx, show_untagged=True)
            status_lines.append("F%d (T%d): %s%s" % (idx, idx - 1, s_state, badge))
            btn_color = "success" if is_act else ("primary" if present else "secondary")
            edit_btns.append(
                ("Tag F%d%s" % (idx, self._format_spool_badge(idx)), "_ROME_SPOOL_TAG_PROMPT TOOL=%d REOPEN=manager" % (idx,), btn_color)
            )
        self._emit_ui_prompt(
            title="ROME 4-Feeder Spool Manager",
            text_lines=status_lines,
            button_groups=[edit_btns[:2], edit_btns[2:]] if len(edit_btns) > 2 else [edit_btns],
            footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
        )

    def _is_printing_gcode_active(self):
        """Return True while RatOS `START_PRINT.is_printing_gcode` is True (active G-code print motion)."""
        sp_macro = self.printer.lookup_object("gcode_macro START_PRINT", None)
        if sp_macro is not None:
            raw_flag = getattr(sp_macro, "variables", {}).get("is_printing_gcode", False)
            if isinstance(raw_flag, bool):
                if raw_flag:
                    return True
            elif str(raw_flag).strip().lower() == "true":
                return True
        return False

    def get_filament_certainty_state(self):
        """Compute 3-state toolhead filament certainty (`EMPTY`, `KNOWN`, or `UNKNOWN`):
          - `EMPTY`: `toolhead_filament_sensor` is clear.
          - `KNOWN`: `toolhead_filament_sensor` is triggered and `Selected_Filament` is in `1..tool_count`.
          - `UNKNOWN`: `toolhead_filament_sensor` is triggered while `Selected_Filament <= 0` (e.g. reboot or cold abort)."""
        th_present = bool(self.toolhead_filament_sensor_triggered()) if self.toolhead_filament_sensor is not None else False
        if not th_present:
            return "EMPTY"
        if 1 <= int(self.Selected_Filament) <= int(self.tool_count):
            return "KNOWN"
        return "UNKNOWN"

    def compute_t_macro_visuals(self):
        """Compute `(certainty, [(macro_name, active_bool, color_hex), ...])` for `T0..T{tool_count-1}`:
          - `EMPTY`: `active=False` on all `T0..T3`; `"f59e0b"` amber if rear motor manually synced while clear,
            `"22c55e"` green if rear feeder sensor present, else `""`.
          - `KNOWN`: `active=True, color="ffffff"` strictly on `T{Selected_Filament - 1}`; other lanes `"22c55e"` or `""`.
          - `UNKNOWN`: `active=False` on all `T0..T3`; `"ef4444"` red warning on populated lanes, `"f59e0b"` amber on empty lanes."""
        certainty = self.get_filament_certainty_state()
        lanes = []
        for idx in range(1, self.tool_count + 1):
            m_name = "T%d" % (idx - 1,)
            present = self.feeder_filament_present(idx)
            if certainty == "EMPTY":
                active = False
                if idx in self._synced_feeders:
                    color = "f59e0b"
                elif present:
                    color = "22c55e"
                else:
                    color = ""
            elif certainty == "KNOWN":
                if idx == self.Selected_Filament:
                    active = True
                    color = "ffffff"
                else:
                    active = False
                    color = "22c55e" if present else ""
            else:
                # UNKNOWN: never guess a lane; warn across all lanes
                active = False
                color = "ef4444" if present else "f59e0b"
            lanes.append((m_name, active, color))
        return certainty, lanes

    def _read_live_t_macros(self):
        """Read live `(active, color)` directly from Klipper's `gcode_macro T0..T{tool_count-1}` objects.
        Returns dict mapping macro name -> `{'active': val, 'color': val}` (or `None` if macro missing)."""
        live = {}
        for idx in range(1, self.tool_count + 1):
            m_name = "T%d" % (idx - 1,)
            macro_obj = self.printer.lookup_object("gcode_macro " + m_name, None)
            if macro_obj is not None and isinstance(getattr(macro_obj, "variables", None), dict):
                live[m_name] = {
                    "active": macro_obj.variables.get("active"),
                    "color": macro_obj.variables.get("color"),
                }
            else:
                live[m_name] = None
        return live

    def refresh_ui_tool_status(self, reason="", force=False):
        """Update `[gcode_macro T0..T3]` `active` and `color` variables directly in Python memory
        using Klipper's copy-on-write dict replacement (`macro_obj.variables = dict(...)`) so Moonraker
        pushes live status to Mainsail without queueing G-code commands during mid-print toolchanges.
        Compares desired `(active, color)` against BOTH the cached snapshot and the LIVE
        `macro_obj.variables` on `gcode_macro T0..T3` so external writes (such as RatOS
        `INITIAL_FRONTEND_UPDATE` writing `color="FFFF00"` onto `T0`) are detected and repaired while
        preserving all RatOS metadata keys (`hotend_type`, `has_cht_nozzle`, `temperature_offset`, etc.).
        Expected machine state: Any (reactor callback, G-code command, or `klippy:ready`).
        Side effects: Mutates `gcode_macro T0..T3` `.variables` dicts via copy-on-write when changed."""
        certainty, lanes = self.compute_t_macro_visuals()
        snapshot = (certainty, tuple(lanes))
        cached_lanes = {}
        if self._last_ui_snapshot is not None:
            for c_name, c_act, c_col in self._last_ui_snapshot[1]:
                cached_lanes[c_name] = (bool(c_act), str(c_col))

        macro_objs = {}
        live_mismatch = []
        external_drift = []
        for m_name, active_val, color_val in lanes:
            desired_act = bool(active_val)
            desired_col = str(color_val)
            macro_obj = self.printer.lookup_object("gcode_macro " + m_name, None)
            macro_objs[m_name] = macro_obj
            if macro_obj is not None and isinstance(getattr(macro_obj, "variables", None), dict):
                live_act = macro_obj.variables.get("active")
                live_col = macro_obj.variables.get("color")
                if live_act is not desired_act or live_col != desired_col:
                    live_mismatch.append((m_name, live_act, live_col, desired_act, desired_col))
                    if m_name in cached_lanes and (live_act, live_col) != cached_lanes[m_name]:
                        external_drift.append((m_name, live_act, live_col, desired_act, desired_col))

        if not force and snapshot == self._last_ui_snapshot and not live_mismatch:
            return
        self._last_ui_snapshot = snapshot

        for m_name, active_val, color_val in lanes:
            macro_obj = macro_objs.get(m_name)
            if macro_obj is not None and isinstance(getattr(macro_obj, "variables", None), dict):
                desired_act = bool(active_val)
                desired_col = str(color_val)
                if force or macro_obj.variables.get("active") is not desired_act or macro_obj.variables.get("color") != desired_col:
                    new_vars = dict(macro_obj.variables)
                    new_vars["active"] = desired_act
                    new_vars["color"] = desired_col
                    macro_obj.variables = new_vars

        if external_drift and not self._suppress_ui_log:
            drift_summary = ", ".join(
                "%s(external active=%s color='%s' -> restored active=%s color='%s')"
                % (m_name, ext_act, ext_col, des_act, des_col)
                for (m_name, ext_act, ext_col, des_act, des_col) in external_drift
            )
            self._dbg_ui(
                37,
                "Repaired external Tn macro variable drift (%s): %s" % (reason or "update", drift_summary),
            )

        if not self._suppress_ui_log:
            lane_summary = ", ".join(
                "%s=(active=%s,color='%s')" % (m_name, act, col) for (m_name, act, col) in lanes
            )
            self._dbg_ui(
                30,
                "UI tool bar refreshed (%s): certainty=%s | %s" % (reason or "update", certainty, lane_summary),
            )

    def _install_reactive_sensor_hooks(self):
        """Attach lightweight Python listeners to `note_filament_present` on all 5 filament sensors
        (`toolhead_filament_sensor` + `feeder_1..4_filament_sensor`) so `T0..T3` pill colors update
        immediately when filament enters or leaves any switch."""
        if self._sensor_hooks_installed:
            return
        hooked = []
        candidates = []
        if self.toolhead_filament_sensor is not None:
            candidates.append(("toolhead_filament_sensor", self.toolhead_filament_sensor))
        for idx in range(1, self.tool_count + 1):
            sens = self.get_feeder_sensor(idx)
            if sens is not None:
                candidates.append(("feeder_%d_filament_sensor" % (idx,), sens))

        for s_name, sens_obj in candidates:
            helper = getattr(sens_obj, "runout_helper", None)
            orig_fn = getattr(helper, "note_filament_present", None) if helper is not None else None
            if callable(orig_fn) and not getattr(orig_fn, "_rome_ui_hooked", False):
                def _make_wrapper(orig, label):
                    def _wrapped(*args, **kwargs):
                        res = orig(*args, **kwargs)
                        try:
                            self.refresh_ui_tool_status(reason="sensor:" + label)
                        except Exception:
                            logging.exception("ROME: Sensor UI refresh hook error on %s", label)
                        return res
                    _wrapped._rome_ui_hooked = True
                    return _wrapped
                helper.note_filament_present = _make_wrapper(orig_fn, s_name)
                hooked.append(s_name)

        self._sensor_hooks_installed = True
        self._dbg_ui(31, "Installed reactive T0..T3 UI hooks on %d sensor(s): %s" % (len(hooked), ", ".join(hooked)))

    def _emit_ui_prompt(self, title, text_lines, button_groups, footer_buttons=None):
        """Emit a Mainsail `// action:prompt_*` modal dialog via `gcode.respond_raw`.
        Parameters:
          title (str): Modal headline.
          text_lines (list[str]): Body description lines.
          button_groups (list[list[tuple[str, str, str]]]): Grouped `(label, gcode, color)` rows.
          footer_buttons (list[tuple[str, str, str]] | None): Footer `(label, gcode, color)` buttons.
        Side effects: Sends `// action:prompt_begin ... // action:prompt_show` to Mainsail."""
        raw_lines = ["// action:prompt_begin %s" % (str(title),)]
        for txt in (text_lines or []):
            if txt:
                raw_lines.append("// action:prompt_text %s" % (str(txt),))
        btn_count = 0
        for grp in (button_groups or []):
            if not grp:
                continue
            raw_lines.append("// action:prompt_button_group_start")
            for label, cmd, color in grp:
                raw_lines.append("// action:prompt_button %s|%s|%s" % (label, cmd, color))
                btn_count += 1
            raw_lines.append("// action:prompt_button_group_end")
        for f_label, f_cmd, f_color in (footer_buttons or [("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")]):
            raw_lines.append("// action:prompt_footer_button %s|%s|%s" % (f_label, f_cmd, f_color))
        raw_lines.append("// action:prompt_show")

        for ln in raw_lines:
            self.gcode.respond_raw(ln)
        self._dbg_ui(33, "Opened Mainsail prompt '%s' (%d action buttons)" % (title, btn_count))

    def _close_ui_prompt(self):
        """Dismiss any active Mainsail `action:prompt_*` modal immediately."""
        self.gcode.respond_raw("// action:prompt_end")

    def _build_temp_presets(self, include_current_hot=True, tool=None):
        """Return ordered `(temp_int, label_str, btn_color)` presets (`220C PLA`, `245C PETG`, `265C ASA`,
        plus highlighted spool-tag temperature when `tool` is tagged, and current/paused target if hot)."""
        presets = []
        seen = set()
        if tool is not None:
            tag = self.get_spool_tag(tool)
            if tag is not None:
                t_tag = int(tag["temp"])
                presets.append((t_tag, "%dC %s [Tag]" % (t_tag, tag["material"]), "success"))
                seen.add(t_tag)
        if include_current_hot and self.heater is not None:
            min_ext = float(getattr(self.heater, "min_extrude_temp", 170.0))
            cur_target = float(getattr(self.heater, "target_temp", 0.0) or 0.0)
            active_t = self._resolve_active_extrude_temp(cur_target) if (cur_target >= min_ext or (self.Paused and self.saved_pause_extruder_temp >= min_ext)) else 0.0
            if active_t >= min_ext:
                t_int = int(round(active_t))
                if t_int not in seen and t_int not in (220, 245, 265):
                    tag_lbl = "%dC Paused" % (t_int,) if (self.Paused and self.saved_pause_extruder_temp >= min_ext) else "%dC Current" % (t_int,)
                    presets.append((t_int, tag_lbl, "info"))
                    seen.add(t_int)
        for t_int, label in ((220, "220C PLA"), (245, "245C PETG"), (265, "265C ASA")):
            if t_int not in seen:
                presets.append((t_int, label, "primary"))
                seen.add(t_int)
        return presets

    def _format_last_temp_note(self):
        if self.last_loaded_temp >= 170.0:
            return "%.0fC" % (self.last_loaded_temp,)
        return "unrecorded"

    def _open_unknown_state_prompt(self, clicked_tool=None):
        """Open the `UNKNOWN` toolhead certainty warning modal offering Safe Lockstep Unload & Re-Park."""
        last_note = self._format_last_temp_note()
        clicked_prefix = ("Clicked T%d (Feeder %d), but " % (clicked_tool - 1, clicked_tool)) if clicked_tool else ""
        text_lines = [
            "%stoolhead_filament_sensor is TRIGGERED while the active ROME lane (1..%d) is UNKNOWN (rome_last_loaded_temp: %s)."
            % (clicked_prefix, self.tool_count, last_note),
            "Single-lane moves are blocked to prevent 4-into-1 splitter jams. Choose Safe Lockstep Unload & Re-Park to clear the hotend and re-park all present feeders at -%.0f mm:"
            % (self.toolhead_sensor_to_bowden_cache_mm,),
        ]
        unload_btns = []
        if self.last_loaded_temp >= 170.0 and int(round(self.last_loaded_temp)) not in (220, 245, 265):
            lt = int(round(self.last_loaded_temp))
            unload_btns.append(
                ("Safe Lockstep Unload & Re-Park (%dC Last)" % (lt,), "_ROME_UI_EXEC ACTION=LOCKSTEP_UNLOAD TEMP=%d" % (lt,), "error")
            )
        for t_int, _ in ((220, "220C"), (245, "245C"), (265, "265C")):
            unload_btns.append(
                ("Safe Lockstep Unload & Re-Park (%dC)" % (t_int,), "_ROME_UI_EXEC ACTION=LOCKSTEP_UNLOAD TEMP=%d" % (t_int,), "error")
            )
        util_btns = [
            ("Unsync Motors Only", "_ROME_UI_EXEC ACTION=UNSYNC_ONLY", "warning"),
        ]
        self._emit_ui_prompt(
            title="WARNING: Unknown Filament in Toolhead",
            text_lines=text_lines,
            button_groups=[unload_btns, util_btns],
            footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
        )

    def cmd_ROME_UI_CLICK_TOOL(self, param):
        """G-code `ROME_UI_CLICK_TOOL TOOL=1..4`: handle clicking `T0..T3` in Mainsail.
        Silent no-op while `START_PRINT.is_printing_gcode` is True or printer is actively printing;
        otherwise opens a context-aware Mainsail confirmation modal based on 3-state certainty."""
        if self._is_printing_gcode_active() or self.get_print_state() == "printing":
            return

        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="ROME_UI_CLICK_TOOL"):
            return

        self.refresh_ui_tool_status(reason="ui_click_precheck")
        certainty = self.get_filament_certainty_state()
        present = self.feeder_filament_present(tool)
        lane_label = "T%d" % (tool - 1,)
        last_note = self._format_last_temp_note()

        self._dbg_ui(
            32,
            "UI click on %s (Feeder %d): certainty=%s | feeder_present=%s | selected=%d | last_loaded_temp=%s"
            % (lane_label, tool, certainty, present, self.Selected_Filament, last_note),
        )

        if certainty == "UNKNOWN":
            self._open_unknown_state_prompt(clicked_tool=tool)
            return

        if certainty == "EMPTY":
            badge = self._format_spool_badge(tool)
            if present:
                load_btns = [
                    ("Load Feeder %d (%s)" % (tool, lbl), "_ROME_UI_EXEC ACTION=LOAD TOOL=%d TEMP=%d" % (tool, t_int), btn_col)
                    for (t_int, lbl, btn_col) in self._build_temp_presets(include_current_hot=True, tool=tool)
                ]
                groups = [load_btns]
                util_row = [("Tag Spool...", "_ROME_SPOOL_TAG_PROMPT TOOL=%d" % (tool,), "info")]
                if not self.is_printer_paused():
                    util_row.extend([
                        ("Cold Bowden Test", "_ROME_UI_EXEC ACTION=BOWDEN_TEST TOOL=%d" % (tool,), "info"),
                        ("Eject Spool", "_ROME_UI_EXEC ACTION=EJECT TOOL=%d" % (tool,), "warning"),
                    ])
                groups.append(util_row)
                self._emit_ui_prompt(
                    title="ROME Feeder %d (%s)%s — Ready to Load" % (tool, lane_label, badge),
                    text_lines=[
                        "Toolhead sensor is clear and rear sensor F%d detects filament%s." % (tool, self._format_spool_badge(tool, show_untagged=True)),
                        "Confirm loading Feeder %d into the nozzle, tag the spool, or run a utility:" % (tool,),
                    ],
                    button_groups=groups,
                    footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
                )
            else:
                self._emit_ui_prompt(
                    title="ROME Feeder %d (%s)%s — Rear Sensor Empty" % (tool, lane_label, badge),
                    text_lines=[
                        "Rear filament sensor F%d is currently empty (toolhead sensor is clear; tag%s)." % (tool, self._format_spool_badge(tool, show_untagged=True)),
                        "Push filament into Feeder %d (auto-prefeeds on switch trigger) or click Insert / Grab Spool to pull filament into F%d:" % (tool, tool),
                    ],
                    button_groups=[[
                        ("Insert / Grab Spool", "ROME_INSERT_FILAMENT TOOL=%d" % (tool,), "primary"),
                        ("Tag Spool...", "_ROME_SPOOL_TAG_PROMPT TOOL=%d" % (tool,), "info"),
                    ]],
                    footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
                )
            return

        # certainty == "KNOWN"
        active_k = int(self.Selected_Filament)
        active_badge = self._format_spool_badge(active_k)
        target_badge = self._format_spool_badge(tool)
        if tool == active_k:
            unload_btns = []
            seen_u = set()
            tag_u = self.get_spool_tag(tool)
            if tag_u is not None:
                tu = int(tag_u["temp"])
                unload_btns.append(
                    ("Unload Feeder %d (%dC %s [Tag])" % (tool, tu, tag_u["material"]), "_ROME_UI_EXEC ACTION=UNLOAD TOOL=%d TEMP=%d" % (tool, tu), "success")
                )
                seen_u.add(tu)
            if self.Paused and self.saved_pause_extruder_temp >= 170.0 and int(round(self.saved_pause_extruder_temp)) not in seen_u and int(round(self.saved_pause_extruder_temp)) not in (220, 245, 265):
                pt = int(round(self.saved_pause_extruder_temp))
                unload_btns.append(
                    ("Unload Feeder %d to Splitter (%dC Paused)" % (tool, pt), "_ROME_UI_EXEC ACTION=UNLOAD TOOL=%d TEMP=%d" % (tool, pt), "warning")
                )
                seen_u.add(pt)
            elif self.last_loaded_temp >= 170.0 and int(round(self.last_loaded_temp)) not in seen_u and int(round(self.last_loaded_temp)) not in (220, 245, 265):
                lt = int(round(self.last_loaded_temp))
                unload_btns.append(
                    ("Unload Feeder %d to Splitter (%dC Last)" % (tool, lt), "_ROME_UI_EXEC ACTION=UNLOAD TOOL=%d TEMP=%d" % (tool, lt), "warning")
                )
                seen_u.add(lt)
            for t_int in (220, 245, 265):
                if t_int not in seen_u:
                    unload_btns.append(
                        ("Unload Feeder %d to Splitter (%dC)" % (tool, t_int), "_ROME_UI_EXEC ACTION=UNLOAD TOOL=%d TEMP=%d" % (tool, t_int), "warning")
                    )
            self._emit_ui_prompt(
                title="ROME Feeder %d (%s)%s — Active in Nozzle" % (tool, lane_label, active_badge),
                text_lines=[
                    "Feeder %d (%s)%s is currently loaded in the toolhead (rome_last_loaded_temp: %s)." % (tool, lane_label, active_badge, last_note),
                    "Confirm unloading Feeder %d back to the 4-into-1 splitter (-%.0f mm):" % (tool, self.toolhead_sensor_to_bowden_cache_mm),
                ],
                button_groups=[unload_btns, [("Tag Spool...", "_ROME_SPOOL_TAG_PROMPT TOOL=%d" % (tool,), "info")]],
                footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
            )
            return

        # KNOWN + clicked another lane `tool != active_k`
        if present:
            unload_floor = int(round(self.last_loaded_temp)) if self.last_loaded_temp >= 170.0 else 0
            floor_desc = ("max(chosen_temp, %dC)" % (unload_floor,)) if unload_floor > 0 else "chosen_temp"
            swap_btns = []
            seen_s = set()
            tag_s = self.get_spool_tag(tool)
            if tag_s is not None:
                ts = int(tag_s["temp"])
                swap_btns.append(
                    ("Swap F%d -> F%d (%dC %s [Tag])" % (active_k, tool, ts, tag_s["material"]), "_ROME_UI_EXEC ACTION=SWAP TOOL=%d TEMP=%d" % (tool, ts), "success")
                )
                seen_s.add(ts)
            for t_int in (220, 245, 265):
                if t_int not in seen_s:
                    swap_btns.append(
                        ("Swap Feeder %d -> Feeder %d (%dC)" % (active_k, tool, t_int), "_ROME_UI_EXEC ACTION=SWAP TOOL=%d TEMP=%d" % (tool, t_int), "primary")
                    )
            self._emit_ui_prompt(
                title="Swap Feeder %d%s -> Feeder %d%s" % (active_k, active_badge, tool, target_badge),
                text_lines=[
                    "Feeder %d%s is currently loaded (rome_last_loaded_temp: %s) and rear sensor F%d%s is ready." % (active_k, active_badge, last_note, tool, target_badge),
                    "Unloads Feeder %d at %s first, then loads Feeder %d at your chosen temperature:" % (active_k, floor_desc, tool),
                ],
                button_groups=[swap_btns, [("Tag Spool F%d..." % (tool,), "_ROME_SPOOL_TAG_PROMPT TOOL=%d" % (tool,), "info")]],
                footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
            )
        else:
            self._emit_ui_prompt(
                title="ROME Feeder %d (%s)%s — Rear Sensor Empty" % (tool, lane_label, target_badge),
                text_lines=[
                    "Feeder %d (T%d)%s is currently loaded in the nozzle, and rear sensor F%d is empty." % (active_k, active_k - 1, active_badge, tool),
                    "Insert filament into Feeder %d first before swapping, or click T%d to unload Feeder %d." % (tool, active_k - 1, active_k),
                ],
                button_groups=[[
                    ("Insert / Grab Spool F%d" % (tool,), "ROME_INSERT_FILAMENT TOOL=%d" % (tool,), "info"),
                    ("Tag Spool F%d..." % (tool,), "_ROME_SPOOL_TAG_PROMPT TOOL=%d" % (tool,), "info"),
                ]],
                footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
            )

    def cmd_ROME_UI_LOAD_PROMPT(self, param):
        """G-code `ROME_UI_LOAD_PROMPT`: open Extruder panel `Load Filament` feeder chooser modal."""
        if self._is_printing_gcode_active() or self.get_print_state() == "printing":
            return
        self.refresh_ui_tool_status(reason="ui_load_prompt")
        certainty = self.get_filament_certainty_state()
        if certainty == "UNKNOWN":
            self._open_unknown_state_prompt()
            return

        feeder_btns = []
        for idx in range(1, self.tool_count + 1):
            present = self.feeder_filament_present(idx)
            is_act = (certainty == "KNOWN" and self.Selected_Filament == idx)
            if is_act:
                tag = "ACTIVE"
                col = "info"
            elif present:
                tag = "READY"
                col = "primary"
            else:
                tag = "empty"
                col = "secondary"
            sp_badge = self._format_spool_badge(idx)
            feeder_btns.append(
                ("F%d%s [%s]" % (idx, sp_badge, tag), "ROME_UI_CLICK_TOOL TOOL=%d" % (idx,), col)
            )

        paused_note = (
            "Paused print target %.0fC will be preserved automatically." % (self.saved_pause_extruder_temp,)
            if (self.Paused and self.saved_pause_extruder_temp > 0)
            else "Select a ROME feeder lane (F1..F4) to load, swap, pre-feed, or tag spools:"
        )
        self._emit_ui_prompt(
            title="ROME 4-Feeder Load / Swap Selector",
            text_lines=[
                "Toolhead certainty: %s (last loaded temp: %s)." % (certainty, self._format_last_temp_note()),
                paused_note,
            ],
            button_groups=[feeder_btns, [("Manage Spool Tags...", "ROME_SPOOL_MANAGER", "info")]],
            footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
        )

    def cmd_ROME_UI_UNLOAD_PROMPT(self, param):
        """G-code `ROME_UI_UNLOAD_PROMPT`: open Extruder panel `Unload Filament` confirmation modal."""
        if self._is_printing_gcode_active() or self.get_print_state() == "printing":
            return
        self.refresh_ui_tool_status(reason="ui_unload_prompt")
        certainty = self.get_filament_certainty_state()
        if certainty == "UNKNOWN":
            self._open_unknown_state_prompt()
            return
        if certainty == "EMPTY":
            self._emit_ui_prompt(
                title="Toolhead Already Empty",
                text_lines=["toolhead_filament_sensor is already clear — no filament is loaded in the hotend."],
                button_groups=[],
                footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
            )
            return
        # KNOWN -> delegate directly to active tool's unload confirmation modal
        self.cmd_ROME_UI_CLICK_TOOL(
            type(" InlineParam", (), {"get_int": lambda _s, k, default=None, **kw: int(self.Selected_Filament)})()
        )

    def cmd_ROME_UI_CLOSE_PROMPT(self, param):
        """G-code `ROME_UI_CLOSE_PROMPT`: close active Mainsail confirmation modal."""
        self._close_ui_prompt()
        self._dbg_ui(34, "Closed Mainsail ROME confirmation prompt (no action)")

    def _exec_ui_swap_tool(self, target_tool, chosen_temp):
        """Unload active Feeder K at `max(chosen_temp, rome_last_loaded_temp)` (respecting paused print temp),
        then load target Feeder N at `chosen_temp`."""
        prev_k = int(self.Selected_Filament)
        unload_temp = self._resolve_active_extrude_temp(max(float(chosen_temp), float(self.last_loaded_temp)))
        load_temp = self._resolve_active_extrude_temp(float(chosen_temp))

        self._dbg_ui(
            35,
            "Executing UI swap Feeder %d -> Feeder %d (unload_temp=%.1fC, load_temp=%.1fC, last_loaded=%.1fC)"
            % (prev_k, target_tool, unload_temp, load_temp, self.last_loaded_temp),
        )

        self.cmd_origin = "gcode"
        self.extruder_set_temperature(unload_temp, True)
        if self.toolhead_filament_sensor_triggered():
            if not self.unload_tool(target_tool, False):
                self.report_error("Swap aborted: failed unloading Feeder %d at %.0fC." % (prev_k, unload_temp))
                self.refresh_ui_tool_status(reason="swap_unload_failed", force=True)
                return False

        self.extruder_set_temperature(load_temp, True)
        if not self.load_tool(target_tool, int(round(load_temp)), True):
            self.gcode.run_script_from_command("_EXTRUDER_ERROR EXTRUDER=" + str(target_tool))
            self.report_error("Swap failed while loading Feeder %d at %.0fC." % (target_tool, load_temp))
            self.refresh_ui_tool_status(reason="swap_load_failed", force=True)
            return False

        self.refresh_ui_tool_status(reason="swap_complete", force=True)
        return True

    def cmd_ROME_UI_EXEC(self, param):
        """G-code `_ROME_UI_EXEC ACTION=... [TOOL=1..4] [TEMP=...]`: closes active Mainsail prompt first
        with `// action:prompt_end`, then executes the confirmed ROME operation."""
        self._close_ui_prompt()
        action = str(param.get("ACTION", "")).strip().upper()
        tool = param.get_int("TOOL", 0)
        temp = param.get_int("TEMP", -1)

        self._dbg_ui(34, "Confirmed UI prompt action='%s' (tool=%d, temp=%d)" % (action, tool, temp))

        if self._is_printing_gcode_active() or self.get_print_state() == "printing":
            self.report_error("Ignored UI prompt action '%s' because print motion is now active." % (action,))
            return

        if action == "LOAD":
            if not self.validate_tool_index(tool, context="_ROME_UI_EXEC:LOAD"):
                return
            eff_temp = int(round(self._resolve_active_extrude_temp(temp if temp > 0 else 220.0)))
            self.cmd_origin = "gcode"
            self.extruder_set_temperature(eff_temp, True)
            if not self.load_tool(tool, eff_temp, True):
                self.gcode.run_script_from_command("_EXTRUDER_ERROR EXTRUDER=" + str(tool))
                self.report_error("UI Load failed for Feeder %d." % (tool,))
            self.refresh_ui_tool_status(reason="ui_exec_load", force=True)

        elif action == "UNLOAD":
            eff_temp = int(round(self._resolve_active_extrude_temp(temp if temp > 0 else max(220.0, self.last_loaded_temp))))
            self.cmd_origin = "gcode"
            if not self.unload_all(temp=eff_temp):
                self.report_error("UI Unload did not clear toolhead_filament_sensor cleanly.")
            self.refresh_ui_tool_status(reason="ui_exec_unload", force=True)

        elif action == "SWAP":
            if not self.validate_tool_index(tool, context="_ROME_UI_EXEC:SWAP"):
                return
            chosen_t = temp if temp > 0 else 220
            self._exec_ui_swap_tool(target_tool=tool, chosen_temp=chosen_t)

        elif action == "EJECT":
            if not self.validate_tool_index(tool, context="_ROME_UI_EXEC:EJECT"):
                return
            if self.get_filament_certainty_state() == "UNKNOWN":
                self.report_error("Cannot eject single Feeder %d while toolhead holds an UNKNOWN lane. Run Safe Lockstep Unload first." % (tool,))
                return
            self.eject_filament(tool)
            self.refresh_ui_tool_status(reason="ui_exec_eject", force=True)

        elif action == "BOWDEN_TEST":
            if not self.validate_tool_index(tool, context="_ROME_UI_EXEC:BOWDEN_TEST"):
                return
            self.cmd_ROME_BOWDEN_TEST(param)
            self.refresh_ui_tool_status(reason="ui_exec_bowden_test", force=True)

        elif action == "LOCKSTEP_UNLOAD":
            eff_temp = temp if temp > 0 else int(round(max(220.0, self.last_loaded_temp)))
            self.cmd_origin = "gcode"
            if not self.unload_all(temp=eff_temp):
                self.report_error("Safe Lockstep Unload & Re-Park failed to clear toolhead_filament_sensor.")
            self.refresh_ui_tool_status(reason="ui_exec_lockstep_unload", force=True)

        elif action == "UNSYNC_ONLY":
            self.select_tool(0)
            self.Selected_Filament = -1
            self.refresh_ui_tool_status(reason="ui_exec_unsync_only", force=True)
            self.gcode.respond_info("ROME: Unsynced all 4 rear feeder motors (SELECT_TOOL TOOL=0).")

        elif action == "CANCEL_PREFLIGHT":
            self._preflight_paused = False
            self._preflight_empty_feeders = []
            self._preflight_start_rawparams = ""
            self._set_display_text("")
            self.gcode.run_script_from_command("CANCEL_PRINT")

        else:
            self.report_error("Unknown _ROME_UI_EXEC ACTION='%s'." % (action,))

    def cmd_ROME_INSERT_FILAMENT(self, param):
        """G-code `ROME_INSERT_FILAMENT TOOL=1..4`: close prompt, pull 30 mm into rear feeder `rome_extruder_N`
        via cold `FORCE_MOVE` if `feeder_N_filament_sensor` is not triggered yet, and run bowden pre-feed."""
        self._close_ui_prompt()
        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="ROME_INSERT_FILAMENT"):
            return
        if self._is_printing_gcode_active() or self.get_print_state() == "printing":
            self.report_error("ROME_INSERT_FILAMENT cannot run while print motion is active.")
            return
        if self.get_filament_certainty_state() == "UNKNOWN":
            self.report_error("Toolhead holds an UNKNOWN filament lane; clear toolhead via ROME_UNLOAD_ALL before inserting.")
            return

        if not self.feeder_filament_present(tool):
            self.select_tool(0)
            stepper_id = '"extruder_stepper rome_extruder_%d"' % (tool,)
            for _ in range(6):
                self.gcode.run_script_from_command(
                    "FORCE_MOVE STEPPER=%s DISTANCE=5.000 VELOCITY=10 ACCEL=300\nM400" % (stepper_id,)
                )
                if self.feeder_filament_present(tool):
                    break

        if not self.feeder_filament_present(tool):
            self.report_error(
                "Feeder %d sensor (F%d) still does not detect filament after 30 mm grab move. Push filament past feeder gears and retry."
                % (tool, tool)
            )
            self.refresh_ui_tool_status(reason="insert_grab_empty", force=True)
            return

        auto_resume = self.filament_insert(tool)
        self.refresh_ui_tool_status(reason="insert_filament_complete", force=True)
        if auto_resume:
            self.gcode.run_script_from_command("_AUTOLOAD_RESUME_AFTER_INSERT TOOL=" + str(tool))

    def _open_preflight_empty_prompt(self, empty_feeders):
        """Open a Mainsail `action:prompt_begin` dialog naming empty required feeder(s) before heat soak."""
        empty_labels = ", ".join(
            "Feeder %d (T%d)%s" % (f, f - 1, self._format_spool_badge(f)) for f in empty_feeders
        )
        insert_btns = [
            ("Insert Spool F%d" % (f,), "ROME_INSERT_FILAMENT TOOL=%d" % (f,), "primary")
            for f in empty_feeders
        ]
        control_btns = [
            ("Re-check & Resume Start", "ROME_PREFLIGHT_RECHECK", "success"),
            ("Cancel Print", "_ROME_UI_EXEC ACTION=CANCEL_PREFLIGHT", "error"),
        ]
        self._emit_ui_prompt(
            title="ROME Preflight Paused — Empty Feeder(s)",
            text_lines=[
                "Required feeder(s) report EMPTY before bed/chamber heat soak: %s." % (empty_labels,),
                "Load filament into the missing feeder(s), then click 'Re-check & Resume Start' to begin heating and printing:",
            ],
            button_groups=[insert_btns, control_btns],
            footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
        )

    def _parse_preflight_required_feeders(self, param):
        """Parse 1-based required feeder list from `TOOLS_USED` (0|1 / false|true list) with `INITIAL_TOOL` fallback."""
        required = []
        raw_used = str(param.get("TOOLS_USED", "") or "").strip()
        if raw_used:
            for idx, tok in enumerate(raw_used.split(",")):
                val = tok.strip().lower()
                if val in ("1", "true", "yes", "on"):
                    f_num = idx + 1
                    if 1 <= f_num <= self.tool_count and f_num not in required:
                        required.append(f_num)
        raw_init = param.get("INITIAL_TOOL", None)
        if raw_init is None or str(raw_init).strip() == "":
            raw_init = param.get("TOOL", None)
        if raw_init is not None and str(raw_init).strip() != "":
            try:
                init_f = int(float(str(raw_init).strip())) + 1
                if 1 <= init_f <= self.tool_count and init_f not in required:
                    required.insert(0, init_f)
            except (TypeError, ValueError):
                pass
        if not required:
            required = [1]
        return sorted(required)

    def _check_preflight_material_mismatches(self, required_feeders, param):
        """Compare assigned spool tags against slicer `FILAMENT_TYPE` and `EXTRUDER_TEMP` (>= 25 C delta)."""
        raw_types = [t.strip() for t in str(param.get("FILAMENT_TYPE", "") or "").split(",") if t.strip()]
        raw_temps = [t.strip() for t in str(param.get("EXTRUDER_TEMP", "") or "").split(",") if t.strip()]
        if not raw_temps:
            raw_temps = [t.strip() for t in str(param.get("EXTRUDER_OTHER_LAYER_TEMP", "") or "").split(",") if t.strip()]

        warnings = []
        for f_num in required_feeders:
            tag = self.get_spool_tag(f_num)
            if tag is None:
                continue
            zero_idx = f_num - 1
            slicer_type = raw_types[zero_idx] if len(raw_types) > zero_idx else (raw_types[0] if raw_types else "")
            slicer_temp = 0.0
            raw_t_tok = raw_temps[zero_idx] if len(raw_temps) > zero_idx else (raw_temps[0] if raw_temps else "")
            if raw_t_tok:
                try:
                    slicer_temp = float(raw_t_tok)
                except (TypeError, ValueError):
                    slicer_temp = 0.0

            tag_fam = self._normalize_polymer_family(tag["material"])
            slicer_fam = self._normalize_polymer_family(slicer_type)
            type_mismatch = bool(slicer_fam and tag_fam and slicer_fam != tag_fam and not (tag_fam == "PC_PA" and slicer_fam in ("PC", "PA")))
            temp_delta = abs(slicer_temp - float(tag["temp"])) if slicer_temp > 0.0 else 0.0
            temp_mismatch = bool(slicer_temp > 0.0 and temp_delta >= 25.0)
            if type_mismatch or temp_mismatch:
                w_msg = (
                    "WARNING: ROME Preflight mismatch on Feeder %d (T%d): tagged [%s %dC] vs slicer (%s %.0fC, delta %.0fC)."
                    % (f_num, zero_idx, tag["material"], tag["temp"], slicer_type or "unspecified", slicer_temp, temp_delta)
                )
                warnings.append(w_msg)
        return warnings

    def cmd_ROME_PREFLIGHT_CHECK(self, param):
        """G-code `ROME_PREFLIGHT_CHECK`: run early in `START_PRINT` BEFORE bed/chamber heat soak.
        Verifies required feeders (`TOOLS_USED` or `INITIAL_TOOL`) detect filament; pauses and opens a
        Mainsail modal before heating if any required feeder is empty, and warns on spool material/temp mismatch."""
        required = self._parse_preflight_required_feeders(param)
        self._preflight_required_feeders = list(required)
        self._preflight_warnings = []

        # Preserve rawparams so `Re-check & Resume Start` can replay START_PRINT cleanly
        raw_getter = getattr(param, "get_raw_command_parameters", None)
        if callable(raw_getter):
            self._preflight_start_rawparams = str(raw_getter() or "").strip()
        else:
            params_dict = getattr(param, "get_command_parameters", lambda: {})()
            self._preflight_start_rawparams = " ".join("%s=%s" % (k, v) for k, v in params_dict.items())

        empty = []
        certainty = self.get_filament_certainty_state()
        for f_num in required:
            is_loaded_here = (certainty == "KNOWN" and int(self.Selected_Filament) == f_num)
            if not self.feeder_filament_present(f_num) and not is_loaded_here:
                empty.append(f_num)

        self._preflight_empty_feeders = list(empty)
        self._dbg_preflight(
            39,
            "Preflight checked required feeders=%s | empty=%s | FILAMENT_TYPE='%s'"
            % (required, empty, str(param.get("FILAMENT_TYPE", "") or "")),
        )

        if empty:
            self._preflight_paused = True
            empty_str = ", ".join("F%d" % (f,) for f in empty)
            self.gcode.respond_info(
                "ROME PREFLIGHT PAUSED: Required feeder(s) %s are EMPTY! Paused before bed/chamber heat soak."
                % (empty_str,)
            )
            self._set_display_text("Preflight paused: load %s" % (empty_str,))
            self._dbg_preflight(40, "Pausing print before heat soak and opening empty-feeder prompt for %s" % (empty,))
            # Pause virtual_sdcard without moving unhomed axes, open modal, then abort remaining START_PRINT lines
            if "PAUSE_BASE" in getattr(self.gcode, "gcode_help", {}):
                self.gcode.run_script_from_command("PAUSE_BASE")
            elif self.printer.lookup_object("pause_resume", None) is not None:
                self.gcode.run_script_from_command("PAUSE")
            self._open_preflight_empty_prompt(empty)
            raise self.printer.command_error(
                "ROME Preflight paused before heating: insert filament into %s and click 'Re-check & Resume Start'."
                % (empty_str,)
            )

        self._preflight_paused = False
        warnings = self._check_preflight_material_mismatches(required, param)
        self._preflight_warnings = list(warnings)
        if warnings:
            for w in warnings:
                self.gcode.respond_info(w)
            self._set_display_text("WARN: Spool/slicer mismatch! Check console")

    def cmd_ROME_PREFLIGHT_RECHECK(self, param):
        """G-code `ROME_PREFLIGHT_RECHECK`: re-verify empty feeders from the preflight modal and resume START_PRINT."""
        self._close_ui_prompt()
        required = list(self._preflight_required_feeders) or [1]
        still_empty = [f for f in required if not self.feeder_filament_present(f)]
        self._preflight_empty_feeders = list(still_empty)
        if still_empty:
            self._dbg_preflight(41, "Preflight recheck still missing feeders=%s; re-opening prompt" % (still_empty,))
            self.gcode.respond_info(
                "ROME PREFLIGHT: Feeder(s) %s still empty. Load filament and retry."
                % (", ".join("F%d" % (f,) for f in still_empty),)
            )
            self._open_preflight_empty_prompt(still_empty)
            return

        saved_raw = self._preflight_start_rawparams
        self._preflight_paused = False
        self._dbg_preflight(41, "Preflight recheck passed for feeders=%s; restarting START_PRINT and resuming SD print" % (required,))
        self.gcode.respond_info("ROME PREFLIGHT: All required feeders loaded! Resuming START_PRINT...")
        if saved_raw:
            self.gcode.run_script_from_command("START_PRINT " + saved_raw)
        if "RESUME_BASE" in getattr(self.gcode, "gcode_help", {}):
            self.gcode.run_script_from_command("RESUME_BASE")
        elif self.printer.lookup_object("pause_resume", None) is not None:
            self.gcode.run_script_from_command("RESUME")

    def cmd_ROME_PREFLIGHT_DEBUG(self, param):
        """G-code `ROME_PREFLIGHT_DEBUG [ENABLE=0|1]`: toggle or query `[ROME-DBG-39..41]` preflight logging."""
        raw = param.get("ENABLE", None)
        if raw is not None:
            self.debug_preflight = str(raw).strip().lower() not in ("0", "false", "no", "off")
        self.gcode.respond_info("ROME_PREFLIGHT_DEBUG: debug_preflight=%s" % (self.debug_preflight,))

    def cmd_ROME_PREFLIGHT_STATUS(self, param):
        """G-code `ROME_PREFLIGHT_STATUS`: inspect last ROME preflight check result, spool tags, and debug flag."""
        spool_str = ", ".join(
            "F%d=%s" % (i, ("%s/%dC" % (self.spools[i]["material"], self.spools[i]["temp"])) if self.spools.get(i) else "untagged")
            for i in range(1, self.tool_count + 1)
        )
        self.gcode.respond_info(
            "ROME_PREFLIGHT_STATUS: paused=%s | required=%s | empty=%s | warnings=%d | debug_preflight=%s | spools=[%s]"
            % (self._preflight_paused, self._preflight_required_feeders, self._preflight_empty_feeders, len(self._preflight_warnings), self.debug_preflight, spool_str)
        )

    def cmd_ROME_UI_DEBUG(self, param):
        """G-code `ROME_UI_DEBUG [ENABLE=0|1]`: toggle or query `[ROME-DBG-30..38]` UI certainty & spool logging."""
        raw = param.get("ENABLE", None)
        if raw is not None:
            self.debug_ui = str(raw).strip().lower() not in ("0", "false", "no", "off")
        self.gcode.respond_info("ROME_UI_DEBUG: debug_ui=%s" % (self.debug_ui,))

    def cmd_ROME_UI_STATUS(self, param):
        """G-code `ROME_UI_STATUS`: inspect 3-state filament certainty, sensor flags, spool tags, computed `t_macros`,
        and live `gcode_macro T0..T3` `live_t_macros` variables."""
        self.refresh_ui_tool_status(reason="ROME_UI_STATUS")
        certainty, lanes = self.compute_t_macro_visuals()
        th_trig = self.toolhead_filament_sensor_triggered() if self.toolhead_filament_sensor else None
        f_parts = [
            "F%d=%s%s" % (idx, self.feeder_filament_present(idx), self._format_spool_badge(idx))
            for idx in range(1, self.tool_count + 1)
        ]
        cached_parts = [
            "%s(active=%s, color='%s')" % (m_name, act, col)
            for (m_name, act, col) in lanes
        ]
        live_map = self._read_live_t_macros()
        live_parts = []
        for m_name, _, _ in lanes:
            lv = live_map.get(m_name)
            if isinstance(lv, dict):
                live_parts.append("%s(active=%s, color='%s')" % (m_name, lv.get("active"), lv.get("color")))
            else:
                live_parts.append("%s(missing)" % (m_name,))
        lines = [
            "=== ROME_UI_STATUS ===",
            "certainty=%s | selected_filament=%d | synced_feeders=%s | is_printing_gcode=%s | debug_ui=%s | debug_preflight=%s"
            % (certainty, self.Selected_Filament, sorted(self._synced_feeders), self._is_printing_gcode_active(), self.debug_ui, self.debug_preflight),
            "last_loaded_temp=%.1fC | toolhead_sensor=%s | rear_feeders=[%s]"
            % (self.last_loaded_temp, th_trig, ", ".join(f_parts)),
            "t_macros=[%s]" % (", ".join(cached_parts),),
            "live_t_macros=[%s]" % (", ".join(live_parts),),
        ]
        self.gcode.respond_info("\n".join(lines))

    def get_status(self, eventtime):
        """Return live ROME internal state for Klipper Jinja (`printer.rome`) and Moonraker subscriptions.
        Expected machine state: Any (O(1) lock-free status dictionary).
        Parameters: eventtime (float monotonic reactor timestamp).
        Side effects: None."""
        certainty, lanes = self.compute_t_macro_visuals()
        return {
            "certainty": certainty,
            "homed": bool(self.Homed),
            "paused": bool(self.Paused),
            "selected_filament": int(self.Selected_Filament),
            "synced_feeders": sorted(self._synced_feeders),
            "tool_count": int(self.tool_count),
            "rome_setup": int(self.rome_setup),
            "mode": str(self.mode),
            "infinite_spool": bool(self.infinite_spool),
            "runout_detected": bool(self.runout_detected),
            "heater_timed_out": bool(self.heater_timed_out),
            "saved_pause_extruder_temp": round(float(self.saved_pause_extruder_temp), 1),
            "last_loaded_temp": round(float(self.last_loaded_temp), 1),
            "configured_idle_timeout": int(self.configured_idle_timeout),
            "filament_changes": int(self.Filament_Changes),
            "ooze_ex_active": bool(self.is_ooze_ex_active()),
            "armed_by_rome_start_print": bool(self._armed_by_rome_start_print),
            "preflight_paused": bool(self._preflight_paused),
            "spools": {
                "feeder_%d" % (idx,): (dict(self.spools[idx]) if self.spools.get(idx) else None)
                for idx in range(1, self.tool_count + 1)
            },
            "t_macros": {m_name: {"active": act, "color": col} for (m_name, act, col) in lanes},
            "live_t_macros": self._read_live_t_macros(),
            "debug": {
                "state": bool(DEBUG_STATE),
                "accel": bool(DEBUG_ACCEL),
                "ooze_ex": bool(DEBUG_OOZE_EX),
                "load": bool(DEBUG_LOAD),
                "sync": bool(DEBUG_SYNC),
                "runout": bool(DEBUG_RUNOUT),
                "ui": bool(self.debug_ui),
                "preflight": bool(self.debug_preflight),
            },
        }

    def _persist_last_loaded_temp(self, temp_c, reason=""):
        """Persist `rome_last_loaded_temp` to `ratos-variables.cfg` via SAVE_VARIABLE when changed,
        so startup recovery knows the required unload temperature across power loss or restarts.
        Expected machine state: G-code execution context (`load_tool` or `pause_rome`).
        Parameters: temp_c (float target C), reason (str caller label).
        Side effects: Updates self.last_loaded_temp and writes ratos-variables.cfg when delta >= 0.1 C."""
        min_ext = float(getattr(self.heater, 'min_extrude_temp', 170.0)) if self.heater is not None else 170.0
        if float(temp_c) < min_ext:
            return
        rounded = round(float(temp_c), 1)
        self.last_loaded_temp = rounded
        save_vars = self.printer.lookup_object('save_variables', None)
        if save_vars is None:
            return
        all_vars = getattr(save_vars, 'allVariables', None) or {}
        existing = all_vars.get('rome_last_loaded_temp', None)
        try:
            if existing is not None and abs(float(existing) - rounded) < 0.1:
                return
        except (TypeError, ValueError):
            pass
        try:
            self.gcode.run_script_from_command(
                "SAVE_VARIABLE VARIABLE=rome_last_loaded_temp VALUE=%.1f" % (rounded,)
            )
            if DEBUG_STATE:
                self.gcode.respond_info(
                    "[ROME-DBG-25] Persisted rome_last_loaded_temp=%.1fC (%s)" % (rounded, reason or "update")
                )
        except Exception:
            logging.warning("ROME: Unable to persist rome_last_loaded_temp=%.1f", rounded)

    def _resolve_active_extrude_temp(self, default_temp):
        """Return `max(default_temp, self.saved_pause_extruder_temp)` whenever `self.Paused` and
        `self.saved_pause_extruder_temp > 0` so post-timeout reload/insert/eject operations never
        attempt to push high-temp polymers (e.g. 265 C ASA/PC) at 225 C / 195 C.
        Expected machine state: Any (idle, printing, or paused).
        Parameters: default_temp (float fallback temperature in C).
        Side effects: Emits ROME-DBG-26 when paused temperature override raises target."""
        resolved = float(default_temp)
        if self.Paused and self.saved_pause_extruder_temp > 0.0:
            if float(self.saved_pause_extruder_temp) > resolved:
                resolved = float(self.saved_pause_extruder_temp)
                if DEBUG_LOAD:
                    self.gcode.respond_info(
                        "[ROME-DBG-26] Preserving paused print temp %.1fC over fallback %.1fC"
                        % (resolved, float(default_temp))
                    )
        if self.heater is not None:
            min_ext = float(getattr(self.heater, 'min_extrude_temp', 170.0))
            max_ext = float(getattr(self.heater, 'max_temp', 300.0))
            resolved = max(min_ext, min(max_ext, resolved))
        return resolved

    def _restore_configured_idle_timeout(self, origin=""):
        """Restore Klipper `[idle_timeout]` (`21600 s`) if `_PAUSE_ROME` lowered it to `3600 s`.
        Expected machine state: Resume or per-print reset.
        Side effects: Runs `SET_IDLE_TIMEOUT TIMEOUT=<configured_idle_timeout>`."""
        if self._idle_timeout_overridden:
            self._idle_timeout_overridden = False
            timeout_val = int(self.configured_idle_timeout)
            if timeout_val > 0:
                self.gcode.run_script_from_command("SET_IDLE_TIMEOUT TIMEOUT=%d" % (timeout_val,))
                if DEBUG_STATE:
                    self.gcode.respond_info(
                        "[ROME-DBG-28] Restored SET_IDLE_TIMEOUT TIMEOUT=%d (%s)" % (timeout_val, origin or "reset")
                    )

    def _restore_toolchange_gcode_state(self):
        """Restore `ROME_TOOLCHANGE_state` (`MOVE=0`) and zero E so user `M220` speed factor overrides
        and G90/M83 state survive `_UNLOAD_FROM_NOZZLE_TO_PARKING_POSITION`'s `M220 S100`.
        Expected machine state: End or abort of `change_tool()`.
        Side effects: Runs `RESTORE_GCODE_STATE NAME=ROME_TOOLCHANGE_state MOVE=0` + `G92 E0`."""
        if self._toolchange_state_saved:
            self._toolchange_state_saved = False
            self.gcode.run_script_from_command("RESTORE_GCODE_STATE NAME=ROME_TOOLCHANGE_state MOVE=0\nG92 E0")
            if DEBUG_STATE:
                self.gcode.respond_info(
                    "[ROME-DBG-27] Restored ROME_TOOLCHANGE_state (MOVE=0) and zeroed E"
                )

    def _handle_wrapped_cancel_print(self, param):
        """Invoke RatOS's native CANCEL_PRINT handler, then clean up ROME per-print state."""
        try:
            if self._orig_cancel_print_handler is not None:
                self._orig_cancel_print_handler(param)
        finally:
            self.reset_print_state(cancel=True, reset_infinite_spool=True, origin="CANCEL_PRINT")

    def _handle_wrapped_resume(self, param):
        """Clear ROME pause/timeout state, restore configured idle_timeout, and reheat to full
        `restore_temp` whenever ROME `heater_timeout` cooled or lowered the nozzle below `restore_temp`,
        then delegate to RatOS's native RESUME macro."""
        was_rome_paused = self.Paused
        timed_out = self.heater_timed_out
        restore_temp = self.saved_pause_extruder_temp

        self.disable_heater_timeout()
        self._restore_configured_idle_timeout(origin="RESUME")
        self.Paused = False
        self.heater_timed_out = False
        self.saved_pause_extruder_temp = 0.0
        self.runout_detected = False

        if was_rome_paused and timed_out and restore_temp > 0.0 and self.heater is not None:
            cur_target = float(getattr(self.heater, 'target_temp', 0.0) or 0.0)
            cur_temp = float(getattr(self.heater, 'smoothed_temp', cur_target) or 0.0)
            if cur_target < restore_temp or cur_temp < (restore_temp - 2.0):
                self.gcode.respond_info(
                    "ROME: Restoring hotend temperature to %.1fC after pause heater timeout..." % (restore_temp,)
                )
                self.extruder_set_temperature(restore_temp, True)

        if self.toolhead_filament_sensor is not None:
            self.disable_toolhead_filament_sensor()

        if DEBUG_STATE and was_rome_paused:
            self.gcode.respond_info("[ROME-DBG-24] Cleared ROME pause state prior to RatOS RESUME")

        if self._orig_resume_handler is not None:
            self._orig_resume_handler(param)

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
        self.disable_heater_timeout()
        self._restore_configured_idle_timeout(origin=origin)
        self._toolchange_state_saved = False
        self.heater_timed_out = False
        self.saved_pause_extruder_temp = 0.0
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
            self._preflight_paused = False
            self._preflight_empty_feeders = []
            self._set_display_text("")
            if self.toolhead_filament_sensor is not None:
                self.disable_toolhead_filament_sensor()
            if self.printer.lookup_object("gcode_macro _SKEW_RESET_BYPASS_AFTER_PRINT", None) is not None:
                self.gcode.run_script_from_command("_SKEW_RESET_BYPASS_AFTER_PRINT")
                if DEBUG_STATE:
                    self.gcode.respond_info("[ROME-DBG-22] Disarmed one-shot skew bypass on print cancel")
            if self.printer.lookup_object("pid_profiles", None) is not None:
                self.gcode.run_script_from_command("PID_PROFILE_RESET QUIET=1")
                if DEBUG_STATE:
                    self.gcode.respond_info("[ROME-DBG-23] Restored baseline hotend PID profile on print cancel")

        if DEBUG_STATE:
            self.gcode.respond_info(
                "[ROME-DBG-01] Reset per-print state (origin=%s, cancel=%s, homed=%s, infinite_spool=%s)"
                % (origin, cancel, self.Homed, self.infinite_spool)
            )
        self.refresh_ui_tool_status(reason="reset_print_state:" + str(origin), force=True)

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
    # Validation, Print-State & Motion-Sync Helpers
    # -----------------------------------------------------------------------------------------------------------------------------
    def report_error(self, message):
        """Emit an unwrapped fault message so errors remain visible in Mainsail regardless of DEBUG_* flags."""
        self.gcode.respond_info("!! ROME ERROR: " + str(message))

    def validate_tool_index(self, tool, allow_zero=False, allow_all=False, allow_manual=False, context="ROME"):
        """Validate a 1-indexed feeder/tool number before indexing arrays or syncing steppers."""
        if not isinstance(tool, int):
            self.report_error("[%s] Tool index '%s' is not an integer." % (context, tool))
            return False
        if allow_all and tool == -1:
            return True
        if allow_zero and tool == 0:
            return True
        if 1 <= tool <= self.tool_count:
            return True
        if allow_manual and self.tool_count < tool <= (self.tool_count + 3):
            return True
        self.report_error(
            "[%s] Invalid tool index %d (configured feeders: 1..%d)." % (context, tool, self.tool_count)
        )
        return False

    def get_print_state(self):
        """Return current Klipper print_stats state ('standby', 'printing', 'paused', 'complete', 'cancelled', 'error')."""
        if self.print_stats is not None:
            st = self.print_stats.get_status(self.reactor.monotonic())
            return str(st.get('state', 'standby')).lower()
        return 'standby'

    def is_printer_paused(self):
        """Return True if Klipper pause_resume or ROME pause state is currently active."""
        if self.pause_resume is not None:
            st = self.pause_resume.get_status(self.reactor.monotonic())
            if bool(st.get('is_paused', False)):
                return True
        return bool(self.Paused)

    def get_feeder_sensor(self, tool):
        """Return the filament_switch_sensor object for 1-indexed feeder tool, or None if unregistered."""
        if tool in self.feeder_sensors:
            return self.feeder_sensors[tool]
        fallback = {
            1: self.f1_filament_sensor,
            2: self.f2_filament_sensor,
            3: self.f3_filament_sensor,
            4: self.f4_filament_sensor,
        }
        return fallback.get(tool)

    def feeder_filament_present(self, tool):
        """Return True if feeder tool's switch sensor is registered and currently detects filament."""
        sensor = self.get_feeder_sensor(tool)
        if sensor is None:
            return False
        return bool(sensor.runout_helper.filament_present)

    def unsync_main_extruder(self):
        """Detach main toolhead [extruder] stepper from the 'extruder' motion queue so bowden-only
        feeder moves do not spin the toolhead gears."""
        self.gcode.run_script_from_command('SYNC_EXTRUDER_MOTION EXTRUDER=extruder MOTION_QUEUE=')
        if DEBUG_SYNC:
            self.gcode.respond_info("[ROME-DBG-14] Unsynced main toolhead extruder stepper (MOTION_QUEUE='')")

    def resync_main_extruder(self):
        """Re-attach main toolhead [extruder] stepper back to the 'extruder' motion queue."""
        self.gcode.run_script_from_command('SYNC_EXTRUDER_MOTION EXTRUDER=extruder MOTION_QUEUE=extruder')
        if DEBUG_SYNC:
            self.gcode.respond_info("[ROME-DBG-15] Restored main toolhead extruder stepper (MOTION_QUEUE=extruder)")

    # -----------------------------------------------------------------------------------------------------------------------------
    # Heater Timeout Handler
    # -----------------------------------------------------------------------------------------------------------------------------
    def enable_heater_timeout(self):
        """Arm or update the one-shot pause heater-timeout reactor timer without leaking duplicate timers."""
        if self.heater is not None:
            cur_target = float(getattr(self.heater, 'target_temp', 0.0) or 0.0)
            if cur_target > 0.0:
                self.saved_pause_extruder_temp = cur_target
                self._persist_last_loaded_temp(cur_target, reason="pause_rome")
        self.heater_timed_out = False
        if not self.heater_timeout or self.heater_timeout <= 0:
            return
        waketime = self.reactor.monotonic() + self.heater_timeout
        if self.heater_timeout_handler is None:
            self.heater_timeout_handler = self.reactor.register_timer(self.execute_heater_timeout, waketime)
        else:
            self.reactor.update_timer(self.heater_timeout_handler, waketime)

    def disable_heater_timeout(self):
        """Disarm the pause heater-timeout reactor timer if registered."""
        if self.heater_timeout_handler is not None:
            self.reactor.update_timer(self.heater_timeout_handler, self.reactor.NEVER)

    def execute_heater_timeout(self, eventtime):
        """Reactor callback turning off the hotend heater if the printer remains paused past heater_timeout."""
        if self.Paused:
            self.heater_timed_out = True
            self.report_error(
                "Heater timeout (%.0f s) elapsed while paused; turning off hotend heater." % (self.heater_timeout,)
            )
            self.extruder_set_temperature(0, False)
        return self.reactor.NEVER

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
        self.gcode.register_command('ROME_RESUME', self.cmd_ROME_RESUME, desc=("Clear ROME pause state and resume print via RatOS RESUME"))
        self.gcode.register_command('ROME_STATUS', self.cmd_ROME_STATUS, desc=("Display current ROME internal state and sensor status"))
        self.gcode.register_command('_ROME_BOWDEN_TEST', self.cmd_ROME_BOWDEN_TEST, desc=("Cold-test ROME feeder bowden travel to toolhead_filament_sensor and re-park at hub"))
        self.gcode.register_command('ROME_UI_CLICK_TOOL', self.cmd_ROME_UI_CLICK_TOOL, desc=("Open ROME feeder confirmation popup on idle T0..T3 click (no-op while printing)"))
        self.gcode.register_command('ROME_UI_LOAD_PROMPT', self.cmd_ROME_UI_LOAD_PROMPT, desc=("Open ROME 4-feeder load/swap confirmation modal from Extruder panel"))
        self.gcode.register_command('ROME_UI_UNLOAD_PROMPT', self.cmd_ROME_UI_UNLOAD_PROMPT, desc=("Open ROME unload confirmation modal from Extruder panel"))
        self.gcode.register_command('ROME_UI_CLOSE_PROMPT', self.cmd_ROME_UI_CLOSE_PROMPT, desc=("Dismiss active Mainsail ROME confirmation modal"))
        self.gcode.register_command('_ROME_UI_EXEC', self.cmd_ROME_UI_EXEC, desc=("Execute confirmed ROME UI modal action after closing prompt"))
        self.gcode.register_command('ROME_INSERT_FILAMENT', self.cmd_ROME_INSERT_FILAMENT, desc=("Grab newly inserted spool at rear feeder and pre-feed reverse bowden"))
        self.gcode.register_command('ROME_UI_DEBUG', self.cmd_ROME_UI_DEBUG, desc=("Toggle or inspect [ROME-DBG-30..38] UI certainty & spool logging (ENABLE=0|1)"))
        self.gcode.register_command('ROME_UI_STATUS', self.cmd_ROME_UI_STATUS, desc=("Inspect 3-state ROME filament certainty, spool tags, and live T0..T3 variables"))
        self.gcode.register_command('ROME_SET_SPOOL', self.cmd_ROME_SET_SPOOL, desc=("Assign persistent material tag and default temp to ROME feeder 1..4"))
        self.gcode.register_command('ROME_CLEAR_SPOOL', self.cmd_ROME_CLEAR_SPOOL, desc=("Clear persistent material tag on ROME feeder 1..4"))
        self.gcode.register_command('ROME_SPOOL_MANAGER', self.cmd_ROME_SPOOL_MANAGER, desc=("Open 4-feeder ROME spool material tag overview modal"))
        self.gcode.register_command('_ROME_SPOOL_TAG_PROMPT', self.cmd_ROME_SPOOL_TAG_PROMPT, desc=("Open material tag picker modal for a ROME feeder"))
        self.gcode.register_command('ROME_PREFLIGHT_CHECK', self.cmd_ROME_PREFLIGHT_CHECK, desc=("Verify required ROME feeders are loaded and check spool material tags before heat soak"))
        self.gcode.register_command('ROME_PREFLIGHT_RECHECK', self.cmd_ROME_PREFLIGHT_RECHECK, desc=("Re-verify required feeders after preflight pause and resume START_PRINT"))
        self.gcode.register_command('ROME_PREFLIGHT_DEBUG', self.cmd_ROME_PREFLIGHT_DEBUG, desc=("Toggle or inspect [ROME-DBG-39..41] preflight check logging (ENABLE=0|1)"))
        self.gcode.register_command('ROME_PREFLIGHT_STATUS', self.cmd_ROME_PREFLIGHT_STATUS, desc=("Inspect last ROME preflight check state and spool tags"))

    def cmd_SELECT_TOOL(self, param):
        """G-code SELECT_TOOL: sync specified feeder (1..tool_count), 0 (unselect all), or -1 (all, requires ALL=1)."""
        tool = param.get_int('TOOL', None, minval=-1, maxval=self.tool_count)
        if tool == -1 and param.get_int('ALL', 0) == 0:
            self.report_error(
                "[SELECT_TOOL] Simultaneous %d-feeder sync (TOOL=-1) is blocked to prevent splitter jams. "
                "Use TOOL=0 to unselect rear feeders, TOOL=1..%d for a single feeder, or TOOL=-1 ALL=1 to force."
                % (self.tool_count, self.tool_count)
            )
            return
        if not self.validate_tool_index(tool, allow_zero=True, allow_all=True, context="SELECT_TOOL"):
            return
        self.select_tool(tool)

    def cmd_LOAD_TOOL(self, param):
        """G-code LOAD_TOOL: load 1-indexed feeder (1..tool_count, or manual >tool_count) at optional TEMP."""
        self.cmd_origin = "gcode"
        tool = param.get_int('TOOL', None)
        if not self.validate_tool_index(tool, allow_manual=True, context="LOAD_TOOL"):
            return
        temp = param.get_int('TEMP', -1, minval=-1, maxval=int(self.heater.max_temp))

        if DEBUG_LOAD:
            self.respond("Load: " + str(tool))

        # load tool
        if not self.load_tool(tool, temp, True):
            self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
            self.report_error("LOAD_TOOL failed for tool %d; pausing print." % (tool,))
            self.pause_rome()
            return

        return

    def cmd_UNLOAD_TOOL(self, param):
        """G-code UNLOAD_TOOL: unload active or specified TOOL (1..tool_count or -1) at optional TEMP."""
        self.cmd_origin = "gcode"
        tool = param.get_int('TOOL', -1)
        if not self.validate_tool_index(tool, allow_all=True, allow_manual=True, context="UNLOAD_TOOL"):
            return
        temp = param.get_int('TEMP', -1, minval=-1, maxval=int(self.heater.max_temp))

        # set hotend temperature
        if temp > 0:
            self.extruder_set_temperature(temp, True)

        if 1 <= tool <= self.tool_count:
            if self.Selected_Filament in (-1, 0):
                self.select_tool(tool)
            elif self.Selected_Filament != tool and self.toolhead_filament_sensor_triggered():
                self.gcode.respond_info(
                    "ROME [UNLOAD_TOOL]: Requested TOOL=%d while feeder %d is active in toolhead; unloading active feeder %d."
                    % (tool, self.Selected_Filament, self.Selected_Filament)
                )

        if self.toolhead_filament_sensor_triggered():
            if DEBUG_LOAD:
                self.respond("Something is in there...")
            if not self.unload_tool(-1, False):
                self.report_error("UNLOAD_TOOL failed to clear toolhead filament sensor.")

    def cmd_EJECT_TOOL(self, param):
        """G-code EJECT_TOOL: retract filament completely out of 1-indexed feeder (1..tool_count)."""
        tool = param.get_int('TOOL', None)
        if not self.validate_tool_index(tool, context="EJECT_TOOL"):
            return
        if self.get_filament_certainty_state() == "UNKNOWN":
            self.report_error(
                "[EJECT_TOOL] Toolhead holds an UNKNOWN filament lane; run ROME_UNLOAD_ALL first before ejecting feeder %d."
                % (tool,)
            )
            return
        self.eject_filament(tool)
        self.refresh_ui_tool_status(reason="cmd_EJECT_TOOL")

    def cmd_HOME_ROME(self, param):
        """G-code HOME_ROME: verify toolhead is clear (unloading if needed) and mark ROME homed."""
        self.Homed = False
        if not self.home():
            self.report_error("Can not home ROME!")

    def cmd_CHANGE_TOOL(self, param):
        """G-code CHANGE_TOOL: slicer 0-indexed toolchange (0..tool_count-1, or manual)."""
        tool = param.get_int('TOOL', None)
        if tool is None or not self.validate_tool_index(tool + 1, allow_manual=True, context="CHANGE_TOOL"):
            return
        if not self.change_tool(tool):
            self.report_error("CHANGE_TOOL failed for T%d (feeder %d); pausing print." % (tool, tool + 1))
            self.pause_rome()

    def cmd_ROME_END_PRINT(self, param):
        """G-code ROME_END_PRINT: finish ROME multi-material print on RatOS 2.1.3, unload active filament,
        clear START_PRINT.is_printing_gcode & named thermal expansion offsets, and launch gradual_cooldown."""
        self.cmd_origin = "gcode"
        self.infinite_spool = False

        # Clear RatOS START_PRINT.is_printing_gcode first so subsequent SET_HEATER_TEMPERATURE calls
        # (such as gradual_cooldown / _pi_cooling_watchdog setting TARGET=5 after M18) do not trigger
        # _BEACON_SET_NOZZLE_TEMP_OFFSET MOVE=1 on unhomed steppers.
        if self.printer.lookup_object("gcode_macro START_PRINT", None) is not None:
            self.gcode.run_script_from_command(
                "SET_GCODE_VARIABLE MACRO=START_PRINT VARIABLE=is_printing_gcode VALUE=False"
            )

        self.gcode.run_script_from_command("_END_PRINT_BEFORE_HEATERS_OFF")

        # Lift Z safely off the finished part before XY parking if all axes are homed
        if self.toolhead is not None:
            eventtime = self.reactor.monotonic()
            status = self.toolhead.get_status(eventtime)
            if "xyz" in str(status.get("homed_axes", "")).lower():
                pos = status.get("position", [0.0, 0.0, 0.0])
                max_z = float(status.get("axis_maximum", [400.0, 400.0, 400.0])[2])
                cur_z = float(pos[2])
                z_hop = min(20.0, max(0.0, max_z - cur_z))
                if z_hop > 0.0:
                    self.gcode.run_script_from_command("G91\nG0 Z%.2f F900\nG90" % (z_hop,))

        self.gcode.run_script_from_command("_END_PRINT_PARK")

        if self.unload_filament_after_print == 1:
            if self.toolhead_filament_sensor_triggered():
                self.unload_tool(-1, False)
            if self.use_filament_caching:
                self.uncache_all()

        self.gcode.run_script_from_command("M107")
        if self.printer.lookup_object("gcode_macro _CHAMBER_HEATER_ON", None) is not None:
            self.gcode.run_script_from_command(
                "SET_GCODE_VARIABLE MACRO=_CHAMBER_HEATER_ON VARIABLE=chamber_temp VALUE=0"
            )
        if self.printer.lookup_object("gcode_macro _CHAMBER_HEATER_EXTRA_FAN_OFF", None) is not None:
            self.gcode.run_script_from_command("_CHAMBER_HEATER_EXTRA_FAN_OFF")
        if self.printer.lookup_object("skew_correction", None) is not None:
            self.gcode.run_script_from_command("SET_SKEW CLEAR=1")
        if self.printer.lookup_object("gcode_macro _SKEW_RESET_BYPASS_AFTER_PRINT", None) is not None:
            self.gcode.run_script_from_command("_SKEW_RESET_BYPASS_AFTER_PRINT")
        if self.printer.lookup_object("pid_profiles", None) is not None:
            self.gcode.run_script_from_command("PID_PROFILE_RESET QUIET=1")
        if self.printer.lookup_object("named_offsets", None) is not None:
            self.gcode.run_script_from_command('RESET_NAMED_OFFSET EVENT="end_print"')
        cache_macro = self.printer.lookup_object("gcode_macro CACHE_TOOLHEAD_SETTINGS", None)
        if cache_macro is not None and "start_print" in getattr(cache_macro, "variables", {}).get("cache", {}):
            self.gcode.run_script_from_command('RESTORE_TOOLHEAD_SETTINGS KEY="start_print"')

        self.Homed = False
        self._set_display_text("")
        self.reset_print_state(cancel=False, reset_infinite_spool=True, origin="ROME_END_PRINT")
        if self.printer.lookup_object("save_guard", None) is not None:
            self.gcode.run_script_from_command("SAVE_GUARD_NOTE_END CANCELLED=0 COOLDOWN=1")
        if DEBUG_STATE:
            self.gcode.respond_info("[ROME-DBG-21] Completed ROME_END_PRINT cleanup and scheduled gradual_cooldown")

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

    def cmd_ROME_RESUME(self, param):
        """G-code ROME_RESUME: clear ROME pause state and delegate resume to RatOS RESUME."""
        self.resume_rome()

    def cmd_ROME_STATUS(self, param):
        """Inspectable diagnostic command reporting ROME internal state and sensor flags to Mainsail."""
        th_trig = self.toolhead_filament_sensor_triggered() if self.toolhead_filament_sensor else None
        f_states = []
        for idx in range(1, self.tool_count + 1):
            sensor = self.get_feeder_sensor(idx)
            if sensor is not None:
                f_states.append("F%d=%s" % (idx, bool(sensor.runout_helper.filament_present)))
            else:
                f_states.append("F%d=unregistered" % (idx,))
        lines = [
            "=== ROME_STATUS ===",
            "print_state=%s | certainty=%s | homed=%s | paused=%s | selected_filament=%s | tool_count=%d | rome_setup=%d"
            % (self.get_print_state(), self.get_filament_certainty_state(), self.Homed, self.Paused, self.Selected_Filament, self.tool_count, self.rome_setup),
            "mode=%s | cmd_origin=%s | armed_by_rome_start_print=%s | filament_changes=%d | infinite_spool=%s | runout_detected=%s"
            % (self.mode, self.cmd_origin, self._armed_by_rome_start_print, self.Filament_Changes, self.infinite_spool, self.runout_detected),
            "heater_timed_out=%s | saved_pause_extruder_temp=%.1f | last_loaded_temp=%.1f | configured_idle_timeout=%d"
            % (self.heater_timed_out, self.saved_pause_extruder_temp, self.last_loaded_temp, self.configured_idle_timeout),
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
            "debug_flags=(state=%s, accel=%s, ooze_ex=%s, load=%s, sync=%s, runout=%s, ui=%s)"
            % (DEBUG_STATE, DEBUG_ACCEL, DEBUG_OOZE_EX, DEBUG_LOAD, DEBUG_SYNC, DEBUG_RUNOUT, self.debug_ui),
        ]
        self.gcode.respond_info("\n".join(lines))

    def cmd_ROME_BOWDEN_TEST(self, param):
        """G-code ROME_BOWDEN_TEST [FEEDER=0..4] [MAX_DIST=35.0] [STEP_MM=2.0] [PARK_MM=15.0] [FORCE=0]:
        Cold-test parked ROME feeder travel to `toolhead_filament_sensor` via `FORCE_MOVE` on
        `extruder_stepper rome_extruder_<N>` without heating the hotend or spinning toolhead gears,
        reporting distance-to-trigger and travel margin, then re-parking cleanly at `-PARK_MM`.
        Expected machine state: Printer idle (`standby`/`complete`/`cancelled`), `toolhead_filament_sensor` empty.
        Side effects: Temporarily unsyncs rear feeders, jogs selected `rome_extruder_<N>` steppers, and re-parks."""
        state = self.get_print_state()
        if state in ("printing", "paused"):
            self.report_error("ROME_BOWDEN_TEST cannot run while print state is '%s'." % (state,))
            raise param.error("Printer is busy ('%s')." % (state,))

        if self.toolhead_filament_sensor_triggered():
            self.report_error(
                "ROME_BOWDEN_TEST requires an empty toolhead_filament_sensor before testing. Run ROME_UNLOAD_ALL first."
            )
            raise param.error("toolhead_filament_sensor is currently triggered.")

        feeder = param.get_int("FEEDER", 0, minval=0, maxval=self.tool_count)
        max_dist = param.get_float("MAX_DIST", 35.0, minval=10.0, maxval=80.0)
        step_mm = param.get_float("STEP_MM", 2.0, minval=0.5, maxval=10.0)
        park_mm = param.get_float("PARK_MM", float(self.toolhead_sensor_to_bowden_cache_mm), minval=5.0, maxval=80.0)
        force = param.get_int("FORCE", 0) != 0

        targets = list(range(1, self.tool_count + 1)) if feeder == 0 else [feeder]
        prev_selected = self.Selected_Filament

        if DEBUG_LOAD:
            self.gcode.respond_info(
                "[ROME-DBG-29] Starting ROME_BOWDEN_TEST (targets=%s, max_dist=%.1fmm, step=%.1fmm, park=%.1fmm)"
                % (targets, max_dist, step_mm, park_mm)
            )

        self.select_tool(0)
        results = []
        aborted_jam = False

        try:
            for f_idx in targets:
                has_fil = self.feeder_filament_present(f_idx)
                if not has_fil and not force:
                    results.append("  Feeder %d: SKIPPED (feeder_%d_filament_sensor is empty; pass FORCE=1 to override)" % (f_idx, f_idx))
                    continue

                stepper_id = '"extruder_stepper rome_extruder_%d"' % (f_idx,)
                advanced = 0.0
                triggered_at = None

                while advanced + 1e-6 < max_dist:
                    chunk = min(step_mm, max_dist - advanced)
                    self.gcode.run_script_from_command(
                        "FORCE_MOVE STEPPER=%s DISTANCE=%.3f VELOCITY=25 ACCEL=500\nM400"
                        % (stepper_id, chunk)
                    )
                    advanced += chunk
                    if self.toolhead_filament_sensor_triggered():
                        triggered_at = advanced
                        break

                if triggered_at is None:
                    # Did not reach switch within budget; retract exact advanced distance so path stays clear
                    if advanced > 0.0:
                        self.gcode.run_script_from_command(
                            "FORCE_MOVE STEPPER=%s DISTANCE=-%.3f VELOCITY=25 ACCEL=500\nM400"
                            % (stepper_id, advanced)
                        )
                    results.append(
                        "  Feeder %d: FAIL (did not trigger toolhead_filament_sensor within %.1f mm; retracted %.1f mm)"
                        % (f_idx, max_dist, advanced)
                    )
                    continue

                # Step back in 1 mm increments to locate exact switch release edge (0.0 mm reference)
                clear_back = 0.0
                max_clear_steps = int(max(15.0, triggered_at + 10.0))
                for _ in range(max_clear_steps):
                    if not self.toolhead_filament_sensor_triggered():
                        break
                    self.gcode.run_script_from_command(
                        "FORCE_MOVE STEPPER=%s DISTANCE=-1.000 VELOCITY=15 ACCEL=500\nM400"
                        % (stepper_id,)
                    )
                    clear_back += 1.0

                if self.toolhead_filament_sensor_triggered():
                    self.report_error(
                        "ROME_BOWDEN_TEST: Feeder %d failed to clear toolhead_filament_sensor after %.1f mm retract! Aborting remaining feeders."
                        % (f_idx, clear_back)
                    )
                    results.append("  Feeder %d: JAM/STUCK (sensor stayed triggered after %.1f mm retract!)" % (f_idx, clear_back))
                    aborted_jam = True
                    break

                # Retract exact park_mm back into 4-into-1 hub parking
                self.gcode.run_script_from_command(
                    "FORCE_MOVE STEPPER=%s DISTANCE=-%.3f VELOCITY=25 ACCEL=500\nM400"
                    % (stepper_id, park_mm)
                )
                margin = max_dist - triggered_at
                results.append(
                    "  Feeder %d: PASS (triggered at +%.1f mm | margin=%.1f mm of %.1f mm | re-parked -%.1f mm above sensor)"
                    % (f_idx, triggered_at, margin, max_dist, park_mm)
                )
        finally:
            if not aborted_jam:
                if 1 <= prev_selected <= self.tool_count:
                    self.select_tool(prev_selected)
                else:
                    self.select_tool(0)
                    self.Selected_Filament = -1

        header = "=== ROME_BOWDEN_TEST (cold bowden -> toolhead_filament_sensor check) ==="
        self.gcode.respond_info("\n".join([header] + results))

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
        """G-code F_INSERT: feeder filament-insert callback (guarded during active/paused prints)."""
        tool = param.get_int('TOOL', None)
        if not self.validate_tool_index(tool, context="F_INSERT"):
            return
        if self.filament_insert(tool):
            self.gcode.run_script_from_command('_AUTOLOAD_RESUME_AFTER_INSERT TOOL=' + str(tool))

    def cmd_F_RUNOUT(self, param):
        """G-code F_RUNOUT: feeder filament-runout callback handling inactive vs active spool depletion."""
        self.cmd_origin = "gcode"
        tool = param.get_int('TOOL', None)
        if not self.validate_tool_index(tool, context="F_RUNOUT"):
            return
        swapped, loaded_tool = self.filament_runout(tool)
        if swapped:
            self.gcode.run_script_from_command('_INFINITE_RESUME_AFTER_SWAP TOOL=' + str(loaded_tool))

    def cmd_SET_INFINITE_SPOOL(self, param):
        """Toggle infinite_spool mode from Mainsail UI; preserved across ROME_START_PRINT / ROME_INIT_PRINT."""
        self.infinite_spool = not self.infinite_spool
        if DEBUG_STATE:
            self.gcode.respond_info("[ROME-DBG-12] Infinite spool toggled: infinite_spool=%s" % (self.infinite_spool,))

    def cmd_UNLOAD_ALL(self, param=None):
        """G-code UNLOAD_ALL: safely unload active toolhead filament and cached feeders without simultaneous 4-feeder motion."""
        self.cmd_origin = "gcode"
        temp = param.get_int('TEMP', -1, minval=-1, maxval=int(self.heater.max_temp)) if param is not None else -1
        if not self.unload_all(temp=temp):
            self.report_error("UNLOAD_ALL did not complete cleanly; check toolhead filament path.")

    def _clear_y_sensor_bounded(self, feeder_tool):
        """Retract a single selected feeder in bounded 1 mm steps until its Y-sensor clears."""
        if not self.validate_tool_index(feeder_tool, context="_clear_y_sensor_bounded"):
            return False
        self.select_tool(feeder_tool)
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-55 F' + str(5 * 60))
        self.gcode.run_script_from_command('M400')

        for _ in range(MAX_Y_SENSOR_CLEAR_STEPS):
            if not self.y_filament_sensor_triggered() and not self.toolhead_filament_sensor_triggered():
                return True
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E-1 F' + str(1 * 60))
            self.gcode.run_script_from_command('M400')

        if self.y_filament_sensor_triggered() or self.toolhead_filament_sensor_triggered():
            self.report_error(
                "Feeder %d failed to clear Y/toolhead sensor after %d mm bounded retraction."
                % (feeder_tool, 55 + MAX_Y_SENSOR_CLEAR_STEPS)
            )
            return False
        return True

    def _unload_all_unknown_lockstep_and_repark(self):
        """Safely clear an UNKNOWN loaded lane from the hotend/toolhead in lockstep (`select_tool(-1)`
        during retraction ONLY so parked feeders never advance into the 4-into-1 throat and the active
        unknown lane never buckles against stationary rear gears), then unsync and individually re-park
        every populated feeder (`1..tool_count`) cold via `FORCE_MOVE` to `-toolhead_sensor_to_bowden_cache_mm`."""
        unload_dist = (
            float(self.toolhead_sensor_to_bowden_cache_mm)
            if self.rome_setup == 0
            else float(self.toolhead_sensor_to_bowden_parking_mm)
        )
        self._dbg_ui(
            36,
            "Starting UNKNOWN-lane Safe Lockstep Unload & Re-Park across feeders 1..%d (park=%.1fmm)"
            % (self.tool_count, unload_dist),
        )

        # 1. Sync rear feeders in lockstep for retraction out of meltzone, toolhead gears, and sensor
        self.select_tool(-1)
        try:
            if self.mode != "slicer":
                if not self.unload_filament_from_nozzle_to_parking_position():
                    return False
            if not self.unload_filament_from_parking_position_to_toolhead_sensor():
                return False
            self.gcode.run_script_from_command("G92 E0")
            self.gcode.run_script_from_command(
                "G0 E-%.3f F%d\nM400" % (unload_dist, int(round(self.filament_homing_speed_mms * 60)))
            )
            # Bounded extra lockstep pull if tip slipped slightly before clearing sensor
            for _ in range(12):
                if not self.toolhead_filament_sensor_triggered():
                    break
                self.gcode.run_script_from_command(
                    "G92 E0\nG0 E-5.000 F%d\nM400" % (int(round(self.filament_homing_speed_mms * 60)),)
                )
        finally:
            self.select_tool(0)

        if self.toolhead_filament_sensor_triggered():
            self.report_error(
                "Safe Lockstep Unload could not clear toolhead_filament_sensor across feeders 1..%d."
                % (self.tool_count,)
            )
            return False

        # 2. Individually advance each populated feeder cold via FORCE_MOVE to touch toolhead_filament_sensor
        #    and re-park cleanly at -toolhead_sensor_to_bowden_cache_mm (-15 mm).
        if self.rome_setup == 0:
            park_mm = float(self.toolhead_sensor_to_bowden_cache_mm)
            max_repark_mm = float(
                self.extruder_gear_to_parking_position_mm
                + self.toolhead_sensor_to_extruder_gear_mm
                + park_mm
                + 95.0
            )
            reparked = []
            for f_idx in range(1, self.tool_count + 1):
                if not self.feeder_filament_present(f_idx):
                    continue
                stepper_id = '"extruder_stepper rome_extruder_%d"' % (f_idx,)
                advanced = 0.0
                hit_sensor = False
                while advanced + 1e-6 < max_repark_mm:
                    step = min(5.0, max_repark_mm - advanced)
                    self.gcode.run_script_from_command(
                        "FORCE_MOVE STEPPER=%s DISTANCE=%.3f VELOCITY=30 ACCEL=500\nM400" % (stepper_id, step)
                    )
                    advanced += step
                    if self.toolhead_filament_sensor_triggered():
                        hit_sensor = True
                        break
                if not hit_sensor:
                    if advanced > 0.0:
                        self.gcode.run_script_from_command(
                            "FORCE_MOVE STEPPER=%s DISTANCE=-%.3f VELOCITY=30 ACCEL=500\nM400" % (stepper_id, advanced)
                        )
                    continue

                for _ in range(25):
                    if not self.toolhead_filament_sensor_triggered():
                        break
                    self.gcode.run_script_from_command(
                        "FORCE_MOVE STEPPER=%s DISTANCE=-1.000 VELOCITY=15 ACCEL=500\nM400" % (stepper_id,)
                    )
                if self.toolhead_filament_sensor_triggered():
                    self.report_error(
                        "Feeder %d stayed triggered at toolhead_filament_sensor during re-park! Check splitter."
                        % (f_idx,)
                    )
                    return False

                self.gcode.run_script_from_command(
                    "FORCE_MOVE STEPPER=%s DISTANCE=-%.3f VELOCITY=25 ACCEL=500\nM400" % (stepper_id, park_mm)
                )
                self.uncache_filament(f_idx)
                reparked.append(f_idx)

            self._dbg_ui(
                36,
                "Completed UNKNOWN-lane Lockstep Unload & Re-Park (re-parked feeders=%s at -%.1fmm)"
                % (reparked, park_mm),
            )

        return True

    def unload_all(self, temp=-1):
        """Unload any loaded toolhead filament and re-park/uncache feeders 1..tool_count safely."""
        if DEBUG_LOAD:
            self.gcode.respond_info(
                "[ROME-DBG-13] unload_all started (selected_filament=%s, temp=%s)" % (self.Selected_Filament, temp)
            )

        if temp > 0:
            self.extruder_set_temperature(temp, True)
        else:
            default_floor = max(float(self.heater.min_extrude_temp + 25), float(self.last_loaded_temp))
            unload_temp = self._resolve_active_extrude_temp(default_floor)
            cur_target = float(getattr(self.heater, 'target_temp', 0.0) or 0.0) if self.heater is not None else 0.0
            if (
                not self.extruder_can_extrude()
                or (self.Paused and self.saved_pause_extruder_temp > 0.0 and cur_target < unload_temp)
                or (self.last_loaded_temp > 0.0 and cur_target < unload_temp and self.toolhead_filament_sensor_triggered())
            ):
                if DEBUG_LOAD:
                    self.respond("Hotend too cold!")
                self.extruder_set_temperature(unload_temp, True)

        if self.toolhead_filament_sensor_triggered():
            if 1 <= self.Selected_Filament <= self.tool_count:
                active_tool = self.Selected_Filament
                self.select_tool(active_tool)
                if self.mode != "slicer":
                    if not self.unload_filament_from_nozzle_to_parking_position():
                        self.refresh_ui_tool_status(reason="unload_all_nozzle_fail")
                        return False
                if not self.unload_filament_from_parking_position_to_toolhead_sensor():
                    self.refresh_ui_tool_status(reason="unload_all_park_fail")
                    return False
                if not self.unload_filament_from_toolhead_sensor(-1, False):
                    self.refresh_ui_tool_status(reason="unload_all_sensor_fail")
                    return False
                if self.y_filament_sensor_triggered():
                    if not self._clear_y_sensor_bounded(active_tool):
                        self.refresh_ui_tool_status(reason="unload_all_y_fail")
                        return False
            elif self.Selected_Filament > self.tool_count:
                if not self._unload_manual_filament_bounded():
                    self.refresh_ui_tool_status(reason="unload_all_manual_fail")
                    return False
            else:
                if not self._unload_all_unknown_lockstep_and_repark():
                    self.refresh_ui_tool_status(reason="unload_all_unknown_fail")
                    return False

        if self.use_filament_caching:
            self.uncache_all()

        self.select_tool(0)
        self.Selected_Filament = -1
        self.refresh_ui_tool_status(reason="unload_all_done")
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
        self.refresh_ui_tool_status(reason="home_rome")
        
        return True


    def can_home(self):
        """Ensure hotend is at extrusion temp and toolhead sensor is clear before marking ROME homed."""
        if DEBUG_STATE:
            self.respond("***** CAN_HOME START")

        # check hotend temperature
        if not self.extruder_can_extrude():
            home_temp = self._resolve_active_extrude_temp(self.heater.min_extrude_temp + 30)
            if DEBUG_LOAD:
                self.respond("Preheat Nozzle to " + str(home_temp))
            self.extruder_set_temperature(home_temp, True)

        # check extruder
        if self.toolhead_filament_sensor_triggered():
            if not self.unload_tool(-1, False):
                self.report_error("can_home: Standard unload failed; attempting bounded %d mm recovery retract." % (MAX_CAN_HOME_CLEAR_STEPS,))
                for _ in range(MAX_CAN_HOME_CLEAR_STEPS):
                    if not self.toolhead_filament_sensor_triggered():
                        break
                    self.gcode.run_script_from_command('G92 E0')
                    self.gcode.run_script_from_command('G0 E-1 F600')
                    self.gcode.run_script_from_command('M400')

            if self.toolhead_filament_sensor_triggered():
                self.report_error("Filament stuck in toolhead extruder after %d mm recovery limit; aborting home." % (MAX_CAN_HOME_CLEAR_STEPS,))
                return False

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
        if not self.validate_tool_index(filament, context="home_extruder_filament"):
            return False
        if DEBUG_LOAD:
            self.respond("home_extruder_filament " + str(filament))
        # select tool
        self.select_tool(filament)

        # home filament
        if not self.load_filament_from_reverse_bowden_to_toolhead_sensor(False):
            self.report_error("Filament %d cannot be loaded into the toolhead sensor!" % (filament,))
            return False
        if not self.unload_filament_from_toolhead_sensor(-1, -1):
            self.report_error("Filament %d cannot be unloaded from the toolhead sensor!" % (filament,))
            return False

        # success
        return True


    # -----------------------------------------------------------------------------------------------------------------------------
    # Autoload & Runout
    # -----------------------------------------------------------------------------------------------------------------------------

    def filament_insert(self, tool):
        """Pre-feed newly inserted filament up the reverse bowden with the main toolhead extruder
        unsynced so hotend gears never spin during insertion. Blocked during active prints and
        during non-runout pauses or occupied paths."""
        if not self.validate_tool_index(tool, context="filament_insert"):
            return False
        if self.rome_setup != 0:
            return False

        state = self.get_print_state()
        if state == "printing":
            self.report_error(
                "[F_INSERT] Ignored filament insert on feeder %d while print is actively running." % (tool,)
            )
            return False

        if state == "paused" or self.is_printer_paused():
            if not self.runout_detected:
                self.report_error(
                    "[F_INSERT] Ignored filament insert on feeder %d while print is paused without an active runout." % (tool,)
                )
                return False
            if self.toolhead_filament_sensor_triggered():
                self.report_error(
                    "[F_INSERT] Toolhead filament path is still occupied; clear toolhead before autoloading feeder %d." % (tool,)
                )
                return False
        else:
            if self.toolhead_filament_sensor_triggered() and self.Selected_Filament == tool:
                self.report_error(
                    "[F_INSERT] Feeder %d is already loaded in the toolhead; skipping bowden pre-feed." % (tool,)
                )
                return False

        prev_selected = self.Selected_Filament
        if DEBUG_LOAD:
            self.respond("Filament inserted on feeder " + str(tool) + "...")

        # Klipper's PrinterExtruder still enforces min_extrude_temp on G0 E moves even while its
        # main stepper is detached from MOTION_QUEUE. Preserve paused print temperature (C-01).
        insert_temp = self._resolve_active_extrude_temp(225.0)
        cur_target = float(getattr(self.heater, 'target_temp', 0.0) or 0.0) if self.heater is not None else 0.0
        min_ext = float(getattr(self.heater, 'min_extrude_temp', 170.0)) if self.heater is not None else 170.0
        if not self.extruder_can_extrude() or cur_target < min_ext or (self.Paused and self.saved_pause_extruder_temp > 0.0 and cur_target < insert_temp):
            if DEBUG_LOAD:
                self.respond("Heating up nozzle to " + str(insert_temp))
            self.extruder_set_temperature(insert_temp, True)

        self.select_tool(tool)
        segment_mm = (self.toolhead_sensor_to_bowden_parking_mm - 50.0) / 6.0
        feed_f = str(self.filament_homing_speed_mms * 60)

        try:
            self.unsync_main_extruder()
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E50 F1000')
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('M400')
            if segment_mm > 0.0:
                for _ in range(6):
                    self.gcode.run_script_from_command('G0 E' + str(segment_mm) + ' F' + feed_f)
                    self.gcode.run_script_from_command('G92 E0')
                    self.gcode.run_script_from_command('M400')
        finally:
            self.resync_main_extruder()

        # If recovering from an active runout pause, load filament to nozzle and signal auto-resume.
        if self.runout_detected:
            self.runout_detected = False
            self.cmd_origin = "gcode"
            if not self.load_tool(tool, -1, True):
                self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
                self.report_error("Autoload failed; please check filament %d and resume manually." % (tool,))
                return False
            return True

        # Idle pre-feed finished: restore prior feeder selection cleanly.
        if 1 <= prev_selected <= self.tool_count:
            self.select_tool(prev_selected)
        else:
            self.select_tool(0)
            self.Selected_Filament = -1
        return False

    def eject_filament(self, tool):
        """Retract filament out of 1-indexed feeder tool; detaches main toolhead extruder once
        toolhead_filament_sensor is clear so hotend gears do not spin for 1.66 m."""
        if not self.validate_tool_index(tool, context="eject_filament"):
            return False

        if DEBUG_LOAD:
            self.respond("Ejecting filament " + str(tool))

        eject_temp = self._resolve_active_extrude_temp(225.0)
        cur_target = float(getattr(self.heater, 'target_temp', 0.0) or 0.0) if self.heater is not None else 0.0
        if not self.extruder_can_extrude() or (self.Paused and self.saved_pause_extruder_temp > 0.0 and cur_target < eject_temp):
            if DEBUG_LOAD:
                self.respond("Hotend too cold!")
                self.respond("Heating up nozzle to " + str(eject_temp))
            self.extruder_set_temperature(eject_temp, True)

        self.select_tool(tool)
        seg_mm = (self.toolhead_sensor_to_bowden_parking_mm + 250.0) / 10.0
        feed_f = str(self.filament_homing_speed_mms * 60)
        unsynced_th = False

        try:
            if not self.toolhead_filament_sensor_triggered():
                self.unsync_main_extruder()
                unsynced_th = True
            for _ in range(10):
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E-' + str(seg_mm) + ' F' + feed_f)
                self.gcode.run_script_from_command('M400')
                if not unsynced_th and not self.toolhead_filament_sensor_triggered():
                    self.unsync_main_extruder()
                    unsynced_th = True
        finally:
            if unsynced_th:
                self.resync_main_extruder()

        return True

    def _find_infinite_spool_candidate(self, depleted_tool):
        """Deterministically search feeders 1..tool_count in cyclic order after depleted_tool
        for the first feeder whose filament sensor currently detects filament."""
        for offset in range(1, self.tool_count):
            cand = ((depleted_tool - 1 + offset) % self.tool_count) + 1
            if self.feeder_filament_present(cand):
                return cand
        return None

    def filament_runout(self, tool):
        """Handle feeder runout switch opening with pause_on_runout: False.
        - Inactive feeder or idle printer: logs notice and returns (False, None) without pausing.
        - Active feeder while printing: parks/pauses via pause_rome(), unloads & ejects depleted
          filament, and if infinite_spool is enabled loads the next available feeder (1..tool_count)."""
        if not self.validate_tool_index(tool, context="filament_runout"):
            return (False, None)

        state = self.get_print_state()
        logging.info("Runout detected on feeder %d (selected=%s, state=%s)", tool, self.Selected_Filament, state)

        if self.Selected_Filament != tool or state not in ("printing", "paused"):
            self.gcode.respond_info(
                "ROME [F_RUNOUT]: Feeder %d sensor opened while inactive (active_feeder=%s, state=%s); ignoring without pausing."
                % (tool, self.Selected_Filament, state)
            )
            return (False, None)

        self.report_error("Active feeder %d runout detected!" % (tool,))
        self.runout_detected = True

        # Park the hotend safely off the print via RatOS PAUSE before unloading/ejecting.
        if state == "printing" and not self.is_printer_paused():
            self.pause_rome()

        if not self.unload_tool(-1, False):
            self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
            self.report_error("Could not unload depleted feeder %d from toolhead; staying paused." % (tool,))
            return (False, None)

        self.eject_filament(tool)

        if self.infinite_spool:
            if DEBUG_RUNOUT:
                self.gcode.respond_info(
                    "[ROME-DBG-16] Searching feeders 1..%d for infinite_spool replacement after feeder %d"
                    % (self.tool_count, tool)
                )
            next_tool = self._find_infinite_spool_candidate(tool)
            if next_tool is None:
                self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
                self.report_error(
                    "Infinite spool enabled, but no other feeder (1..%d) detects filament. Insert filament and press Resume."
                    % (self.tool_count,)
                )
                return (False, None)

            if DEBUG_RUNOUT:
                self.gcode.respond_info(
                    "[ROME-DBG-17] Infinite spool selected feeder %d to replace depleted feeder %d"
                    % (next_tool, tool)
                )

            if not self.load_tool(next_tool, -1, True):
                self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(next_tool))
                self.report_error(
                    "Infinite spool failed loading feeder %d; fix filament and press Resume." % (next_tool,)
                )
                return (False, None)

            self.runout_detected = False
            return (True, next_tool)

        self.gcode.respond_info(
            "ROME: Feeder %d unloaded and ejected. Insert fresh filament (or load another tool) and press Resume."
            % (tool,)
        )
        return (False, None)

    # -----------------------------------------------------------------------------------------------------------------------------
    # Change Tool
    # -----------------------------------------------------------------------------------------------------------------------------
    mode = "native"
    cmd_origin = "rome"

    Filament_Changes = 0
    ooze_move_x = 0
    exchange_old_position = None

    def change_tool(self, tool):
        """Execute a slicer toolchange (0-indexed tool -> 1-indexed feeder), preserving print M204 and M220."""
        if DEBUG_LOAD:
            self.respond("&&&&&&& change_tool : " + str(tool + 1))
        self.cmd_origin = "rome"

        prev_feeder = int(self.Selected_Filament)
        next_feeder = int(tool) + 1
        if prev_feeder > 0:
            self._set_display_text("Toolchange: Feeder %d -> Feeder %d..." % (prev_feeder, next_feeder))
        else:
            self._set_display_text("Toolchange: Loading Feeder %d..." % (next_feeder,))

        self._suppress_ui_log = True
        try:
            # change tool
            self.before_change()

            if DEBUG_LOAD:
                self.respond("PRE LOAD_TOOL")

            if not self.load_tool(tool + 1, -1, self.use_filament_caching):
                self._restore_toolchange_gcode_state()
                self.restore_previous_accel()
                # send notification
                self.gcode.run_script_from_command('_EXTRUDER_ERROR EXTRUDER=' + str(tool))
                return False

            self.after_change()
        finally:
            self._suppress_ui_log = False
            self.refresh_ui_tool_status(reason="change_tool:T%d" % (tool,))

        self._set_display_text("Printing (Feeder %d)" % (next_feeder,))
        self.Filament_Changes = self.Filament_Changes + 1
        if DEBUG_LOAD:
            self.respond("&&&&&&& Change_tool done: " + str(tool + 1))
        # success
        return True

    def load_tool(self, tool, temp, cache):
        if DEBUG_LOAD:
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
      
        # check hotend temperature (preserve paused high-temp target when recovering from heater_timeout, C-01)
        load_fallback_temp = self._resolve_active_extrude_temp(self.heater.min_extrude_temp + 25)
        cur_target = float(getattr(self.heater, 'target_temp', 0.0) or 0.0) if self.heater is not None else 0.0
        if not self.extruder_can_extrude() or (self.Paused and self.saved_pause_extruder_temp > 0.0 and cur_target < load_fallback_temp):
            self.extruder_set_temperature(load_fallback_temp, True)
            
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
            # Bounded manual filament load (MAX_MANUAL_LOAD_STEPS x 1 mm @ F60 = 60 s max wait)
            self.gcode.run_script_from_command('M117 LOAD FILAMENT ' + str(self.Selected_Filament))
            accuracy_in_mm = 1

            for _ in range(MAX_MANUAL_LOAD_STEPS):
                self.gcode.run_script_from_command('G92 E0')
                self.gcode.run_script_from_command('G0 E' + str(accuracy_in_mm) + ' F' + str(1 * 60))
                self.gcode.run_script_from_command('M400')
                if self.toolhead_filament_sensor_triggered():
                    self.gcode.run_script_from_command('G92 E0')
                    self.gcode.run_script_from_command('G4 P3000')
                    self.gcode.run_script_from_command('G0 E5 F' + str(1 * 60))
                    self.gcode.run_script_from_command('G0 E38 F' + str(5 * 60))
                    self.gcode.run_script_from_command('G0 E10 F' + str(2 * 60))
                    self.gcode.run_script_from_command('M400')
                    break

            if not self.toolhead_filament_sensor_triggered():
                self.gcode.run_script_from_command('M117')
                self.report_error(
                    "Timed out waiting for manual filament %d at toolhead sensor (%d mm / %d s limit)."
                    % (tool, MAX_MANUAL_LOAD_STEPS, MAX_MANUAL_LOAD_STEPS)
                )
                return False
            
        else:
            if DEBUG_LOAD:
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
        
        # Persist active extrusion temperature for post-reboot / cold-cancel startup recovery (C-01 / C-04)
        loaded_target = float(temp) if temp > 0 else (float(getattr(self.heater, 'target_temp', 0.0) or 0.0) if self.heater is not None else 0.0)
        self._persist_last_loaded_temp(loaded_target, reason="load_tool_F%d" % (tool,))

        if DEBUG_LOAD:
            self.respond("Tool " + str(tool) + " loaded")

        # send notification
        self.gcode.run_script_from_command('_EXTRUDER_SELECTED EXTRUDER=' + str(tool))
        
        self.gcode.run_script_from_command('M117')
        self.refresh_ui_tool_status(reason="load_tool:F%d" % (tool,))

        return True

    def _unload_manual_filament_bounded(self):
        """Retract manual filament (>tool_count) with an explicit distance bound instead of a 27.7 h loop."""
        accuracy_in_mm = 1
        self.gcode.run_script_from_command('G92 E0')
        self.gcode.run_script_from_command('G0 E-75 F' + str(5 * 60))
        self.gcode.run_script_from_command('M400')

        for _ in range(MAX_MANUAL_UNLOAD_STEPS):
            if not self.toolhead_filament_sensor_triggered():
                return True
            self.gcode.run_script_from_command('G92 E0')
            self.gcode.run_script_from_command('G0 E-' + str(accuracy_in_mm) + ' F' + str(1 * 60))
            self.gcode.run_script_from_command('M400')

        if self.toolhead_filament_sensor_triggered():
            self.report_error(
                "Manual filament %s failed to clear toolhead sensor after %d mm bounded retraction."
                % (self.Selected_Filament, 75 + MAX_MANUAL_UNLOAD_STEPS)
            )
            return False
        return True

    def unload_tool(self, new_filament, cache):
        """Unload active filament from hotend and toolhead sensor."""
        if DEBUG_LOAD:
            self.respond("UNLOAD_TOOL (new fil): " + str(new_filament))

        if self.Selected_Filament in (-1, 0):
            return self.unload_all(temp=-1)

        elif self.Selected_Filament > self.tool_count:
            if not self._unload_manual_filament_bounded():
                return False
             
        else:
            # unload tool AUTO
            #self.respond("UNLOAD_TOOL ELSE (new fil): " + str(new_filament))
            #self.respond('mode: ' + self.cmd_origin)    
            
            if self.mode != "slicer":
                if DEBUG_LOAD:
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
        
        # Standalone unload (`new_filament <= 0`): unsync rear feeders cleanly so T0..T3 return to green EMPTY
        if new_filament <= 0:
            self.select_tool(0)
            self.Selected_Filament = -1

        self.gcode.run_script_from_command('M117')
        self.refresh_ui_tool_status(reason="unload_tool")
        return True

    def before_change(self):
        """Prepare toolhead state, ooze_ex target, and wipe-tower acceleration before tool swap."""
        if self.mode == "native":
            self.before_change_rome_native()
        elif self.mode == "slicer":
            self.before_change_rome_slicer()

    def after_change(self):
        """Restore pre-toolchange G-code state (`M220`, `G90`/`M83`), restore M204 acceleration,
        disable toolhead runout sensor, and notify."""
        self._restore_toolchange_gcode_state()
        self.restore_previous_accel()
        self.disable_toolhead_filament_sensor()

        # send notification
        self.gcode.run_script_from_command('_CONTINUE_PRINTING EXTRUDER=' + str(self.Selected_Filament))

    # -----------------------------------------------------------------------------------------------------------------------------
    # Rome Native
    # -----------------------------------------------------------------------------------------------------------------------------

    def before_change_rome_native(self):
        """Save toolchange state in ROME_TOOLCHANGE_state (separate from RatOS PAUSE_state),
        compute clamped wipe-tower ooze_ex X target if configured, set M204, and retract 2 mm."""
        self.gcode.run_script_from_command('SAVE_GCODE_STATE NAME=ROME_TOOLCHANGE_state')
        self._toolchange_state_saved = True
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
        """Save toolchange state in ROME_TOOLCHANGE_state and apply wipe-tower M204 acceleration."""
        self.gcode.run_script_from_command('SAVE_GCODE_STATE NAME=ROME_TOOLCHANGE_state')
        self._toolchange_state_saved = True
        self.exchange_old_position = self.toolhead.get_position()
        self.save_and_set_wipe_tower_accel()
        
    # -----------------------------------------------------------------------------------------------------------------------------
    # Select Tool
    # -----------------------------------------------------------------------------------------------------------------------------
    Selected_Filament = -1

    def select_tool(self, tool=-1):
        """Unsync all configured feeders and sync target feeder (1..tool_count), 0 (none), or -1 (all)."""
        if tool == 0:
            if DEBUG_SYNC:
                self.respond("*** Unselecting tools")
        elif tool == -1:
            if DEBUG_SYNC:
                self.respond("*** Selecting all tools")
        elif tool > self.tool_count:
            # Manual filament (>tool_count): keep all rear feeders unsynced while recording selection.
            self.unselect_tool()
            self.Selected_Filament = tool
            self.refresh_ui_tool_status(reason="select_tool:manual")
            return
        elif not self.validate_tool_index(tool, context="select_tool"):
            return

        self.unselect_tool()
        self.select_tool_extruder_feeder(tool)

        self.Selected_Filament = tool
        self.refresh_ui_tool_status(reason="select_tool:%d" % (tool,))

    def select_tool_extruder_feeder(self, tool):
        """Sync target feeder stepper (1..tool_count) to the main extruder motion queue."""
        if tool != 0:
            for i in range(1, self.tool_count + 1):
                if tool == i or tool == -1:
                    self.gcode.run_script_from_command('SYNC_EXTRUDER_MOTION EXTRUDER=rome_extruder_' + str(i) + ' MOTION_QUEUE=extruder')
                    self._synced_feeders.add(i)

    def unselect_tool(self):
        self.unselect_tool_extruder_feeder()


    def unselect_tool_extruder_feeder(self):
        self.Selected_Filament = -1
        self._synced_feeders.clear()
        #self.respond("Unselect extr. feeder - filament: " + str(self.Selected_Filament))
        for i in range(1, self.tool_count + 1):
            self.gcode.run_script_from_command('SYNC_EXTRUDER_MOTION EXTRUDER=rome_extruder_' + str(i) + ' MOTION_QUEUE=')

     # -----------------------------------------------------------------------------------------------------------------------------
    # Load Filament
    # -----------------------------------------------------------------------------------------------------------------------------
    def load_filament_from_reverse_bowden_to_toolhead_sensor(self, exact_positioning=True):
        if DEBUG_LOAD:
            self.respond("load_filament_from_reverse_bowden_to_toolhead_sensor")

        # set load distance
        load_distance = self.toolhead_sensor_to_bowden_cache_mm

        # filament caching
        is_cached = False
        if self.use_filament_caching == True:
            if self.tool_count > 2:
                if self.is_filament_cached(self.Selected_Filament):
                    is_cached = False
                    if DEBUG_LOAD:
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
        if DEBUG_LOAD:
            self.respond("load_filament_from_toolhead_sensor_to_parking_position")
        # move filament to parking position
        self.gcode.run_script_from_command('G92 E0')
        if DEBUG_LOAD:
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
        if DEBUG_LOAD:
            self.respond("&&&& LOAD_filament_from_parking_position_TO_NOZZLE")
        #self.respond("self.cmd_origin: " + self.cmd_origin)
        #self.respond("self.cmd_origin: " + self.cmd_origin)

        # load filament into nozzle
        self.gcode.run_script_from_command('G92 E0')
        
        if not self.is_ooze_ex_active():
            if DEBUG_OOZE_EX:
                self.respond("### ### LOAD_filament_from_parking_position_to_nozzle IF NO OOZE_EX")
            self.gcode.run_script_from_command('G0 E' + str(self.parking_position_to_nozzle_mm) + ' F' + str(self.nozzle_loading_speed_mms * 60))
        else:
            if DEBUG_OOZE_EX:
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
        if DEBUG_LOAD:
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
        if DEBUG_LOAD:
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
        if DEBUG_LOAD:
            self.respond("unload_filament_from_toolhead_sensor")
            self.respond("New_filament : " + str(new_filament))

        # set unload distance
        unload_distance = self.toolhead_sensor_to_bowden_parking_mm
        if self.rome_setup == 0:
            unload_distance = self.toolhead_sensor_to_bowden_cache_mm

        # filament caching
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
        if DEBUG_LOAD:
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
        if DEBUG_LOAD:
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
    def cache_filament(self, filament):
        """Mark 1-indexed feeder filament (1..tool_count) as cached behind the toolhead sensor."""
        if not self.validate_tool_index(filament, context="cache_filament"):
            return
        self.Filament_Cache[filament - 1] = True

    def uncache_all(self):
        """Uncache all cached feeders across 1..self.tool_count (fixes prior tool_count - 1 off-by-one)."""
        if DEBUG_LOAD:
            self.gcode.respond_info("[ROME-DBG-20] uncache_all checking feeders 1..%d (cache=%s)" % (self.tool_count, self.Filament_Cache))
        for tool_idx in range(1, self.tool_count + 1):
            if self.is_filament_cached(tool_idx):
                self.select_tool(tool_idx)
                self.unload_filament_from_caching_position_to_reverse_bowden(tool_idx)

    def uncache_filament(self, filament):
        """Clear cached flag for 1-indexed feeder filament (1..tool_count); ignores -1/0 safely."""
        if 1 <= filament <= len(self.Filament_Cache):
            self.Filament_Cache[filament - 1] = False

    def is_filament_cached(self, filament):
        """Return True if 1-indexed feeder filament (1..tool_count) is currently marked cached."""
        if 1 <= filament <= len(self.Filament_Cache):
            return bool(self.Filament_Cache[filament - 1])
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
        if DEBUG_STATE:
            self.respond("Insert_gcode")

    def runout_gcode(self):
        if DEBUG_STATE:
            self.respond("Runout_gcode")

    # -----------------------------------------------------------------------------------------------------------------------------
    # Pause / Resume (Aligned with RatOS PAUSE & RESUME)
    # -----------------------------------------------------------------------------------------------------------------------------
    Paused = False

    def pause_rome(self):
        """Mark ROME paused, arm pause heater timeout, and invoke _PAUSE_ROME -> RatOS PAUSE
        so the toolhead parks safely off the print."""
        self.Paused = True
        if self.heater_timeout > 0:
            self.enable_heater_timeout()
        if self.idle_timeout > 0:
            self._idle_timeout_overridden = True
        if DEBUG_STATE:
            self.gcode.respond_info(
                "[ROME-DBG-18] Engaging _PAUSE_ROME (idle_timeout=%d, heater_timeout=%.1f)"
                % (self.idle_timeout, self.heater_timeout)
            )
        self.gcode.run_script_from_command("_PAUSE_ROME IDLE_TIMEOUT=" + str(self.idle_timeout))

    def resume_rome(self):
        """Resume a paused print via _RESUME_ROME -> RatOS RESUME (wrapped by _handle_wrapped_resume,
        which clears ROME pause flags, disarms heater_timeout, reheats if timed out, and lets RatOS
        unpark cleanly from PAUSE_state)."""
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
        if self.Selected_Filament < 1:
            return False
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

