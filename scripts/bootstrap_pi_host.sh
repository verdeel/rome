#!/usr/bin/env bash
# Idempotently bootstrap host-owned ~/printer_data/config/printer.cfg and moonraker.conf
# on a freshly flashed RatOS 2.1.3 Raspberry Pi while keeping both as regular local files
# (never symlinked, so Klipper SAVE_CONFIG and Moonraker updates work cleanly).
#
# Usage:
#   bash ~/rome/scripts/bootstrap_pi_host.sh [--dry-run] [--skip-install] [-d|--debug]

set -euo pipefail

DEBUG_BOOTSTRAP="${DEBUG_BOOTSTRAP:-0}"
DRY_RUN=0
SKIP_INSTALL=0
CONFIG_DIR="${HOME}/printer_data/config"

if [ "${EUID:-$(id -u)}" -eq 0 ]; then
    echo "ERROR: Do not run bootstrap_pi_host.sh as root (run as 'pi')." >&2
    exit 1
fi

function usage {
    echo "Usage: $0 [--config-dir <dir>] [--dry-run] [--skip-install] [-d|--debug]"
    echo "  --config-dir <dir>  Target Klipper config dir (default: ~/printer_data/config)"
    echo "  --dry-run           Preview merges without modifying files or restarting services"
    echo "  --skip-install      Bootstrap printer.cfg & moonraker.conf without running install.sh"
    echo "  -d, --debug         Enable numbered [BOOT-DBG-xx] trace output (or DEBUG_BOOTSTRAP=1)"
}

function dbg {
    local step="$1"
    shift
    if [ "${DEBUG_BOOTSTRAP}" = "1" ] || [ "${DEBUG_BOOTSTRAP}" = "true" ] || [ "${DEBUG_BOOTSTRAP}" = "TRUE" ]; then
        printf '[BOOT-DBG-%02d] %s\n' "${step}" "$*"
    fi
}

while [ $# -gt 0 ]; do
    case "$1" in
        --config-dir)
            if [ $# -lt 2 ]; then
                echo "ERROR: --config-dir requires a directory argument." >&2
                exit 1
            fi
            CONFIG_DIR="$2"
            shift 2
            ;;
        --dry-run)
            DRY_RUN=1
            shift
            ;;
        --skip-install)
            SKIP_INSTALL=1
            shift
            ;;
        -d|--debug)
            DEBUG_BOOTSTRAP="1"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "ERROR: Unknown argument '$1'." >&2
            usage >&2
            exit 1
            ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PRINTER_CFG="${CONFIG_DIR}/printer.cfg"
MOONRAKER_CONF="${CONFIG_DIR}/moonraker.conf"
RATOS_VARS_CFG="${CONFIG_DIR}/ratos-variables.cfg"
CROWSNEST_CONF="${CONFIG_DIR}/crowsnest.conf"
THEME_CUSTOM_CSS="${CONFIG_DIR}/.theme/custom.css"
REF_RATOS_VARS_CFG="${REPO_DIR}/reference/ratos-variables.cfg"
REF_CUSTOM_CSS="${REPO_DIR}/reference/custom.css"
SEED_CROWSNEST_CONF="${REPO_DIR}/reference/crowsnest.conf"
if [ ! -f "${SEED_CROWSNEST_CONF}" ]; then
    SEED_CROWSNEST_CONF="${REPO_DIR}/printer_custom/crowsnest.conf"
fi

dbg 1 "Config dir='${CONFIG_DIR}', repo='${REPO_DIR}', dry_run=${DRY_RUN}, skip_install=${SKIP_INSTALL}."

for host_file in "${PRINTER_CFG}" "${MOONRAKER_CONF}"; do
    if [ ! -e "${host_file}" ]; then
        echo "ERROR: Expected host file '${host_file}' does not exist." >&2
        exit 1
    fi
    if [ -L "${host_file}" ]; then
        echo "ERROR: '${host_file}' is a symlink! Host-owned files must remain regular local files." >&2
        exit 1
    fi
done
if [ -L "${RATOS_VARS_CFG}" ]; then
    echo "ERROR: '${RATOS_VARS_CFG}' is a symlink! Host-owned files must remain regular local files." >&2
    exit 1
