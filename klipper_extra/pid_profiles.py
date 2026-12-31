# Multi-Profile Runtime Hotend PID Tuning & Weighted Nearest-Neighbor Selector
# for V-Core 3.1 (400) + Phaetus Rapido UHF + RatOS 2.1.3 + 4-Feeder ROME.
#
# Symlinked into ~/klipper/klippy/extras/pid_profiles.py by ~/rome/install.sh
# and instantiated via [pid_profiles] in printer_custom/customtuning.cfg.

import configparser
import datetime
import importlib
import logging
import math
import os
import re

from . import heaters
from . import pid_calibrate

# -----------------------------------------------------------------------------------------------------------------------------
# Diagnostic Default Flag (also toggleable live via `PID_PROFILE_DEBUG ENABLE=0|1`)
# -----------------------------------------------------------------------------------------------------------------------------
DEBUG_pid_profiles = True

PROFILE_KEY_PREFIX = "pid_prof_"
SCHEMA_VERSION = 1


class PIDProfiles:
    """Klipper [pid_profiles] extra providing:
      - Lock-safe, bumpless in-memory ControlPID gain switching on [extruder]
      - Direct ControlAutoTune calibration at realistic Z=5.0 mm part-fan airflow without
        polluting Klipper's pending SAVE_CONFIG state or requiring firmware restarts
      - Atomic single-line-per-profile persistence (`pid_prof_<slug>`) in ratos-variables.cfg
      - Weighted 4D `(F_eff, T_ext, T_chm, T_bed)` nearest-neighbor matching with automatic
        `[fan] off_below` clamping and 3D thermal fallback when `FAN_PCT` is omitted
      - Gated RatOS 2.1.3 START_PRINT / 4-feeder ROME toolchange lifecycle hooks (`toolchange_armed`)."""

    def __init__(self, config):
        """Initialize [pid_profiles] configuration parameters, state caches, G-code commands,
        and Klipper connect event hook.
        Expected machine state: Klipper config load phase.
        Side effects: Registers G-code commands and klippy:connect handler."""
        self.config = config
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object("gcode")

        self.heater_name = config.get("heater", "extruder")
        self.tool_count = config.getint("tool_count", 4, minval=1, maxval=16)
        self.switch_on_toolchange = config.getboolean("switch_on_toolchange", True)
        self.debug_enabled = config.getboolean("debug", DEBUG_pid_profiles)

        # Normalized weighted Euclidean distance weights & characteristic scales
        self.weight_fan = config.getfloat("weight_fan", 1.00, minval=0.0)
        self.weight_ext = config.getfloat("weight_extruder", 0.85, minval=0.0)
        self.weight_chm = config.getfloat("weight_chamber", 0.35, minval=0.0)
        self.weight_bed = config.getfloat("weight_bed", 0.15, minval=0.0)

        self.scale_fan = config.getfloat("scale_fan", 25.0, above=0.0)
        self.scale_ext = config.getfloat("scale_extruder", 20.0, above=0.0)
        self.scale_chm = config.getfloat("scale_chamber", 15.0, above=0.0)
        self.scale_bed = config.getfloat("scale_bed", 30.0, above=0.0)

        # Calibration defaults
        self.cal_x = config.getfloat("calibrate_x", 200.0)
        self.cal_y = config.getfloat("calibrate_y", 200.0)
        self.cal_park_z = config.getfloat("calibrate_park_z", 15.0, above=1.0)
        self.cal_tune_z = config.getfloat("calibrate_z", 5.0, minval=1.0, maxval=50.0)

        # Read `[fan] off_below` if present so sub-threshold fan speeds map to 0% physical airflow
        self.fan_off_below_pct = 0.0
        if config.has_section("fan"):
            fan_cfg = config.getsection("fan")
            self.fan_off_below_pct = fan_cfg.getfloat("off_below", 0.0, minval=0.0, maxval=1.0) * 100.0

        # Runtime object references populated on klippy:connect
        self.pheaters = None
        self.heater = None
        self.toolhead = None
        self.print_stats = None

        # Active & baseline PID state (user-facing unscaled Klipper values, i.e. ControlPID * 255.0)
        self.baseline_pid = (0.0, 0.0, 0.0)
        self.active_profile = "baseline"
        self.active_kp = 0.0
        self.active_ki = 0.0
        self.active_kd = 0.0

        # Per-print cached 4-tool slicer parameters and toolchange gate
        self.toolchange_armed = False
        self.print_session_active = False
        self.initial_tool = 0
        self.active_tool_index = 0
        self.print_tool_temps = []
        self.print_tool_fans = None  # None => FAN_PCT omitted (3D fallback); list[float] => 4D match
        self.print_bed_temp = 0.0
        self.print_chm_temp = 25.0
        self.print_chm_source = "ambient"

        self._register_commands()
        self.printer.register_event_handler("klippy:connect", self._handle_connect)

    # -------------------------------------------------------------------------------------------------------------------------
    # Diagnostics, Error Reporting & Moonraker/Jinja Status
    # -------------------------------------------------------------------------------------------------------------------------
    def _dbg(self, step_num, message):
        """Emit a sequentially numbered `[PID-DBG-xx]` message when debug_enabled is True.
        Expected machine state: Any.
        Side effects: Writes to Mainsail console via gcode.respond_info and klippy.log."""
        if self.debug_enabled:
            prefix = "[PID-DBG-%02d] %s" % (int(step_num), str(message))
            logging.info(prefix)
            self.gcode.respond_info(prefix)

    def report_error(self, message):
        """Emit an unwrapped fault message so errors are always visible regardless of debug_enabled.
        Expected machine state: Any.
        Side effects: Writes unwrapped error line to Mainsail console and klippy.log."""
        text = "!! PID_PROFILES ERROR: " + str(message)
        logging.error(text)
        self.gcode.respond_info(text)

    def get_status(self, eventtime):
        """Return live module state for Klipper Jinja (`printer.pid_profiles`) and Moonraker subscriptions.
        Expected machine state: Any (called asynchronously by Moonraker/Jinja; lock-free O(1)).
        Parameters: eventtime (float monotonic reactor timestamp).
        Side effects: None."""
        return {
            "active_profile": self.active_profile,
            "kp": round(self.active_kp, 3),
            "ki": round(self.active_ki, 3),
            "kd": round(self.active_kd, 3),
            "baseline_pid": [round(v, 3) for v in self.baseline_pid],
            "profile_count": len(self.get_saved_profiles()),
            "toolchange_armed": bool(self.toolchange_armed),
            "switch_on_toolchange": bool(self.switch_on_toolchange),
            "debug_enabled": bool(self.debug_enabled),
        }

    # -------------------------------------------------------------------------------------------------------------------------
    # Lifecycle & ControlPID Register Management
    # -------------------------------------------------------------------------------------------------------------------------
    def _handle_connect(self):
        """Resolve Klipper heaters/toolhead/print_stats objects and snapshot printer.cfg baseline PID.
        Expected machine state: klippy:connect event.
        Side effects: Populates self.heater, self.baseline_pid, and active_* fields."""
        self.pheaters = self.printer.lookup_object("heaters")
        self.heater = self.pheaters.lookup_heater(self.heater_name)
        self.toolhead = self.printer.lookup_object("toolhead", None)
        self.print_stats = self.printer.lookup_object("print_stats", None)

        ctrl = self.heater.control
        if not self._is_valid_pid_control(ctrl):
            raise self.printer.config_error(
                "[pid_profiles] Target heater '%s' must use 'control: pid' (found %s)."
                % (self.heater_name, type(ctrl).__name__)
            )

        with self.heater.lock:
            kp0 = float(ctrl.Kp) * heaters.PID_PARAM_BASE
            ki0 = float(ctrl.Ki) * heaters.PID_PARAM_BASE
            kd0 = float(ctrl.Kd) * heaters.PID_PARAM_BASE

        self.baseline_pid = (kp0, ki0, kd0)
        self.active_profile = "baseline"
        self.active_kp, self.active_ki, self.active_kd = kp0, ki0, kd0

        # Register direct console names only when not wrapped by UI [gcode_macro] entries in customtuning.cfg
        if self.printer.lookup_object("gcode_macro PID_PROFILE_STATUS", None) is None:
            self.gcode.register_command(
                "PID_PROFILE_STATUS",
                self.cmd_PID_PROFILE_STATUS,
                desc="Inspect live ControlPID registers, active PID profile, baseline, and cached print vectors",
            )
        if self.printer.lookup_object("gcode_macro LIST_PID_PROFILES", None) is None:
            self.gcode.register_command(
                "LIST_PID_PROFILES",
                self.cmd_LIST_PID_PROFILES,
                desc="List saved PID profiles in ratos-variables.cfg and preview nearest-neighbor distance scores",
            )

        profiles = self.get_saved_profiles()
        self._dbg(
            1,
            "Connected to heater='%s' | baseline=(Kp=%.3f, Ki=%.3f, Kd=%.3f) | fan_off_below=%.1f%% | saved_profiles=%d"
            % (self.heater_name, kp0, ki0, kd0, self.fan_off_below_pct, len(profiles)),
        )

    def _is_valid_pid_control(self, ctrl):
        """Verify heater.control is a Klipper ControlPID instance (or compatible PID control object)
        and NOT an active ControlAutoTune relay controller.
        Expected machine state: Any.
        Side effects: None."""
        if ctrl is None or isinstance(ctrl, pid_calibrate.ControlAutoTune):
            return False
        if isinstance(ctrl, heaters.ControlPID):
            return True
        required = ("Kp", "Ki", "Kd", "temp_integ_max", "prev_temp_integ", "heater_max_power")
        return all(hasattr(ctrl, attr) for attr in required)

    def apply_pid_gains(self, kp, ki, kd, profile_name, reason=""):
        """Mutate heater.control (ControlPID) in-place under `with heater.lock:` with bumpless
        integral rescaling so steady-state PWM output `co` has zero step discontinuity.
        Expected machine state: Idle or printing (not actively inside ControlAutoTune).
        Parameters:
          kp, ki, kd (float): User-scaled Klipper PID gains (pre-division by PID_PARAM_BASE=255).
          profile_name (str): Active profile identifier ('baseline' or saved slug).
          reason (str): Diagnostic caller tag.
        Side effects: Mutates ControlPID Kp, Ki, Kd, temp_integ_max, prev_temp_integ."""
        kp_f = float(kp)
        ki_f = float(ki)
        kd_f = float(kd)
        if kp_f <= 0.0 or ki_f < 0.0 or kd_f < 0.0:
            self.report_error("Refusing invalid PID gains (Kp=%.3f, Ki=%.3f, Kd=%.3f)." % (kp_f, ki_f, kd_f))
            raise self.printer.command_error("Invalid PID gains (Kp must be > 0, Ki/Kd >= 0).")

        ctrl = self.heater.control
        if not self._is_valid_pid_control(ctrl):
            self.report_error(
                "Heater '%s' control is currently '%s' (not ControlPID); cannot apply profile '%s'."
                % (self.heater_name, type(ctrl).__name__, profile_name)
            )
            raise self.printer.command_error("Heater control is not ControlPID.")

        with self.heater.lock:
            old_kp = float(ctrl.Kp) * heaters.PID_PARAM_BASE
            old_ki = float(ctrl.Ki) * heaters.PID_PARAM_BASE
            old_kd = float(ctrl.Kd) * heaters.PID_PARAM_BASE
            old_i_pwm = float(ctrl.Ki) * float(ctrl.prev_temp_integ)

            ctrl.Kp = kp_f / heaters.PID_PARAM_BASE
            ctrl.Ki = ki_f / heaters.PID_PARAM_BASE
            ctrl.Kd = kd_f / heaters.PID_PARAM_BASE
            ctrl.temp_integ_max = (float(ctrl.heater_max_power) / ctrl.Ki) if ctrl.Ki > 0.0 else 0.0

            target_temp = float(getattr(self.heater, "target_temp", 0.0) or 0.0)
            if target_temp > 0.0 and ctrl.Ki > 0.0:
                ctrl.prev_temp_integ = max(0.0, min(ctrl.temp_integ_max, old_i_pwm / ctrl.Ki))
            else:
                ctrl.prev_temp_integ = 0.0

            new_integ = float(ctrl.prev_temp_integ)
            new_integ_max = float(ctrl.temp_integ_max)

        self.active_profile = str(profile_name)
        self.active_kp, self.active_ki, self.active_kd = kp_f, ki_f, kd_f

        self._dbg(
            2,
            "Applied '%s' (%s): (%.3f, %.3f, %.3f) -> (%.3f, %.3f, %.3f) | target=%.1fC | i_pwm=%.4f | integ=%.3f/%.3f"
            % (
                profile_name,
                reason or "direct",
                old_kp,
                old_ki,
                old_kd,
                kp_f,
                ki_f,
                kd_f,
                target_temp,
                old_i_pwm,
                new_integ,
                new_integ_max,
            ),
        )

    # -------------------------------------------------------------------------------------------------------------------------
    # Storage & Atomic Persistence in ratos-variables.cfg (`save_variables`)
    # -------------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def sanitize_slug(raw_name):
        """Sanitize a profile name strictly to `[a-z0-9_]` (guaranteed free of `%` for ConfigParser).
        Expected machine state: Any.
        Side effects: None."""
        cleaned = re.sub(r"[^a-z0-9_]+", "_", str(raw_name or "").strip().lower()).strip("_")
        if cleaned.startswith(PROFILE_KEY_PREFIX):
            cleaned = cleaned[len(PROFILE_KEY_PREFIX) :]
        return cleaned

    def build_auto_slug(self, ext_temp, bed_temp, chm_temp, fan_pct):
        """Construct a deterministic `%`-free slug from target thermal/fan coordinates.
        Expected machine state: Any.
        Side effects: None."""
        return "t%d_b%d_c%d_f%d" % (
            int(round(float(ext_temp))),
            int(round(float(bed_temp))),
            int(round(float(chm_temp))),
            int(round(float(fan_pct))),
        )

    def resolve_profile_slug(self, raw_profile, ext_temp, bed_temp, chm_temp, fan_pct):
        """Return explicit sanitized slug or deterministic auto-generated slug when empty/'auto'."""
        raw = str(raw_profile or "").strip()
        if not raw or raw.lower() == "auto":
            return self.build_auto_slug(ext_temp, bed_temp, chm_temp, fan_pct)
        slug = self.sanitize_slug(raw)
        if not slug:
            raise self.printer.command_error("Invalid PROFILE name '%s' (must contain alphanumeric chars)." % (raw,))
        return slug

    def get_saved_profiles(self):
        """Read all valid `pid_prof_<slug>` records for `self.heater_name` from `save_variables`.
        Expected machine state: Any (returns empty dict if `[save_variables]` is absent or empty).
        Side effects: None."""
        save_vars = self.printer.lookup_object("save_variables", None)
        if save_vars is None:
            return {}
        all_vars = getattr(save_vars, "allVariables", None) or {}
        out = {}
        for var_key, val in all_vars.items():
            if not isinstance(var_key, str) or not var_key.startswith(PROFILE_KEY_PREFIX):
                continue
            if not isinstance(val, dict):
                continue
            rec_heater = str(val.get("heater", "extruder"))
            if rec_heater != self.heater_name:
                continue
            try:
                slug = var_key[len(PROFILE_KEY_PREFIX) :]
                out[slug] = {
                    "v": int(val.get("v", SCHEMA_VERSION)),
                    "name": str(val.get("name", slug)),
                    "heater": rec_heater,
                    "ext": float(val["ext"]),
                    "bed": float(val.get("bed", 0.0)),
                    "chm": float(val.get("chm", 25.0)),
                    "fan": float(val.get("fan", 0.0)),
                    "kp": float(val["kp"]),
                    "ki": float(val["ki"]),
                    "kd": float(val["kd"]),
                    "updated": str(val.get("updated", "")),
                }
            except (KeyError, TypeError, ValueError):
                logging.warning("PIDProfiles: Ignoring malformed variable '%s' in ratos-variables.cfg", var_key)
        return out

    def _atomic_update_save_variables(self, mutator_fn):
        """Atomically update `ratos-variables.cfg` via temp file + `os.replace()` using Klipper's
        exact `configparser.ConfigParser()` format, then call `save_vars.loadVariables()` so
        in-memory `save_vars.allVariables` stays 100% synchronized.
        Expected machine state: Any (`[save_variables]` must be configured).
        Parameters: mutator_fn (callable mutating a shallow copy of `allVariables` dict).
        Side effects: Rewrites `save_vars.filename` atomically and reloads `save_vars.allVariables`."""
        save_vars = self.printer.lookup_object("save_variables", None)
        if save_vars is None:
            self.report_error("[save_variables] section is not configured; cannot persist PID profiles.")
            raise self.printer.command_error("[save_variables] is required to persist PID profiles.")

        newvars = dict(save_vars.allVariables)
        mutator_fn(newvars)

        varfile = configparser.ConfigParser()
        varfile.add_section("Variables")
        for name, val in sorted(newvars.items()):
            serialized = repr(val)
            if "%" in serialized:
                self.report_error("Refusing to write '%%' character into ConfigParser variable '%s'." % (name,))
                raise self.printer.command_error("Variable '%s' contains '%%' unsafe for ConfigParser." % (name,))
            varfile.set("Variables", name, serialized)

        target_file = save_vars.filename
        tmp_file = target_file + ".pid_tmp"
        try:
            with open(tmp_file, "w", encoding="utf-8", newline="\n") as f:
                varfile.write(f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_file, target_file)
        except Exception as e:
            if os.path.exists(tmp_file):
                try:
                    os.remove(tmp_file)
                except OSError:
                    pass
            self.report_error("Failed writing '%s': %s" % (target_file, e))
            raise self.printer.command_error("Unable to save PID profile to '%s'." % (target_file,))

        save_vars.loadVariables()

    def _save_profile_record(self, slug, ext_temp, bed_temp, chm_temp, fan_pct, kp, ki, kd):
        """Validate and atomically persist `pid_prof_<slug>` in `ratos-variables.cfg`."""
        clean_slug = self.sanitize_slug(slug)
        if not clean_slug:
            raise self.printer.command_error("Profile slug cannot be empty.")

        ts = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        record = {
            "bed": round(float(bed_temp), 1),
            "chm": round(float(chm_temp), 1),
            "ext": round(float(ext_temp), 1),
            "fan": round(max(0.0, min(100.0, float(fan_pct))), 1),
            "heater": str(self.heater_name),
            "kd": round(float(kd), 3),
            "ki": round(float(ki), 3),
            "kp": round(float(kp), 3),
            "name": clean_slug,
            "updated": ts,
            "v": SCHEMA_VERSION,
        }
        var_key = PROFILE_KEY_PREFIX + clean_slug

        def _put(d):
            d[var_key] = record

        self._atomic_update_save_variables(_put)
        self._dbg(12, "Saved '%s' -> %s" % (var_key, repr(record)))
        return record

    # -------------------------------------------------------------------------------------------------------------------------
    # Effective Airflow Clamping, Weighted 4D/3D Distance & Tool Index Normalization
    # -------------------------------------------------------------------------------------------------------------------------
    def effective_fan_pct(self, fan_pct):
        """Map requested fan percentage (0..100) to effective physical fan output after
        accounting for Klipper `[fan] off_below` (e.g. `off_below: 0.20` => `< 20%` is `0%`)."""
        clamped = max(0.0, min(100.0, float(fan_pct)))
        if 0.0 < clamped < self.fan_off_below_pct:
            return 0.0
        return clamped

    def compute_distance(self, profile_rec, ext_temp, fan_pct_or_none, bed_temp, chm_temp):
        """Compute normalized weighted Euclidean distance between `profile_rec` and target regime.
        When `fan_pct_or_none is None` (older sliced G-code omitting `FAN_PCT`), drops the fan term
        (`w_fan = 0.0`, 3D thermal projection) so legacy PLA/PETG/ASA files match their material
        regime without falsely assuming 0% fan."""
        p_ext = float(profile_rec["ext"])
        p_bed = float(profile_rec["bed"])
        p_chm = float(profile_rec["chm"])
        p_fan_eff = self.effective_fan_pct(profile_rec["fan"])

        d_ext_sq = self.weight_ext * (((float(ext_temp) - p_ext) / self.scale_ext) ** 2)
        d_chm_sq = self.weight_chm * (((float(chm_temp) - p_chm) / self.scale_chm) ** 2)
        d_bed_sq = self.weight_bed * (((float(bed_temp) - p_bed) / self.scale_bed) ** 2)

        if fan_pct_or_none is None:
            d_fan_sq = 0.0
        else:
            q_fan_eff = self.effective_fan_pct(fan_pct_or_none)
            d_fan_sq = self.weight_fan * (((q_fan_eff - p_fan_eff) / self.scale_fan) ** 2)

        return math.sqrt(d_fan_sq + d_ext_sq + d_chm_sq + d_bed_sq)

    def match_nearest_profile(self, ext_temp, fan_pct_or_none, bed_temp, chm_temp):
        """Find closest saved PID profile for `(ext_temp, fan_pct_or_none, bed_temp, chm_temp)`.
        Returns `(best_slug, best_rec, best_dist, ranked_list)` or `(None, None, None, [])` when
        0 profiles exist in `ratos-variables.cfg`."""
        profiles = self.get_saved_profiles()
        if not profiles:
            return (None, None, None, [])

        q_fan_eff = None if fan_pct_or_none is None else self.effective_fan_pct(fan_pct_or_none)
        ranked = []
        for slug, rec in profiles.items():
            dist = self.compute_distance(rec, ext_temp, fan_pct_or_none, bed_temp, chm_temp)
            fan_tie = 0.0 if q_fan_eff is None else abs(q_fan_eff - self.effective_fan_pct(rec["fan"]))
            ext_tie = abs(float(ext_temp) - float(rec["ext"]))
            ranked.append((dist, fan_tie, ext_tie, slug, rec))

        ranked.sort(key=lambda item: (round(item[0], 9), round(item[1], 6), round(item[2], 6), item[3]))
        best_dist, _, _, best_slug, best_rec = ranked[0]

        mode_str = "3D-no-fan" if fan_pct_or_none is None else ("4D fan_eff=%.1f%%" % (q_fan_eff,))
        self._dbg(
            4,
            "Matched '%s' (D=%.3f, %s) for target=(ext=%.1fC, bed=%.1fC, chm=%.1fC, fan=%s)"
            % (best_slug, best_dist, mode_str, ext_temp, bed_temp, chm_temp, fan_pct_or_none),
        )
        return (best_slug, best_rec, best_dist, ranked)

    def normalize_tool_index(self, tool=None, feeder=None, index_base=None):
        """Single authoritative normalizer converting either:
          - 0-based slicer tool index (`TOOL=0..tool_count-1`, default `INDEX_BASE=0`), OR
          - 1-based ROME feeder index (`FEEDER=1..tool_count`, or `TOOL=1..tool_count` with `INDEX_BASE=1`)
        into canonical 0-based tool index `0..self.tool_count - 1`.
        Raises `command_error` with an unwrapped error message on invalid/ambiguous indices."""
        if feeder is not None and tool is not None:
            self.report_error("Pass either TOOL (0-based) or FEEDER (1-based), not both.")
            raise self.printer.command_error("Ambiguous parameters: both TOOL and FEEDER specified.")

        if feeder is not None:
            f_idx = int(feeder)
            if f_idx < 1 or f_idx > self.tool_count:
                self.report_error(
                    "Invalid 1-based FEEDER=%d (expected 1..%d)." % (f_idx, self.tool_count)
                )
                raise self.printer.command_error("FEEDER out of range 1..%d." % (self.tool_count,))
            return f_idx - 1

        if tool is not None:
            base = 0 if index_base is None else int(index_base)
            if base not in (0, 1):
                self.report_error("Invalid INDEX_BASE=%s (must be 0 or 1)." % (index_base,))
                raise self.printer.command_error("INDEX_BASE must be 0 or 1.")
            t_val = int(tool)
            if base == 1:
                if t_val < 1 or t_val > self.tool_count:
                    self.report_error(
                        "Invalid 1-based TOOL=%d with INDEX_BASE=1 (expected 1..%d)." % (t_val, self.tool_count)
                    )
                    raise self.printer.command_error("TOOL out of range 1..%d." % (self.tool_count,))
                return t_val - 1
            if t_val < 0 or t_val >= self.tool_count:
                self.report_error(
                    "Invalid 0-based TOOL=%d (expected 0..%d, or use FEEDER=1..%d for 1-based ROME feeder)."
                    % (t_val, self.tool_count - 1, self.tool_count)
                )
                raise self.printer.command_error("TOOL out of range 0..%d." % (self.tool_count - 1,))
            return t_val

        return int(self.initial_tool)

    # -------------------------------------------------------------------------------------------------------------------------
    # Helpers for Live Sensor Queries & Comma-List Parsing
    # -------------------------------------------------------------------------------------------------------------------------
    def _get_print_state(self):
        if self.print_stats is not None:
            st = self.print_stats.get_status(self.reactor.monotonic())
            return str(st.get("state", "standby")).lower()
        return "standby"

    def _read_live_bed_temp(self, prefer_target=True):
        try:
            bed = self.pheaters.lookup_heater("heater_bed")
            eventtime = self.reactor.monotonic()
            cur, target = bed.get_temp(eventtime)
            if prefer_target and target > 0.0:
                return float(target)
            return float(cur)
        except Exception:
            return 0.0

    def _read_live_chamber_temp(self, prefer_target=False):
        eventtime = self.reactor.monotonic()
        chm_heater = self.printer.lookup_object("heater_generic chamber_heater", None)
        if chm_heater is not None:
            cur, target = chm_heater.get_temp(eventtime)
            if prefer_target and target > 0.0:
                return (float(target), "chamber_heater target")
            return (float(cur), "live chamber_heater")
        chm_sensor = self.printer.lookup_object("temperature_sensor chamber", None)
        if chm_sensor is not None:
            st = chm_sensor.get_status(eventtime)
            if "temperature" in st:
                return (float(st["temperature"]), "live chamber sensor")
        return (25.0, "ambient fallback")

    def _parse_tool_vector(self, raw_csv, fallback_csv=None, default_val=220.0, clamp_bounds=None):
        """Parse a scalar or 4-element comma-separated slicer argument into a `self.tool_count`-length float list."""
        primary_tokens = [tok.strip() for tok in str(raw_csv or "").split(",")] if raw_csv is not None else []
        fallback_tokens = [tok.strip() for tok in str(fallback_csv or "").split(",")] if fallback_csv is not None else []

        def _parse_slot(tokens, idx):
            if not tokens:
                return None
            cand = tokens[idx] if idx < len(tokens) else tokens[0]
            if cand == "":
                return None
            try:
                val = float(cand)
                if clamp_bounds is not None:
                    val = max(clamp_bounds[0], min(clamp_bounds[1], val))
                return val
            except ValueError:
                return None

        vec = []
        for idx in range(self.tool_count):
            val = _parse_slot(primary_tokens, idx)
            if val is None:
                val = _parse_slot(fallback_tokens, idx)
            if val is None:
                val = float(default_val)
            vec.append(val)
        return vec

    # -------------------------------------------------------------------------------------------------------------------------
    # G-Code Command Registration & Handlers
    # -------------------------------------------------------------------------------------------------------------------------
    def _register_commands(self):
        self.gcode.register_command(
            "PID_PROFILE_DEBUG",
            self.cmd_PID_PROFILE_DEBUG,
            desc="Toggle or inspect [PID-DBG-xx] diagnostic output (ENABLE=0|1)",
        )
        self.gcode.register_command(
            "_PID_PROFILE_STATUS",
            self.cmd_PID_PROFILE_STATUS,
            desc="Inspect live ControlPID registers, active PID profile, baseline, and cached print vectors",
        )
        self.gcode.register_command(
            "_LIST_PID_PROFILES",
            self.cmd_LIST_PID_PROFILES,
            desc="List saved PID profiles in ratos-variables.cfg and preview nearest-neighbor distance scores",
        )
        self.gcode.register_command(
            "PID_PROFILE_INIT_PRINT",
            self.cmd_PID_PROFILE_INIT_PRINT,
            desc="Capture START_PRINT thermal/fan vectors, disarm toolchange switching, and apply baseline PID for probing",
        )
        self.gcode.register_command(
            "PID_PROFILE_APPLY_TOOL",
            self.cmd_PID_PROFILE_APPLY_TOOL,
            desc="Apply nearest-neighbor PID profile for active tool/feeder (arms toolchange switching when ARM=1)",
        )
        self.gcode.register_command(
            "PID_PROFILE_RESET",
            self.cmd_PID_PROFILE_RESET,
            desc="Disarm per-print toolchange PID switching and bumplessly restore printer.cfg baseline PID",
        )
        self.gcode.register_command(
            "SELECT_PID_PROFILE",
            self.cmd_SELECT_PID_PROFILE,
            desc="Manually activate an explicit PROFILE=<slug> or nearest-neighbor match for specified thermal/fan coords",
        )
        self.gcode.register_command(
            "SAVE_PID_PROFILE",
            self.cmd_SAVE_PID_PROFILE,
            desc="Manually save or import a PID profile into ratos-variables.cfg without running autotune",
        )
        self.gcode.register_command(
            "DELETE_PID_PROFILE",
            self.cmd_DELETE_PID_PROFILE,
            desc="Atomically delete a saved PID profile from ratos-variables.cfg",
        )
        self.gcode.register_command(
            "CALIBRATE_PID_PROFILE",
            self.cmd_CALIBRATE_PID_PROFILE,
            desc="Stabilize bed/chamber, run direct ControlAutoTune at Z=5mm with part fan, and save to ratos-variables.cfg",
        )

    def cmd_PID_PROFILE_DEBUG(self, gcmd):
        """G-code `PID_PROFILE_DEBUG [ENABLE=0|1]`: toggle or query `[PID-DBG-xx]` console logging."""
        enable_raw = gcmd.get("ENABLE", None)
        if enable_raw is not None:
            self.debug_enabled = str(enable_raw).strip().lower() not in ("0", "false", "no", "off")
        self.gcode.respond_info("PID_PROFILE_DEBUG: debug_enabled=%s" % (self.debug_enabled,))

    def cmd_PID_PROFILE_STATUS(self, gcmd):
        """G-code `PID_PROFILE_STATUS [DEBUG=0|1]`: dump live `ControlPID` registers and session state."""
        dbg_raw = gcmd.get("DEBUG", None)
        if dbg_raw is not None:
            self.debug_enabled = str(dbg_raw).strip().lower() not in ("0", "false", "no", "off")

        ctrl = self.heater.control
        is_pid = self._is_valid_pid_control(ctrl)
        if is_pid:
            with self.heater.lock:
                live_kp = float(ctrl.Kp) * heaters.PID_PARAM_BASE
                live_ki = float(ctrl.Ki) * heaters.PID_PARAM_BASE
                live_kd = float(ctrl.Kd) * heaters.PID_PARAM_BASE
                integ = float(ctrl.prev_temp_integ)
                integ_max = float(ctrl.temp_integ_max)
                i_pwm = float(ctrl.Ki) * integ
                deriv = float(getattr(ctrl, "prev_temp_deriv", 0.0))
                target = float(getattr(self.heater, "target_temp", 0.0) or 0.0)
                cur_temp = float(getattr(self.heater, "smoothed_temp", 0.0) or 0.0)
        else:
            live_kp = live_ki = live_kd = integ = integ_max = i_pwm = deriv = target = cur_temp = 0.0

        profiles = self.get_saved_profiles()
        lines = [
            "=== PID_PROFILE_STATUS (%s) ===" % (self.heater_name,),
            "active_profile='%s' | saved_profiles=%d | debug_enabled=%s"
            % (self.active_profile, len(profiles), self.debug_enabled),
            "control_type=%s | live_PID=(Kp=%.3f, Ki=%.3f, Kd=%.3f) | baseline_PID=(Kp=%.3f, Ki=%.3f, Kd=%.3f)"
            % (
                type(ctrl).__name__,
                live_kp,
                live_ki,
                live_kd,
                self.baseline_pid[0],
                self.baseline_pid[1],
                self.baseline_pid[2],
            ),
            "temp=%.2fC / target=%.1fC | prev_temp_integ=%.3f / %.3f (i_pwm=%.3f) | prev_temp_deriv=%.3f"
            % (cur_temp, target, integ, integ_max, i_pwm, deriv),
            "print_session_active=%s | toolchange_armed=%s | switch_on_toolchange=%s | active_tool=T%d (Feeder %d)"
            % (
                self.print_session_active,
                self.toolchange_armed,
                self.switch_on_toolchange,
                self.active_tool_index,
                self.active_tool_index + 1,
            ),
            "cached_slicer=(temps=%s, fans=%s, bed=%.1fC, chm=%.1fC [%s]) | fan_off_below=%.1f%%"
            % (
                self.print_tool_temps if self.print_session_active else "none",
                self.print_tool_fans if self.print_session_active else "none",
                self.print_bed_temp,
                self.print_chm_temp,
                self.print_chm_source,
                self.fan_off_below_pct,
            ),
        ]
        self.gcode.respond_info("\n".join(lines))

    def cmd_LIST_PID_PROFILES(self, gcmd):
        """G-code `LIST_PID_PROFILES [EXTRUDER_TEMP=..] [FAN_PCT=..] [BED_TEMP=..] [CHAMBER_TEMP=..]`:
        display all saved `pid_prof_*` entries and preview nearest-neighbor distance scores."""
        profiles = self.get_saved_profiles()
        eventtime = self.reactor.monotonic()
        cur_ext, target_ext = self.heater.get_temp(eventtime)
        default_ext = target_ext if target_ext > 0.0 else (
            self.print_tool_temps[self.active_tool_index]
            if (self.print_session_active and self.print_tool_temps)
            else max(cur_ext, 215.0)
        )
        q_ext = gcmd.get_float("EXTRUDER_TEMP", default_ext)
        q_bed = gcmd.get_float(
            "BED_TEMP",
            self.print_bed_temp if self.print_session_active else self._read_live_bed_temp(prefer_target=True),
        )
        live_chm, _ = self._read_live_chamber_temp(prefer_target=True)
        q_chm = gcmd.get_float("CHAMBER_TEMP", self.print_chm_temp if self.print_session_active else live_chm)

        raw_fan = gcmd.get("FAN_PCT", None)
        if raw_fan is not None and str(raw_fan).strip() != "":
            q_fan = float(str(raw_fan).split(",")[0].strip())
        elif self.print_session_active and self.print_tool_fans is not None:
            q_fan = self.print_tool_fans[self.active_tool_index]
        else:
            fan_obj = self.printer.lookup_object("fan", None)
            q_fan = float(fan_obj.get_status(eventtime).get("speed", 0.0)) * 100.0 if fan_obj is not None else None

        lines = [
            "=== Saved Hotend PID Profiles (active='%s' | printer.cfg baseline: Kp=%.3f, Ki=%.3f, Kd=%.3f) ==="
            % (self.active_profile, self.baseline_pid[0], self.baseline_pid[1], self.baseline_pid[2])
        ]
        if not profiles:
            lines.append(
                "  (0 profiles saved in ratos-variables.cfg; using printer.cfg baseline PID. "
                "Run CALIBRATE_PID_LADDER or CALIBRATE_PID_CUSTOM to populate.)"
            )
            self.gcode.respond_info("\n".join(lines))
            return

        best_slug, _, best_dist, ranked = self.match_nearest_profile(q_ext, q_fan, q_bed, q_chm)
        for idx, (dist, _, _, slug, rec) in enumerate(ranked, start=1):
            marker = "*" if slug == best_slug else " "
            active_tag = " [ACTIVE]" if slug == self.active_profile else ""
            lines.append(
                " %s[%d] %-24s ext=%5.1fC  fan=%5.1f%% (eff %4.0f%%)  bed=%5.1fC  chm=%4.1fC | "
                "Kp=%6.3f Ki=%5.3f Kd=%6.3f | D=%.3f%s"
                % (
                    marker,
                    idx,
                    slug,
                    rec["ext"],
                    rec["fan"],
                    self.effective_fan_pct(rec["fan"]),
                    rec["bed"],
                    rec["chm"],
                    rec["kp"],
                    rec["ki"],
                    rec["kd"],
                    dist,
                    active_tag,
                )
            )

        fan_desc = "omitted->3D" if q_fan is None else ("%.1f%% (eff %.0f%%)" % (q_fan, self.effective_fan_pct(q_fan)))
        lines.append(
            "Preview query (ext=%.1fC, fan=%s, bed=%.1fC, chm=%.1fC) -> '%s' (D=%.3f)"
            % (q_ext, fan_desc, q_bed, q_chm, best_slug, best_dist)
        )
        self.gcode.respond_info("\n".join(lines))

    def cmd_PID_PROFILE_INIT_PRINT(self, gcmd):
        """G-code `PID_PROFILE_INIT_PRINT ...`: called from `_USER_START_PRINT`.
        Expected machine state: Start of `START_PRINT` before 150 C probing and heat soak.
        Side effects:
          - Caches 4-tool print temperatures (`EXTRUDER_OTHER_LAYER_TEMP`, fallback `EXTRUDER_TEMP`)
            and optional 4-tool `FAN_PCT`, `BED_TEMP`, and `CHAMBER_TEMP`
          - Disarms `self.toolchange_armed = False` so initial `LOAD_TOOL` before `PRIME_BLOB`
            does not trigger premature toolchange PID switching
          - Restores `printer.cfg` `baseline_pid` so 150 C probing and 0%-fan heat-up never overshoot."""
        raw_init_tool = gcmd.get("INITIAL_TOOL", gcmd.get("TOOL", None))
        init_idx = 0
        if raw_init_tool is not None and str(raw_init_tool).strip() != "":
            try:
                parsed_t = int(float(str(raw_init_tool).strip()))
                if 0 <= parsed_t < self.tool_count:
                    init_idx = parsed_t
            except ValueError:
                init_idx = 0

        raw_other_temp = gcmd.get("EXTRUDER_OTHER_LAYER_TEMP", None)
        raw_first_temp = gcmd.get("EXTRUDER_TEMP", None)
        self.print_tool_temps = self._parse_tool_vector(
            raw_other_temp,
            fallback_csv=raw_first_temp,
            default_val=220.0,
            clamp_bounds=(0.0, float(self.heater.max_temp)),
        )

        raw_fan = gcmd.get("FAN_PCT", None)
        if raw_fan is not None and str(raw_fan).strip() != "":
            self.print_tool_fans = self._parse_tool_vector(
                raw_fan,
                fallback_csv=None,
                default_val=0.0,
                clamp_bounds=(0.0, 100.0),
            )
        else:
            self.print_tool_fans = None

        raw_bed = str(gcmd.get("BED_TEMP", "")).split(",")[0].strip()
        if raw_bed != "":
            try:
                self.print_bed_temp = max(0.0, float(raw_bed))
            except ValueError:
                self.print_bed_temp = self._read_live_bed_temp(prefer_target=True)
        else:
            self.print_bed_temp = self._read_live_bed_temp(prefer_target=True)

        raw_chm = str(gcmd.get("CHAMBER_TEMP", "")).split(",")[0].strip()
        raw_start_chm = str(gcmd.get("START_CHAMBER_TEMP", "")).split(",")[0].strip()
        req_chm = 0.0
        for candidate in (raw_chm, raw_start_chm):
            if candidate != "":
                try:
                    req_chm = float(candidate)
                    break
                except ValueError:
                    pass
        if req_chm > 0.0:
            self.print_chm_temp = req_chm
            self.print_chm_source = "requested"
        else:
            self.print_chm_temp, self.print_chm_source = self._read_live_chamber_temp(prefer_target=False)

        self.initial_tool = init_idx
        self.active_tool_index = init_idx
        self.toolchange_armed = False
        self.print_session_active = True

        self.apply_pid_gains(
            self.baseline_pid[0],
            self.baseline_pid[1],
            self.baseline_pid[2],
            profile_name="baseline",
            reason="PID_PROFILE_INIT_PRINT",
        )
        self._dbg(
            3,
            "Initialized print session: initial_tool=T%d | temps=%s | fans=%s | bed=%.1fC | chm=%.1fC (%s) | toolchange_armed=False"
            % (
                self.initial_tool,
                self.print_tool_temps,
                self.print_tool_fans,
                self.print_bed_temp,
                self.print_chm_temp,
                self.print_chm_source,
            ),
        )

    def cmd_PID_PROFILE_APPLY_TOOL(self, gcmd):
        """G-code `PID_PROFILE_APPLY_TOOL [TOOL=0..3 | FEEDER=1..4] [INDEX_BASE=0|1] [ARM=0|1] [FROM_TOOLCHANGE=0|1]`:
        - Called from `_USER_END_START_PRINT` with `ARM=1` after `LOAD_TOOL` and `PRIME_BLOB` complete:
          sets `self.toolchange_armed = True` and activates the steady-state PID profile for `initial_tool`.
        - Called from `_EXTRUDER_SELECTED` (`rome.cfg`) with `FEEDER=<1..4> FROM_TOOLCHANGE=1`:
          only acts when `self.toolchange_armed and self.switch_on_toolchange` are both True."""
        from_tc = gcmd.get_int("FROM_TOOLCHANGE", 0) != 0
        arm = gcmd.get_int("ARM", 0) != 0
        quiet = gcmd.get_int("QUIET", 0) != 0

        if from_tc:
            if not self.toolchange_armed or not self.switch_on_toolchange:
                self._dbg(
                    5,
                    "Skipped toolchange PID hook (toolchange_armed=%s, switch_on_toolchange=%s)"
                    % (self.toolchange_armed, self.switch_on_toolchange),
                )
                return

        raw_tool = gcmd.get("TOOL", None)
        raw_feeder = gcmd.get("FEEDER", None)
        raw_base = gcmd.get("INDEX_BASE", None)

        # In ROME manual-filament mode (> tool_count), ignore toolchange switching cleanly
        if raw_feeder is not None:
            try:
                if int(raw_feeder) > self.tool_count:
                    self._dbg(5, "Manual filament feeder=%s (> tool_count=%d); keeping active PID." % (raw_feeder, self.tool_count))
                    return
            except ValueError:
                pass

        tool_arg = int(raw_tool) if (raw_tool is not None and str(raw_tool).strip() != "") else None
        feeder_arg = int(raw_feeder) if (raw_feeder is not None and str(raw_feeder).strip() != "") else None
        base_arg = int(raw_base) if (raw_base is not None and str(raw_base).strip() != "") else None

        tool_idx = self.normalize_tool_index(tool=tool_arg, feeder=feeder_arg, index_base=base_arg)
        self.active_tool_index = tool_idx

        if arm:
            self.toolchange_armed = True
            # Refresh live chamber reading if print requested 0 chamber temp and printer just finished heat soaking
            if self.print_session_active and self.print_chm_source != "requested":
                self.print_chm_temp, self.print_chm_source = self._read_live_chamber_temp(prefer_target=False)

        if self.print_session_active and len(self.print_tool_temps) > tool_idx:
            ext_temp = self.print_tool_temps[tool_idx]
            fan_pct = self.print_tool_fans[tool_idx] if self.print_tool_fans is not None else None
            bed_temp = self.print_bed_temp
            chm_temp = self.print_chm_temp
        else:
            eventtime = self.reactor.monotonic()
            cur_ext, target_ext = self.heater.get_temp(eventtime)
            ext_temp = target_ext if target_ext > 0.0 else cur_ext
            fan_obj = self.printer.lookup_object("fan", None)
            fan_pct = float(fan_obj.get_status(eventtime).get("speed", 0.0)) * 100.0 if fan_obj is not None else None
            bed_temp = self._read_live_bed_temp(prefer_target=True)
            chm_temp, _ = self._read_live_chamber_temp(prefer_target=True)

        best_slug, best_rec, best_dist, _ = self.match_nearest_profile(ext_temp, fan_pct, bed_temp, chm_temp)
        if best_slug is None:
            if self.active_profile != "baseline":
                self.apply_pid_gains(
                    self.baseline_pid[0],
                    self.baseline_pid[1],
                    self.baseline_pid[2],
                    profile_name="baseline",
                    reason="0-profiles-fallback",
                )
            if arm and not quiet:
                self.gcode.respond_info(
                    "PID Profiles: 0 saved profiles in ratos-variables.cfg; using printer.cfg baseline "
                    "(Kp=%.3f, Ki=%.3f, Kd=%.3f)." % self.baseline_pid
                )
            return

        already_active = (best_slug == self.active_profile)
        if already_active and from_tc and not arm:
            self._dbg(5, "Tool T%d (Feeder %d) already matches active profile '%s'; no-op." % (tool_idx, tool_idx + 1, best_slug))
            return

        self.apply_pid_gains(
            best_rec["kp"],
            best_rec["ki"],
            best_rec["kd"],
            profile_name=best_slug,
            reason="START_PRINT_END" if arm else ("TOOLCHANGE_T%d" % (tool_idx,)),
        )
        self._dbg(
            5,
            "Activated profile '%s' for T%d (Feeder %d) | armed=%s | D=%.3f"
            % (best_slug, tool_idx, tool_idx + 1, self.toolchange_armed, best_dist),
        )

        if not quiet:
            d_ext = ext_temp - best_rec["ext"]
            d_bed = bed_temp - best_rec["bed"]
            d_chm = chm_temp - best_rec["chm"]
            if fan_pct is None:
                fan_str = "fan=omitted(3D)"
            else:
                d_fan = self.effective_fan_pct(fan_pct) - self.effective_fan_pct(best_rec["fan"])
                fan_str = "fan=%.0f%% (delta %+.0f%%)" % (fan_pct, d_fan)
            self.gcode.respond_info(
                "PID Profile [T%d/F%d]: '%s' (Kp=%.3f, Ki=%.3f, Kd=%.3f | D=%.2f | ext=%.0fC [%+.0fC], %s, bed=%.0fC [%+.0fC], chm=%.0fC [%+.0fC])"
                % (
                    tool_idx,
                    tool_idx + 1,
                    best_slug,
                    best_rec["kp"],
                    best_rec["ki"],
                    best_rec["kd"],
                    best_dist,
                    ext_temp,
                    d_ext,
                    fan_str,
                    bed_temp,
                    d_bed,
                    chm_temp,
                    d_chm,
                )
            )

    def cmd_PID_PROFILE_RESET(self, gcmd):
        """G-code `PID_PROFILE_RESET [QUIET=0|1]`: disarm per-print switching and restore `printer.cfg` baseline PID."""
        quiet = gcmd.get_int("QUIET", 0) != 0
        self.toolchange_armed = False
        self.print_session_active = False
        self.print_tool_temps = []
        self.print_tool_fans = None

        self.apply_pid_gains(
            self.baseline_pid[0],
            self.baseline_pid[1],
            self.baseline_pid[2],
            profile_name="baseline",
            reason="PID_PROFILE_RESET",
        )
        self._dbg(6, "Disarmed toolchange PID switching and restored printer.cfg baseline PID.")
        if not quiet:
            self.gcode.respond_info(
                "PID Profiles: Restored printer.cfg baseline PID (Kp=%.3f, Ki=%.3f, Kd=%.3f)." % self.baseline_pid
            )

    def cmd_SELECT_PID_PROFILE(self, gcmd):
        """G-code `SELECT_PID_PROFILE [PROFILE=<slug>] [EXTRUDER_TEMP=..] [FAN_PCT=..] [BED_TEMP=..] [CHAMBER_TEMP=..]`:
        activate a named profile or nearest-neighbor match on demand."""
        quiet = gcmd.get_int("QUIET", 0) != 0
        explicit = gcmd.get("PROFILE", None)
        profiles = self.get_saved_profiles()

        if explicit is not None and str(explicit).strip() != "" and str(explicit).strip().lower() != "auto":
            raw_name = str(explicit).strip()
            if raw_name.lower() == "baseline":
                self.cmd_PID_PROFILE_RESET(gcmd)
                return
            slug = self.sanitize_slug(raw_name)
            if slug not in profiles:
                self.report_error("Saved PID profile '%s' not found in ratos-variables.cfg." % (slug,))
                raise gcmd.error("Unknown PID profile '%s'." % (slug,))
            rec = profiles[slug]
            self.apply_pid_gains(rec["kp"], rec["ki"], rec["kd"], profile_name=slug, reason="SELECT_PID_PROFILE")
            if not quiet:
                self.gcode.respond_info(
                    "PID Profiles: Activated '%s' (Kp=%.3f, Ki=%.3f, Kd=%.3f)."
                    % (slug, rec["kp"], rec["ki"], rec["kd"])
                )
            return

        eventtime = self.reactor.monotonic()
        cur_ext, target_ext = self.heater.get_temp(eventtime)
        ext_temp = gcmd.get_float("EXTRUDER_TEMP", target_ext if target_ext > 0.0 else max(cur_ext, 215.0))
        bed_temp = gcmd.get_float("BED_TEMP", self._read_live_bed_temp(prefer_target=True))
        live_chm, _ = self._read_live_chamber_temp(prefer_target=True)
        chm_temp = gcmd.get_float("CHAMBER_TEMP", live_chm)

        raw_fan = gcmd.get("FAN_PCT", None)
        fan_pct = float(str(raw_fan).split(",")[0].strip()) if (raw_fan is not None and str(raw_fan).strip() != "") else None

        best_slug, best_rec, best_dist, _ = self.match_nearest_profile(ext_temp, fan_pct, bed_temp, chm_temp)
        if best_slug is None:
            self.apply_pid_gains(
                self.baseline_pid[0],
                self.baseline_pid[1],
                self.baseline_pid[2],
                profile_name="baseline",
                reason="SELECT_PID_PROFILE_EMPTY",
            )
            if not quiet:
                self.gcode.respond_info(
                    "PID Profiles: No saved profiles yet; keeping printer.cfg baseline (Kp=%.3f, Ki=%.3f, Kd=%.3f)."
                    % self.baseline_pid
                )
            return

        self.apply_pid_gains(
            best_rec["kp"],
            best_rec["ki"],
            best_rec["kd"],
            profile_name=best_slug,
            reason="SELECT_PID_PROFILE_AUTO",
        )
        if not quiet:
            self.gcode.respond_info(
                "PID Profiles: Selected '%s' (Kp=%.3f, Ki=%.3f, Kd=%.3f | D=%.3f)."
                % (best_slug, best_rec["kp"], best_rec["ki"], best_rec["kd"], best_dist)
            )

    def cmd_SAVE_PID_PROFILE(self, gcmd):
        """G-code `SAVE_PID_PROFILE PROFILE=<name> EXTRUDER_TEMP=.. BED_TEMP=.. CHAMBER_TEMP=.. FAN_PCT=.. KP=.. KI=.. KD=.. [APPLY=0|1]`:
        save or import known PID gains directly into `ratos-variables.cfg`."""
        ext_temp = gcmd.get_float("EXTRUDER_TEMP", above=0.0)
        bed_temp = gcmd.get_float("BED_TEMP", 0.0, minval=0.0)
        chm_temp = gcmd.get_float("CHAMBER_TEMP", 25.0, minval=0.0)
        fan_pct = gcmd.get_float("FAN_PCT", 0.0, minval=0.0, maxval=100.0)
        kp = gcmd.get_float("KP", above=0.0)
        ki = gcmd.get_float("KI", minval=0.0)
        kd = gcmd.get_float("KD", minval=0.0)
        apply_now = gcmd.get_int("APPLY", 0) != 0

        slug = self.resolve_profile_slug(gcmd.get("PROFILE", "auto"), ext_temp, bed_temp, chm_temp, fan_pct)
        rec = self._save_profile_record(slug, ext_temp, bed_temp, chm_temp, fan_pct, kp, ki, kd)
        if apply_now:
            self.apply_pid_gains(kp, ki, kd, profile_name=slug, reason="SAVE_PID_PROFILE")
        self.gcode.respond_info(
            "PID Profiles: Saved '%s' (ext=%.1fC, bed=%.1fC, chm=%.1fC, fan=%.1f%% -> Kp=%.3f, Ki=%.3f, Kd=%.3f)."
            % (slug, rec["ext"], rec["bed"], rec["chm"], rec["fan"], rec["kp"], rec["ki"], rec["kd"])
        )

    def cmd_DELETE_PID_PROFILE(self, gcmd):
        """G-code `DELETE_PID_PROFILE PROFILE=<slug>`: atomically delete `pid_prof_<slug>` from
        `ratos-variables.cfg` and refresh `save_vars.loadVariables()`. If the deleted profile was
        currently active, restores `printer.cfg` baseline PID."""
        raw_name = gcmd.get("PROFILE")
        slug = self.sanitize_slug(raw_name)
        var_key = PROFILE_KEY_PREFIX + slug
        profiles = self.get_saved_profiles()
        if slug not in profiles:
            self.report_error("PID profile '%s' does not exist in ratos-variables.cfg." % (slug,))
            raise gcmd.error("Unknown PID profile '%s'." % (slug,))

        def _remove(d):
            d.pop(var_key, None)

        self._atomic_update_save_variables(_remove)
        self._dbg(13, "Deleted '%s' from ratos-variables.cfg and refreshed SaveVariables." % (var_key,))

        if self.active_profile == slug:
            self.apply_pid_gains(
                self.baseline_pid[0],
                self.baseline_pid[1],
                self.baseline_pid[2],
                profile_name="baseline",
                reason="DELETE_PID_PROFILE",
            )
        self.gcode.respond_info("PID Profiles: Deleted '%s' from ratos-variables.cfg." % (slug,))

    # -------------------------------------------------------------------------------------------------------------------------
    # Direct ControlAutoTune Calibration Routine (`CALIBRATE_PID_PROFILE`)
    # -------------------------------------------------------------------------------------------------------------------------
    def _pause_with_temp_reports(self, duration_sec):
        """Yield to Klipper reactor in 1 s increments while streaming M105 updates to Mainsail."""
        if duration_sec <= 0.0:
            return
        if self.printer.get_start_args().get("debugoutput") is not None:
            return
        end_time = self.reactor.monotonic() + float(duration_sec)
        eventtime = self.reactor.monotonic()
        while not self.printer.is_shutdown() and eventtime < end_time:
            if self.toolhead is not None:
                self.toolhead.get_last_move_time()
            if hasattr(self.pheaters, "_get_temp"):
                self.gcode.respond_raw(self.pheaters._get_temp(eventtime))
            step = min(1.0, max(0.05, end_time - eventtime))
            eventtime = self.reactor.pause(eventtime + step)

    def _wait_for_chamber_with_plateau_guard(self, chm_heater, target_chm, tolerance, max_wait_sec):
        """Wait for `[heater_generic chamber_heater]` to reach `target_chm - tolerance`, or proceed
        cleanly with the actual stabilized chamber temperature if `max_wait_sec` (or a long thermal
        equilibrium plateau) is reached rather than hanging forever.
        Returns actual/target stabilized chamber temperature (float)."""
        if target_chm <= 0.0 or chm_heater is None:
            live_chm, _ = self._read_live_chamber_temp(prefer_target=False)
            return round(live_chm, 1)

        if self.printer.get_start_args().get("debugoutput") is not None:
            return float(target_chm)

        goal_min = max(0.0, float(target_chm) - float(tolerance))
        start_time = self.reactor.monotonic()
        eventtime = start_time
        cur_temp, _ = chm_heater.get_temp(eventtime)
        if cur_temp >= goal_min:
            return float(target_chm)

        self.gcode.respond_info(
            "PID Profiles: Waiting for chamber_heater >= %.1fC (target %.1fC, max_wait=%ds)..."
            % (goal_min, target_chm, int(max_wait_sec))
        )

        # Track 60-second temperature samples to detect genuine asymptotic equilibrium after >= 15 min
        history = [(start_time, float(cur_temp))]

        while not self.printer.is_shutdown():
            cur_temp, _ = chm_heater.get_temp(eventtime)
            if cur_temp >= goal_min:
                return float(target_chm)

            elapsed = eventtime - start_time
            if elapsed >= float(max_wait_sec):
                actual = round(float(cur_temp), 1)
                self.gcode.respond_info(
                    "PID Profiles: Chamber reached %.1fC after max_wait=%ds (target %.1fC); "
                    "recording actual stabilized chamber temp %.1fC and proceeding."
                    % (actual, int(max_wait_sec), target_chm, actual)
                )
                return actual

            if elapsed - (history[-1][0] - start_time) >= 60.0:
                history.append((eventtime, float(cur_temp)))
                # After >= 900 s (15 min) post-bed-stabilization, check 8-minute (480 s) temperature gain
                if elapsed >= 900.0:
                    anchor = None
                    for h_t, h_temp in reversed(history):
                        if (eventtime - h_t) >= 480.0:
                            anchor = h_temp
                            break
                    if anchor is not None and (float(cur_temp) - anchor) < 0.25:
                        actual = round(float(cur_temp), 1)
                        self.gcode.respond_info(
                            "PID Profiles: Chamber thermally plateaued at %.1fC (<0.25C rise over 8 min; target %.1fC); "
                            "recording actual chamber temp %.1fC and proceeding."
                            % (actual, target_chm, actual)
                        )
                        return actual

            if self.toolhead is not None:
                self.toolhead.get_last_move_time()
            if hasattr(self.pheaters, "_get_temp"):
                self.gcode.respond_raw(self.pheaters._get_temp(eventtime))
            eventtime = self.reactor.pause(eventtime + 1.0)

        return round(float(cur_temp), 1)

    def cmd_CALIBRATE_PID_PROFILE(self, gcmd):
        """G-code `CALIBRATE_PID_PROFILE EXTRUDER_TEMP=265 BED_TEMP=110 CHAMBER_TEMP=55 FAN_PCT=25
        [PROFILE=auto] [CHAMBER_TOLERANCE=2.0] [CHAMBER_MAX_WAIT=2700] [SOAK_SECONDS=30]
        [Z_HEIGHT=5.0] [KEEP_HEATERS=0] [FORCE=0]`:
        Expected machine state: Printer idle (`standby`/`complete`/`cancelled`) with unloaded clean nozzle.
        Side effects:
          1. Homes if needed, parks at `(200, 200, Z=15)`, heats bed + chamber concurrently
          2. Lowers to `(200, 200, Z=5.0)`, spins part fan to `FAN_PCT` (+5 s spin-up dwell)
          3. Runs direct `pid_calibrate.ControlAutoTune` without calling `configfile.set()`
          4. On normal completion only: saves `pid_prof_<slug>` in `ratos-variables.cfg` and activates gains
          5. In `finally`: restores `old_control`, sets `M106 S0`, lifts `Z=20`, and cools down (unless `KEEP_HEATERS=1`)."""
        state = self._get_print_state()
        if state in ("printing", "paused"):
            self.report_error("CALIBRATE_PID_PROFILE cannot run while print state is '%s'." % (state,))
            raise gcmd.error("Printer is busy ('%s')." % (state,))

        force = gcmd.get_int("FORCE", 0) != 0
        th_sensor = self.printer.lookup_object("filament_switch_sensor toolhead_filament_sensor", None)
        if th_sensor is not None and bool(th_sensor.runout_helper.filament_present) and not force:
            self.report_error(
                "Filament detected at toolhead_filament_sensor! Run ROME_UNLOAD_ALL (or pass FORCE=1) "
                "before stationary hotend PID calibration."
            )
            raise gcmd.error("Unload filament from toolhead before CALIBRATE_PID_PROFILE.")

        if not self._is_valid_pid_control(self.heater.control):
            self.report_error("Heater '%s' does not have an active ControlPID controller." % (self.heater_name,))
            raise gcmd.error("Heater '%s' is not using ControlPID." % (self.heater_name,))

        min_ext = max(float(self.heater.min_extrude_temp), 150.0)
        max_ext = float(self.heater.max_temp) - 5.0
        target_ext = gcmd.get_float("EXTRUDER_TEMP", 265.0, minval=min_ext, maxval=max_ext)
        target_bed = gcmd.get_float("BED_TEMP", 110.0, minval=0.0, maxval=125.0)
        target_chm = gcmd.get_float("CHAMBER_TEMP", 55.0, minval=0.0, maxval=65.0)
        fan_pct = gcmd.get_float("FAN_PCT", 25.0, minval=0.0, maxval=100.0)
        raw_profile = gcmd.get("PROFILE", "auto")
        chm_tol = gcmd.get_float("CHAMBER_TOLERANCE", 2.0, minval=0.2, maxval=15.0)
        chm_max_wait = gcmd.get_float("CHAMBER_MAX_WAIT", 2700.0, minval=0.0, maxval=10800.0)
        soak_seconds = gcmd.get_float("SOAK_SECONDS", 30.0, minval=0.0, maxval=1800.0)
        tune_z = gcmd.get_float("Z_HEIGHT", self.cal_tune_z, minval=1.5, maxval=50.0)
        keep_heaters = gcmd.get_int("KEEP_HEATERS", 0) != 0

        eff_fan = self.effective_fan_pct(fan_pct)
        if 0.0 < fan_pct < self.fan_off_below_pct:
            self.gcode.respond_info(
                "!! PID_PROFILES WARNING: Requested FAN_PCT=%.1f%% is below [fan] off_below (%.1f%%); "
                "Klipper will clamp physical fan output to 0%%!"
                % (fan_pct, self.fan_off_below_pct)
            )

        self._dbg(
            7,
            "Starting CALIBRATE_PID_PROFILE: ext=%.1fC, bed=%.1fC, chm=%.1fC, fan=%.1f%% (eff=%.1f%%), z=%.1fmm, keep_heaters=%s"
            % (target_ext, target_bed, target_chm, fan_pct, eff_fan, tune_z, keep_heaters),
        )

        # Cancel any post-print gradual cooldown and start concurrent bed + chamber heating
        self.gcode.run_script_from_command("UPDATE_DELAYED_GCODE ID=gradual_cooldown DURATION=0\nM106 S0")
        if float(getattr(self.heater, "target_temp", 0.0) or 0.0) < 5.0:
            self.pheaters.set_temperature(self.heater, 5.0, False)

        bed_heater = None
        if target_bed > 0.0:
            bed_heater = self.pheaters.lookup_heater("heater_bed")
            self.pheaters.set_temperature(bed_heater, target_bed, False)
        chm_heater = self.printer.lookup_object("heater_generic chamber_heater", None)
        if chm_heater is not None and target_chm > 0.0:
            self.pheaters.set_temperature(chm_heater, target_chm, False)

        # Home if needed and park at center Z=15 mm during thermal stabilization
        if self.printer.lookup_object("gcode_macro MAYBE_HOME", None) is not None:
            self.gcode.run_script_from_command("MAYBE_HOME")
        else:
            self.gcode.run_script_from_command("G28")

        self.gcode.run_script_from_command(
            "G90\nG0 Z%.2f F900\nG0 X%.2f Y%.2f F18000\nM400"
            % (self.cal_park_z, self.cal_x, self.cal_y)
        )

        if bed_heater is not None and target_bed > 0.0:
            self.gcode.respond_info("PID Profiles: Waiting for heater_bed to stabilize at %.1fC..." % (target_bed,))
            self.gcode.run_script_from_command(
                "TEMPERATURE_WAIT SENSOR=heater_bed MINIMUM=%.1f MAXIMUM=%.1f"
                % (max(0.0, target_bed - 1.0), target_bed + 5.0)
            )

        recorded_chm = self._wait_for_chamber_with_plateau_guard(
            chm_heater=chm_heater,
            target_chm=target_chm,
            tolerance=chm_tol,
            max_wait_sec=chm_max_wait,
        )

        if soak_seconds > 0.0 and (target_bed > 0.0 or target_chm > 0.0):
            self.gcode.respond_info(
                "PID Profiles: Settling thermal boundary layer for %.0fs before hotend relay autotune..."
                % (soak_seconds,)
            )
            self._pause_with_temp_reports(soak_seconds)

        self._dbg(
            8,
            "Thermal stabilization complete (bed_target=%.1fC, recorded_chamber=%.1fC)."
            % (target_bed, recorded_chm),
        )

        # Lower to Z=5.0 mm airflow measurement height and spin part fan to steady RPM
        fan_pwm = int(round(max(0.0, min(100.0, fan_pct)) * 255.0 / 100.0))
        self.gcode.run_script_from_command(
            "G90\nG0 X%.2f Y%.2f Z%.2f F900\nM106 S%d\nM400"
            % (self.cal_x, self.cal_y, tune_z, fan_pwm)
        )
        if fan_pwm > 0:
            self._pause_with_temp_reports(5.0)

        self._dbg(
            9,
            "Positioned at (%.1f, %.1f, Z=%.2f) with M106 S%d (%.1f%%); launching direct ControlAutoTune at %.1fC."
            % (self.cal_x, self.cal_y, tune_z, fan_pwm, fan_pct, target_ext),
        )
        self.gcode.respond_info(
            "PID Profiles: Running hotend ControlAutoTune at %.1fC (bed=%.1fC, chamber=%.1fC, fan=%.1f%%, Z=%.1fmm)..."
            % (target_ext, target_bed, recorded_chm, fan_pct, tune_z)
        )

        if self.toolhead is not None:
            self.toolhead.get_last_move_time()

        calibrate = pid_calibrate.ControlAutoTune(self.heater, target_ext)
        old_control = self.heater.set_control(calibrate)
        control_restored = False
        try:
            self.pheaters.set_temperature(self.heater, target_ext, True)
            if self.printer.is_shutdown() or calibrate.check_busy(0.0, 0.0, 0.0):
                raise gcmd.error("CALIBRATE_PID_PROFILE interrupted before oscillation cycles completed.")

            # Restore ControlPID BEFORE applying tuned gains so set_control's target_temp=0 reset
            # happens cleanly once and never inside finally after post-calibration target updates.
            self.heater.set_control(old_control)
            control_restored = True

            kp, ki, kd = calibrate.calc_final_pid()
            slug = self.resolve_profile_slug(raw_profile, target_ext, target_bed, recorded_chm, fan_pct)
            rec = self._save_profile_record(
                slug=slug,
                ext_temp=target_ext,
                bed_temp=target_bed,
                chm_temp=recorded_chm,
                fan_pct=fan_pct,
                kp=kp,
                ki=ki,
                kd=kd,
            )
            self.apply_pid_gains(kp, ki, kd, profile_name=slug, reason="CALIBRATE_PID_PROFILE")
            self._dbg(
                10,
                "ControlAutoTune complete for '%s': Kp=%.3f, Ki=%.3f, Kd=%.3f (SAVE_CONFIG untouched)."
                % (slug, kp, ki, kd),
            )
            self.gcode.respond_info(
                "PID Profiles: Saved & activated '%s' -> pid_Kp=%.3f pid_Ki=%.3f pid_Kd=%.3f "
                "(ext=%.1fC, bed=%.1fC, chm=%.1fC, fan=%.1f%% | printer.cfg baseline Kp=%.3f Ki=%.3f Kd=%.3f)."
                % (
                    slug,
                    rec["kp"],
                    rec["ki"],
                    rec["kd"],
                    rec["ext"],
                    rec["bed"],
                    rec["chm"],
                    rec["fan"],
                    self.baseline_pid[0],
                    self.baseline_pid[1],
                    self.baseline_pid[2],
                )
            )
        finally:
            if not control_restored:
                self.heater.set_control(old_control)
            if not self.printer.is_shutdown():
                try:
                    self.gcode.run_script_from_command("M106 S0\nG90\nG0 Z20.0 F900\nM400")
                    if keep_heaters and control_restored:
                        # Hold hotend at safe 150 C preheat while preserving bed & chamber targets for next ladder point
                        self.pheaters.set_temperature(self.heater, 150.0, False)
                    else:
                        if target_bed > 50.0 and self.printer.lookup_object("gcode_macro DELAYED_COOLDOWN", None) is not None:
                            self.pheaters.set_temperature(self.heater, 5.0, False)
                            self.gcode.run_script_from_command("DELAYED_COOLDOWN")
                        else:
                            self.gcode.run_script_from_command("TURN_OFF_HEATERS")
                            self.pheaters.set_temperature(self.heater, 5.0, False)
                    self._dbg(
                        11,
                        "Teardown complete (control_restored=%s, fan=0%%, Z=20mm, keep_heaters=%s)."
                        % (control_restored, keep_heaters and control_restored),
                    )
                except Exception:
                    logging.exception("PIDProfiles: Exception during CALIBRATE_PID_PROFILE teardown")


