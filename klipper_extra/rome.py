import colorsys
import importlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from math import fabs
import logging

# -----------------------------------------------------------------------------------------------------------------------------
# Diagnostic Flags (toggle off to silence non-error [ROME-DBG-xx] / [ROME-SPOOL-DBG-xx] console output)
# -----------------------------------------------------------------------------------------------------------------------------
DEBUG_STATE = True
DEBUG_ACCEL = True
DEBUG_OOZE_EX = True
DEBUG_LOAD = True
DEBUG_SYNC = True
DEBUG_RUNOUT = True
DEBUG_UI = True
DEBUG_PREFLIGHT = True
DEBUG_SPOOL = True

# Reserved non-palette hardware certainty indicator colors (never used as filament palette swatches)
ROME_FAULT_UNKNOWN_HEX = "ef4444"      # UNKNOWN toolhead-sensor fault dot on populated feeders
ROME_UNTAGGED_PRESENT_HEX = "22c55e"   # Untagged triggered rear feeder / active dot
ROME_MANUAL_WARN_HEX = "f59e0b"        # UNKNOWN empty-lane / untagged manual motor-sync warning dot
ROME_HOLLOW_RING_ALPHA = "fe"          # 8-char hex alpha suffix (<hex6>fe -> DOM rgba(...) hollow ring in custom.css)

# Curated 3D filament color palette:
#   (slug, display_name, hex6, (R, G, B), contrast_mode, text_hex, border_hex)
#   - Dark text (#111827): White, Natural, Silver, Yellow, Amber, RatRig Lime, Cyan
#   - Light text (#ffffff): Black, Charcoal, Red, Orange, Green, Blue, Navy, Purple, Magenta, Brown
#   - Subtle dark-card border (#52525b): Black, Charcoal, Navy
SPOOL_COLOR_PALETTE = (
    ("white", "White", "f8fafc", (248, 250, 252), "dark", "#111827", ""),
    ("natural", "Natural", "e2e8f0", (226, 232, 240), "dark", "#111827", ""),
    ("silver", "Silver", "9ca3af", (156, 163, 175), "dark", "#111827", ""),
    ("yellow", "Yellow", "facc15", (250, 204, 21), "dark", "#111827", ""),
    ("amber", "Amber", "f59e0b", (245, 158, 11), "dark", "#111827", ""),
    ("ratrig_lime", "RatRig Lime", "84cc16", (132, 204, 22), "dark", "#111827", ""),
    ("cyan", "Cyan", "06b6d4", (6, 182, 212), "dark", "#111827", ""),
    ("black", "Black", "18181b", (24, 24, 27), "light", "#ffffff", "#52525b"),
    ("charcoal", "Charcoal", "4b5563", (75, 85, 99), "light", "#ffffff", "#52525b"),
    ("red", "Red", "dc2626", (220, 38, 38), "light", "#ffffff", ""),
    ("orange", "Orange", "ea580c", (234, 88, 12), "light", "#ffffff", ""),
    ("green", "Green", "16a34a", (22, 163, 74), "light", "#ffffff", ""),
    ("blue", "Blue", "2563eb", (37, 99, 235), "light", "#ffffff", ""),
    ("navy", "Navy", "1e3a8a", (30, 58, 138), "light", "#ffffff", "#52525b"),
    ("purple", "Purple", "9333ea", (147, 51, 234), "light", "#ffffff", ""),
    ("magenta", "Magenta", "db2777", (219, 39, 119), "light", "#ffffff", ""),
    ("brown", "Brown", "92400e", (146, 64, 14), "light", "#ffffff", ""),
)

SPOOL_SWATCH_BY_HEX = {
    hex6: {
        "slug": slug,
        "name": name,
        "hex": hex6,
        "rgb": rgb,
        "contrast": contrast,
        "text_hex": text_hex,
        "border_hex": border_hex,
    }
    for (slug, name, hex6, rgb, contrast, text_hex, border_hex) in SPOOL_COLOR_PALETTE
}

SPOOL_SWATCH_BY_NAME = {}
for _slug, _name, _hex6, _rgb, _contrast, _text_hex, _border_hex in SPOOL_COLOR_PALETTE:
    _entry = SPOOL_SWATCH_BY_HEX[_hex6]
    SPOOL_SWATCH_BY_NAME[_slug.lower()] = _entry
    SPOOL_SWATCH_BY_NAME[_name.lower()] = _entry
    SPOOL_SWATCH_BY_NAME[_name.lower().replace(" ", "_")] = _entry
    SPOOL_SWATCH_BY_NAME[_name.lower().replace(" ", "")] = _entry
SPOOL_SWATCH_BY_NAME["lime"] = SPOOL_SWATCH_BY_HEX["84cc16"]
SPOOL_SWATCH_BY_NAME["grey"] = SPOOL_SWATCH_BY_HEX["9ca3af"]
SPOOL_SWATCH_BY_NAME["gray"] = SPOOL_SWATCH_BY_HEX["9ca3af"]
SPOOL_SWATCH_BY_NAME["dark_grey"] = SPOOL_SWATCH_BY_HEX["4b5563"]
SPOOL_SWATCH_BY_NAME["dark_gray"] = SPOOL_SWATCH_BY_HEX["4b5563"]

# Perceptual RGB distance threshold within which slight hex variations of the same hue count as matching
PREFLIGHT_COLOR_RGB_TOLERANCE = 48.0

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