fi
dbg 2 "Verified printer.cfg, moonraker.conf, and ratos-variables.cfg are non-symlinked local files."

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: python3 is required on the Raspberry Pi to merge host configuration blocks safely." >&2
    exit 1
fi

TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
MERGE_RESULT="$(python3 - "${PRINTER_CFG}" "${MOONRAKER_CONF}" "${RATOS_VARS_CFG}" "${REF_RATOS_VARS_CFG}" "${CROWSNEST_CONF}" "${SEED_CROWSNEST_CONF}" "${TIMESTAMP}" "${DRY_RUN}" "${THEME_CUSTOM_CSS}" "${REF_CUSTOM_CSS}" <<'PYEOF'
import ast
import configparser
import glob
import os
import re
import shutil
import subprocess
import sys

printer_path, moonraker_path, vars_path, ref_vars_path, crowsnest_path, seed_crowsnest_path, ts, dry_run_str = sys.argv[1:9]
theme_css_dest = sys.argv[9] if len(sys.argv) > 9 else ""
ref_theme_css = sys.argv[10] if len(sys.argv) > 10 else ""
dry_run = dry_run_str == "1"


def has_section(text: str, sec_name: str) -> bool:
    pat = r"(?m)^\[%s\]\s*(?:[#;].*)?$" % re.escape(sec_name)
    return re.search(pat, text) is not None


# --- 1. Merge printer.cfg (strictly above SAVE_CONFIG boundary) ---
with open(printer_path, "r", encoding="utf-8") as f:
    p_orig = f.read()

save_marker = "#*# <---------------------- SAVE_CONFIG ---------------------->"
if save_marker in p_orig:
    idx = p_orig.index(save_marker)
    p_active = p_orig[:idx]
    p_save = p_orig[idx:]
else:
    p_active = p_orig
    p_save = ""

p_changes = []

# Upgrade stock uncalibrated RatOS template PID placeholders if still untouched
stock_ext_pid = re.compile(
    r"(\[extruder\][^\[]*?pid_kp:\s*)28\.413(\s*\r?\npid_ki:\s*)1\.334(\s*\r?\npid_kd:\s*)151\.300",
    re.IGNORECASE,
)
if stock_ext_pid.search(p_active) and "pid_kp" not in p_save.lower():
    p_active = stock_ext_pid.sub(r"\g<1>31.759\g<2>4.072\g<3>61.931", p_active, count=1)
    p_changes.append("updated stock [extruder] PID to V-Core 3.1 Rapido UHF baseline")

stock_bed_pid = re.compile(
    r"(\[heater_bed\][^\[]*?pid_Kp:\s*)22\.2(\s*\r?\npid_Ki:\s*)1\.08(\s*\r?\npid_Kd:\s*)114\b",
    re.IGNORECASE,
)
if stock_bed_pid.search(p_active) and "pid_kp" not in p_save.lower():
    p_active = stock_bed_pid.sub(r"\g<1>65.184\g<2>2.120\g<3>501.103", p_active, count=1)
    p_changes.append("updated stock [heater_bed] PID to V-Core 3.1 bed baseline")

append_blocks = []

inc_lines = []
if not has_section(p_active, "include customconfig.cfg"):
    inc_lines.append("[include customconfig.cfg]")
if not has_section(p_active, "include custombeacon.cfg"):
    inc_lines.append("[include custombeacon.cfg]")
if inc_lines:
    append_blocks.append(
        "# --- V-Core 3.1 + ROME Custom Includes (customconfig.cfg also includes customtuning.cfg) ---\n"
        + "\n".join(inc_lines)
    )
    p_changes.append("added " + ", ".join(inc_lines))

if not has_section(p_active, "input_shaper") and "[input_shaper]" not in p_save:
    append_blocks.append(
        "[input_shaper]\n"
        "shaper_freq_x: 74.6\n"
        "shaper_freq_y: 46.8\n"
        "shaper_type: mzv"
    )
    p_changes.append("added [input_shaper] baseline")

