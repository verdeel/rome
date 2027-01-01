# Post-Cooldown Pending SAVE_CONFIG Reminder & Armed One-Shot Auto-Save Guard
# for V-Core 3.1 (400) + Beacon Contact + Phaetus Rapido UHF + RatOS 2.1.3 + 4-Feeder ROME.
#
# Symlinked into ~/klipper/klippy/extras/save_guard.py by ~/rome/install.sh (and bootstrap_pi_host.sh)
# and instantiated via [save_guard] in printer_custom/customtuning.cfg.

import logging

# -----------------------------------------------------------------------------------------------------------------------------
# Diagnostic Default Flag (also toggleable live via `SAVE_GUARD_DEBUG ENABLE=0|1`)
# -----------------------------------------------------------------------------------------------------------------------------
DEBUG_save_guard = True


class SaveGuard:
    """Klipper [save_guard] extra providing Option 2 pending SAVE_CONFIG protection:
      - Collision-free `klippy:ready` Python wrappers around `Z_OFFSET_APPLY_PROBE` (`CLEAR=1` safe)
        and `CANCEL_PRINT` (disarms one-shot auto-save before/after RatOS `END_PRINT` teardown)
      - Pre-print `save_config_pending_items` snapshotting to ignore per-print transients
        (`bed_mesh ratos` and `START_PRINT`-generated `beacon model default`) while surfacing real
        changes (`beacon_user_z_offset`, `beacon`, heater PID, `input_shaper`, `skew_correction *`,
        `bed_mesh comp_*`, or idle-calibrated `beacon model default`)
      - Non-blocking mid-print `Z_OFFSET_APPLY_PROBE` Mainsail modal (`Auto-Save After Cooldown` vs
        `Remind Me After Cooldown`)
      - Non-blocking 15 s thermal wait (`extruder < 50.0 C` and `heater_bed <= 45.0 C`) so MCU reset
        never interrupts `PE5` (`toolhead_cooling_fan`) on a hot Rapido UHF heatbreak
      - Full safety-guard validation (idle state, `Dryer_heater` off / `_DRYER_CTL` inactive, print
        heaters off, `extruder <= 5.0 C`, `toolhead_filament_sensor` empty so ROME never boots into
        red `UNKNOWN` certainty state)
      - Non-blocking 60 s cancelable auto-save countdown that strips transient `bed_mesh ratos` right
        before `SAVE_CONFIG`, or falls back to a persistent reminder modal + `CONSOLE_ECHO`."""

    def __init__(self, config):
        """Initialize [save_guard] configuration thresholds, state tracking, reactor timer handles,
        G-code commands, and Klipper connect/ready/shutdown hooks.
        Expected machine state: Klipper config load phase.
        Parameters: config (Klipper ConfigWrapper for `[save_guard]`).
        Side effects: Registers G-code commands and Klipper lifecycle event handlers."""
        self.config = config
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")

        self.countdown_seconds = config.getint("countdown_seconds", 60, minval=5, maxval=600)
        self.thermal_poll_seconds = config.getfloat("thermal_poll_seconds", 15.0, minval=1.0, maxval=120.0)
        self.max_thermal_wait_seconds = config.getfloat("max_thermal_wait_seconds", 7200.0, minval=60.0, maxval=43200.0)
        self.countdown_tick_seconds = config.getfloat("countdown_tick_seconds", 5.0, minval=1.0, maxval=30.0)
        self.max_safe_extruder_temp = config.getfloat("max_safe_extruder_temp", 50.0, minval=30.0, maxval=100.0)
        self.max_safe_bed_temp = config.getfloat("max_safe_bed_temp", 45.0, minval=25.0, maxval=90.0)
        self.default_bed_mesh_profile = config.get("default_bed_mesh_profile", "ratos").strip() or "ratos"
        self.debug_enabled = config.getboolean("debug", DEBUG_save_guard)

        # Wrapped upstream command handlers populated on klippy:ready
        self._orig_z_offset_apply_handler = None
        self._orig_cancel_print_handler = None

        # State machine & transient pending filter flags
        self.state = "idle"
        self.auto_save_armed = False
        self.is_cancelling = False
        self.last_print_cancelled = False
        self.cooldown_active = False
        self._print_session_started = False
        self._idle_calibrated_beacon_model = False

        # Reactor timer handles (never pause inside timer callbacks)
        self._defer_eval_timer = None
        self._thermal_wait_timer = None
        self._thermal_wait_started_at = 0.0
        self._thermal_wait_mode = "auto"  # 'auto' (leads to 60s countdown) or 'manual' (leads directly to SAVE_CONFIG)
        self._countdown_timer = None
        self._countdown_deadline = 0.0
        self.countdown_remaining = 0

        self._register_commands()
        self.printer.register_event_handler("klippy:connect", self._handle_connect)
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        self.printer.register_event_handler("klippy:shutdown", self._handle_shutdown)
        self.printer.register_event_handler("klippy:disconnect", self._handle_disconnect)

    # -------------------------------------------------------------------------------------------------------------------------
    # Diagnostics, Error Reporting & Moonraker/Jinja Status
    # -------------------------------------------------------------------------------------------------------------------------
    def _dbg(self, step_num, message):
        """Emit a sequentially numbered `[SAVE-DBG-xx]` console/log message when `debug_enabled` is True.
        Expected machine state: Any.
        Parameters: step_num (int 1..12), message (str).
        Side effects: Writes to klippy.log and Mainsail console via `gcode.respond_info`."""
        if self.debug_enabled:
            prefix = "[SAVE-DBG-%02d] %s" % (int(step_num), str(message))
            logging.info(prefix)
            self.gcode.respond_info(prefix)

    def report_error(self, message):
        """Emit an unwrapped fault message so errors remain visible regardless of `debug_enabled`.
        Expected machine state: Any.
        Parameters: message (str).
        Side effects: Writes unwrapped error line to klippy.log and Mainsail console."""
        text = "!! SAVE_GUARD ERROR: " + str(message)
        logging.error(text)
        self.gcode.respond_info(text)

    def get_status(self, eventtime):
        """Return live module state for Klipper Jinja (`printer.save_guard`) and Moonraker subscriptions.
        Expected machine state: Any (called asynchronously; lock-free O(1) dictionary read).
        Parameters: eventtime (float monotonic reactor timestamp).
        Side effects: None."""
        meaningful, transient = self.classify_pending_items()
        return {
            "state": str(self.state),
            "auto_save_armed": bool(self.auto_save_armed),
            "is_cancelling": bool(self.is_cancelling),
            "last_print_cancelled": bool(self.last_print_cancelled),
            "cooldown_active": bool(self.cooldown_active),
            "countdown_remaining": int(self.countdown_remaining),
            "meaningful_pending": sorted(meaningful.keys()),
            "transient_pending": sorted(transient.keys()),
            "meaningful_count": len(meaningful),
            "debug_enabled": bool(self.debug_enabled),
        }

    # -------------------------------------------------------------------------------------------------------------------------
    # Klipper Lifecycle Event Handlers & Safe Reactor G-Code Dispatch
    # -------------------------------------------------------------------------------------------------------------------------
    def _handle_connect(self):
        """Register direct `AUTO_SAVE_AFTER_PRINT` command if not wrapped by `[gcode_macro AUTO_SAVE_AFTER_PRINT]`
        in `customtuning.cfg`, and log initial connection configuration.
        Expected machine state: `klippy:connect` event.
        Side effects: Conditionally registers `AUTO_SAVE_AFTER_PRINT`."""
        if self.printer.lookup_object("gcode_macro AUTO_SAVE_AFTER_PRINT", None) is None:
            self.gcode.register_command(
                "AUTO_SAVE_AFTER_PRINT",
                self.cmd_AUTO_SAVE_AFTER_PRINT,
                desc="Arm/disarm one-shot post-cooldown SAVE_CONFIG or open status modal (ENABLE=0|1)",
            )
        self._dbg(
            1,
            "Connected [save_guard] | countdown=%ds | thermal_poll=%.0fs | max_ext=%.1fC | max_bed=%.1fC | mesh='%s'"
            % (
                self.countdown_seconds,
                self.thermal_poll_seconds,
                self.max_safe_extruder_temp,
                self.max_safe_bed_temp,
                self.default_bed_mesh_profile,
            ),
        )

    def _handle_ready(self):
        """Wrap `Z_OFFSET_APPLY_PROBE` and `CANCEL_PRINT` in Python after all Klipper/RatOS extras
        (including `[beacon_user_z_offset]` and `[rome]`) have finished registering commands.
        Expected machine state: `klippy:ready` event.
        Side effects: Replaces `Z_OFFSET_APPLY_PROBE` and `CANCEL_PRINT` handlers with delegating wrappers."""
        wrapped = []
        if self._orig_z_offset_apply_handler is None:
            prev_z_desc = self.gcode.gcode_help.get("Z_OFFSET_APPLY_PROBE", "Adjust the probe's z_offset")
            orig_z = self.gcode.register_command("Z_OFFSET_APPLY_PROBE", None)
            if orig_z is not None:
                self._orig_z_offset_apply_handler = orig_z
                self.gcode.register_command(
                    "Z_OFFSET_APPLY_PROBE",
                    self._handle_wrapped_z_offset_apply_probe,
                    desc=prev_z_desc,
                )
                wrapped.append("Z_OFFSET_APPLY_PROBE")

        if self._orig_cancel_print_handler is None:
            prev_c_desc = self.gcode.gcode_help.get("CANCEL_PRINT", "Cancel the current print")
            orig_c = self.gcode.register_command("CANCEL_PRINT", None)
            if orig_c is not None:
                self._orig_cancel_print_handler = orig_c
                self.gcode.register_command(
                    "CANCEL_PRINT",
                    self._handle_wrapped_cancel_print,
                    desc=prev_c_desc,
                )
                wrapped.append("CANCEL_PRINT")

        self._dbg(2, "Ready hook installed Python command wrappers: %s" % (", ".join(wrapped) if wrapped else "none",))

    def _handle_shutdown(self):
        """Cancel all active reactor timers and disarm auto-save immediately on MCU shutdown / M112.
        Expected machine state: `klippy:shutdown` event.
        Side effects: Unregisters timers and resets `auto_save_armed = False`."""
        self._cancel_all_timers()
        self.auto_save_armed = False
        self.is_cancelling = False
        self.cooldown_active = False
        self.state = "idle"

    def _handle_disconnect(self):
        """Cancel all active reactor timers cleanly on host disconnect/restart.
        Expected machine state: `klippy:disconnect` event.
        Side effects: Unregisters timers."""
        self._cancel_all_timers()

    def _cancel_timer_attr(self, attr_name):
        """Safely unregister a single reactor timer stored on `self` if active."""
        timer_handle = getattr(self, attr_name, None)
        if timer_handle is not None:
            setattr(self, attr_name, None)
            try:
                self.reactor.unregister_timer(timer_handle)
            except Exception:
                pass

    def _cancel_all_timers(self):
        """Cancel deferred evaluation, thermal-wait, and 60 s countdown timers.
        Expected machine state: Any.
        Side effects: Unregisters active timers and zeroes `countdown_remaining`."""
        self._cancel_timer_attr("_defer_eval_timer")
        self._cancel_timer_attr("_thermal_wait_timer")
        self._cancel_timer_attr("_countdown_timer")
        self._countdown_deadline = 0.0
        self.countdown_remaining = 0

    def _run_gcode_async(self, script):
        """Schedule a G-code script to execute inside a dedicated reactor callback greenlet so timer
        callbacks never pause the main reactor dispatch loop or deadlock `gcode.get_mutex()`.
        Expected machine state: Reactor timer callback (not shutdown).
        Parameters: script (str multi-line G-code).
        Side effects: Spawns greenlet calling `self.gcode.run_script(script)`."""
        if not script or self.printer.is_shutdown():
            return

        def _runner(eventtime):
            if self.printer.is_shutdown():
                return
            try:
                self.gcode.run_script(script)
            except Exception:
                logging.exception("SaveGuard: Async G-code script execution failed")

        self.reactor.register_callback(_runner)

    def _emit_gcode(self, script, from_command=True):
        """Run G-code directly when inside a G-code command handler (`from_command=True`) or spawn an
        async reactor greenlet when called from a reactor timer (`from_command=False`).
        Expected machine state: Not shutdown.
        Parameters: script (str), from_command (bool).
        Side effects: Executes `script`."""
        if not script or self.printer.is_shutdown():
            return
        if from_command:
            self.gcode.run_script_from_command(script)
        else:
            self._run_gcode_async(script)

    # -------------------------------------------------------------------------------------------------------------------------
    # Mainsail `action:prompt_*` & Display Helpers
    # -------------------------------------------------------------------------------------------------------------------------
    def _send_prompt_lines(self, lines):
        """Emit Mainsail `// action:prompt_*` directives via non-blocking `gcode.respond_raw`
        (works both inside command handlers and inside reactor timer callbacks without G-code mutex).
        Expected machine state: Any.
        Parameters: lines (iterable of `action:prompt_...` strings without `// ` prefix).
        Side effects: Sends WebSocket action prompt lines to Mainsail."""
        for line in lines:
            self.gcode.respond_raw("// " + str(line))

    def _close_prompt(self):
        """Close any open Mainsail action modal dialog cleanly."""
        self.gcode.respond_raw("// action:prompt_end")

    def _is_dryer_timer_active(self):
        """Return True when `_DRYER_CTL.active` is True (timed `DRY_FILAMENT` countdown owns display text)."""
        dryer_macro = self.printer.lookup_object("gcode_macro _DRYER_CTL", None)
        if dryer_macro is None:
            return False
        raw = getattr(dryer_macro, "variables", {}).get("active", False)
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() == "true"

    def _set_display_if_free(self, msg, from_command=True):
        """Update `SET_DISPLAY_TEXT` only when `_DRYER_CTL.active` is False and no print is running.
        Expected machine state: Idle or cooldown.
        Parameters: msg (str), from_command (bool).
        Side effects: Updates Klipper `display_status` message."""
        if self.printer.is_shutdown() or self._is_dryer_timer_active() or self._is_print_in_progress():
            return
        if self.printer.lookup_object("display_status", None) is None:
            return
        safe_msg = str(msg or "").replace('"', "'")
        self._emit_gcode('SET_DISPLAY_TEXT MSG="%s"' % (safe_msg,), from_command=from_command)

    def _emit_console_echo(self, title, msg, kind="info", from_command=True):
        """Emit a persistentRatOS `CONSOLE_ECHO` card (falling back to `gcode.respond_info` if unavailable).
        Expected machine state: Any.
        Parameters: title (str), msg (str with `_N_` line breaks), kind ('info'|'warning'|'result'), from_command (bool).
        Side effects: Writes formatted notice to Mainsail console."""
        safe_title = str(title).replace('"', "'")
        safe_msg = str(msg).replace('"', "'")
        if not self.printer.is_shutdown() and self.printer.lookup_object("gcode_macro CONSOLE_ECHO", None) is not None:
            self._emit_gcode(
                'CONSOLE_ECHO TITLE="%s" TYPE="%s" MSG="%s"' % (safe_title, kind, safe_msg),
                from_command=from_command,
            )
        else:
            self.gcode.respond_info("%s: %s" % (safe_title, safe_msg.replace("_N_", "\n")))

    # -------------------------------------------------------------------------------------------------------------------------
    # Pending `configfile` Classification (Meaningful vs Per-Print Transient)
    # -------------------------------------------------------------------------------------------------------------------------
    def _get_raw_pending_items(self):
        """Return `(save_config_pending_bool, dict_of_pending_sections)` from Klipper `configfile`."""
        cfg_obj = self.printer.lookup_object("configfile", None)
        if cfg_obj is None:
            return (False, {})
        st = cfg_obj.get_status(self.reactor.monotonic())
        pending_flag = bool(st.get("save_config_pending", False))
        raw_items = st.get("save_config_pending_items") or {}
        if not isinstance(raw_items, dict):
            return (pending_flag, {})
        return (pending_flag, dict(raw_items))

    def _resolve_transient_mesh_name(self):
        """Return the transient per-print adaptive bed_mesh profile name (default `'ratos'`)."""
        ratos_macro = self.printer.lookup_object("gcode_macro RatOS", None)
        if ratos_macro is not None:
            cand = str(getattr(ratos_macro, "variables", {}).get("bed_mesh_profile", "") or "").strip()
            if cand:
                return cand
        return self.default_bed_mesh_profile

    def _ratos_calibrates_beacon_model_each_print(self):
        """Return True when RatOS `START_PRINT` automatically calibrates `[beacon model default]` at True-Zero."""
        ratos_macro = self.printer.lookup_object("gcode_macro RatOS", None)
        if ratos_macro is None:
            return False
        vars_dict = getattr(ratos_macro, "variables", {})
        tz = str(vars_dict.get("beacon_contact_start_print_true_zero", False)).strip().lower() == "true"
        cal = str(vars_dict.get("beacon_contact_calibrate_model_on_true_zero", False)).strip().lower() == "true"
        return bool(tz and cal)

    def classify_pending_items(self):
        """Partition `configfile.save_config_pending_items` into `(meaningful_dict, transient_dict)`:
          - Transient:
            1) `bed_mesh <default_profile>` (e.g. `bed_mesh ratos`) unless `ratos_mesh_kind == 'compensation'`.
            2) `beacon model default` when staged during a `START_PRINT` session with
               `beacon_contact_calibrate_model_on_true_zero: True`, `model_offset == 0`, and NOT pre-existing
               from an idle calibration before the print began.
          - Meaningful:
            `beacon_user_z_offset`, `beacon`, `probe`, `extruder`, `heater_bed`, `heater_generic *`,
            `input_shaper`, `skew_correction *`, `bed_mesh comp_*`, idle-calibrated `beacon model default`,
            or any other section/removal staged in `configfile`.
        Expected machine state: Any.
        Side effects: None."""
        _, raw_items = self._get_raw_pending_items()
        meaningful = {}
        transient = {}
        if not raw_items:
            return (meaningful, transient)

        transient_mesh_sec = "bed_mesh " + self._resolve_transient_mesh_name()
        auto_model_each_print = self._ratos_calibrates_beacon_model_each_print()

        for sec_name, opts in raw_items.items():
            opts_dict = opts if isinstance(opts, dict) else {}

            if sec_name == transient_mesh_sec:
                mesh_kind = str(opts_dict.get("ratos_mesh_kind", "")).strip().lower()
                if mesh_kind != "compensation":
                    transient[sec_name] = opts_dict
                    continue

            if sec_name == "beacon model default":
                nonzero_offset = False
                try:
                    nonzero_offset = abs(float(opts_dict.get("model_offset", 0.0) or 0.0)) > 1e-6
                except (TypeError, ValueError):
                    nonzero_offset = True

                if (
                    self._print_session_started
                    and not self._idle_calibrated_beacon_model
                    and auto_model_each_print
                    and not nonzero_offset
                ):
                    transient[sec_name] = opts_dict
                    continue

            meaningful[sec_name] = opts_dict

        return (meaningful, transient)

    def format_meaningful_summary(self, meaningful_dict):
        """Format concise human-readable descriptions of meaningful pending sections for modals/console."""
        parts = []
        for sec in sorted(meaningful_dict.keys()):
            opts = meaningful_dict[sec]
            if not isinstance(opts, dict) or not opts:
                parts.append(sec)
                continue
            if "z_offset" in opts:
                parts.append("%s (z_offset=%s)" % (sec, str(opts["z_offset"]).strip()))
            elif "pid_kp" in opts or "pid_Kp" in opts:
                kp = opts.get("pid_kp", opts.get("pid_Kp", "?"))
                ki = opts.get("pid_ki", opts.get("pid_Ki", "?"))
                kd = opts.get("pid_kd", opts.get("pid_Kd", "?"))
                parts.append("%s (PID=%s/%s/%s)" % (sec, kp, ki, kd))
            elif sec == "input_shaper":
                fx = opts.get("shaper_freq_x", "?")
                fy = opts.get("shaper_freq_y", "?")
                parts.append("input_shaper (x=%s, y=%s)" % (fx, fy))
            elif sec.startswith("bed_mesh "):
                parts.append(sec)
            else:
                keys_preview = ", ".join(sorted(opts.keys())[:3])
                parts.append("%s (%s)" % (sec, keys_preview))
        return ", ".join(parts) if parts else "none"

    # -------------------------------------------------------------------------------------------------------------------------
    # Machine State & Safety-Guard Queries
    # -------------------------------------------------------------------------------------------------------------------------
    def _is_print_in_progress(self):
        """Return True when Klipper is actively printing or paused (`print_stats`, `pause_resume`, or `START_PRINT`)."""
        eventtime = self.reactor.monotonic()
        ps = self.printer.lookup_object("print_stats", None)
        if ps is not None:
            ps_state = str(ps.get_status(eventtime).get("state", "standby")).strip().lower()
            if ps_state in ("printing", "paused"):
                return True
        pr = self.printer.lookup_object("pause_resume", None)
        if pr is not None and bool(pr.get_status(eventtime).get("is_paused", False)):
            return True
        sp = self.printer.lookup_object("gcode_macro START_PRINT", None)
        if sp is not None:
            raw_flag = getattr(sp, "variables", {}).get("is_printing_gcode", False)
            if (isinstance(raw_flag, bool) and raw_flag) or str(raw_flag).strip().lower() == "true":
                return True
        return False

    def _read_heater_temp_and_target(self, object_name):
        """Return `(present_bool, current_temp_float, target_temp_float)` for a Klipper heater object."""
        eventtime = self.reactor.monotonic()
        if object_name in ("extruder", "heater_bed"):
            pheaters = self.printer.lookup_object("heaters", None)
            if pheaters is not None:
                try:
                    h = pheaters.lookup_heater(object_name)
                    cur, tgt = h.get_temp(eventtime)
                    return (True, float(cur), float(tgt))
                except Exception:
                    pass
        obj = self.printer.lookup_object(object_name, None)
        if obj is None:
            return (False, 0.0, 0.0)
        if hasattr(obj, "get_temp"):
            cur, tgt = obj.get_temp(eventtime)
            return (True, float(cur), float(tgt))
        st = obj.get_status(eventtime)
        return (True, float(st.get("temperature", 0.0) or 0.0), float(st.get("target", 0.0) or 0.0))

    def _is_toolhead_filament_detected(self):
        """Return True when `filament_switch_sensor toolhead_filament_sensor` detects loaded filament."""
        th_obj = self.printer.lookup_object("filament_switch_sensor toolhead_filament_sensor", None)
        if th_obj is None:
            return False
        if hasattr(th_obj, "runout_helper"):
            return bool(th_obj.runout_helper.filament_present)
        return bool(th_obj.get_status(self.reactor.monotonic()).get("filament_detected", False))

    def evaluate_safety_guards(self):
        """Evaluate all Option 2 auto-save safety & thermal guards.
        Returns `(blocking_reasons_list, thermal_wait_needed_bool, snapshot_dict)`:
          - `blocking_reasons_list`: non-empty if any non-thermal safety guard blocks auto-save
            (busy/printing/paused/`idle_timeout == 'printing'`, cancelled print, `Dryer_heater.target > 0`,
            `_DRYER_CTL.active`, `heater_bed.target > 0`, `chamber_heater.target > 0`,
            `extruder.target > 5.0`, or `toolhead_filament_sensor.filament_detected`).
          - `thermal_wait_needed_bool`: True when print heaters are off (`bed/chamber target == 0`,
            `extruder target <= 5.0`) while `extruder.temperature >= max_safe_extruder_temp` (`50.0 C`)
            or `heater_bed.temperature > max_safe_bed_temp` (`45.0 C`).
        Expected machine state: Any.
        Side effects: None."""
        eventtime = self.reactor.monotonic()
        reasons = []

        if self.last_print_cancelled or self.is_cancelling:
            reasons.append("last print was cancelled")

        ps = self.printer.lookup_object("print_stats", None)
        ps_state = str(ps.get_status(eventtime).get("state", "standby")).strip().lower() if ps is not None else "standby"
        if ps_state in ("printing", "paused"):
            reasons.append("print_stats is '%s'" % (ps_state,))

        pr = self.printer.lookup_object("pause_resume", None)
        is_paused = bool(pr.get_status(eventtime).get("is_paused", False)) if pr is not None else False
        if is_paused and "print_stats" not in " ".join(reasons):
            reasons.append("printer is paused")

        it = self.printer.lookup_object("idle_timeout", None)
        idle_state = str(it.get_status(eventtime).get("state", "Ready")).strip().lower() if it is not None else "ready"
        if idle_state == "printing":
            reasons.append("idle_timeout is 'Printing'")

        sp = self.printer.lookup_object("gcode_macro START_PRINT", None)
        sp_active = False
        if sp is not None:
            raw_sp = getattr(sp, "variables", {}).get("is_printing_gcode", False)
            sp_active = (isinstance(raw_sp, bool) and raw_sp) or str(raw_sp).strip().lower() == "true"
        if sp_active:
            reasons.append("START_PRINT.is_printing_gcode is True")

        _, ext_temp, ext_tgt = self._read_heater_temp_and_target("extruder")
        _, bed_temp, bed_tgt = self._read_heater_temp_and_target("heater_bed")
        _, chm_temp, chm_tgt = self._read_heater_temp_and_target("heater_generic chamber_heater")
        _, dry_temp, dry_tgt = self._read_heater_temp_and_target("heater_generic Dryer_heater")
        dryer_timer = self._is_dryer_timer_active()
        th_filament = self._is_toolhead_filament_detected()

        if dry_tgt > 0.0 or dryer_timer:
            reasons.append("Dryer_heater is active (target=%.0fC, timer=%s)" % (dry_tgt, dryer_timer))
        if bed_tgt > 0.0:
            reasons.append("heater_bed target is %.0fC (> 0C)" % (bed_tgt,))
        if chm_tgt > 0.0:
            reasons.append("chamber_heater target is %.0fC (> 0C)" % (chm_tgt,))
        if ext_tgt > 5.0:
            reasons.append("extruder target is %.0fC (> 5C keepalive)" % (ext_tgt,))
        if th_filament:
            reasons.append("filament detected in toolhead_filament_sensor (would reboot into ROME UNKNOWN state)")

        thermal_wait = (ext_temp >= self.max_safe_extruder_temp) or (bed_temp > self.max_safe_bed_temp)
        snap = {
            "print_stats": ps_state,
            "idle_timeout": idle_state,
            "is_printing_gcode": sp_active,
            "ext_temp": round(ext_temp, 1),
            "ext_target": round(ext_tgt, 1),
            "bed_temp": round(bed_temp, 1),
            "bed_target": round(bed_tgt, 1),
            "chm_temp": round(chm_temp, 1),
            "chm_target": round(chm_tgt, 1),
            "dryer_temp": round(dry_temp, 1),
            "dryer_target": round(dry_tgt, 1),
            "dryer_timer": dryer_timer,
            "toolhead_filament": th_filament,
        }
        return (reasons, thermal_wait, snap)

    # -------------------------------------------------------------------------------------------------------------------------
    # Wrapped Command Handlers (`Z_OFFSET_APPLY_PROBE` & `CANCEL_PRINT`)
    # -------------------------------------------------------------------------------------------------------------------------
    def _handle_wrapped_z_offset_apply_probe(self, gcmd):
        """Delegate to native/RatOS `Z_OFFSET_APPLY_PROBE` first (preserving `CLEAR=1`), then if a
        print is active/paused and meaningful pending items exist while `not auto_save_armed`, open
        a non-blocking Mainsail modal offering one-click `Auto-Save After Cooldown`.
        Expected machine state: Idle, printing, or paused.
        Parameters: gcmd (Klipper GCodeCommand).
        Side effects: Executes `Z_OFFSET_APPLY_PROBE` and optionally opens Mainsail prompt."""
        if self._orig_z_offset_apply_handler is not None:
            self._orig_z_offset_apply_handler(gcmd)

        meaningful, _ = self.classify_pending_items()
        in_print = self._is_print_in_progress()
        self._dbg(
            3,
            "Intercepted Z_OFFSET_APPLY_PROBE | in_print=%s | meaningful=%s | auto_save_armed=%s"
            % (in_print, sorted(meaningful.keys()), self.auto_save_armed),
        )

        if in_print and meaningful and not self.auto_save_armed:
            summary = self.format_meaningful_summary(meaningful)
            self._send_prompt_lines(
                [
                    "action:prompt_begin Z-Offset Staged in Memory",
                    "action:prompt_text Active in memory: %s" % (summary,),
                    "action:prompt_text Persist to printer.cfg automatically once post-print cooldown finishes (nozzle < 50C, bed <= 45C)?",
                    "action:prompt_button_group_start",
                    "action:prompt_button Auto-Save After Cooldown|_SAVE_GUARD_EXEC ACTION=ARM|primary",
                    "action:prompt_button Remind Me After Cooldown|_SAVE_GUARD_EXEC ACTION=DISMISS|info",
                    "action:prompt_button_group_end",
                    "action:prompt_footer_button Close|_SAVE_GUARD_EXEC ACTION=DISMISS|secondary",
                    "action:prompt_show",
                ]
            )

    def _should_preserve_dryer_across_turn_off(self):
        """Return `(keep_bool, target_float)` matching `_DRYER_CTL` manual + timed dryer preservation rules:
        preserve `Dryer_heater` whenever `_DRYER_CTL.active` is True OR (`Dryer_heater.target > 0` and not
        an untouched `ENSURE_DRYER_PREHEAT` target where `preheat_only` is True and `target == preheat_temp`)."""
        has_dry, _, dry_tgt = self._read_heater_temp_and_target("heater_generic Dryer_heater")
        if not has_dry or dry_tgt <= 0.0:
            return (False, 0.0)
        dryer_macro = self.printer.lookup_object("gcode_macro _DRYER_CTL", None)
        vars_d = getattr(dryer_macro, "variables", {}) if dryer_macro is not None else {}
        raw_act = vars_d.get("active", False)
        is_act = raw_act if isinstance(raw_act, bool) else (str(raw_act).strip().lower() == "true")
        raw_po = vars_d.get("preheat_only", False)
        preheat_only = raw_po if isinstance(raw_po, bool) else (str(raw_po).strip().lower() == "true")
        try:
            preheat_temp = float(vars_d.get("preheat_temp", 0.0) or 0.0)
        except (TypeError, ValueError):
            preheat_temp = 0.0
        untouched_preheat = preheat_only and abs(dry_tgt - preheat_temp) < 0.1
        keep = bool(is_act or (dry_tgt > 0.0 and not untouched_preheat))
        return (keep, dry_tgt if keep else 0.0)

    def _handle_wrapped_cancel_print(self, gcmd):
        """Disarm `auto_save_armed` BEFORE and AFTER RatOS `CANCEL_PRINT` (which invokes `END_PRINT`
        and a trailing `TURN_OFF_HEATERS`) so aborted prints never auto-commit a bad first-layer
        Z-offset, preserve any active manual/timed `Dryer_heater` run, and remind the user how to
        discard (`Z_OFFSET_APPLY_PROBE CLEAR=1` / `RESTART`) or keep pending changes.
        Expected machine state: Printing or paused.
        Parameters: gcmd (Klipper GCodeCommand).
        Side effects: Disarms `auto_save_armed`, cancels timers, runs native `CANCEL_PRINT`, logs reminder."""
        was_armed = bool(self.auto_save_armed)
        keep_dryer, saved_dryer_tgt = self._should_preserve_dryer_across_turn_off()
        self._cancel_all_timers()
        self.auto_save_armed = False
        self.cooldown_active = False
        self.is_cancelling = True
        self.last_print_cancelled = True

        try:
            if self._orig_cancel_print_handler is not None:
                self._orig_cancel_print_handler(gcmd)
        finally:
            self.is_cancelling = False
            self.auto_save_armed = False
            self.cooldown_active = False
            if keep_dryer and saved_dryer_tgt > 0.0 and not self.printer.is_shutdown():
                _, _, post_tgt = self._read_heater_temp_and_target("heater_generic Dryer_heater")
                if post_tgt <= 0.0:
                    self._emit_gcode(
                        "SET_HEATER_TEMPERATURE HEATER=Dryer_heater TARGET=%.1f" % (saved_dryer_tgt,),
                        from_command=True,
                    )
            meaningful, _ = self.classify_pending_items()
            self._dbg(
                5,
                "CANCEL_PRINT completed | was_armed=%s -> auto_save_armed=False | meaningful=%s"
                % (was_armed, sorted(meaningful.keys())),
            )
            if meaningful:
                summary = self.format_meaningful_summary(meaningful)
                disarm_note = "Auto-save was disarmed because the print was cancelled._N_" if was_armed else ""
                self.state = "manual_prompt"
                self._emit_console_echo(
                    title="Print Cancelled With Unsaved Config Changes",
                    kind="warning",
                    msg=(
                        "%sPending in memory: %s._N_"
                        "To DISCARD bad Z-offset changes: run Z_OFFSET_APPLY_PROBE CLEAR=1 (or RESTART)._N_"
                        "To KEEP changes: run SAVE_CONFIG once hotend cools below %.0fC."
                        % (disarm_note, summary, self.max_safe_extruder_temp)
                    ),
                    from_command=True,
                )
            else:
                self.state = "idle"

    # -------------------------------------------------------------------------------------------------------------------------
    # G-Code Command Registration & Lifecycle Hooks
    # -------------------------------------------------------------------------------------------------------------------------
    def _register_commands(self):
        """Register digit-free `[save_guard]` G-code commands matching `^[A-Za-z_]+[0-9]*$`."""
        self.gcode.register_command(
            "_AUTO_SAVE_AFTER_PRINT",
            self.cmd_AUTO_SAVE_AFTER_PRINT,
            desc="Arm/disarm one-shot post-cooldown SAVE_CONFIG or open status modal (ENABLE=0|1)",
        )
        self.gcode.register_command(
            "SAVE_GUARD_CHECK",
            self.cmd_SAVE_GUARD_CHECK,
            desc="Evaluate meaningful pending SAVE_CONFIG items, safety/thermal guards, and modal/countdown",
        )
        self.gcode.register_command(
            "SAVE_GUARD_INIT_PRINT",
            self.cmd_SAVE_GUARD_INIT_PRINT,
            desc="Snapshot pre-print pending configfile keys and defer active timers across back-to-back prints",
        )
        self.gcode.register_command(
            "SAVE_GUARD_NOTE_END",
            self.cmd_SAVE_GUARD_NOTE_END,
            desc="Record print end / gradual_cooldown start and display pending SAVE_CONFIG status",
        )
        self.gcode.register_command(
            "_SAVE_GUARD_EXEC",
            self.cmd_SAVE_GUARD_EXEC,
            desc="Internal Mainsail action:prompt button callback for [save_guard]",
        )
        self.gcode.register_command(
            "SAVE_GUARD_STATUS",
            self.cmd_SAVE_GUARD_STATUS,
            desc="Inspect meaningful vs transient pending SAVE_CONFIG items, armed state, and safety guards",
        )
        self.gcode.register_command(
            "SAVE_GUARD_DEBUG",
            self.cmd_SAVE_GUARD_DEBUG,
            desc="Toggle or query sequential [SAVE-DBG-01..12] diagnostic output (ENABLE=0|1)",
        )

    def cmd_SAVE_GUARD_DEBUG(self, gcmd):
        """G-code `SAVE_GUARD_DEBUG [ENABLE=0|1]`: toggle or query `[SAVE-DBG-xx]` console output."""
        raw = gcmd.get("ENABLE", None)
        if raw is not None:
            self.debug_enabled = str(raw).strip().lower() not in ("0", "false", "no", "off")
        self.gcode.respond_info("SAVE_GUARD_DEBUG: debug_enabled=%s" % (self.debug_enabled,))

    def cmd_SAVE_GUARD_STATUS(self, gcmd):
        """G-code `SAVE_GUARD_STATUS`: inspect pending items, armed state, timers, and live guard checks."""
        meaningful, transient = self.classify_pending_items()
        reasons, thermal_wait, snap = self.evaluate_safety_guards()
        lines = [
            "=== SAVE_GUARD_STATUS ===",
            "state='%s' | auto_save_armed=%s | cooldown_active=%s | last_print_cancelled=%s | countdown_remaining=%ds | debug_enabled=%s"
            % (
                self.state,
                self.auto_save_armed,
                self.cooldown_active,
                self.last_print_cancelled,
                self.countdown_remaining,
                self.debug_enabled,
            ),
            "meaningful_pending (%d): %s" % (len(meaningful), self.format_meaningful_summary(meaningful)),
            "transient_ignored  (%d): %s" % (len(transient), ", ".join(sorted(transient.keys())) if transient else "none"),
            "thermal_wait_needed=%s (extruder=%.1f/%.0fC [safe <%.1fC], bed=%.1f/%.0fC [safe <=%.1fC], chamber=%.1f/%.0fC)"
            % (
                thermal_wait,
                snap["ext_temp"],
                snap["ext_target"],
                self.max_safe_extruder_temp,
                snap["bed_temp"],
                snap["bed_target"],
                self.max_safe_bed_temp,
                snap["chm_temp"],
                snap["chm_target"],
            ),
            "auto_save_guards=%s (dryer=%.1f/%.0fC [timer=%s], toolhead_filament=%s)"
            % (
                "READY" if not reasons else ("BLOCKED: " + "; ".join(reasons)),
                snap["dryer_temp"],
                snap["dryer_target"],
                snap["dryer_timer"],
                snap["toolhead_filament"],
            ),
        ]
        self.gcode.respond_info("\n".join(lines))

    def cmd_SAVE_GUARD_INIT_PRINT(self, gcmd):
        """G-code `SAVE_GUARD_INIT_PRINT`: called from `_USER_START_PRINT` at print start.
        Expected machine state: Start of `START_PRINT` before homing, probing, or adaptive meshing.
        Side effects:
          - Cancels any active post-print deferred check, thermal wait, or 60 s countdown
          - Closes any lingering save_guard modal
          - Preserves `self.auto_save_armed` and pending items so back-to-back prints defer cleanly
          - Records whether `[beacon model default]` was already calibrated while idle pre-print."""
        was_waiting = self.state in ("thermal_wait", "countdown", "cooldown")
        if self.state == "countdown":
            self._close_prompt()
        self._cancel_all_timers()

        pre_meaningful, _ = self.classify_pending_items()
        if "beacon model default" in pre_meaningful:
            self._idle_calibrated_beacon_model = True

        self._print_session_started = True
        self.last_print_cancelled = False
        self.is_cancelling = False
        self.cooldown_active = False
        self.state = "printing"

        self._dbg(
            4,
            "Initialized print session | deferred_from_prev=%s | pre_meaningful=%s | idle_beacon_model=%s | auto_save_armed=%s"
            % (
                was_waiting,
                sorted(pre_meaningful.keys()),
                self._idle_calibrated_beacon_model,
                self.auto_save_armed,
            ),
        )

    def cmd_SAVE_GUARD_NOTE_END(self, gcmd):
        """G-code `SAVE_GUARD_NOTE_END [CANCELLED=0|1] [COOLDOWN=0|1]`: called from `cmd_ROME_END_PRINT`
        and `DELAYED_COOLDOWN` when `gradual_cooldown` starts stepping down.
        Expected machine state: End of print entering `gradual_cooldown`.
        Side effects: Marks `cooldown_active` and displays a non-intrusive pending/armed status note."""
        cancelled = gcmd.get_int("CANCELLED", 0) != 0
        cooldown = gcmd.get_int("COOLDOWN", 1) != 0

        if cancelled:
            self._cancel_all_timers()
            self.auto_save_armed = False
            self.last_print_cancelled = True
            self.cooldown_active = False
        else:
            self.last_print_cancelled = False
            self.cooldown_active = bool(cooldown)

        meaningful, _ = self.classify_pending_items()
        self._dbg(
            5,
            "Noted print end | cancelled=%s | cooldown_active=%s | auto_save_armed=%s | meaningful=%s"
            % (cancelled, self.cooldown_active, self.auto_save_armed, sorted(meaningful.keys())),
        )

        if not cancelled and self.cooldown_active and meaningful:
            self.state = "cooldown"
            summary = self.format_meaningful_summary(meaningful)
            mode_txt = "Auto-Save ARMED" if self.auto_save_armed else "Reminder queued"
            self.gcode.respond_info(
                "SaveGuard: %s for end of gradual_cooldown -> %s" % (mode_txt, summary)
            )
            banner = "Cooldown: SAVE_CONFIG armed" if self.auto_save_armed else "Cooldown: SAVE_CONFIG pending"
            self._set_display_if_free(banner, from_command=True)

    def cmd_AUTO_SAVE_AFTER_PRINT(self, gcmd):
        """G-code `AUTO_SAVE_AFTER_PRINT [ENABLE=0|1]`:
          - With `ENABLE=1` or `ENABLE=0`: directly arms or disarms one-shot post-cooldown auto-save.
          - With no `ENABLE` parameter (Mainsail dashboard button click): opens an interactive status
            and toggle modal showing staged pending items and live safety-guard readiness."""
        raw_en = gcmd.get("ENABLE", None)
        if raw_en is not None and str(raw_en).strip() != "":
            enable = str(raw_en).strip().lower() not in ("0", "false", "no", "off")
            self._set_armed(enable, reason="AUTO_SAVE_AFTER_PRINT", from_command=True)
            return

        meaningful, _ = self.classify_pending_items()
        reasons, thermal_wait, _ = self.evaluate_safety_guards()
        summary = self.format_meaningful_summary(meaningful)
        armed_txt = "ARMED (one-shot after cooldown)" if self.auto_save_armed else "DISARMED (remind only)"
        guard_txt = "READY" if not reasons else ("Note while active/warm: " + "; ".join(reasons))

        prompt = [
            "action:prompt_begin Post-Print SAVE_CONFIG Guard",
            "action:prompt_text Mode: %s | Thermal wait needed now: %s" % (armed_txt, thermal_wait),
            "action:prompt_text Meaningful pending items: %s" % (summary,),
            "action:prompt_text Guard status: %s" % (guard_txt,),
            "action:prompt_button_group_start",
            "action:prompt_button Arm Auto-Save After Cooldown|_SAVE_GUARD_EXEC ACTION=ARM|primary",
            "action:prompt_button Disarm (Remind Only)|_SAVE_GUARD_EXEC ACTION=DISARM|warning",
            "action:prompt_button_group_end",
        ]
        if meaningful and not self._is_print_in_progress():
            prompt.extend(
                [
                    "action:prompt_button_group_start",
                    "action:prompt_button Save & Restart Now (Safe <50C)|_SAVE_GUARD_EXEC ACTION=SAVE_NOW|info",
                    "action:prompt_button_group_end",
                ]
            )
        prompt.extend(
            [
                "action:prompt_footer_button Close|_SAVE_GUARD_EXEC ACTION=DISMISS|secondary",
                "action:prompt_show",
            ]
        )
        self._send_prompt_lines(prompt)

    def _set_armed(self, enable, reason="", from_command=True):
        """Arm or disarm one-shot `self.auto_save_armed` and log `[SAVE-DBG-08]`."""
        self.auto_save_armed = bool(enable)
        if not self.auto_save_armed and self.state in ("countdown", "thermal_wait") and self._thermal_wait_mode == "auto":
            self._cancel_all_timers()
            self.state = "idle"
        meaningful, _ = self.classify_pending_items()
        summary = self.format_meaningful_summary(meaningful)
        self._dbg(8, "Set auto_save_armed=%s (reason=%s, meaningful=%s)" % (self.auto_save_armed, reason, summary))
        if self.auto_save_armed:
            self.gcode.respond_info(
                "SaveGuard: Armed one-shot AUTO_SAVE_AFTER_PRINT (pending now: %s). "
                "Will run SAVE_CONFIG after cooldown + safety checks + %ds cancelable countdown."
                % (summary, self.countdown_seconds)
            )
        else:
            self.gcode.respond_info("SaveGuard: Disarmed AUTO_SAVE_AFTER_PRINT (will show reminder modal only).")

    def cmd_SAVE_GUARD_EXEC(self, gcmd):
        """G-code `_SAVE_GUARD_EXEC ACTION=ARM|DISARM|SAVE_NOW|CANCEL_COUNTDOWN|DISMISS`:
        handle Mainsail `action:prompt` button clicks, always closing the prompt first."""
        self._close_prompt()
        action = str(gcmd.get("ACTION", "DISMISS")).strip().upper()

        if action == "ARM":
            self.last_print_cancelled = False
            self._set_armed(True, reason="modal_arm", from_command=True)
            if not self._is_print_in_progress() and not self.cooldown_active:
                meaningful, _ = self.classify_pending_items()
                if meaningful:
                    self._evaluate_and_act(from_command=True)

        elif action == "DISARM":
            self._set_armed(False, reason="modal_disarm", from_command=True)

        elif action == "CANCEL_COUNTDOWN":
            self._cancel_all_timers()
            self.auto_save_armed = False
            meaningful, _ = self.classify_pending_items()
            self.state = "manual_prompt" if meaningful else "idle"
            self._dbg(10, "User cancelled 60 s auto-save countdown; changes remain pending in memory.")
            self.gcode.respond_info(
                "SaveGuard: Auto-save cancelled. Pending changes remain staged in memory "
                "(run SAVE_CONFIG to persist or Z_OFFSET_APPLY_PROBE CLEAR=1 / RESTART to discard)."
            )
            self._set_display_if_free("SAVE_CONFIG pending (auto-save cancelled)", from_command=True)

        elif action == "SAVE_NOW":
            if self._is_print_in_progress():
                self.report_error("Cannot run SAVE_CONFIG while a print is active or paused!")
                return
            self._cancel_all_timers()
            self.auto_save_armed = False
            _, ext_temp, ext_tgt = self._read_heater_temp_and_target("extruder")
            if ext_tgt > 5.0:
                self._emit_gcode("SET_HEATER_TEMPERATURE HEATER=extruder TARGET=0", from_command=True)
            if ext_temp >= self.max_safe_extruder_temp:
                self.gcode.respond_info(
                    "SaveGuard: Hotend is %.1fC (>= %.1fC); waiting via 15s non-blocking poll until < %.1fC "
                    "before SAVE_CONFIG so PE5 heatbreak fan stays active..."
                    % (ext_temp, self.max_safe_extruder_temp, self.max_safe_extruder_temp)
                )
                self._start_thermal_wait(mode="manual", from_command=True)
                return
            self._execute_save_config(source="manual", from_command=True)

        else:
            # DISMISS
            if self.state == "manual_prompt":
                self.state = "idle"

    # -------------------------------------------------------------------------------------------------------------------------
    # Post-Cooldown Evaluation, 15 s Non-Blocking Thermal Poll & 60 s Auto-Save Countdown
    # -------------------------------------------------------------------------------------------------------------------------
    def cmd_SAVE_GUARD_CHECK(self, gcmd):
        """G-code `SAVE_GUARD_CHECK [DEFER=0|1]`: called at the end of `gradual_cooldown`,
        `DELAYED_COOLDOWN` (`<= 50 C`), `stop_gradual`, and native `_USER_END_PRINT_FINISHED`,
        or directly from the console.
        When `DEFER=1`, schedules evaluation `+0.5 s` on the reactor so synchronous `M18`/`M84`
        stepper-flush `idle_timeout='Printing'` states settle cleanly first."""
        self.cooldown_active = False
        defer = gcmd.get_int("DEFER", 0) != 0
        if defer:
            self._cancel_timer_attr("_defer_eval_timer")
            self._defer_eval_timer = self.reactor.register_timer(
                self._deferred_eval_timer_cb,
                self.reactor.monotonic() + 0.5,
            )
            return
        self._evaluate_and_act(from_command=True)

    def _deferred_eval_timer_cb(self, eventtime):
        """One-shot reactor timer firing 0.5 s after cooldown/end macro finishes."""
        self._defer_eval_timer = None
        if self.printer.is_shutdown():
            return self.reactor.NEVER
        if self.gcode.get_mutex().test():
            self._defer_eval_timer = self.reactor.register_timer(self._deferred_eval_timer_cb, eventtime + 0.2)
            return self.reactor.NEVER
        self._evaluate_and_act(from_command=False)
        return self.reactor.NEVER

    def _evaluate_and_act(self, from_command=True):
        """Core Option 2 post-cooldown decision engine:
          1. Filter `save_config_pending_items` -> ignore if 0 meaningful items.
          2. If `auto_save_armed` is True:
             - Verify all safety guards -> if any fails, disarm & fall back to manual reminder modal.
             - If `extruder >= 50 C` or `bed > 45 C`, start 15 s non-blocking thermal wait.
             - Otherwise start 60 s cancelable auto-save countdown.
          3. If `not auto_save_armed`: show persistent `CONSOLE_ECHO` + manual reminder modal."""
        if self.printer.is_shutdown():
            return

        meaningful, transient = self.classify_pending_items()
        self._dbg(
            6,
            "SAVE_GUARD_CHECK | meaningful=%s | transient=%s | auto_save_armed=%s"
            % (sorted(meaningful.keys()), sorted(transient.keys()), self.auto_save_armed),
        )
        if not meaningful:
            self._cancel_all_timers()
            self.state = "idle"
            return

        reasons, thermal_wait, snap = self.evaluate_safety_guards()
        if self.auto_save_armed:
            if reasons:
                self._cancel_all_timers()
                self.auto_save_armed = False
                self._dbg(10, "Auto-save blocked by safety guard(s): %s" % ("; ".join(reasons),))
                self._present_manual_reminder(meaningful, blocked_reasons=reasons, snap=snap, from_command=from_command)
                return

            if thermal_wait:
                self._start_thermal_wait(mode="auto", from_command=from_command)
                return

            self._start_auto_save_countdown(meaningful, from_command=from_command)
            return

        self._present_manual_reminder(meaningful, blocked_reasons=None, snap=snap, from_command=from_command)

    def _start_thermal_wait(self, mode="auto", from_command=True):
        """Start non-blocking 15 s reactor timer waiting for `extruder < 50.0 C` (and `bed <= 45.0 C`
        in `'auto'` mode) so MCU reset never interrupts `PE5` heatbreak cooling."""
        self._cancel_timer_attr("_thermal_wait_timer")
        self._cancel_timer_attr("_countdown_timer")
        self._thermal_wait_mode = str(mode)
        self._thermal_wait_started_at = self.reactor.monotonic()
        self.state = "thermal_wait"

        _, ext_temp, _ = self._read_heater_temp_and_target("extruder")
        _, bed_temp, _ = self._read_heater_temp_and_target("heater_bed")
        self._dbg(
            7,
            "Entering non-blocking %.0fs thermal wait (mode=%s): extruder=%.1fC (need <%.1fC), bed=%.1fC (need <=%.1fC)"
            % (
                self.thermal_poll_seconds,
                self._thermal_wait_mode,
                ext_temp,
                self.max_safe_extruder_temp,
                bed_temp,
                self.max_safe_bed_temp,
            ),
        )
        self._set_display_if_free(
            "SAVE_CONFIG waiting (<%.0fC hotend / <=%.0fC bed)" % (self.max_safe_extruder_temp, self.max_safe_bed_temp),
            from_command=from_command,
        )
        self._thermal_wait_timer = self.reactor.register_timer(
            self._thermal_wait_timer_cb,
            self.reactor.monotonic() + self.thermal_poll_seconds,
        )

    def _thermal_wait_timer_cb(self, eventtime):
        """Reactor timer callback polling temperatures every 15 s without holding `gcode.mutex`.
        Expected machine state: `state == 'thermal_wait'`.
        Parameters: eventtime (float monotonic timestamp).
        Side effects: Transitions to 60 s countdown, manual reminder, or executes manual save once cool."""
        if self.printer.is_shutdown():
            self._thermal_wait_timer = None
            return self.reactor.NEVER

        if self.gcode.get_mutex().test():
            return eventtime + 0.5

        meaningful, _ = self.classify_pending_items()
        if not meaningful:
            self._thermal_wait_timer = None
            self.state = "idle"
            return self.reactor.NEVER

        wait_elapsed = max(0.0, eventtime - float(self._thermal_wait_started_at or eventtime))
        if wait_elapsed >= float(self.max_thermal_wait_seconds):
            self._thermal_wait_timer = None
            self.auto_save_armed = False
            timeout_reason = "thermal wait exceeded %.0fs upper bound" % (self.max_thermal_wait_seconds,)
            self._dbg(10, "Thermal wait timed out (%s); falling back to manual reminder." % (timeout_reason,))
            self._present_manual_reminder(meaningful, blocked_reasons=[timeout_reason], snap=None, from_command=False)
            return self.reactor.NEVER

        if self._thermal_wait_mode == "manual":
            if self._is_print_in_progress():
                self._thermal_wait_timer = None
                self.state = "printing"
                return self.reactor.NEVER
            _, ext_temp, _ = self._read_heater_temp_and_target("extruder")
            if ext_temp >= self.max_safe_extruder_temp:
                self._dbg(7, "Manual save thermal poll: extruder=%.1fC (waiting for <%.1fC)" % (ext_temp, self.max_safe_extruder_temp))
                return eventtime + self.thermal_poll_seconds
            self._thermal_wait_timer = None
            self._execute_save_config(source="manual", from_command=False)
            return self.reactor.NEVER

        # 'auto' mode
        if not self.auto_save_armed:
            self._thermal_wait_timer = None
            self.state = "idle"
            return self.reactor.NEVER

        reasons, thermal_wait, snap = self.evaluate_safety_guards()
        if reasons:
            self._thermal_wait_timer = None
            self.auto_save_armed = False
            self._dbg(10, "Auto-save thermal wait aborted by safety guard(s): %s" % ("; ".join(reasons),))
            self._present_manual_reminder(meaningful, blocked_reasons=reasons, snap=snap, from_command=False)
            return self.reactor.NEVER

        if thermal_wait:
            self._dbg(
                7,
                "Auto-save thermal poll: extruder=%.1fC (<%.1fC), bed=%.1fC (<=%.1fC)"
                % (snap["ext_temp"], self.max_safe_extruder_temp, snap["bed_temp"], self.max_safe_bed_temp),
            )
            return eventtime + self.thermal_poll_seconds

        self._thermal_wait_timer = None
        self._start_auto_save_countdown(meaningful, from_command=False)
        return self.reactor.NEVER

    def _start_auto_save_countdown(self, meaningful, from_command=True):
        """Launch non-blocking 60 s cancelable auto-save countdown modal and reactor timer."""
        self._cancel_timer_attr("_countdown_timer")
        self.state = "countdown"
        self.countdown_remaining = int(self.countdown_seconds)
        now = self.reactor.monotonic()
        self._countdown_deadline = now + float(self.countdown_seconds)
        summary = self.format_meaningful_summary(meaningful)

        self._dbg(9, "Started %ds auto-save grace countdown for: %s" % (self.countdown_seconds, summary))
        self._send_prompt_lines(
            [
                "action:prompt_begin Auto-Save Armed: Saving & Restarting in %ds" % (self.countdown_seconds,),
                "action:prompt_text Pending changes to persist to printer.cfg: %s" % (summary,),
                "action:prompt_text Transient 'bed_mesh %s' will be stripped automatically. Double-click sync_from_pi.cmd on Windows after restart to back up to GitHub."
                % (self._resolve_transient_mesh_name(),),
                "action:prompt_button_group_start",
                "action:prompt_button Save & Restart Now|_SAVE_GUARD_EXEC ACTION=SAVE_NOW|primary",
                "action:prompt_button Cancel Auto-Save (Keep Pending)|_SAVE_GUARD_EXEC ACTION=CANCEL_COUNTDOWN|error",
                "action:prompt_button_group_end",
                "action:prompt_footer_button Cancel Auto-Save|_SAVE_GUARD_EXEC ACTION=CANCEL_COUNTDOWN|secondary",
                "action:prompt_show",
            ]
        )
        self._set_display_if_free(
            "Auto SAVE_CONFIG in %ds (prompt open)" % (self.countdown_remaining,),
            from_command=from_command,
        )
        step = min(float(self.countdown_tick_seconds), float(self.countdown_seconds))
        self._countdown_timer = self.reactor.register_timer(self._countdown_timer_cb, now + step)

    def _countdown_timer_cb(self, eventtime):
        """Non-blocking reactor timer ticking the 60 s auto-save grace window down to `t = 0`,
        re-verifying all safety & thermal guards right before executing `SAVE_CONFIG`."""
        if self.printer.is_shutdown():
            self._countdown_timer = None
            self.countdown_remaining = 0
            return self.reactor.NEVER

        if not self.auto_save_armed or self.state != "countdown":
            self._countdown_timer = None
            self.countdown_remaining = 0
            return self.reactor.NEVER

        if self.gcode.get_mutex().test():
            return eventtime + 0.25

        meaningful, _ = self.classify_pending_items()
        if not meaningful:
            self._countdown_timer = None
            self.countdown_remaining = 0
            self.auto_save_armed = False
            self.state = "idle"
            self._close_prompt()
            return self.reactor.NEVER

        reasons, thermal_wait, snap = self.evaluate_safety_guards()
        if reasons or thermal_wait:
            self._countdown_timer = None
            self.countdown_remaining = 0
            self.auto_save_armed = False
            all_reasons = list(reasons)
            if thermal_wait:
                all_reasons.append(
                    "temperatures rose above safe threshold (extruder=%.1fC, bed=%.1fC)"
                    % (snap["ext_temp"], snap["bed_temp"])
                )
            self._dbg(10, "Auto-save countdown aborted by guard violation: %s" % ("; ".join(all_reasons),))
            self._present_manual_reminder(meaningful, blocked_reasons=all_reasons, snap=snap, from_command=False)
            return self.reactor.NEVER

        rem_float = self._countdown_deadline - eventtime
        if rem_float > 0.05:
            self.countdown_remaining = max(1, int(round(rem_float)))
            self._dbg(9, "Auto-save countdown tick: %ds remaining" % (self.countdown_remaining,))
            self._set_display_if_free("Auto SAVE_CONFIG in %ds" % (self.countdown_remaining,), from_command=False)
            next_step = min(float(self.countdown_tick_seconds), max(0.25, rem_float))
            return eventtime + next_step

        # t = 0 reached and all safety & thermal guards verified!
        self._countdown_timer = None
        self.countdown_remaining = 0
        self._execute_save_config(source="auto", from_command=False)
        return self.reactor.NEVER

    def _present_manual_reminder(self, meaningful, blocked_reasons=None, snap=None, from_command=True):
        """Show persistent `CONSOLE_ECHO`, display banner (when dryer timer inactive), and Mainsail
        reminder modal listing pending items and any safety warnings."""
        self.state = "manual_prompt"
        summary = self.format_meaningful_summary(meaningful)

        notes = []
        if blocked_reasons:
            notes.append("Auto-save was disarmed because: " + "; ".join(blocked_reasons) + ".")
        elif snap is not None:
            if snap.get("dryer_target", 0.0) > 0.0 or snap.get("dryer_timer"):
                notes.append(
                    "Warning: Dryer_heater is active at %.0fC - saving now will restart Klipper and stop the dryer."
                    % (snap.get("dryer_target", 0.0),)
                )
            if snap.get("toolhead_filament"):
                notes.append(
                    "Warning: Filament is still detected in toolhead_filament_sensor - unload before saving so ROME does not reboot into UNKNOWN lane state."
                )

        note_console = ("_N_" + "_N_".join(notes)) if notes else ""
        self._emit_console_echo(
            title="Pending SAVE_CONFIG Reminder",
            kind="warning" if blocked_reasons else "info",
            msg=(
                "Unsaved configuration changes in memory: %s.%s_N_"
                "Click 'Save & Restart Klipper Now' in the prompt (or run SAVE_CONFIG), then double-click "
                "sync_from_pi.cmd on Windows to back up reference/printer.cfg to GitHub."
                % (summary, note_console)
            ),
            from_command=from_command,
        )
        self._set_display_if_free("SAVE_CONFIG pending (see Mainsail)", from_command=from_command)

        prompt = [
            "action:prompt_begin Pending SAVE_CONFIG Reminder",
            "action:prompt_text Unsaved changes in memory: %s" % (summary,),
        ]
        for n_line in notes:
            prompt.append("action:prompt_text %s" % (n_line,))
        prompt.extend(
            [
                "action:prompt_text Saving restarts Klipper (~5-10s) and excludes transient 'bed_mesh %s'. Run sync_from_pi.cmd on Windows afterward."
                % (self._resolve_transient_mesh_name(),),
                "action:prompt_button_group_start",
                "action:prompt_button Save & Restart Klipper Now|_SAVE_GUARD_EXEC ACTION=SAVE_NOW|primary",
                "action:prompt_button Remind After Next Print|_SAVE_GUARD_EXEC ACTION=DISMISS|secondary",
                "action:prompt_button_group_end",
                "action:prompt_footer_button Dismiss|_SAVE_GUARD_EXEC ACTION=DISMISS|secondary",
                "action:prompt_show",
            ]
        )
        self._send_prompt_lines(prompt)

    def _should_strip_transient_bed_mesh(self):
        """Return `(True, profile_name)` if the transient adaptive `bed_mesh` profile (e.g. `'ratos'`,
        NOT a `compensation` mesh) currently exists in `printer.bed_mesh.profiles` and should be removed
        immediately prior to `SAVE_CONFIG`."""
        mesh_name = self._resolve_transient_mesh_name()
        bm_obj = self.printer.lookup_object("bed_mesh", None)
        if bm_obj is None:
            return (False, mesh_name)
        st = bm_obj.get_status(self.reactor.monotonic())
        profiles = st.get("profiles") or {}
        if mesh_name not in profiles:
            return (False, mesh_name)
        p_info = profiles.get(mesh_name) or {}
        mp = p_info.get("mesh_params") or {}
        if str(mp.get("ratos_mesh_kind", "")).strip().lower() == "compensation":
            return (False, mesh_name)
        return (True, mesh_name)

    def _execute_save_config(self, source="auto", from_command=True):
        """Strip transient `bed_mesh ratos` if present, remind the user to run `sync_from_pi.cmd`,
        and execute `SAVE_CONFIG` cleanly."""
        if self.printer.is_shutdown():
            return

        self._close_prompt()
        self._cancel_all_timers()
        self.auto_save_armed = False
        self.state = "saving"

        meaningful, _ = self.classify_pending_items()
        summary = self.format_meaningful_summary(meaningful)

        script_lines = []
        strip_mesh, mesh_name = self._should_strip_transient_bed_mesh()
        if strip_mesh:
            self._dbg(11, "Stripping transient bed_mesh profile '%s' right before SAVE_CONFIG." % (mesh_name,))
            script_lines.append('BED_MESH_PROFILE REMOVE="%s"' % (mesh_name,))

        self.gcode.respond_info(
            "SaveGuard (%s): Saving [%s] to printer.cfg and restarting Klipper... "
            "Reminder: double-click sync_from_pi.cmd on Windows once Klipper is back online to back up reference/printer.cfg to GitHub."
            % (source, summary)
        )
        self._dbg(12, "Executing SAVE_CONFIG (source=%s, saved=%s)" % (source, sorted(meaningful.keys())))
        script_lines.append("SAVE_CONFIG")
        self._emit_gcode("\n".join(script_lines), from_command=from_command)


def load_config(config):
    """Klipper `[save_guard]` module entry point."""
    return SaveGuard(config)