# Deterministic in-memory cache & isolated fork+exec worker for RatOS beacon_adaptive_heat_soak
# ThresholdPredictor (eliminates os.fork() + unclosed child_conn pipe recv() reactor deadlock).
_ADAPTIVE_SOAK_THRESHOLD_CACHE = {}
_ADAPTIVE_SOAK_SUBPROCESS_TIMEOUT_S = 45.0
_ADAPTIVE_SOAK_GAM_WORKER = """
import json, sys, numpy as np, pygam
csv_path, z_val, p_val = sys.argv[1], float(sys.argv[2]), float(sys.argv[3])
data = np.genfromtxt(csv_path, delimiter=',', names=True)
Xp, Xz, y = data['period'], data['max_z_change'], data['threshold']
X = np.column_stack([Xp, Xz, Xz / Xp, 1.0 / Xp])
gam = pygam.LinearGAM(
    pygam.s(0, n_splines=20)
    + pygam.s(1, n_splines=20)
    + pygam.te(0, 1, n_splines=[10, 10])
    + pygam.s(2, n_splines=20)
    + pygam.s(3, n_splines=20),
    tol=1e-6,
    lam=0.6,
    spline_order=3,
    fit_intercept=True,
)
gam.fit(X, y)
pred = gam.predict(np.array([[p_val, z_val, z_val / p_val, 1.0 / p_val]]))
if pred.size == 0:
    raise LookupError('Prediction failed, no data available in the model.')
sys.stdout.write(json.dumps({'ok': True, 'threshold': max(float(pred[0]), 12.5)}))
"""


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
        self.DEBUG_SPOOL = DEBUG_SPOOL
        self.DEBUG_PREFLIGHT = DEBUG_PREFLIGHT
        self.auto_prompt_on_insert = 1
        self.auto_adopt_untagged = 1
        self.sync_all_slicer_colors = 1
        self._synced_slicer_colors_this_start = False
        self.spools = {}
        self._preflight_paused = False
        self._preflight_required_feeders = []
        self._preflight_empty_feeders = []
        self._preflight_warnings = []
        self._preflight_mismatches = []
        self._preflight_slicer_specs = {}
        self._preflight_blocked_filename = ""
        self._preflight_bypass_filename = None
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
        self.auto_prompt_on_insert = 1 if self.config.getint('auto_prompt_on_insert', 1) != 0 else 0
        self.auto_adopt_untagged = 1 if self.config.getint('auto_adopt_untagged', 1) != 0 else 0
        self.sync_all_slicer_colors = 1 if self.config.getint('sync_all_slicer_colors', 1) != 0 else 0
        self.debug_ui = self.config.getboolean('debug_ui', DEBUG_UI)
        self.DEBUG_SPOOL = self.config.getboolean('debug_spool', DEBUG_SPOOL)
        self.DEBUG_PREFLIGHT = self.config.getboolean('debug_preflight', DEBUG_PREFLIGHT)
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

        self._install_adaptive_heat_soak_fork_guard()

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

        self._sync_mainsail_theme_css()
        self._reload_spools_from_save_variables(emit_log=True, context="klippy:ready")
        self._install_reactive_sensor_hooks()
        self.refresh_ui_tool_status(reason="klippy:ready", force=True)
        self._schedule_post_ready_ui_sync()

    def _sync_mainsail_theme_css(self):
        """Ensure `<config_dir>/.theme/custom.css` on the Pi matches `rome/reference/custom.css` (pure LF),
        backing up the original RatOS `custom.css` once to `<config_dir>/pre_git_backup/theme_custom.css`
        and marking `git update-index --skip-worktree custom.css` when `.theme/.git` is present so
        Moonraker's `[update_manager RatOSTheme]` stays clean while serving ROME's 3-state tool styles."""
        try:
            start_args = self.printer.get_start_args() if hasattr(self.printer, "get_start_args") else {}
            cfg_file = str((start_args or {}).get("config_file", "") or "").strip()
            if not cfg_file:
                return
            cfg_dir = os.path.dirname(os.path.abspath(cfg_file))
            theme_dir = os.path.join(cfg_dir, ".theme")
            if not os.path.isdir(theme_dir):
                return
            repo_root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
            ref_css = os.path.join(repo_root, "reference", "custom.css")
            if not os.path.isfile(ref_css):
                return
            with open(ref_css, "rb") as rf:
                src_bytes = rf.read().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            dest_css = os.path.join(theme_dir, "custom.css")
            cur_bytes = None
            if os.path.isfile(dest_css) and not os.path.islink(dest_css):
                with open(dest_css, "rb") as df:
                    cur_bytes = df.read()
            if cur_bytes != src_bytes:
                bak_dir = os.path.join(cfg_dir, "pre_git_backup")
                bak_css = os.path.join(bak_dir, "theme_custom.css")
                if os.path.isfile(dest_css) and not os.path.islink(dest_css) and not os.path.exists(bak_css):
                    os.makedirs(bak_dir, exist_ok=True)
                    shutil.copy2(dest_css, bak_css)
                if os.path.islink(dest_css):
                    os.unlink(dest_css)
                tmp_css = dest_css + ".rome_tmp"
                with open(tmp_css, "wb") as wf:
                    wf.write(src_bytes)
                os.replace(tmp_css, dest_css)
            if os.path.exists(os.path.join(theme_dir, ".git")):
                subprocess.run(
                    ["git", "-C", theme_dir, "update-index", "--skip-worktree", "custom.css"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
        except Exception:
            logging.warning("ROME: Non-fatal warning syncing .theme/custom.css", exc_info=True)

    def _install_adaptive_heat_soak_fork_guard(self):
        """Patch RatOS `beacon_adaptive_heat_soak.ThresholdPredictor.predict_threshold` in memory so it uses
        an isolated `subprocess.Popen([sys.executable, ...])` (`fork+exec` with single-threaded BLAS,
        auto-closed pipe FDs, `printer.is_shutdown()` check, and 45 s timeout) + deterministic `(csv_mtime, z, p)`
        cache instead of raw `multiprocessing.Process` (`os.fork()` in multi-threaded Klippy with unclosed
        `child_conn` + unbounded `parent_conn.recv()`), preventing main-reactor deadlocks without dirtying RatOS git."""
        ahs_mod = None
        for mod_name, mod_obj in list(sys.modules.items()):
            if mod_obj is not None and (
                mod_name == "beacon_adaptive_heat_soak" or mod_name.endswith(".beacon_adaptive_heat_soak")
            ):
                ahs_mod = mod_obj
                break
        if ahs_mod is None and self.config.has_section("beacon_adaptive_heat_soak") and __package__:
            try:
                ahs_mod = importlib.import_module(".beacon_adaptive_heat_soak", __package__)
            except Exception:
                ahs_mod = None
        if ahs_mod is None:
            return

        tp_cls = getattr(ahs_mod, "ThresholdPredictor", None)
        if tp_cls is None or getattr(getattr(tp_cls, "predict_threshold", None), "_rome_fork_guarded", False):
            return

        mod_file = getattr(ahs_mod, "__file__", "") or ""
        csv_path = os.path.join(os.path.dirname(os.path.realpath(mod_file)), "beacon_adaptive_heat_soak_model_training.csv")

        def _safe_predict_threshold(tp_self, maximum_z_change_microns, period_seconds):
            z_f = float(maximum_z_change_microns)
            p_f = float(period_seconds)
            if not os.path.isfile(csv_path):
                raise tp_self.printer.command_error(
                    "Error predicting adaptive heat soak threshold: training CSV missing at '%s'" % (csv_path,)
                )
            try:
                csv_mtime = round(float(os.path.getmtime(csv_path)), 3)
            except OSError:
                csv_mtime = 0.0

            cache_key = (csv_mtime, round(z_f, 4), round(p_f, 4))
            cached = _ADAPTIVE_SOAK_THRESHOLD_CACHE.get(cache_key)
            if cached is not None:
                return float(cached)

            child_env = dict(os.environ)
            child_env["OPENBLAS_NUM_THREADS"] = "1"
            child_env["OMP_NUM_THREADS"] = "1"
            child_env["MKL_NUM_THREADS"] = "1"
            child_env["NUMEXPR_NUM_THREADS"] = "1"

            last_err = ""
            for attempt in (1, 2):
                proc = subprocess.Popen(
                    [sys.executable, "-B", "-c", _ADAPTIVE_SOAK_GAM_WORKER, csv_path, repr(z_f), repr(p_f)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    env=child_env,
                )
                reactor = tp_self.reactor
                wall_start = time.monotonic()
                eventtime = reactor.monotonic()
                try:
                    while proc.poll() is None:
                        if tp_self.printer.is_shutdown():
                            proc.kill()
                            proc.wait(timeout=2.0)
                            raise tp_self.printer.command_error(
                                "Adaptive heat soak threshold prediction aborted: printer is shutting down."
                            )
                        if (time.monotonic() - wall_start) > _ADAPTIVE_SOAK_SUBPROCESS_TIMEOUT_S:
                            proc.kill()
                            proc.wait(timeout=2.0)
                            raise tp_self.printer.command_error(
                                "Adaptive heat soak threshold prediction timed out after %.0fs."
                                % (_ADAPTIVE_SOAK_SUBPROCESS_TIMEOUT_S,)
                            )
                        eventtime = reactor.pause(eventtime + 0.1)

                    out_b, err_b = proc.communicate(timeout=2.0)
                finally:
                    if proc.poll() is None:
                        try:
                            proc.kill()
                            proc.wait(timeout=1.0)
                        except Exception:
                            pass

                out_txt = (out_b or b"").decode("utf-8", errors="replace").strip()
                err_txt = (err_b or b"").decode("utf-8", errors="replace").strip()
                if proc.returncode == 0 and out_txt:
                    try:
                        payload = json.loads(out_txt.splitlines()[-1])
                        if isinstance(payload, dict) and payload.get("ok") and "threshold" in payload:
                            val = float(payload["threshold"])
                            _ADAPTIVE_SOAK_THRESHOLD_CACHE[cache_key] = val
                            return val
                    except Exception as parse_exc:
                        last_err = "JSON parse error (%s): stdout=%r stderr=%r" % (parse_exc, out_txt, err_txt)
                else:
                    last_err = "rc=%s stderr=%s" % (proc.returncode, err_txt or out_txt or "empty pipe")
                    logging.warning(
                        "ROME: Adaptive heat soak threshold worker attempt %d/2 failed (%s)", attempt, last_err
                    )

            raise tp_self.printer.command_error(
                "Error predicting adaptive heat soak threshold: %s" % (last_err,)
            )

        _safe_predict_threshold._rome_fork_guarded = True
        tp_cls.predict_threshold = _safe_predict_threshold
        if DEBUG_STATE:
            logging.info("[ROME-DBG-42] Installed fork+exec deadlock guard on ThresholdPredictor.predict_threshold")

    def execute_handle_disconnect(self):
        """Cancel any pending post-ready UI sync and pause heater-timeout reactor timers on disconnect or shutdown."""
        self._cancel_post_ready_ui_sync_timers()
        self.disable_heater_timeout()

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
    @property
    def debug_spool(self):
        return bool(self.DEBUG_SPOOL)

    @debug_spool.setter
    def debug_spool(self, val):
        self.DEBUG_SPOOL = bool(val)

    @property
    def debug_preflight(self):
        return bool(self.DEBUG_PREFLIGHT)

    @debug_preflight.setter
    def debug_preflight(self, val):
        self.DEBUG_PREFLIGHT = bool(val)

    def _dbg_ui(self, step_num, message):
        """Emit sequentially numbered `[ROME-DBG-30..38]` UI/certainty/spool diagnostic line when `self.debug_ui` is True."""
        if self.debug_ui:
            self.gcode.respond_info("[ROME-DBG-%02d] %s" % (int(step_num), str(message)))

    def _dbg_preflight(self, step_num, message):
        """Emit sequentially numbered `[ROME-DBG-39..41]` preflight diagnostic line when `self.DEBUG_PREFLIGHT` is True."""
        if self.DEBUG_PREFLIGHT:
            self.gcode.respond_info("[ROME-DBG-%02d] %s" % (int(step_num), str(message)))

    def _dbg_spool(self, step_num, message):
        """Emit sequentially numbered `[ROME-SPOOL-DBG-01..07]` diagnostic line when `self.DEBUG_SPOOL` is True."""
        if self.DEBUG_SPOOL:
            self.gcode.respond_info("[ROME-SPOOL-DBG-%02d] %s" % (int(step_num), str(message)))

    def _dbg_spool_preflight(self, step_num, message):
        """Emit sequentially numbered `[ROME-SPOOL-DBG-08..12]` preflight gate diagnostic line when `self.DEBUG_PREFLIGHT` is True."""
        if self.DEBUG_PREFLIGHT:
            self.gcode.respond_info("[ROME-SPOOL-DBG-%02d] %s" % (int(step_num), str(message)))

    def _set_display_text(self, message):
        """Update Klipper `[display_status]` status banner safely without failing if display_status is absent."""
        if self.printer.lookup_object("display_status", None) is not None or "SET_DISPLAY_TEXT" in getattr(self.gcode, "gcode_help", {}):
            clean = str(message or "").replace('"', "'").replace("\n", " ").strip()
            self.gcode.run_script_from_command('SET_DISPLAY_TEXT MSG="%s"' % (clean,))

    def _is_printer_truly_idle(self):
        """Return True when Klipper is completely idle:
        `print_stats.state` not in `['printing', 'paused']`, `not self.is_printer_paused()`,
        `not START_PRINT.is_printing_gcode`, and `idle_timeout.state.lower() != 'printing'`."""
        if self.get_print_state() in ("printing", "paused"):
            return False
        if self.is_printer_paused() or self._is_printing_gcode_active():
            return False
        idle_obj = self.printer.lookup_object("idle_timeout", None)
        if idle_obj is not None and hasattr(idle_obj, "get_status"):
            try:
                it_state = str(idle_obj.get_status(self.reactor.monotonic()).get("state", "")).strip().lower()
                if it_state == "printing":
                    return False
            except Exception:
                pass
        return True

    # -----------------------------------------------------------------------------------------------------------------------------
    # Persistent Spool Palette, Perceptual Color Snapping & Printer-Master State (`rome_spool_1..4`)
    # -----------------------------------------------------------------------------------------------------------------------------
    @staticmethod
    def parse_hex_rgb(raw_color):
        """Parse `#RRGGBB`, `RRGGBB`, `#RGB`, `RRGGBBAA`, or a palette swatch name into `(R, G, B)` or `None`."""
        s = str(raw_color or "").strip()
        if not s:
            return None
        by_name = SPOOL_SWATCH_BY_NAME.get(s.lower())
        if by_name is not None:
            return tuple(by_name["rgb"])
        h = s.lstrip("#").strip().lower()
        if len(h) == 3 and all(c in "0123456789abcdef" for c in h):
            h = "".join(c * 2 for c in h)
        elif len(h) == 8 and all(c in "0123456789abcdef" for c in h):
            h = h[:6]
        if len(h) == 6 and all(c in "0123456789abcdef" for c in h):
            return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        return None

    @staticmethod
    def perceptual_rgb_distance(rgb1, rgb2, swatch_hex=""):
        """Compute Compuphase redmean perceptual RGB distance between two `(R, G, B)` tuples,
        with saturation-gated hue alignment for pure slicer orange (`#FF8000` -> `Orange`) and purple."""
        r1, g1, b1 = int(rgb1[0]), int(rgb1[1]), int(rgb1[2])
        r2, g2, b2 = int(rgb2[0]), int(rgb2[1]), int(rgb2[2])
        r_bar = 0.5 * (r1 + r2)
        rm = math.sqrt(
            (2.0 + r_bar / 256.0) * ((r1 - r2) ** 2)
            + 4.0 * ((g1 - g2) ** 2)
            + (2.0 + (255.0 - r_bar) / 256.0) * ((b1 - b2) ** 2)
        )
        if swatch_hex:
            h1, s1, v1 = colorsys.rgb_to_hsv(r1 / 255.0, g1 / 255.0, b1 / 255.0)
            deg1 = h1 * 360.0
            if swatch_hex == "ea580c" and s1 >= 0.75 and v1 >= 0.75 and 12.0 <= deg1 <= 33.0:
                rm = max(0.0, rm - 32.0)
            elif swatch_hex == "9333ea" and s1 >= 0.60 and 265.0 <= deg1 <= 308.0:
                rm = max(0.0, rm - 25.0)
            elif swatch_hex == "9ca3af" and s1 <= 0.10 and 115 <= max(r1, g1, b1) <= 195:
                rm = max(0.0, rm - 12.0)
        return rm

    def snap_color_to_palette(self, raw_color, emit_log=False):
        """Resolve a palette swatch name or arbitrary hex color (e.g. `#FF8000`, `#101010`, `#FAFAFA`)
        to the nearest swatch dict in `SPOOL_COLOR_PALETTE`, returning `dict(swatch, distance=float)` or `None`."""
        s = str(raw_color or "").strip()
        if not s:
            return None
        key_low = s.lower()
        if key_low in SPOOL_SWATCH_BY_NAME:
            sw = dict(SPOOL_SWATCH_BY_NAME[key_low])
            sw["distance"] = 0.0
            if emit_log:
                self._dbg_spool(2, "Resolved swatch name '%s' -> %s (#%s, dist=0.0)" % (s, sw["name"], sw["hex"]))
            return sw
        clean_hex = key_low.lstrip("#")
        if len(clean_hex) == 8:
            clean_hex = clean_hex[:6]
        if clean_hex in SPOOL_SWATCH_BY_HEX:
            sw = dict(SPOOL_SWATCH_BY_HEX[clean_hex])
            sw["distance"] = 0.0
            if emit_log:
                self._dbg_spool(2, "Matched exact palette hex '%s' -> %s (#%s, dist=0.0)" % (s, sw["name"], sw["hex"]))
            return sw
        rgb = self.parse_hex_rgb(s)
        if rgb is None:
            return None
        best_entry = None
        best_dist = 1e9
        for _, _, hex6, sw_rgb, _, _, _ in SPOOL_COLOR_PALETTE:
            d = self.perceptual_rgb_distance(rgb, sw_rgb, swatch_hex=hex6)
            if d < best_dist:
                best_dist = d
                best_entry = SPOOL_SWATCH_BY_HEX[hex6]
        if best_entry is None:
            return None
        sw = dict(best_entry)
        sw["distance"] = round(float(best_dist), 2)
        if emit_log:
            self._dbg_spool(2, "Snapped color '%s' (rgb=%s) -> %s (#%s, dist=%.1f)" % (s, rgb, sw["name"], sw["hex"], best_dist))
        return sw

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

    def _normalize_spool_record(self, rec):
        """Normalize a raw `rome_spool_N` dictionary into canonical
        `{'color_hex': str, 'color_name': str, 'material': str, 'temp': int}` or `None` if empty."""
        if not isinstance(rec, dict):
            return None
        mat = str(rec.get("material", "") or "").replace("%", "").replace('"', "").replace("'", "").strip().upper()
        try:
            tmp = int(round(float(rec.get("temp", 0) or 0)))
        except (TypeError, ValueError):
            tmp = 0
        if mat and tmp <= 0:
            tmp = self._default_temp_for_material(mat)
        if not mat:
            tmp = 0

        raw_hex = str(rec.get("color_hex", "") or "").strip()
        raw_name = str(rec.get("color_name", "") or "").strip()
        sw = None
        if raw_hex:
            sw = self.snap_color_to_palette(raw_hex, emit_log=False)
        elif raw_name:
            sw = self.snap_color_to_palette(raw_name, emit_log=False)
        c_hex = sw["hex"] if sw is not None else ""
        c_name = sw["name"] if sw is not None else ""

        if not mat and not c_hex:
            return None
        return {
            "color_hex": c_hex,
            "color_name": c_name,
            "material": mat,
            "temp": int(tmp),
        }

    def _load_spools_from_save_variables(self, all_sv, emit_log=False, context="connect"):
        """Load persisted `rome_spool_1..4` metadata dicts from `save_variables.allVariables`."""
        self.spools = {idx: None for idx in range(1, self.tool_count + 1)}
        if isinstance(all_sv, dict):
            for idx in range(1, self.tool_count + 1):
                rec = all_sv.get("rome_spool_%d" % (idx,))
                self.spools[idx] = self._normalize_spool_record(rec)
        if emit_log:
            loaded_cnt = sum(1 for v in self.spools.values() if v is not None)
            summary = ", ".join(
                "F%d=%s" % (i, self._format_spool_inline(i))
                for i in range(1, self.tool_count + 1)
            )
            self._dbg_spool(1, "Loaded %d/%d spool tag(s) on %s: %s" % (loaded_cnt, self.tool_count, context, summary))

    def _reload_spools_from_save_variables(self, emit_log=False, context="klippy:ready"):
        """Refresh `self.spools` from Klipper's `save_variables` object on `klippy:ready`."""
        save_vars = self.printer.lookup_object("save_variables", None)
        all_sv = (getattr(save_vars, "allVariables", None) or {}) if save_vars is not None else {}
        self._load_spools_from_save_variables(all_sv, emit_log=emit_log, context=context)

    def get_spool_tag(self, tool):
        """Return `{'color_hex': str, 'color_name': str, 'material': str, 'temp': int}` for 1-indexed feeder `tool`, or `None`."""
        return self.spools.get(int(tool))

    def _format_spool_inline(self, tool):
        """Format compact inline description like `Black ASA 265C`, `Black`, `ASA 265C`, or `untagged`."""
        tag = self.get_spool_tag(tool)
        if tag is None:
            return "untagged"
        parts = []
        if tag.get("color_name"):
            parts.append(str(tag["color_name"]))
        if tag.get("material"):
            if int(tag.get("temp", 0)) > 0:
                parts.append("%s %dC" % (tag["material"], int(tag["temp"])))
            else:
                parts.append(str(tag["material"]))
        return " ".join(parts) if parts else "untagged"

    def _format_spool_badge(self, tool, show_untagged=False):
        """Format ` [Black ASA 265C]` badge for Mainsail modal labels (or ` [untagged]` when requested)."""
        desc = self._format_spool_inline(tool)
        if desc != "untagged":
            return " [%s]" % (desc,)
        return " [untagged]" if show_untagged else ""

    def _persist_spool_tag(self, tool, tag_dict, refresh_ui=True):
        """Persist `rome_spool_{tool}` via `SAVE_VARIABLE` using `%`-free dict literal formatting."""
        idx = int(tool)
        norm = self._normalize_spool_record(tag_dict) if tag_dict is not None else None
        if norm is None:
            self.spools[idx] = None
            payload = {"color_hex": "", "color_name": "", "material": "", "temp": 0}
        else:
            self.spools[idx] = dict(norm)
            payload = dict(norm)
        if self.printer.lookup_object("save_variables", None) is not None:
            self.gcode.run_script_from_command(
                'SAVE_VARIABLE VARIABLE=rome_spool_%d VALUE="%s"' % (idx, repr(payload))
            )
        self._dbg_ui(38, "Persisted rome_spool_%d = %s" % (idx, payload))
        if norm is None:
            self._dbg_spool(4, "Cleared rome_spool_%d in ratos-variables.cfg" % (idx,))
        else:
            self._dbg_spool(3, "Saved rome_spool_%d = %s" % (idx, payload))
        if refresh_ui:
            self.refresh_ui_tool_status(reason="spool_tag:F%d" % (idx,))

    def _open_spool_config_prompt(self, tool, origin="click", extra_note=""):
        """Open the interactive Mainsail `action:prompt_begin` color & material picker for Feeder `tool` (`1..4`).
        Used on idle `F_INSERT` (`origin='insert'`), `T0..T3` clicks (`origin='click'`), `LOAD_FILAMENT`
        (`origin='load'`), and `ROME_SPOOL_MANAGER` (`origin='manager'`)."""
        cur_tag = self.get_spool_tag(tool)
        cur_desc = self._format_spool_inline(tool)
        present = self.feeder_filament_present(tool)
        certainty = self.get_filament_certainty_state()
        lane_label = "T%d" % (tool - 1,)
        cur_mat = cur_tag.get("material", "") if cur_tag else ""
        cur_hex = cur_tag.get("color_hex", "") if cur_tag else ""
        load_temp = int(cur_tag["temp"]) if (cur_tag and int(cur_tag.get("temp", 0)) >= 170) else 220

        text_lines = []
        if extra_note:
            text_lines.append(str(extra_note))
        text_lines.append(
            "Feeder %d (%s) | Sensor F%d: %s | Saved Tag: [%s]"
            % (tool, lane_label, tool, "PRESENT" if present else "empty", cur_desc)
        )
        text_lines.append("Select filament material and color swatch (persisted in ratos-variables.cfg):")

        groups = []
        # 1. Quick Keep + 1-Click Load row
        quick_row = []
        if cur_tag is not None:
            quick_row.append((
                "Keep [%s]" % (cur_desc,),
                "_ROME_SPOOL_PROMPT_ACTION ACTION=KEEP TOOL=%d ORIGIN=%s" % (tool, origin),
                "success",
            ))
        if present and (origin == "insert" or certainty != "UNKNOWN") and not (certainty == "KNOWN" and int(self.Selected_Filament) == tool):
            load_lbl = (
                "Load to Extruder Now (%dC %s)" % (load_temp, cur_mat)
                if cur_mat
                else "Load to Extruder Now (%dC)" % (load_temp,)
            )
            quick_row.append((
                load_lbl,
                "_ROME_SPOOL_PROMPT_ACTION ACTION=LOAD_NOW TOOL=%d TEMP=%d" % (tool, load_temp),
                "primary",
            ))
        if quick_row:
            groups.append(quick_row)

        # 2. Material preset buttons
        mat_btns = [
            (
                ("* " + lbl) if (cur_mat == mat) else lbl,
                "_ROME_SPOOL_PROMPT_ACTION ACTION=SET_MATERIAL TOOL=%d MATERIAL=%s TEMP=%d ORIGIN=%s" % (tool, mat, tmp, origin),
                "success" if (cur_mat == mat) else "primary",
            )
            for (mat, tmp, lbl) in SPOOL_MATERIAL_PRESETS
        ]
        groups.append(mat_btns)

        # 3. Curated color swatch rows (Neutral/Light, Warm, Cool)
        swatch_rows = (
            ("f8fafc", "e2e8f0", "9ca3af", "4b5563", "18181b", "92400e"),
            ("dc2626", "ea580c", "f59e0b", "facc15", "84cc16"),
            ("16a34a", "06b6d4", "2563eb", "1e3a8a", "9333ea", "db2777"),
        )
        for hex_row in swatch_rows:
            row_btns = []
            for hx in hex_row:
                sw = SPOOL_SWATCH_BY_HEX[hx]
                is_sel = (cur_hex == hx)
                lbl = ("* " + sw["name"]) if is_sel else sw["name"]
                row_btns.append((
                    lbl,
                    "_ROME_SPOOL_PROMPT_ACTION ACTION=SET_COLOR TOOL=%d COLOR=%s ORIGIN=%s" % (tool, hx, origin),
                    "success" if is_sel else "secondary",
                ))
            groups.append(row_btns)

        # 4. Clear Tag utility row
        util_row = [
            ("Clear Tag", "_ROME_SPOOL_PROMPT_ACTION ACTION=CLEAR TOOL=%d ORIGIN=%s" % (tool, origin), "warning"),
        ]
        groups.append(util_row)

        if origin == "manager":
            footer = [
                ("Back to Spool Manager", "ROME_SPOOL_MANAGER", "info"),
                ("Done", "ROME_UI_CLOSE_PROMPT", "secondary"),
            ]
        elif origin in ("click", "load"):
            footer = [
                ("Back to Feeder %d" % (tool,), "ROME_UI_CLICK_TOOL TOOL=%d" % (tool,), "info"),
                ("Done", "ROME_UI_CLOSE_PROMPT", "secondary"),
            ]
        else:
            footer = [("Done", "ROME_UI_CLOSE_PROMPT", "secondary")]

        headline = (
            "Spool Inserted — Configure Feeder %d (%s)" % (tool, lane_label)
            if origin == "insert"
            else "Configure Spool — Feeder %d (%s)" % (tool, lane_label)
        )
        self._emit_ui_prompt(
            title=headline,
            text_lines=text_lines,
            button_groups=groups,
            footer_buttons=footer,
        )

    def cmd_ROME_SET_SPOOL(self, param):
        """G-code `ROME_SET_SPOOL TOOL=1..4 [MATERIAL=PLA|PETG|ASA|PC|...] [TEMP=<C>] [COLOR=<name_or_hex>]`:
        assign persistent spool material, nozzle temp, and/or palette color to a ROME feeder."""
        from_ui = param.get_int("FROM_UI", 0) != 0
        reopen = str(param.get("REOPEN", "") or "").strip().lower()
        if from_ui:
            self._close_ui_prompt()
        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="ROME_SET_SPOOL"):
            return

        existing = dict(self.get_spool_tag(tool) or {"color_hex": "", "color_name": "", "material": "", "temp": 0})
        raw_mat = param.get("MATERIAL", None)
        raw_col = param.get("COLOR", None)
        raw_tmp = param.get("TEMP", None)

        if raw_mat is None and raw_col is None and raw_tmp is None:
            self.report_error("ROME_SET_SPOOL requires MATERIAL=<name> and/or COLOR=<name_or_hex>.")
            return

        mat = str(raw_mat).strip().upper() if raw_mat is not None else existing.get("material", "")
        max_t = int(getattr(self.heater, "max_temp", 300.0)) if self.heater is not None else 300
        if raw_tmp is not None:
            temp = param.get_int("TEMP", 220, minval=150, maxval=max_t)
        elif raw_mat is not None and mat:
            temp = self._default_temp_for_material(mat)
        else:
            temp = int(existing.get("temp", 0) or (self._default_temp_for_material(mat) if mat else 0))

        c_hex = existing.get("color_hex", "")
        c_name = existing.get("color_name", "")
        if raw_col is not None:
            col_str = str(raw_col).strip()
            if col_str.lower() in ("", "none", "clear", "untagged"):
                c_hex = ""
                c_name = ""
            else:
                sw = self.snap_color_to_palette(col_str, emit_log=True)
                if sw is None:
                    self.report_error("ROME_SET_SPOOL: Invalid COLOR='%s' (pass a palette name or 6-char hex)." % (col_str,))
                    return
                c_hex = sw["hex"]
                c_name = sw["name"]

        if not mat and not c_hex:
            self.report_error("ROME_SET_SPOOL requires a non-empty MATERIAL or COLOR.")
            return

        self._persist_spool_tag(tool, {
            "color_hex": c_hex,
            "color_name": c_name,
            "material": mat,
            "temp": temp if mat else 0,
        })
        self.gcode.respond_info(
            "ROME: Tagged Feeder %d (T%d) as [%s]." % (tool, tool - 1, self._format_spool_inline(tool))
        )
        if reopen == "manager":
            self.cmd_ROME_SPOOL_MANAGER(param)
        elif reopen in ("config", "insert", "click", "load"):
            self._open_spool_config_prompt(tool, origin=("click" if reopen == "config" else reopen))

    def cmd_ROME_CLEAR_SPOOL(self, param):
        """G-code `ROME_CLEAR_SPOOL TOOL=1..4`: clear persistent color & material tag on a ROME feeder."""
        from_ui = param.get_int("FROM_UI", 0) != 0
        reopen = str(param.get("REOPEN", "") or "").strip().lower()
        if from_ui:
            self._close_ui_prompt()
        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="ROME_CLEAR_SPOOL"):
            return
        self._persist_spool_tag(tool, None)
        self.gcode.respond_info("ROME: Cleared spool tag on Feeder %d (T%d)." % (tool, tool - 1))
        if reopen == "manager":
            self.cmd_ROME_SPOOL_MANAGER(param)
        elif reopen in ("config", "insert", "click", "load"):
            self._open_spool_config_prompt(tool, origin=("click" if reopen == "config" else reopen))

    def cmd_ROME_SPOOL_TAG_PROMPT(self, param):
        """G-code `_ROME_SPOOL_TAG_PROMPT TOOL=1..4 [REOPEN=manager]`: open color + material picker modal."""
        tool = param.get_int("TOOL", None)
        if not self.validate_tool_index(tool, context="_ROME_SPOOL_TAG_PROMPT"):
            return
        reopen = str(param.get("REOPEN", "") or "").strip().lower()
        origin = "manager" if reopen == "manager" else "click"
        self._open_spool_config_prompt(tool, origin=origin)

    def cmd_ROME_SPOOL_MANAGER(self, param):
        """G-code `ROME_SPOOL_MANAGER`: open 4-feeder spool overview modal with sensor states, colors, materials & quick-edit buttons."""
        self.refresh_ui_tool_status(reason="ROME_SPOOL_MANAGER")
        certainty = self.get_filament_certainty_state()
        status_lines = ["Toolhead certainty: %s. Click a feeder below to configure or clear its color & material:" % (certainty,)]
        edit_btns = []
        for idx in range(1, self.tool_count + 1):
            present = self.feeder_filament_present(idx)
            is_act = (certainty == "KNOWN" and self.Selected_Filament == idx)
            s_state = "ACTIVE" if is_act else ("PRESENT" if present else "empty")
            badge = self._format_spool_badge(idx, show_untagged=True)
            status_lines.append("F%d (T%d): %s%s" % (idx, idx - 1, s_state, badge))
            btn_color = "success" if is_act else ("primary" if present else "secondary")
            edit_btns.append((
                "Configure F%d%s" % (idx, self._format_spool_badge(idx)),
                "_ROME_SPOOL_PROMPT_ACTION ACTION=OPEN_CONFIG TOOL=%d ORIGIN=manager" % (idx,),
                btn_color,
            ))
        self._emit_ui_prompt(
            title="ROME 4-Feeder Spool Manager",
            text_lines=status_lines,
            button_groups=[edit_btns[:2], edit_btns[2:]] if len(edit_btns) > 2 else [edit_btns],
            footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
        )

    def cmd_ROME_SPOOL_DEBUG(self, param):
        """G-code `ROME_SPOOL_DEBUG [ENABLE=0|1]`: toggle or query `[ROME-SPOOL-DBG-01..14]` diagnostic logging."""
        raw = param.get("ENABLE", None)
        if raw is not None:
            enabled = str(raw).strip().lower() not in ("0", "false", "no", "off")
            self.DEBUG_SPOOL = enabled
            self.DEBUG_PREFLIGHT = enabled
        self.gcode.respond_info(
            "ROME_SPOOL_DEBUG: DEBUG_SPOOL=%s | DEBUG_PREFLIGHT=%s" % (self.DEBUG_SPOOL, self.DEBUG_PREFLIGHT)
        )

    def cmd_ROME_SPOOL_STATUS(self, param):
        """G-code `ROME_SPOOL_STATUS [QUIET=0|1]`: refresh T0..T3 visual state and inspect persistent spool palette & feeder tags."""
        self.refresh_ui_tool_status(reason="ROME_SPOOL_STATUS")
        if param.get_int("QUIET", 0) != 0:
            return
        certainty, lanes = self.compute_t_macro_visuals()
        lane_map = {m_name: (act, col) for (m_name, act, col) in lanes}
        lines = [
            "=== ROME_SPOOL_STATUS ===",
            "certainty=%s | palette_swatches=%d | sync_all_slicer_colors=%d | auto_prompt_on_insert=%d | auto_adopt_untagged=%d | bypass_armed=%s"
            % (
                certainty,
                len(SPOOL_COLOR_PALETTE),
                self.sync_all_slicer_colors,
                self.auto_prompt_on_insert,
                self.auto_adopt_untagged,
                self._preflight_bypass_filename,
            ),
            "DEBUG_SPOOL=%s | DEBUG_PREFLIGHT=%s | debug_ui=%s"
            % (self.DEBUG_SPOOL, self.DEBUG_PREFLIGHT, self.debug_ui),
        ]
        for idx in range(1, self.tool_count + 1):
            m_name = "T%d" % (idx - 1,)
            act, col_tok = lane_map.get(m_name, (False, ""))
            present = self.feeder_filament_present(idx)
            tag = self.get_spool_tag(idx)
            if col_tok == ROME_FAULT_UNKNOWN_HEX:
                vis_kind = "unknown_fault"
            elif col_tok.endswith(ROME_HOLLOW_RING_ALPHA) and len(col_tok) == 8:
                vis_kind = "active_ring" if act else "hollow_ring"
            elif act:
                vis_kind = "active_full_button"
            elif col_tok == ROME_UNTAGGED_PRESENT_HEX:
                vis_kind = "untagged_present_dot"
            elif col_tok:
                vis_kind = "solid_dot"
            else:
                vis_kind = "empty_untagged"
            lines.append(
                "  F%d (%s): sensor=%s | tag=%s | active=%s | token='%s' (%s)"
                % (
                    idx,
                    m_name,
                    "PRESENT" if present else "empty",
                    (repr(tag) if tag else "untagged"),
                    act,
                    col_tok,
                    vis_kind,
                )
            )
        self.gcode.respond_info("\n".join(lines))

    def cmd_ROME_SPOOL_PROMPT_ACTION(self, param):
        """G-code `_ROME_SPOOL_PROMPT_ACTION ACTION=...`: unified non-blocking Mainsail modal action handler
        for spool configuration (insert/click/load/manager) and deadlock-free `START_PRINT` preflight resolution."""
        self._close_ui_prompt()
        action = str(param.get("ACTION", "") or "").strip().upper()
        tool = param.get_int("TOOL", 0)
        origin = str(param.get("ORIGIN", "click") or "click").strip().lower()
        self._dbg_spool(7, "Handling _ROME_SPOOL_PROMPT_ACTION: ACTION='%s' TOOL=%d ORIGIN='%s'" % (action, tool, origin))

        if action == "OPEN_CONFIG":
            if not self.validate_tool_index(tool, context="_ROME_SPOOL_PROMPT_ACTION:OPEN_CONFIG"):
                return
            self._open_spool_config_prompt(tool, origin=origin)
            return

        if action == "KEEP":
            if not self.validate_tool_index(tool, context="_ROME_SPOOL_PROMPT_ACTION:KEEP"):
                return
            self.gcode.respond_info(
                "ROME: Kept saved spool tag on Feeder %d (T%d): [%s]."
                % (tool, tool - 1, self._format_spool_inline(tool))
            )
            return

        if action == "SET_MATERIAL":
            if not self.validate_tool_index(tool, context="_ROME_SPOOL_PROMPT_ACTION:SET_MATERIAL"):
                return
            mat = str(param.get("MATERIAL", "") or "").strip().upper()
            if not mat:
                self.report_error("_ROME_SPOOL_PROMPT_ACTION SET_MATERIAL requires MATERIAL.")
                return
            default_t = self._default_temp_for_material(mat)
            max_t = int(getattr(self.heater, "max_temp", 300.0)) if self.heater is not None else 300
            temp = param.get_int("TEMP", default_t, minval=150, maxval=max_t)
            existing = dict(self.get_spool_tag(tool) or {"color_hex": "", "color_name": "", "material": "", "temp": 0})
            existing["material"] = mat
            existing["temp"] = temp
            self._persist_spool_tag(tool, existing)
            self._open_spool_config_prompt(tool, origin=origin)
            return

        if action == "SET_COLOR":
            if not self.validate_tool_index(tool, context="_ROME_SPOOL_PROMPT_ACTION:SET_COLOR"):
                return
            raw_col = str(param.get("COLOR", "") or "").strip()
            sw = self.snap_color_to_palette(raw_col, emit_log=True)
            if sw is None:
                self.report_error("_ROME_SPOOL_PROMPT_ACTION SET_COLOR: unknown color '%s'." % (raw_col,))
                return
            existing = dict(self.get_spool_tag(tool) or {"color_hex": "", "color_name": "", "material": "", "temp": 0})
            existing["color_hex"] = sw["hex"]
            existing["color_name"] = sw["name"]
            self._persist_spool_tag(tool, existing)
            self._open_spool_config_prompt(tool, origin=origin)
            return

        if action == "CLEAR":
            if not self.validate_tool_index(tool, context="_ROME_SPOOL_PROMPT_ACTION:CLEAR"):
                return
            self._persist_spool_tag(tool, None)
            self.gcode.respond_info("ROME: Cleared spool tag on Feeder %d (T%d)." % (tool, tool - 1))
            if origin == "manager":
                self.cmd_ROME_SPOOL_MANAGER(param)
            elif origin in ("insert", "click", "load"):
                self._open_spool_config_prompt(tool, origin=origin)
            return

        if action == "LOAD_NOW":
            if not self.validate_tool_index(tool, context="_ROME_SPOOL_PROMPT_ACTION:LOAD_NOW"):
                return
            if self._is_printing_gcode_active() or self.get_print_state() == "printing":
                self.report_error("Cannot load Feeder %d while print motion is active." % (tool,))
                return
            if self.get_filament_certainty_state() == "UNKNOWN":
                self.report_error("Toolhead holds an UNKNOWN filament lane; clear toolhead via Safe Lockstep Unload first.")
                self._open_unknown_state_prompt(clicked_tool=tool)
                return
            tag = self.get_spool_tag(tool)
            saved_t = int(tag["temp"]) if (tag and int(tag.get("temp", 0)) >= 170) else 220
            req_t = param.get_int("TEMP", saved_t)
            if self.get_filament_certainty_state() == "KNOWN" and int(self.Selected_Filament) != tool:
                self._exec_ui_swap_tool(target_tool=tool, chosen_temp=req_t)
            else:
                eff_temp = int(round(self._resolve_active_extrude_temp(req_t)))
                self.cmd_origin = "gcode"
                self.extruder_set_temperature(eff_temp, True)
                if not self.load_tool(tool, eff_temp, True):
                    self.gcode.run_script_from_command("_EXTRUDER_ERROR EXTRUDER=" + str(tool))
                    self.report_error("UI Load failed for Feeder %d." % (tool,))
                self.refresh_ui_tool_status(reason="spool_prompt_load_now", force=True)
            return

        if action == "PREFLIGHT_CONTINUE":
            required = list(self._preflight_required_feeders) or [1]
            still_empty = [f for f in required if not self.feeder_filament_present(f)]
            if still_empty:
                self._preflight_empty_feeders = list(still_empty)
                self.report_error(
                    "Cannot continue START_PRINT: required feeder(s) %s are still empty."
                    % (", ".join("F%d" % (f,) for f in still_empty),)
                )
                self._open_preflight_gate_prompt()
                return
            self._arm_bypass_and_restart_print(reason="Continue Anyway (Keep Printer Tags)")
            return

        if action == "PREFLIGHT_UPDATE_START":
            required = list(self._preflight_required_feeders) or [1]
            still_empty = [f for f in required if not self.feeder_filament_present(f)]
            if still_empty:
                self._preflight_empty_feeders = list(still_empty)
                self.report_error(
                    "Cannot start print: required feeder(s) %s are still empty."
                    % (", ".join("F%d" % (f,) for f in still_empty),)
                )
                self._open_preflight_gate_prompt()
                return
            updated_lanes = []
            for f_num in required:
                spec = self._preflight_slicer_specs.get(f_num)
                if not isinstance(spec, dict):
                    continue
                cur = dict(self.get_spool_tag(f_num) or {"color_hex": "", "color_name": "", "material": "", "temp": 0})
                changed = False
                if spec.get("swatch") is not None:
                    sw = spec["swatch"]
                    if cur.get("color_hex") != sw["hex"]:
                        cur["color_hex"] = sw["hex"]
                        cur["color_name"] = sw["name"]
                        changed = True
                if spec.get("material"):
                    s_mat = str(spec["material"]).strip().upper()
                    s_tmp = int(round(float(spec["temp"]))) if float(spec.get("temp", 0.0)) >= 170.0 else self._default_temp_for_material(s_mat)
                    if cur.get("material") != s_mat or abs(int(cur.get("temp", 0)) - s_tmp) >= 25:
                        cur["material"] = s_mat
                        cur["temp"] = s_tmp
                        changed = True
                if changed:
                    self._persist_spool_tag(f_num, cur)
                    updated_lanes.append("F%d=[%s]" % (f_num, self._format_spool_inline(f_num)))
            if updated_lanes:
                self.gcode.respond_info("ROME PREFLIGHT: Updated feeder tag(s) to slicer: %s" % (", ".join(updated_lanes),))
            self._arm_bypass_and_restart_print(reason="Update Feeder Tag to Slicer & Start")
            return

        if action == "PREFLIGHT_RECHECK":
            required = list(self._preflight_required_feeders) or [1]
            still_empty = [f for f in required if not self.feeder_filament_present(f)]
            self._preflight_empty_feeders = list(still_empty)
            if still_empty:
                self._dbg_preflight(41, "Preflight recheck still missing feeders=%s; re-opening prompt" % (still_empty,))
                self.gcode.respond_info(
                    "ROME PREFLIGHT: Feeder(s) %s still empty. Insert filament and retry."
                    % (", ".join("F%d" % (f,) for f in still_empty),)
                )
                self._open_preflight_gate_prompt()
                return
            self._restart_print_without_bypass(reason="Re-check Sensors & Start")
            return

        if action == "PREFLIGHT_CANCEL_MANAGER":
            self._preflight_paused = False
            self._preflight_empty_feeders = []
            self._preflight_mismatches = []
            self._set_display_text("")
            self.cmd_ROME_SPOOL_MANAGER(param)
            return

        self.report_error("Unknown _ROME_SPOOL_PROMPT_ACTION ACTION='%s'." % (action,))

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
        """Compute `(certainty, [(macro_name, active_bool, color_token), ...])` for `T0..T{tool_count-1}`:
          - `UNKNOWN` (`toolhead_filament_sensor` triggered while `Selected_Filament <= 0`):
            `active = False` on `T0..T3`, `color = "ef4444"` on populated feeders (`"f59e0b"` on empty feeders);
            does NOT overwrite saved `rome_spool_1..4` so colors restore automatically once unloaded.
          - `EMPTY` or `KNOWN` non-active lanes:
            `active = False`;
            * tagged with `color_hex` & rear sensor empty -> hollow-ring token `<color_hex>fe`;
            * tagged with `color_hex` & rear sensor triggered -> solid-dot token `<color_hex>`;
            * untagged & manually motor-synced while `EMPTY` -> `"f59e0b"`;
            * untagged & rear sensor triggered -> `"22c55e"`;
            * untagged & rear sensor empty -> `""`.
          - `KNOWN` active lane (`Selected_Filament` in `1..4` & `toolhead_filament_sensor` triggered):
            `T{Selected_Filament - 1}` sets `active = True` and uses `<color_hex>` when rear sensor is triggered,
            `<color_hex>fe` hollow-ring token if rear sensor ran out while bowden is still printing,
            or `"22c55e"` if untagged."""
        certainty = self.get_filament_certainty_state()
        lanes = []
        for idx in range(1, self.tool_count + 1):
            m_name = "T%d" % (idx - 1,)
            present = self.feeder_filament_present(idx)
            tag = self.get_spool_tag(idx)
            tag_hex = str(tag.get("color_hex", "") or "").strip().lower() if isinstance(tag, dict) else ""

            if certainty == "UNKNOWN":
                active = False
                color = ROME_FAULT_UNKNOWN_HEX if present else ROME_MANUAL_WARN_HEX
            elif certainty == "KNOWN" and idx == int(self.Selected_Filament):
                active = True
                if tag_hex:
                    color = tag_hex if present else (tag_hex + ROME_HOLLOW_RING_ALPHA)
                else:
                    color = ROME_UNTAGGED_PRESENT_HEX
            else:
                active = False
                if tag_hex:
                    color = tag_hex if present else (tag_hex + ROME_HOLLOW_RING_ALPHA)
                elif certainty == "EMPTY" and idx in self._synced_feeders:
                    color = ROME_MANUAL_WARN_HEX
                elif present:
                    color = ROME_UNTAGGED_PRESENT_HEX
                else:
                    color = ""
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
            self._dbg_spool(
                5,
                "Updated T0..T3 3-state tokens (%s): certainty=%s | %s" % (reason or "update", certainty, lane_summary),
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
                        if not self.printer.is_shutdown():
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
        plus highlighted spool-tag temperature when `tool` has a saved material temp, and current/paused target if hot)."""
        presets = []
        seen = set()
        if tool is not None:
            tag = self.get_spool_tag(tool)
            if tag is not None and int(tag.get("temp", 0)) >= 170 and tag.get("material"):
                t_tag = int(tag["temp"])
                col_prefix = (tag["color_name"] + " ") if tag.get("color_name") else ""
                presets.append((t_tag, "%dC %s%s [Tag]" % (t_tag, col_prefix, tag["material"]), "success"))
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
            has_tag = self.get_spool_tag(tool) is not None
            if present:
                load_btns = [
                    ("Load Feeder %d (%s)" % (tool, lbl), "_ROME_UI_EXEC ACTION=LOAD TOOL=%d TEMP=%d" % (tool, t_int), btn_col)
                    for (t_int, lbl, btn_col) in self._build_temp_presets(include_current_hot=True, tool=tool)
                ]
                groups = [load_btns]
                util_row = [
                    ("Configure Color & Material...", "_ROME_SPOOL_PROMPT_ACTION ACTION=OPEN_CONFIG TOOL=%d ORIGIN=click" % (tool,), "info"),
                ]
                if has_tag:
                    util_row.append(("Clear Tag", "_ROME_SPOOL_PROMPT_ACTION ACTION=CLEAR TOOL=%d ORIGIN=click" % (tool,), "warning"))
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
                        "Confirm loading Feeder %d into the nozzle, configure spool color/material, or run a utility:" % (tool,),
                    ],
                    button_groups=groups,
                    footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
                )
            else:
                empty_row = [
                    ("Insert / Grab Spool", "ROME_INSERT_FILAMENT TOOL=%d" % (tool,), "primary"),
                    ("Configure Color & Material...", "_ROME_SPOOL_PROMPT_ACTION ACTION=OPEN_CONFIG TOOL=%d ORIGIN=click" % (tool,), "info"),
                ]
                if has_tag:
                    empty_row.append(("Clear Tag", "_ROME_SPOOL_PROMPT_ACTION ACTION=CLEAR TOOL=%d ORIGIN=click" % (tool,), "warning"))
                self._emit_ui_prompt(
                    title="ROME Feeder %d (%s)%s — Rear Sensor Empty" % (tool, lane_label, badge),
                    text_lines=[
                        "Rear filament sensor F%d is currently empty (toolhead sensor is clear; tag%s)." % (tool, self._format_spool_badge(tool, show_untagged=True)),
                        "Push filament into Feeder %d (auto-prefeeds on switch trigger), click Insert / Grab Spool, or pre-configure color & material:" % (tool,),
                    ],
                    button_groups=[empty_row],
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
            if tag_u is not None and int(tag_u.get("temp", 0)) >= 170 and tag_u.get("material"):
                tu = int(tag_u["temp"])
                col_prefix = (tag_u["color_name"] + " ") if tag_u.get("color_name") else ""
                unload_btns.append(
                    ("Unload Feeder %d (%dC %s%s [Tag])" % (tool, tu, col_prefix, tag_u["material"]), "_ROME_UI_EXEC ACTION=UNLOAD TOOL=%d TEMP=%d" % (tool, tu), "success")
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
            tag_row = [("Configure Color & Material...", "_ROME_SPOOL_PROMPT_ACTION ACTION=OPEN_CONFIG TOOL=%d ORIGIN=click" % (tool,), "info")]
            if tag_u is not None:
                tag_row.append(("Clear Tag", "_ROME_SPOOL_PROMPT_ACTION ACTION=CLEAR TOOL=%d ORIGIN=click" % (tool,), "warning"))
            self._emit_ui_prompt(
                title="ROME Feeder %d (%s)%s — Active in Nozzle" % (tool, lane_label, active_badge),
                text_lines=[
                    "Feeder %d (%s)%s is currently loaded in the toolhead (rome_last_loaded_temp: %s)." % (tool, lane_label, active_badge, last_note),
                    "Confirm unloading Feeder %d back to the 4-into-1 splitter (-%.0f mm):" % (tool, self.toolhead_sensor_to_bowden_cache_mm),
                ],
                button_groups=[unload_btns, tag_row],
                footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
            )
            return

        # KNOWN + clicked another lane `tool != active_k`
        tag_s = self.get_spool_tag(tool)
        if present:
            unload_floor = int(round(self.last_loaded_temp)) if self.last_loaded_temp >= 170.0 else 0
            floor_desc = ("max(chosen_temp, %dC)" % (unload_floor,)) if unload_floor > 0 else "chosen_temp"
            swap_btns = []
            seen_s = set()
            if tag_s is not None and int(tag_s.get("temp", 0)) >= 170 and tag_s.get("material"):
                ts = int(tag_s["temp"])
                col_prefix = (tag_s["color_name"] + " ") if tag_s.get("color_name") else ""
                swap_btns.append(
                    ("Swap F%d -> F%d (%dC %s%s [Tag])" % (active_k, tool, ts, col_prefix, tag_s["material"]), "_ROME_UI_EXEC ACTION=SWAP TOOL=%d TEMP=%d" % (tool, ts), "success")
                )
                seen_s.add(ts)
            for t_int in (220, 245, 265):
                if t_int not in seen_s:
                    swap_btns.append(
                        ("Swap Feeder %d -> Feeder %d (%dC)" % (active_k, tool, t_int), "_ROME_UI_EXEC ACTION=SWAP TOOL=%d TEMP=%d" % (tool, t_int), "primary")
                    )
            tag_row = [("Configure Color & Material F%d..." % (tool,), "_ROME_SPOOL_PROMPT_ACTION ACTION=OPEN_CONFIG TOOL=%d ORIGIN=click" % (tool,), "info")]
            if tag_s is not None:
                tag_row.append(("Clear Tag F%d" % (tool,), "_ROME_SPOOL_PROMPT_ACTION ACTION=CLEAR TOOL=%d ORIGIN=click" % (tool,), "warning"))
            self._emit_ui_prompt(
                title="Swap Feeder %d%s -> Feeder %d%s" % (active_k, active_badge, tool, target_badge),
                text_lines=[
                    "Feeder %d%s is currently loaded (rome_last_loaded_temp: %s) and rear sensor F%d%s is ready." % (active_k, active_badge, last_note, tool, target_badge),
                    "Unloads Feeder %d at %s first, then loads Feeder %d at your chosen temperature:" % (active_k, floor_desc, tool),
                ],
                button_groups=[swap_btns, tag_row],
                footer_buttons=[("Cancel", "ROME_UI_CLOSE_PROMPT", "secondary")],
            )
        else:
            tag_row = [
                ("Insert / Grab Spool F%d" % (tool,), "ROME_INSERT_FILAMENT TOOL=%d" % (tool,), "info"),
                ("Configure Color & Material F%d..." % (tool,), "_ROME_SPOOL_PROMPT_ACTION ACTION=OPEN_CONFIG TOOL=%d ORIGIN=click" % (tool,), "info"),
            ]
            if tag_s is not None:
                tag_row.append(("Clear Tag F%d" % (tool,), "_ROME_SPOOL_PROMPT_ACTION ACTION=CLEAR TOOL=%d ORIGIN=click" % (tool,), "warning"))
            self._emit_ui_prompt(
                title="ROME Feeder %d (%s)%s — Rear Sensor Empty" % (tool, lane_label, target_badge),
                text_lines=[
                    "Feeder %d (T%d)%s is currently loaded in the nozzle, and rear sensor F%d is empty." % (active_k, active_k - 1, active_badge, tool),
                    "Insert filament into Feeder %d first before swapping, pre-configure its tag, or click T%d to unload Feeder %d." % (tool, active_k - 1, active_k),
                ],
                button_groups=[tag_row],
                footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
            )

    def cmd_ROME_UI_LOAD_PROMPT(self, param):
        """G-code `ROME_UI_LOAD_PROMPT`: open Extruder panel `Load Filament` feeder chooser modal
        with 1-click load buttons at saved material temps and direct color/material configuration."""
        if self._is_printing_gcode_active() or self.get_print_state() == "printing":
            return
        self.refresh_ui_tool_status(reason="ui_load_prompt")
        certainty = self.get_filament_certainty_state()
        if certainty == "UNKNOWN":
            self._open_unknown_state_prompt()
            return

        feeder_btns = []
        one_click_load_btns = []
        config_btns = []
        for idx in range(1, self.tool_count + 1):
            present = self.feeder_filament_present(idx)
            is_act = (certainty == "KNOWN" and self.Selected_Filament == idx)
            tag_obj = self.get_spool_tag(idx)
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
            if present and not is_act and tag_obj is not None and int(tag_obj.get("temp", 0)) >= 170:
                t_load = int(tag_obj["temp"])
                one_click_load_btns.append((
                    "1-Click Load F%d (%dC %s)" % (idx, t_load, self._format_spool_inline(idx)),
                    "_ROME_SPOOL_PROMPT_ACTION ACTION=LOAD_NOW TOOL=%d TEMP=%d" % (idx, t_load),
                    "success",
                ))
            config_btns.append((
                "Tag F%d" % (idx,),
                "_ROME_SPOOL_PROMPT_ACTION ACTION=OPEN_CONFIG TOOL=%d ORIGIN=load" % (idx,),
                "info",
            ))

        groups = [feeder_btns]
        if one_click_load_btns:
            groups.append(one_click_load_btns)
        groups.append(config_btns + [("Spool Manager...", "ROME_SPOOL_MANAGER", "info")])

        paused_note = (
            "Paused print target %.0fC will be preserved automatically." % (self.saved_pause_extruder_temp,)
            if (self.Paused and self.saved_pause_extruder_temp > 0)
            else "One-click load at saved tag temperature, select a feeder (F1..F4), or edit spool color & material:"
        )
        self._emit_ui_prompt(
            title="ROME 4-Feeder Load / Swap & Spool Selector",
            text_lines=[
                "Toolhead certainty: %s (last loaded temp: %s)." % (certainty, self._format_last_temp_note()),
                paused_note,
            ],
            button_groups=groups,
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

        was_idle = self._is_printer_truly_idle()
        auto_resume = self.filament_insert(tool)
        self.refresh_ui_tool_status(reason="insert_filament_complete", force=True)
        if auto_resume:
            self.gcode.run_script_from_command("_AUTOLOAD_RESUME_AFTER_INSERT TOOL=" + str(tool))
        elif was_idle and self.auto_prompt_on_insert == 1 and self.get_print_state() not in ("printing", "paused") and not self._is_printing_gcode_active():
            self._dbg_spool(6, "Idle ROME_INSERT_FILAMENT finished on Feeder %d; opening spool config modal" % (tool,))
            self._open_spool_config_prompt(
                tool,
                origin="insert",
                extra_note="Bowden pre-feed completed for Feeder %d (T%d)." % (tool, tool - 1),
            )

    def _get_current_print_filename(self):
        """Return active `print_stats.filename` (str) or `""` when started outside `virtual_sdcard`."""
        if self.print_stats is not None:
            try:
                st = self.print_stats.get_status(self.reactor.monotonic())
                return str(st.get("filename", "") or "").strip()
            except Exception:
                pass
        return ""

    @staticmethod
    def _split_slicer_vector(raw_val):
        """Split a SuperSlicer / PrusaSlicer / OrcaSlicer multi-extruder list string into positional tokens.
        Handles semicolon-delimited footer values (`#1C02FF;#7C7C7C;#535353;#D3D2AD`, `;;;`, `ASA;ASA;ASA;ASA`)
        and comma-delimited `START_PRINT` parameters while preserving empty positional slots."""
        s = str(raw_val or "").strip().strip('"').strip("'")
        if not s:
            return []
        delim = ";" if ";" in s else ","
        return [tok.strip().strip('"').strip("'") for tok in s.split(delim)]

    def _resolve_active_sd_gcode_path(self):
        """Return absolute filesystem path to `virtual_sdcard`'s currently active `.gcode` file, or `""`."""
        v_sd = self.printer.lookup_object("virtual_sdcard", None)
        if v_sd is None:
            return ""
        fpath = None
        if callable(getattr(v_sd, "file_path", None)):
            try:
                fpath = v_sd.file_path()
            except Exception:
                fpath = None
        if not fpath:
            cur_f = getattr(v_sd, "current_file", None)
            if cur_f is not None and getattr(cur_f, "name", None):
                fpath = cur_f.name
        if not fpath:
            sd_dir = getattr(v_sd, "sdcard_dirname", None)
            fname = self._get_current_print_filename()
            if sd_dir and fname:
                fpath = os.path.join(str(sd_dir), fname)
        if not fpath or not os.path.isfile(str(fpath)):
            return ""
        return str(fpath)

    @staticmethod
    def _extract_start_print_kv(line_str, key_name):
        """Extract `KEY="val"` / `KEY='val'` / `KEY=val` from a `START_PRINT` header line (before `#`-comment stripping)."""
        pattern = r"""(?i)(?:^|\s)%s=(?:"([^"]*)"|'([^']*)'|([^\s;]+))""" % (re.escape(key_name),)
        m = re.search(pattern, line_str)
        if not m:
            return ""
        for grp in m.groups():
            if grp is not None:
                return grp.strip()
        return ""

    def _recover_slicer_metadata_from_active_sd_file(self):
        """Recover multi-lane slicer colors, filament types, and nozzle temperatures from the active
        `virtual_sdcard` `.gcode` file:
          1. Header scan (first 64 KB — past 400x300 base64 thumbnails at ~18 KB) for `START_PRINT`
             parameters (`EXTRUDER_COLORS`, `TOOL_COLORS`, `FILAMENT_TYPE`, `EXTRUDER_TEMP`, `EXTRUDER_OTHER_LAYER_TEMP`).
          2. Footer scan (last 64 KB — covering SuperSlicer's trailing `; key = value` config block)
             for `; extruder_colour = ...`, `; filament_colour = ...`, `; filament_type = ...`,
             `; first_layer_temperature = ...`, and `; temperature = ...` so existing `.gcode` files sliced
             without `TOOL_COLORS=` on `START_PRINT` also populate all 4 `T0..T3` colors automatically."""
        meta = {
            "path": "",
            "header_extruder_colors": "",
            "header_tool_colors": "",
            "header_filament_type": "",
            "header_extruder_temp": "",
            "header_other_temp": "",
            "footer_extruder_colour": "",
            "footer_filament_colour": "",
            "footer_filament_type": "",
            "footer_first_temp": "",
            "footer_temp": "",
        }
        fpath = self._resolve_active_sd_gcode_path()
        if not fpath:
            return meta
        meta["path"] = fpath
        try:
            fsize = os.path.getsize(fpath)
            with open(fpath, "rb") as bf:
                head_txt = bf.read(65536).decode("utf-8", errors="ignore")
                for raw_ln in head_txt.splitlines():
                    ln = raw_ln.strip()
                    if ln.upper().startswith("START_PRINT "):
                        meta["header_extruder_colors"] = self._extract_start_print_kv(ln, "EXTRUDER_COLORS")
                        meta["header_tool_colors"] = self._extract_start_print_kv(ln, "TOOL_COLORS")
                        meta["header_filament_type"] = self._extract_start_print_kv(ln, "FILAMENT_TYPE")
                        meta["header_extruder_temp"] = self._extract_start_print_kv(ln, "EXTRUDER_TEMP")
                        meta["header_other_temp"] = self._extract_start_print_kv(ln, "EXTRUDER_OTHER_LAYER_TEMP")
                        break

                tail_offset = max(0, fsize - 65536)
                bf.seek(tail_offset)
                tail_txt = bf.read(65536).decode("utf-8", errors="ignore")
                footer_map = {
                    "extruder_colour": "footer_extruder_colour",
                    "extruder_color": "footer_extruder_colour",
                    "filament_colour": "footer_filament_colour",
                    "filament_color": "footer_filament_colour",
                    "filament_type": "footer_filament_type",
                    "first_layer_temperature": "footer_first_temp",
                    "temperature": "footer_temp",
                }
                for raw_ln in tail_txt.splitlines():
                    s = raw_ln.strip()
                    if not s.startswith(";") or "=" not in s:
                        continue
                    k_part, v_part = s[1:].split("=", 1)
                    k_norm = k_part.strip().lower()
                    dest_key = footer_map.get(k_norm)
                    if dest_key is not None:
                        meta[dest_key] = v_part.strip()
        except Exception:
            logging.warning("ROME: Non-fatal warning reading slicer metadata from '%s'", fpath, exc_info=True)

        if any(
            meta[k]
            for k in (
                "header_extruder_colors",
                "header_tool_colors",
                "footer_extruder_colour",
                "footer_filament_colour",
            )
        ):
            self._dbg_spool(
                13,
                "Recovered SD gcode metadata from '%s': hdr_tc='%s' hdr_ec='%s' ftr_ec='%s' ftr_fc='%s' ftr_ft='%s'"
                % (
                    os.path.basename(fpath),
                    meta["header_tool_colors"],
                    meta["header_extruder_colors"],
                    meta["footer_extruder_colour"],
                    meta["footer_filament_colour"],
                    meta["footer_filament_type"],
                ),
            )
        return meta

    def _recover_tool_colors_from_active_sd_file(self):
        """Backward-compatible helper returning header or footer color vector string from active SD `.gcode`."""
        meta = self._recover_slicer_metadata_from_active_sd_file()
        return (
            meta["header_tool_colors"]
            or meta["header_extruder_colors"]
            or meta["footer_filament_colour"]
            or meta["footer_extruder_colour"]
        )

    def _arm_bypass_and_restart_print(self, reason=""):
        """Arm one-shot preflight bypass for `self._preflight_blocked_filename` (or `'__manual__'`)
        and restart `SDCARD_PRINT_FILE FILENAME=\"...\"` (or replay `START_PRINT` when no SD filename)."""
        fname = self._preflight_blocked_filename
        bypass_token = fname if fname else "__manual__"
        self._preflight_bypass_filename = bypass_token
        self._preflight_paused = False
        self._preflight_empty_feeders = []
        self._preflight_mismatches = []
        self._set_display_text("")
        self._dbg_spool_preflight(
            12,
            "%s: armed one-shot preflight bypass for '%s' and restarting print"
            % (reason or "Preflight resolution", bypass_token),
        )
        self._dbg_preflight(41, "Preflight resolution '%s' restarting print (target='%s')" % (reason, bypass_token))
        if fname:
            clean_fn = fname.replace('"', "")
            self.gcode.run_script_from_command('SDCARD_PRINT_FILE FILENAME="%s"' % (clean_fn,))
        elif self._preflight_start_rawparams:
            self.gcode.run_script_from_command("START_PRINT " + self._preflight_start_rawparams)

    def _restart_print_without_bypass(self, reason=""):
        """Re-run `SDCARD_PRINT_FILE FILENAME=\"...\"` (or `START_PRINT`) without arming mismatch bypass
        so newly inserted feeders still run full preflight validation cleanly."""
        fname = self._preflight_blocked_filename
        self._preflight_paused = False
        self._preflight_empty_feeders = []
        self._set_display_text("")
        self._dbg_spool_preflight(
            12,
            "%s: all required feeder sensors triggered; restarting '%s'"
            % (reason or "Re-check Sensors & Start", fname or "START_PRINT"),
        )
        self._dbg_preflight(41, "Preflight recheck passed; restarting '%s'" % (fname or "START_PRINT",))
        if fname:
            clean_fn = fname.replace('"', "")
            self.gcode.run_script_from_command('SDCARD_PRINT_FILE FILENAME="%s"' % (clean_fn,))
        elif self._preflight_start_rawparams:
            self.gcode.run_script_from_command("START_PRINT " + self._preflight_start_rawparams)

    def _open_preflight_gate_prompt(self):
        """Open the deadlock-free Printer-Master `START_PRINT` preflight modal detailing Slicer expected vs
        Feeder actual for each flagged lane, offering `Continue Anyway`, `Update Feeder Tag to Slicer & Start`,
        `Re-check Sensors & Start`, and `Cancel / Open Spool Manager`."""
        empty = list(self._preflight_empty_feeders)
        mismatches = list(self._preflight_mismatches)
        fname = self._preflight_blocked_filename
        file_note = ("File: %s | " % (fname,)) if fname else ""
        text_lines = [
            "%sSTART_PRINT halted safely BEFORE homing or bed/chamber heating:" % (file_note,),
        ]
        for f_num in empty:
            spec = self._preflight_slicer_specs.get(f_num, {})
            exp_desc = spec.get("expected_desc", "filament required")
            text_lines.append(
                "  - Feeder %d (T%d): MISSING FILAMENT (sensor F%d empty | Slicer expects: %s | Saved: [%s])"
                % (f_num, f_num - 1, f_num, exp_desc, self._format_spool_inline(f_num))
            )
        for item in mismatches:
            text_lines.append("  - %s" % (item,))

        groups = []
        if empty:
            insert_btns = [
                ("Insert Spool F%d" % (f,), "ROME_INSERT_FILAMENT TOOL=%d" % (f,), "primary")
                for f in empty
            ]
            groups.append(insert_btns)

        if not empty:
            groups.append([
                (
                    "Continue Anyway (Keep Printer Tags)",
                    "_ROME_SPOOL_PROMPT_ACTION ACTION=PREFLIGHT_CONTINUE",
                    "warning",
                ),
                (
                    "Update Feeder Tag to Slicer & Start",
                    "_ROME_SPOOL_PROMPT_ACTION ACTION=PREFLIGHT_UPDATE_START",
                    "success",
                ),
            ])

        groups.append([
            (
                "Re-check Sensors & Start",
                "_ROME_SPOOL_PROMPT_ACTION ACTION=PREFLIGHT_RECHECK",
                "primary" if not empty else "success",
            ),
            (
                "Cancel / Open Spool Manager",
                "_ROME_SPOOL_PROMPT_ACTION ACTION=PREFLIGHT_CANCEL_MANAGER",
                "error",
            ),
        ])

        title = (
            "ROME Preflight Gate — Missing Filament"
            if empty and not mismatches
            else ("ROME Preflight Gate — Spool Color / Material Mismatch" if not empty else "ROME Preflight Gate — Check Feeders & Spool Tags")
        )
        self._emit_ui_prompt(
            title=title,
            text_lines=text_lines,
            button_groups=groups,
            footer_buttons=[("Close", "ROME_UI_CLOSE_PROMPT", "secondary")],
        )

    def _parse_preflight_required_feeders(self, param):
        """Parse 1-based required feeder list strictly from `TOOLS_USED` (0|1 / false|true list)
        when present, falling back cleanly to `INITIAL_TOOL` (or `[1]`) when `TOOLS_USED` is omitted."""
        required = []
        raw_used = str(param.get("TOOLS_USED", "") or "").strip()
        if raw_used:
            for idx, tok in enumerate(raw_used.split(",")):
                val = tok.strip().lower()
                if val in ("1", "true", "yes", "on"):
                    f_num = idx + 1
                    if 1 <= f_num <= self.tool_count and f_num not in required:
                        required.append(f_num)
            if required:
                return sorted(required)

        raw_init = param.get("INITIAL_TOOL", None)
        if raw_init is None or str(raw_init).strip() == "":
            raw_init = param.get("TOOL", None)
        if raw_init is not None and str(raw_init).strip() != "":
            try:
                init_f = int(float(str(raw_init).strip())) + 1
                if 1 <= init_f <= self.tool_count and init_f not in required:
                    required.append(init_f)
            except (TypeError, ValueError):
                pass
        if not required:
            required = [1]
        return sorted(required)

    @staticmethod
    def _pick_lane_token(vectors, z_idx, allow_scalar_fallback=False):
        """Return the first non-empty token at 0-based lane `z_idx` across ordered candidate `vectors`
        (falling back to index 0 of a 1-element scalar vector ONLY when `allow_scalar_fallback` is True)."""
        for vec in vectors:
            if not vec:
                continue
            if len(vec) > z_idx and vec[z_idx]:
                return vec[z_idx]
            if allow_scalar_fallback and len(vec) == 1 and vec[0]:
                return vec[0]
        return ""

    def _extract_slicer_lane_specs(self, required_feeders, param):
        """Extract positional `(swatch, raw_color, material, temp, expected_desc)` across ALL feeders `1..tool_count`,
        preferring non-empty `EXTRUDER_COLORS[i]`, then `TOOL_COLORS[i]`, then SD `.gcode` header `START_PRINT`
        tokens, and falling back to SuperSlicer `.gcode` footer `; extruder_colour` / `; filament_colour` /
        `; filament_type` / `; first_layer_temperature` comments."""
        req_set = set(int(x) for x in (required_feeders or []))
        p_ec_str = str(param.get("EXTRUDER_COLORS", "") or "").strip().strip('"').strip("'")
        p_tc_str = str(param.get("TOOL_COLORS", "") or "").strip().strip('"').strip("'")
        p_ft_str = str(param.get("FILAMENT_TYPE", "") or "").strip().strip('"').strip("'")
        p_et_str = str(param.get("EXTRUDER_TEMP", "") or "").strip()
        p_ot_str = str(param.get("EXTRUDER_OTHER_LAYER_TEMP", "") or "").strip()

        need_sd_meta = (not p_tc_str and not p_ec_str) or (not p_ft_str) or (not p_et_str and not p_ot_str)
        sd_meta = self._recover_slicer_metadata_from_active_sd_file() if need_sd_meta else {
            "header_extruder_colors": "",
            "header_tool_colors": "",
            "header_filament_type": "",
            "header_extruder_temp": "",
            "header_other_temp": "",
            "footer_extruder_colour": "",
            "footer_filament_colour": "",
            "footer_filament_type": "",
            "footer_first_temp": "",
            "footer_temp": "",
        }

        color_vecs = [
            self._split_slicer_vector(p_ec_str),
            self._split_slicer_vector(sd_meta["header_extruder_colors"]),
            self._split_slicer_vector(p_tc_str),
            self._split_slicer_vector(sd_meta["header_tool_colors"]),
            self._split_slicer_vector(sd_meta["footer_extruder_colour"]),
            self._split_slicer_vector(sd_meta["footer_filament_colour"]),
        ]
        type_vecs = [
            self._split_slicer_vector(p_ft_str),
            self._split_slicer_vector(sd_meta["header_filament_type"]),
            self._split_slicer_vector(sd_meta["footer_filament_type"]),
        ]
        temp_vecs = [
            self._split_slicer_vector(p_et_str),
            self._split_slicer_vector(p_ot_str),
            self._split_slicer_vector(sd_meta["header_extruder_temp"]),
            self._split_slicer_vector(sd_meta["header_other_temp"]),
            self._split_slicer_vector(sd_meta["footer_first_temp"]),
            self._split_slicer_vector(sd_meta["footer_temp"]),
        ]

        specs = {}
        resolved_colors = []
        for f_num in range(1, self.tool_count + 1):
            z_idx = f_num - 1
            is_used = f_num in req_set
            s_col_raw = self._pick_lane_token(color_vecs, z_idx, allow_scalar_fallback=is_used)
            s_swatch = self.snap_color_to_palette(s_col_raw, emit_log=True) if s_col_raw else None
            s_rgb = self.parse_hex_rgb(s_col_raw) if s_col_raw else None
            resolved_colors.append(s_col_raw)

            s_type = self._pick_lane_token(type_vecs, z_idx, allow_scalar_fallback=is_used)
            s_type_clean = s_type.strip().upper()

            s_temp = 0.0
            raw_t_tok = self._pick_lane_token(temp_vecs, z_idx, allow_scalar_fallback=is_used)
            if raw_t_tok:
                try:
                    s_temp = float(raw_t_tok)
                except (TypeError, ValueError):
                    s_temp = 0.0

            exp_parts = []
            if s_swatch is not None:
                exp_parts.append("%s (%s)" % (s_swatch["name"], s_col_raw))
            elif s_col_raw:
                exp_parts.append(s_col_raw)
            if s_type_clean:
                exp_parts.append(s_type_clean)
            if s_temp > 0.0:
                exp_parts.append("%.0fC" % (s_temp,))
            specs[f_num] = {
                "raw_color": s_col_raw,
                "rgb": s_rgb,
                "swatch": s_swatch,
                "material": s_type_clean,
                "temp": s_temp,
                "expected_desc": " ".join(exp_parts) if exp_parts else "unspecified",
            }

        summary_tc = ",".join(resolved_colors) if any(resolved_colors) else ""
        return summary_tc, specs

    def _sync_all_lanes_from_slicer(self, all_specs, required_feeders, origin="ROME_PREFLIGHT_CHECK"):
        """Sync and persist (`SAVE_VARIABLE` -> `rome_spool_1..4`) slicer colors (and `FILAMENT_TYPE` when provided)
        across ALL 4 lanes (`1..tool_count`), even when `TOOLS_USED` only uses 1 lane, without triggering
        color-mismatch abort popups when SuperSlicer updates slot colors.
        Preserves cross-polymer mismatch safety on active `required_feeders` when a used feeder already has a
        conflicting polymer family manually saved on the printer."""
        req_set = set(int(x) for x in (required_feeders or []))
        changed_lanes = []
        for f_num in range(1, self.tool_count + 1):
            spec = (all_specs or {}).get(f_num) or {}
            sw = spec.get("swatch")
            s_mat = str(spec.get("material", "") or "").strip().upper()
            s_tmp = float(spec.get("temp", 0.0) or 0.0)
            if sw is None and not s_mat:
                continue

            prev_tag = self.get_spool_tag(f_num)
            cur = dict(prev_tag or {"color_hex": "", "color_name": "", "material": "", "temp": 0})

            if sw is not None:
                cur["color_hex"] = sw["hex"]
                cur["color_name"] = sw["name"]

            if s_mat:
                saved_mat = str(cur.get("material", "") or "").strip().upper()
                same_family = False
                if saved_mat:
                    saved_fam = self._normalize_polymer_family(saved_mat)
                    slicer_fam = self._normalize_polymer_family(s_mat)
                    same_family = bool(
                        saved_fam == slicer_fam or (saved_fam == "PC_PA" and slicer_fam in ("PC", "PA"))
                    )
                saved_temp = int(cur.get("temp", 0) or 0)
                resolved_t = (
                    int(round(s_tmp))
                    if s_tmp >= 170.0
                    else self._default_temp_for_material(s_mat)
                )
                temp_close = (saved_temp < 170) or (s_tmp <= 0.0) or (abs(float(saved_temp) - s_tmp) < 25.0)
                if (not saved_mat) or (f_num not in req_set) or (same_family and temp_close):
                    cur["material"] = s_mat
                    cur["temp"] = resolved_t

            norm_new = self._normalize_spool_record(cur)
            if norm_new != prev_tag:
                self._persist_spool_tag(f_num, norm_new, refresh_ui=False)
                changed_lanes.append("F%d=[%s]" % (f_num, self._format_spool_inline(f_num)))

        self.refresh_ui_tool_status(reason="slicer_sync:" + str(origin), force=True)
        lane_state = ", ".join(
            "F%d(T%d)=[%s]" % (i, i - 1, self._format_spool_inline(i))
            for i in range(1, self.tool_count + 1)
        )
        self._dbg_spool(
            14,
            "Synced 4-lane slicer metadata (%s, changed=%d): %s"
            % (origin, len(changed_lanes), lane_state),
        )
        if changed_lanes:
            self.gcode.respond_info(
                "ROME SPOOL SYNC (%s): Updated %s." % (origin, ", ".join(changed_lanes))
            )

    def cmd_ROME_PREFLIGHT_CHECK(self, param):
        """G-code `ROME_PREFLIGHT_CHECK`: Preflight gate invoked at the start of `_USER_START_PRINT`
        BEFORE homing, bed heating, or chamber soaking.
        - When `sync_all_slicer_colors == 1` (default): syncs & persists (`rome_spool_1..4`) slicer colors
          (from `EXTRUDER_COLORS`, `TOOL_COLORS`, or active `.gcode` footer `; extruder_colour` / `; filament_colour`)
          and `FILAMENT_TYPE` across ALL 4 lanes (`1..4`) without color-mismatch abort popups, while restricting
          physical `filament_detected == True` checks strictly to `TOOLS_USED` (or `INITIAL_TOOL`).
        - When `sync_all_slicer_colors == 0`: enforces strict Printer-Master color & material checks on `TOOLS_USED`.
        - On failure (without armed one-shot bypass for `print_stats.filename`), resets `START_PRINT.is_printing_gcode = False`,
          opens an interactive resolution modal, and aborts cleanly via `command_error` (zero `PAUSE_BASE` deadlock)."""
        required = self._parse_preflight_required_feeders(param)
        self._preflight_required_feeders = list(required)
        self._preflight_warnings = []
        self._preflight_mismatches = []

        raw_getter = getattr(param, "get_raw_command_parameters", None)
        if callable(raw_getter):
            self._preflight_start_rawparams = str(raw_getter() or "").strip()
        else:
            params_dict = getattr(param, "get_command_parameters", lambda: {})()
            self._preflight_start_rawparams = " ".join("%s=%s" % (k, v) for k, v in params_dict.items())

        cur_filename = self._get_current_print_filename()
        raw_tc_str, specs = self._extract_slicer_lane_specs(required, param)
        self._preflight_slicer_specs = specs

        self._dbg_preflight(
            39,
            "Preflight checked required feeders=%s | filename='%s' | sync_all=%d | colors='%s' | FILAMENT_TYPE='%s'"
            % (required, cur_filename, self.sync_all_slicer_colors, raw_tc_str, str(param.get("FILAMENT_TYPE", "") or "")),
        )
        self._dbg_spool_preflight(
            8,
            "ROME_PREFLIGHT_CHECK started: filename='%s' | used_feeders=%s | sync_all=%d | colors='%s' | FILAMENT_TYPE='%s'"
            % (cur_filename, required, self.sync_all_slicer_colors, raw_tc_str, str(param.get("FILAMENT_TYPE", "") or "")),
        )

        # 0. Sync all 4 slicer filament colors (and non-conflicting types) across T0..T3 when `sync_all_slicer_colors == 1`
        if self.sync_all_slicer_colors == 1:
            self._sync_all_lanes_from_slicer(specs, required, origin="ROME_PREFLIGHT_CHECK")
            self._synced_slicer_colors_this_start = True

        # 1. Check armed one-shot preflight bypass for this exact filename (still verify sensors are not empty!)
        bypass_target = cur_filename if cur_filename else "__manual__"
        bypass_hit = (
            self._preflight_bypass_filename is not None
            and self._preflight_bypass_filename == bypass_target
        )

        empty = [f_num for f_num in required if not self.feeder_filament_present(f_num)]
        self._preflight_empty_feeders = list(empty)

        if bypass_hit and not empty:
            self._preflight_bypass_filename = None
            self._preflight_paused = False
            self._dbg_spool_preflight(
                9,
                "Consumed armed one-shot preflight bypass for '%s'; proceeding with START_PRINT" % (bypass_target,),
            )
            self.gcode.respond_info(
                "ROME PREFLIGHT: One-shot bypass active for '%s' — keeping printer spool tags and starting print."
                % (cur_filename or "START_PRINT",)
            )
            return
        if bypass_hit and empty:
            # Keep bypass clean if filament ran out before restart
            self._preflight_bypass_filename = None

        # 2. Auto-adopt untagged used feeders when `auto_adopt_untagged == 1` (relevant when `sync_all_slicer_colors == 0`)
        for f_num in required:
            tag = self.get_spool_tag(f_num)
            spec = specs.get(f_num, {})
            if tag is None and self.auto_adopt_untagged == 1:
                sw = spec.get("swatch")
                s_mat = spec.get("material", "")
                s_tmp = float(spec.get("temp", 0.0) or 0.0)
                if sw is not None or s_mat:
                    adopted_temp = (
                        int(round(s_tmp))
                        if (s_mat and s_tmp >= 170.0)
                        else (self._default_temp_for_material(s_mat) if s_mat else 0)
                    )
                    adopted = {
                        "color_hex": sw["hex"] if sw is not None else "",
                        "color_name": sw["name"] if sw is not None else "",
                        "material": s_mat,
                        "temp": adopted_temp,
                    }
                    self._persist_spool_tag(f_num, adopted)
                    self._dbg_spool_preflight(
                        10,
                        "Auto-adopted slicer tag onto untagged used Feeder %d (T%d): [%s]"
                        % (f_num, f_num - 1, self._format_spool_inline(f_num)),
                    )
                    self.gcode.respond_info(
                        "ROME PREFLIGHT: Auto-adopted slicer tag onto untagged Feeder %d (T%d): [%s]."
                        % (f_num, f_num - 1, self._format_spool_inline(f_num))
                    )

        # 3. Check every used feeder for color mismatch (only when sync_all_slicer_colors == 0)
        #    and polymer / temperature (>= 25 C) mismatch
        mismatches = []
        for f_num in required:
            tag = self.get_spool_tag(f_num)
            if tag is None:
                continue
            z_idx = f_num - 1
            spec = specs.get(f_num, {})
            reasons = []

            # (b) Color mismatch check (strict Printer-Master mode only: sync_all_slicer_colors == 0)
            if self.sync_all_slicer_colors == 0:
                saved_hex = str(tag.get("color_hex", "") or "").strip().lower()
                s_sw = spec.get("swatch")
                s_rgb = spec.get("rgb")
                if saved_hex and s_sw is not None and s_rgb is not None:
                    saved_sw = SPOOL_SWATCH_BY_HEX.get(saved_hex)
                    saved_rgb = saved_sw["rgb"] if saved_sw else self.parse_hex_rgb(saved_hex)
                    rgb_dist = self.perceptual_rgb_distance(s_rgb, saved_rgb) if saved_rgb else 999.0
                    if s_sw["hex"] != saved_hex and rgb_dist > PREFLIGHT_COLOR_RGB_TOLERANCE:
                        reasons.append(
                            "color saved %s (#%s) vs slicer %s (%s, dist %.0f)"
                            % (tag.get("color_name") or saved_hex, saved_hex, s_sw["name"], spec.get("raw_color"), rgb_dist)
                        )

            # (c) Material or temperature (>= 25 C) mismatch check
            saved_mat = str(tag.get("material", "") or "").strip().upper()
            saved_temp = int(tag.get("temp", 0) or 0)
            s_mat = str(spec.get("material", "") or "").strip().upper()
            s_temp = float(spec.get("temp", 0.0) or 0.0)

            if saved_mat and s_mat:
                tag_fam = self._normalize_polymer_family(saved_mat)
                slicer_fam = self._normalize_polymer_family(s_mat)
                if slicer_fam and tag_fam and slicer_fam != tag_fam and not (tag_fam == "PC_PA" and slicer_fam in ("PC", "PA")):
                    reasons.append("material saved %s vs slicer %s" % (saved_mat, s_mat))

            if saved_temp >= 170 and s_temp > 0.0:
                t_delta = abs(s_temp - float(saved_temp))
                if t_delta >= 25.0:
                    reasons.append("temp saved %dC vs slicer %.0fC (delta %.0fC)" % (saved_temp, s_temp, t_delta))

            if reasons:
                msg = (
                    "Feeder %d (T%d): Saved [%s] vs Slicer [%s] (%s)"
                    % (f_num, z_idx, self._format_spool_inline(f_num), spec.get("expected_desc", ""), "; ".join(reasons))
                )
                mismatches.append(msg)

        self._preflight_mismatches = list(mismatches)
        self._preflight_warnings = list(mismatches)

        # 4. If any check failed, reset START_PRINT.is_printing_gcode = False, open modal, and abort cleanly via gcmd.error(...)
        if empty or mismatches:
            self._preflight_paused = True
            self._preflight_blocked_filename = cur_filename
            if self.printer.lookup_object("gcode_macro START_PRINT", None) is not None:
                self.gcode.run_script_from_command(
                    "SET_GCODE_VARIABLE MACRO=START_PRINT VARIABLE=is_printing_gcode VALUE=False"
                )

            summary_parts = []
            if empty:
                summary_parts.append("missing filament on %s" % (", ".join("F%d" % (f,) for f in empty),))
            if mismatches:
                summary_parts.append("%d spool mismatch(es)" % (len(mismatches),))
            summary_str = "; ".join(summary_parts)

            for m_line in mismatches:
                self.report_error("PREFLIGHT MISMATCH — " + m_line)
            if empty:
                self.report_error(
                    "PREFLIGHT EMPTY FEEDER — Required feeder(s) %s do not detect filament."
                    % (", ".join("F%d" % (f,) for f in empty),)
                )

            self._set_display_text("Preflight blocked: %s" % (summary_str,))
            self._dbg_preflight(40, "Preflight gate blocked START_PRINT (%s); opening resolution modal" % (summary_str,))
            self._dbg_spool_preflight(
                11,
                "Blocked START_PRINT before homing/heating (filename='%s', empty=%s, mismatches=%d)"
                % (cur_filename, empty, len(mismatches)),
            )
            self._open_preflight_gate_prompt()
            err_fn = getattr(param, "error", None)
            err_msg = "ROME Preflight halted START_PRINT before heating (%s). Resolve in Mainsail popup." % (summary_str,)
            if callable(err_fn):
                raise err_fn(err_msg)
            raise self.printer.command_error(err_msg)

        self._preflight_paused = False
        self._preflight_blocked_filename = ""

    def cmd_ROME_PREFLIGHT_RECHECK(self, param):
        """G-code `ROME_PREFLIGHT_RECHECK`: re-verify required feeder sensors and restart `SDCARD_PRINT_FILE`."""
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
            self._open_preflight_gate_prompt()
            return
        self._restart_print_without_bypass(reason="ROME_PREFLIGHT_RECHECK")

    def cmd_ROME_PREFLIGHT_DEBUG(self, param):
        """G-code `ROME_PREFLIGHT_DEBUG [ENABLE=0|1]`: toggle or query `[ROME-DBG-39..41]` / `[ROME-SPOOL-DBG-08..12]` preflight logging."""
        raw = param.get("ENABLE", None)
        if raw is not None:
            self.DEBUG_PREFLIGHT = str(raw).strip().lower() not in ("0", "false", "no", "off")
        self.gcode.respond_info("ROME_PREFLIGHT_DEBUG: debug_preflight=%s" % (self.DEBUG_PREFLIGHT,))

    def cmd_ROME_PREFLIGHT_STATUS(self, param):
        """G-code `ROME_PREFLIGHT_STATUS`: inspect last ROME preflight check result, bypass latch, spool tags, and debug flag."""
        spool_str = ", ".join(
            "F%d=[%s]" % (i, self._format_spool_inline(i))
            for i in range(1, self.tool_count + 1)
        )
        self.gcode.respond_info(
            "ROME_PREFLIGHT_STATUS: blocked=%s | filename='%s' | bypass_armed=%s | sync_all_slicer_colors=%d | required=%s | empty=%s | mismatches=%d | debug_preflight=%s | spools=[%s]"
            % (
                self._preflight_paused,
                self._preflight_blocked_filename,
                self._preflight_bypass_filename,
                self.sync_all_slicer_colors,
                self._preflight_required_feeders,
                self._preflight_empty_feeders,
                len(self._preflight_mismatches),
                self.DEBUG_PREFLIGHT,
                spool_str,
            )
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
            "preflight_bypass_filename": self._preflight_bypass_filename,
            "auto_prompt_on_insert": int(self.auto_prompt_on_insert),
            "auto_adopt_untagged": int(self.auto_adopt_untagged),
            "sync_all_slicer_colors": int(self.sync_all_slicer_colors),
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
                "spool": bool(self.DEBUG_SPOOL),
                "preflight": bool(self.DEBUG_PREFLIGHT),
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
        if self.printer.is_shutdown():
            return self.reactor.NEVER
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
        self.gcode.register_command('ROME_SET_SPOOL', self.cmd_ROME_SET_SPOOL, desc=("Assign persistent color swatch, material, and default temp to ROME feeder 1..4"))
        self.gcode.register_command('ROME_CLEAR_SPOOL', self.cmd_ROME_CLEAR_SPOOL, desc=("Clear persistent color & material tag on ROME feeder 1..4"))
        self.gcode.register_command('ROME_SPOOL_MANAGER', self.cmd_ROME_SPOOL_MANAGER, desc=("Open 4-feeder ROME spool color & material overview modal"))
        self.gcode.register_command('ROME_SPOOL_STATUS', self.cmd_ROME_SPOOL_STATUS, desc=("Inspect 3-state ROME T0..T3 visual tokens, palette config, and saved feeder spool tags"))
        self.gcode.register_command('ROME_SPOOL_DEBUG', self.cmd_ROME_SPOOL_DEBUG, desc=("Toggle or inspect [ROME-SPOOL-DBG-01..12] spool & preflight logging (ENABLE=0|1)"))
        self.gcode.register_command('_ROME_SPOOL_PROMPT_ACTION', self.cmd_ROME_SPOOL_PROMPT_ACTION, desc=("Handle interactive ROME spool configuration & START_PRINT preflight modal buttons"))
        self.gcode.register_command('_ROME_SPOOL_TAG_PROMPT', self.cmd_ROME_SPOOL_TAG_PROMPT, desc=("Open color & material picker modal for a ROME feeder"))
        self.gcode.register_command('ROME_PREFLIGHT_CHECK', self.cmd_ROME_PREFLIGHT_CHECK, desc=("Deadlock-free Printer-Master preflight sensor, color, and material gate before START_PRINT heating"))
        self.gcode.register_command('ROME_PREFLIGHT_RECHECK', self.cmd_ROME_PREFLIGHT_RECHECK, desc=("Re-verify required feeders after preflight block and restart print"))
        self.gcode.register_command('ROME_PREFLIGHT_DEBUG', self.cmd_ROME_PREFLIGHT_DEBUG, desc=("Toggle or inspect preflight check logging (ENABLE=0|1)"))
        self.gcode.register_command('ROME_PREFLIGHT_STATUS', self.cmd_ROME_PREFLIGHT_STATUS, desc=("Inspect last ROME preflight check state, bypass latch, and spool tags"))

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
        Otherwise performs a clean per-print state reset (while preserving UI infinite_spool).
        Also syncs all 4 slicer filament colors when `sync_all_slicer_colors == 1` if `ROME_PREFLIGHT_CHECK`
        was not already executed in `_USER_START_PRINT`."""
        already_synced = self._synced_slicer_colors_this_start
        self._synced_slicer_colors_this_start = False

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

        if self.sync_all_slicer_colors == 1 and not already_synced:
            required = self._parse_preflight_required_feeders(param)
            _, all_specs = self._extract_slicer_lane_specs(required, param)
            self._sync_all_lanes_from_slicer(all_specs, required, origin="ROME_INIT_PRINT")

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
        """G-code F_INSERT: feeder filament-insert callback (guarded during active/paused prints).
        When triggered while truly idle and `auto_prompt_on_insert == 1`, opens the non-blocking
        Mainsail spool color & material configuration dialog after bowden pre-feed completes."""
        tool = param.get_int('TOOL', None)
        if not self.validate_tool_index(tool, context="F_INSERT"):
            return
        was_idle = self._is_printer_truly_idle()
        pre_Occupied = bool(self.toolhead_filament_sensor_triggered() and int(self.Selected_Filament) == int(tool))
        auto_resume = self.filament_insert(tool)
        self.refresh_ui_tool_status(reason="cmd_F_INSERT:F%d" % (tool,))
        if auto_resume:
            self.gcode.run_script_from_command('_AUTOLOAD_RESUME_AFTER_INSERT TOOL=' + str(tool))
        elif (
            was_idle
            and not pre_Occupied
            and self.auto_prompt_on_insert == 1
            and self.get_print_state() not in ("printing", "paused")
            and not self._is_printing_gcode_active()
        ):
            self._dbg_spool(6, "Idle F_INSERT finished on Feeder %d; opening spool config modal" % (tool,))
            self._open_spool_config_prompt(
                tool,
                origin="insert",
                extra_note="Filament detected and pre-fed up reverse bowden on Feeder %d (T%d)." % (tool, tool - 1),
            )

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
            if self.printer.is_shutdown():
                return False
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
                    if self.printer.is_shutdown() or not self.toolhead_filament_sensor_triggered():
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
            if self.printer.is_shutdown():
                return False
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
                if self.printer.is_shutdown():
                    return False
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
        self._install_adaptive_heat_soak_fork_guard()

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
        self._install_adaptive_heat_soak_fork_guard()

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