if not has_section(p_active, "temperature_sensor chamber_heater_core"):
    append_blocks.append(
        "[temperature_sensor chamber_heater_core]\n"
        "sensor_type: ATC Semitec 104NT-4-R025H42G\n"
        "sensor_pin: PF6\n"
        "min_temp: 0\n"
        "max_temp: 160"
    )
    p_changes.append("added [temperature_sensor chamber_heater_core]")

if not has_section(p_active, "heater_generic chamber_heater"):
    append_blocks.append(
        "[heater_generic chamber_heater]\n"
        "gcode_id: chamber\n"
        "heater_pin: PB11\n"
        "sensor_type: ATC Semitec 104NT-4-R025H42G\n"
        "sensor_pin: PF7\n"
        "smooth_time: 0.4\n"
        "control: pid\n"
        "pid_Kp: 7.0\n"
        "pid_Ki: 0.08\n"
        "pid_Kd: 120.0\n"
        "pwm_cycle_time: 0.1\n"
        "max_power: 0.4\n"
        "min_temp: 0\n"
        "max_temp: 150"
    )
    p_changes.append("added [heater_generic chamber_heater]")

if not has_section(p_active, "verify_heater chamber_heater"):
    append_blocks.append(
        "[verify_heater chamber_heater]\n"
        "max_error: 3000\n"
        "check_gain_time: 2800\n"
        "hysteresis: 80\n"
        "heating_gain: 1"
    )
    p_changes.append("added [verify_heater chamber_heater]")

if not has_section(p_active, "idle_timeout"):
    append_blocks.append(
        "[idle_timeout]\n"
        "timeout: 21600"
    )
    p_changes.append("added [idle_timeout] (21600 s)")

if append_blocks:
    p_active = p_active.rstrip() + "\n\n" + "\n\n".join(append_blocks) + "\n\n"

p_new = p_active + p_save
p_modified = p_new != p_orig