def _ensure_sibling_extra_symlinks():
    """Ensure sibling `rome/klipper_extra/*.py` modules (`rome.py`, `pid_profiles.py`, `save_guard.py`)
    are symlinked into `~/klipper/klippy/extras/` when deployed via Moonraker `[update_manager rome]`
    (`type: git_repo` runs `git pull` without executing `install.sh`).
    Expected machine state: Klipper config load phase (`load_config`).
    Side effects: Creates missing symlinks in `klippy/extras` and invalidates `importlib` finder caches."""
    heaters_file = getattr(heaters, "__file__", None)
    if not heaters_file:
        return
    klippy_extras_dir = os.path.dirname(os.path.abspath(heaters_file))
    rome_extras_dir = os.path.dirname(os.path.realpath(__file__))
    if not os.path.isdir(klippy_extras_dir) or not os.path.isdir(rome_extras_dir):
        return
    if os.path.abspath(klippy_extras_dir) == os.path.abspath(rome_extras_dir):
        return

    created_any = False
    for extra_name in ("rome.py", "pid_profiles.py", "save_guard.py"):
        src_path = os.path.join(rome_extras_dir, extra_name)
        dst_path = os.path.join(klippy_extras_dir, extra_name)
        if not os.path.isfile(src_path):
            continue
        if os.path.islink(dst_path) and not os.path.exists(dst_path):
            try:
                os.unlink(dst_path)
            except OSError:
                pass
        if not os.path.exists(dst_path) and not os.path.islink(dst_path):
            try:
                os.symlink(src_path, dst_path)
                created_any = True
                logging.info("PIDProfiles: Created missing Klipper extra symlink %s -> %s", dst_path, src_path)
            except OSError as err:
                logging.warning("PIDProfiles: Unable to symlink %s -> %s: %s", dst_path, src_path, err)

    if created_any:
        importlib.invalidate_caches()


def load_config(config):
    """Klipper `[pid_profiles]` entry point."""
    _ensure_sibling_extra_symlinks()
    return PIDProfiles(config)