if p_modified and not dry_run:
    p_bak = f"{printer_path}.bak.{ts}"
    shutil.copy2(printer_path, p_bak)
    with open(printer_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(p_new)


# --- 2. Merge moonraker.conf ---
with open(moonraker_path, "r", encoding="utf-8") as f:
    m_orig = f.read()

m_new = m_orig
m_changes = []

if not has_section(m_new, "file_manager"):
    m_new = m_new.rstrip() + "\n\n[file_manager]\nenable_object_processing: True\n"
    m_changes.append("added [file_manager] enable_object_processing: True")
elif re.search(r"(?mi)^\s*enable_object_processing\s*[:=]\s*False\b", m_new):
    m_new = re.sub(
        r"(?mi)^(\s*enable_object_processing\s*[:=]\s*)False\b",
        r"\g<1>True",
        m_new,
        count=1,
    )
    m_changes.append("flipped enable_object_processing: False -> True under [file_manager]")
elif not re.search(r"(?mi)^\s*enable_object_processing\s*[:=]\s*True\b", m_new):
    m_new = re.sub(
        r"(?m)^(\[file_manager\]\s*)$",
        r"\1\nenable_object_processing: True",
        m_new,
        count=1,
    )
    m_changes.append("enabled enable_object_processing: True under [file_manager]")

if not has_section(m_new, "update_manager rome"):
    m_new = (
        m_new.rstrip()
        + "\n\n[update_manager rome]\n"
        "type: git_repo\n"
        "channel: dev\n"
        "primary_branch: ratos-2.1\n"
        "path: ~/rome\n"
        "origin: https://github.com/verdeel/rome.git\n"
        "is_system_service: False\n"
        "managed_services: klipper\n"
        "install_script: install.sh\n"
    )
    m_changes.append("added [update_manager rome] (primary_branch: ratos-2.1)")
else:
    updated_branch, n_sub = re.subn(
        r"(?m)^(\[update_manager rome\][^\[]*?primary_branch\s*[:=]\s*)(?!ratos-2\.1\b)\S+",
        r"\g<1>ratos-2.1",
        m_new,
        count=1,
    )
    if n_sub > 0 and updated_branch != m_new:
        m_new = updated_branch
        m_changes.append("updated [update_manager rome] primary_branch -> ratos-2.1")

m_modified = m_new != m_orig
if m_modified and not dry_run:
    m_bak = f"{moonraker_path}.bak.{ts}"
    shutil.copy2(moonraker_path, m_bak)
    with open(moonraker_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(m_new)


# --- 3. Seed backed-up `pid_prof_*` & `ratos_skew_profile` entries into ratos-variables.cfg without clobbering local probe/IDEX vars ---
v_modified = False
v_changes = []

ref_seed_entries = {}
if os.path.isfile(ref_vars_path):
    ref_cp = configparser.ConfigParser()
    ref_cp.read(ref_vars_path, encoding="utf-8")
    if ref_cp.has_section("Variables"):
        for k, raw_v in ref_cp.items("Variables"):
            if k.startswith("pid_prof_"):
                try:
                    parsed_v = ast.literal_eval(raw_v)
                    if isinstance(parsed_v, dict) and "%" not in repr(parsed_v):
                        ref_seed_entries[k] = parsed_v
                except Exception:
                    pass
            elif k.startswith("rome_spool_"):
                try:
                    parsed_spool = ast.literal_eval(raw_v)
                    if isinstance(parsed_spool, dict) and "%" not in repr(parsed_spool):
                        ref_seed_entries[k] = parsed_spool
                except Exception:
                    pass
            elif k == "ratos_skew_profile":
                try:
                    parsed_skew = ast.literal_eval(raw_v)
                    if isinstance(parsed_skew, str) and parsed_skew.strip() and "%" not in repr(parsed_skew):
                        ref_seed_entries[k] = parsed_skew.strip()
                except Exception:
                    pass

if ref_seed_entries:
    local_vars = {}
    local_exists = os.path.isfile(vars_path)
    if local_exists:
        loc_cp = configparser.ConfigParser()
        loc_cp.read(vars_path, encoding="utf-8")
        if loc_cp.has_section("Variables"):
            for k, raw_v in loc_cp.items("Variables"):
                local_vars[k] = ast.literal_eval(raw_v)

    seeded_names = []
    for k, seed_val in sorted(ref_seed_entries.items()):
        if k not in local_vars:
            local_vars[k] = seed_val
            seeded_names.append(k)

    if seeded_names:
        v_modified = True
        v_changes.append(f"seeded {len(seeded_names)} variable(s): {', '.join(seeded_names)}")
        if not dry_run:
            if local_exists:
                shutil.copy2(vars_path, f"{vars_path}.bak.{ts}")
            out_cp = configparser.ConfigParser()
            out_cp.add_section("Variables")
            for k, val in sorted(local_vars.items()):
                out_cp.set("Variables", k, repr(val))
            tmp_v = f"{vars_path}.boot_tmp"
            with open(tmp_v, "w", encoding="utf-8", newline="\n") as f:
                out_cp.write(f)
            os.replace(tmp_v, vars_path)

print("PRINTER_MODIFIED=" + ("1" if p_modified else "0"))
print("PRINTER_SUMMARY=" + ("; ".join(p_changes) if p_changes else "already up to date"))
print("MOONRAKER_MODIFIED=" + ("1" if m_modified else "0"))
print("MOONRAKER_SUMMARY=" + ("; ".join(m_changes) if m_changes else "already up to date"))
print("VARS_MODIFIED=" + ("1" if v_modified else "0"))
print("VARS_SUMMARY=" + ("; ".join(v_changes) if v_changes else "no missing pid_prof_* or ratos_skew_profile entries to seed"))


# --- 4. Materialize & configure local host-owned crowsnest.conf (auto-detecting V4L2 camera device cleanly) ---
def detect_best_v4l2_device(current_dev: str) -> str:
    cur = (current_dev or "").strip()
    if cur.startswith("/dev/v4l/by-id/") and os.path.exists(cur):
        return cur
    by_id = sorted(glob.glob("/dev/v4l/by-id/*"))
    if by_id:
        idx0 = [p for p in by_id if p.endswith("-video-index0")]
        return idx0[0] if idx0 else by_id[0]
    v4l_sys = sorted(glob.glob("/sys/class/video4linux/video*"))
    preferred_nodes = []
    fallback_nodes = []
    for sys_dir in v4l_sys:
        dev_name = os.path.basename(sys_dir)
        dev_node = f"/dev/{dev_name}"
        if not os.path.exists(dev_node):
            continue
        label = ""
        name_file = os.path.join(sys_dir, "name")
        if os.path.isfile(name_file):
            try:
                with open(name_file, "r", encoding="utf-8", errors="ignore") as nf:
                    label = nf.read().strip().lower()
            except OSError:
                pass
        if label.startswith(("bcm2835-", "rpi-hevc", "pispbe")):
            fallback_nodes.append(dev_node)
        else:
            preferred_nodes.append(dev_node)
    if preferred_nodes:
        return preferred_nodes[0]
    if cur and os.path.exists(cur):
        return cur
    return "/dev/video0"


c_modified = False
c_changes = []
was_symlink = os.path.islink(crowsnest_path)
c_exists = os.path.exists(crowsnest_path)

if c_exists:
    with open(crowsnest_path, "r", encoding="utf-8") as cf:
        c_orig = cf.read()
elif os.path.isfile(seed_crowsnest_path):
    with open(seed_crowsnest_path, "r", encoding="utf-8") as cf:
        c_orig = cf.read()
    c_changes.append("seeded from template")
else:
    c_orig = (
        "[crowsnest]\n"
        "log_path: /home/pi/printer_data/logs/crowsnest.log\n"
        "log_level: quiet\n"
        "delete_log: true\n"
        "no_proxy: false\n\n"
        "[cam 1]\n"
        "mode: ustreamer\n"
        "enable_rtsp: false\n"
        "rtsp_port: 8554\n"
        "port: 8080\n"
        "device: /dev/video0\n"
        "resolution: 640x480\n"
        "max_fps: 15\n"
    )
    c_changes.append("created default crowsnest.conf")

c_new = c_orig
c_new, n_ll = re.subn(r"(?mi)^(\s*log_level\s*:\s*)(?!quiet\b)\S+", r"\g<1>quiet", c_new, count=1)
if n_ll > 0:
    c_changes.append("set log_level: quiet")
c_new, n_dl = re.subn(r"(?mi)^(\s*delete_log\s*:\s*)(?!true\b)\S+", r"\g<1>true", c_new, count=1)
if n_dl > 0:
    c_changes.append("set delete_log: true")

m_dev = re.search(r"(?mi)^\s*device\s*:\s*(\S+)", c_new)
cur_dev = m_dev.group(1) if m_dev else "/dev/video0"
best_dev = detect_best_v4l2_device(cur_dev)
if best_dev != cur_dev and m_dev is not None:
    c_new = re.sub(r"(?mi)^(\s*device\s*:\s*)\S+", lambda m: m.group(1) + best_dev, c_new, count=1)
    c_changes.append(f"updated camera device {cur_dev} -> {best_dev}")

if was_symlink:
    c_changes.insert(0, "materialized symlink into local host-owned file")

c_modified = bool(was_symlink or (not c_exists) or (c_new != c_orig))
if c_modified and not dry_run:
    if c_exists and not was_symlink:
        shutil.copy2(crowsnest_path, f"{crowsnest_path}.bak.{ts}")
    if was_symlink:
        os.unlink(crowsnest_path)
    tmp_c = f"{crowsnest_path}.boot_tmp"
    with open(tmp_c, "w", encoding="utf-8", newline="\n") as cf:
        cf.write(c_new if c_new.endswith("\n") else (c_new + "\n"))
    os.replace(tmp_c, crowsnest_path)

print("CROWSNEST_MODIFIED=" + ("1" if c_modified else "0"))
print("CROWSNEST_SUMMARY=" + ("; ".join(c_changes) if c_changes else f"already configured (device={cur_dev})"))

# --- 5. Deploy Mainsail .theme/custom.css (pure LF, local host file) ---
t_modified = False
t_summary = "reference/custom.css not supplied"
if theme_css_dest and ref_theme_css and os.path.isfile(ref_theme_css):
    src_bytes = open(ref_theme_css, "rb").read().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    t_was_link = os.path.islink(theme_css_dest)
    t_exists = os.path.exists(theme_css_dest)
    cur_bytes = open(theme_css_dest, "rb").read() if (t_exists and not t_was_link) else None
    if t_was_link or (not t_exists) or (cur_bytes != src_bytes):
        t_modified = True
        t_summary = f"installed pure-LF .theme/custom.css ({len(src_bytes)} bytes)"
        if not dry_run:
            os.makedirs(os.path.dirname(theme_css_dest), exist_ok=True)
            if t_exists and not t_was_link:
                shutil.copy2(theme_css_dest, f"{theme_css_dest}.bak.{ts}")
            if t_was_link:
                os.unlink(theme_css_dest)
            tmp_t = f"{theme_css_dest}.boot_tmp"
            with open(tmp_t, "wb") as tf:
                tf.write(src_bytes)
            os.replace(tmp_t, theme_css_dest)
            t_dir = os.path.dirname(theme_css_dest)
            if os.path.exists(os.path.join(t_dir, ".git")):
                subprocess.run(
                    ["git", "-C", t_dir, "update-index", "--skip-worktree", "custom.css"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
    else:
        t_summary = f"already up to date ({len(src_bytes)} bytes)"

print("THEME_CSS_MODIFIED=" + ("1" if t_modified else "0"))
print("THEME_CSS_SUMMARY=" + t_summary)
PYEOF
)"

PRINTER_MODIFIED="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^PRINTER_MODIFIED=//p')"
PRINTER_SUMMARY="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^PRINTER_SUMMARY=//p')"
MOONRAKER_MODIFIED="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^MOONRAKER_MODIFIED=//p')"
MOONRAKER_SUMMARY="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^MOONRAKER_SUMMARY=//p')"
VARS_MODIFIED="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^VARS_MODIFIED=//p')"
VARS_SUMMARY="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^VARS_SUMMARY=//p')"
CROWSNEST_MODIFIED="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^CROWSNEST_MODIFIED=//p')"
CROWSNEST_SUMMARY="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^CROWSNEST_SUMMARY=//p')"
THEME_CSS_MODIFIED="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^THEME_CSS_MODIFIED=//p')"
THEME_CSS_SUMMARY="$(printf '%s\n' "${MERGE_RESULT}" | sed -n 's/^THEME_CSS_SUMMARY=//p')"

dbg 3 "printer.cfg modified=${PRINTER_MODIFIED} (${PRINTER_SUMMARY})"
dbg 4 "moonraker.conf modified=${MOONRAKER_MODIFIED} (${MOONRAKER_SUMMARY}); ratos-variables.cfg modified=${VARS_MODIFIED} (${VARS_SUMMARY}); crowsnest.conf modified=${CROWSNEST_MODIFIED} (${CROWSNEST_SUMMARY}); .theme/custom.css modified=${THEME_CSS_MODIFIED} (${THEME_CSS_SUMMARY})"

echo "=== RatOS 2.1.3 Host Config Bootstrap ==="
if [ "${DRY_RUN}" -eq 1 ]; then
    echo "  [DRY-RUN] printer.cfg        : ${PRINTER_SUMMARY}"
    echo "  [DRY-RUN] moonraker.conf     : ${MOONRAKER_SUMMARY}"
    echo "  [DRY-RUN] ratos-variables.cfg: ${VARS_SUMMARY}"
    echo "  [DRY-RUN] crowsnest.conf     : ${CROWSNEST_SUMMARY}"
    echo "  [DRY-RUN] .theme/custom.css  : ${THEME_CSS_SUMMARY}"
    exit 0
fi

if [ "${PRINTER_MODIFIED}" = "1" ]; then
    echo "  [UPDATED] ${PRINTER_CFG} (backup: ${PRINTER_CFG}.bak.${TIMESTAMP})"
    echo "            -> ${PRINTER_SUMMARY}"
else
    echo "  [OK]      ${PRINTER_CFG} (${PRINTER_SUMMARY})"
fi

if [ "${MOONRAKER_MODIFIED}" = "1" ]; then
    echo "  [UPDATED] ${MOONRAKER_CONF} (backup: ${MOONRAKER_CONF}.bak.${TIMESTAMP})"
    echo "            -> ${MOONRAKER_SUMMARY}"
else
    echo "  [OK]      ${MOONRAKER_CONF} (${MOONRAKER_SUMMARY})"
fi

if [ "${VARS_MODIFIED}" = "1" ]; then
    echo "  [UPDATED] ${RATOS_VARS_CFG} -> ${VARS_SUMMARY}"
else
    echo "  [OK]      ${RATOS_VARS_CFG} (${VARS_SUMMARY})"
fi

if [ "${CROWSNEST_MODIFIED}" = "1" ]; then
    echo "  [UPDATED] ${CROWSNEST_CONF} -> ${CROWSNEST_SUMMARY}"
else
    echo "  [OK]      ${CROWSNEST_CONF} (${CROWSNEST_SUMMARY})"
fi

if [ "${THEME_CSS_MODIFIED}" = "1" ]; then
    echo "  [UPDATED] ${THEME_CUSTOM_CSS} -> ${THEME_CSS_SUMMARY}"
else
    echo "  [OK]      ${THEME_CUSTOM_CSS} (${THEME_CSS_SUMMARY})"
fi

# Ensure Klipper Python extras (rome.py, pid_profiles.py, save_guard.py) are symlinked when ~/klipper/klippy/extras exists
KLIPPY_EXTRAS_DIR="${HOME}/klipper/klippy/extras"
if [ -d "${KLIPPY_EXTRAS_DIR}" ]; then
    ln -sf "${REPO_DIR}/klipper_extra/rome.py" "${KLIPPY_EXTRAS_DIR}/rome.py"
    ln -sf "${REPO_DIR}/klipper_extra/pid_profiles.py" "${KLIPPY_EXTRAS_DIR}/pid_profiles.py"
    ln -sf "${REPO_DIR}/klipper_extra/save_guard.py" "${KLIPPY_EXTRAS_DIR}/save_guard.py"
fi

# Run ~/rome/install.sh to create/refresh symlinks and restart Klipper
if [ "${SKIP_INSTALL}" -eq 0 ]; then
    dbg 5 "Running '${REPO_DIR}/install.sh' to deploy symlinks and restart Klipper..."
    bash "${REPO_DIR}/install.sh"
fi

# Restart Moonraker if moonraker.conf changed
if [ "${MOONRAKER_MODIFIED}" = "1" ]; then
    dbg 6 "Restarting moonraker.service to load updated moonraker.conf..."
    if [ -t 0 ]; then
        sudo systemctl restart moonraker
    elif sudo -n systemctl restart moonraker 2>/dev/null; then
        echo "  Restarted moonraker.service."
    else
        echo "  Reminder: Restart Moonraker from Mainsail Power menu to apply moonraker.conf changes."
    fi
fi

# Ensure crowsnest.service is enabled and running (restarting if crowsnest.conf changed)
if systemctl list-unit-files "crowsnest.service" >/dev/null 2>&1 || systemctl list-units --full -all -t service --no-legend 2>/dev/null | grep -Fq "crowsnest.service"; then
    dbg 7 "Ensuring crowsnest.service is enabled and active..."
    crowsnest_need_restart="${CROWSNEST_MODIFIED}"
    if ! systemctl is-active --quiet crowsnest 2>/dev/null; then
        crowsnest_need_restart="1"
    fi
    if ! systemctl is-enabled --quiet crowsnest 2>/dev/null; then
        if [ -t 0 ]; then
            sudo systemctl enable crowsnest || true
        else
            sudo -n systemctl enable crowsnest 2>/dev/null || true
        fi
    fi
    if [ "${crowsnest_need_restart}" = "1" ]; then
        if [ -t 0 ]; then
            sudo systemctl restart crowsnest
            echo "  Enabled and restarted crowsnest.service."
        elif sudo -n systemctl restart crowsnest 2>/dev/null; then
            echo "  Enabled and restarted crowsnest.service."
        else
            echo "  Reminder: Start/restart Crowsnest from Mainsail Power menu to activate webcam streaming."
        fi
    fi
fi

echo ""
echo "Bootstrap complete. Host files remain regular non-symlinked files for SAVE_CONFIG compatibility."

