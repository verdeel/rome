#!/usr/bin/env bash
# Prevent running as root.
if [ ${UID} == 0 ]; then
    echo -e "DO NOT RUN THIS SCRIPT AS 'root' !"
    echo -e "If 'root' privileges needed, you will prompted for sudo password."
    exit 1
fi

# Force script to exit if an error occurs
set -e

# Find SRCDIR from the pathname of this script
SRCDIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )"/ && pwd )"

# Default Parameters
KLIPPER_CONFIG_DIR=""
KLIPPER_CONFIG_MMU_DIR=""
KLIPPER_CONFIG_FEEDER_DIR=""
PRE_GIT_BACKUP_DIR=""
ROME_DIR=""
ROME_BASE_DIR=""
ROME_MMU_DIR=""
ROME_FEEDER_DIR=""
ROME_EXTRUDER_DIR=""
ROME_HOTENDS_DIR=""
ROME_SENSORS_DIR=""
KLIPPY_EXTRAS="${HOME}/klipper/klippy/extras"
RATOS_V1_CONFIG_DIR="${HOME}/klipper_config"
RATOS_V2_CONFIG_DIR="${HOME}/printer_data/config"

PRINTER_CUSTOM_FILES=(
    "customconfig.cfg"
    "custommacros.cfg"
    "customutils.cfg"
    "custombeacon.cfg"
    "customtuning.cfg"
    "buttons.cfg"
    "rome.cfg"
)

function get_ratos_version {
    if [ -z "${KLIPPER_CONFIG_DIR}" ]; then
        if [ -d "${RATOS_V1_CONFIG_DIR}" ]; then
            echo -e "RatOS Version 1.x"
            KLIPPER_CONFIG_DIR="${RATOS_V1_CONFIG_DIR}"
        elif [ -d "${RATOS_V2_CONFIG_DIR}" ]; then
            echo -e "RatOS Version 2.x"
            KLIPPER_CONFIG_DIR="${RATOS_V2_CONFIG_DIR}"
        else
            echo -e "ERROR: No RatOS config folder found."
            exit 1
        fi
    fi
    KLIPPER_CONFIG_MMU_DIR="${KLIPPER_CONFIG_DIR}/mmu"
    KLIPPER_CONFIG_FEEDER_DIR="${KLIPPER_CONFIG_DIR}/feeder"
    PRE_GIT_BACKUP_DIR="${KLIPPER_CONFIG_DIR}/pre_git_backup"
    ROME_DIR="${KLIPPER_CONFIG_DIR}/rome"
    ROME_BASE_DIR="${KLIPPER_CONFIG_DIR}/rome/base"
    ROME_MMU_DIR="${KLIPPER_CONFIG_DIR}/rome/mmu"
    ROME_FEEDER_DIR="${KLIPPER_CONFIG_DIR}/rome/feeder"
    ROME_EXTRUDER_DIR="${KLIPPER_CONFIG_DIR}/rome/extruder"
    ROME_HOTENDS_DIR="${KLIPPER_CONFIG_DIR}/rome/hotends"
    ROME_SENSORS_DIR="${KLIPPER_CONFIG_DIR}/rome/sensors"
}

function run_sudo {
    # Never hang waiting for a password when executed non-interactively (e.g. Moonraker update_manager).
    if [ -t 0 ]; then
        sudo "$@"
    else
        sudo -n "$@"
    fi
}

function stop_klipper {
    if systemctl list-units --full -all -t service --no-legend 2>/dev/null | grep -Fq "klipper.service"; then
        echo "Klipper service found! Stopping during Install."
        run_sudo systemctl stop klipper
    else
        echo "Klipper service not found, please install Klipper first"
        exit 1
    fi
}

function start_klipper {
    echo "Restarting Klipper service!"
    run_sudo systemctl restart klipper
    if systemctl list-units --full -all -t service --no-legend 2>/dev/null | grep -Fq "crowsnest.service"; then
        if sudo -n systemctl restart crowsnest 2>/dev/null; then
            echo "Restarted Crowsnest service!"
        else
            echo "Skipping automatic Crowsnest restart (passwordless sudo not configured for crowsnest.service)."
        fi
    fi
}

function backup_file_once {
    local target_path="$1"
    local backup_rel="$2"
    local backup_path="${PRE_GIT_BACKUP_DIR}/${backup_rel}"

    # Back up any existing local non-symlink file once before replacing it with a symlink.
    if [ -f "${target_path}" ] && [ ! -L "${target_path}" ]; then
        mkdir -p "$(dirname "${backup_path}")"
        if [ ! -e "${backup_path}" ]; then
            echo "Backing up ${target_path} -> ${backup_path}..."
            cp -p "${target_path}" "${backup_path}"
        else
            echo "Pre-git backup already exists for ${backup_rel}, preserving original backup..."
        fi
    fi
}

function backup_existing_local_configs {
    if [ -d "${KLIPPER_CONFIG_DIR}" ]; then
        echo "Checking for existing local configs to back up once into ${PRE_GIT_BACKUP_DIR}..."
        for cfg in "${PRINTER_CUSTOM_FILES[@]}"; do
            backup_file_once "${KLIPPER_CONFIG_DIR}/${cfg}" "${cfg}"
        done
        backup_file_once "${KLIPPER_CONFIG_DIR}/crowsnest.conf" "crowsnest.conf"
        # Preserve any locally edited non-symlink copies under rome/ before create_rome_dir recreates it.
        backup_file_once "${ROME_DIR}/extruder_feeder.cfg" "rome/extruder_feeder.cfg"
        backup_file_once "${ROME_DIR}/mmu_splitter.cfg" "rome/mmu_splitter.cfg"
    else
        echo -e "ERROR: ${KLIPPER_CONFIG_DIR} not found."
        exit 1
    fi
}

function create_rome_dir {
    if [ -d "${ROME_DIR}" ]; then
        rm -rf "${ROME_DIR}"
    fi
    if [ -d "${KLIPPER_CONFIG_DIR}" ]; then
        echo "Creating rome folder..."
        mkdir "${ROME_DIR}"
    else
        echo -e "ERROR: ${KLIPPER_CONFIG_DIR} not found."
        exit 1
    fi
    if [ -d "${ROME_DIR}" ]; then
        echo "Creating rome base folder..."
        mkdir "${ROME_BASE_DIR}"
    else
        echo -e "ERROR: ${ROME_DIR} not found."
        exit 1
    fi
    if [ -d "${ROME_DIR}" ]; then
        echo "Creating rome mmu folder..."
        mkdir "${ROME_MMU_DIR}"
    else
        echo -e "ERROR: ${ROME_DIR} not found."
        exit 1
    fi
    if [ -d "${ROME_DIR}" ]; then
        echo "Creating rome feeder folder..."
        mkdir "${ROME_FEEDER_DIR}"
    else
        echo -e "ERROR: ${ROME_DIR} not found."
        exit 1
    fi
    if [ -d "${ROME_DIR}" ]; then
        echo "Creating rome extruder folder..."
        mkdir "${ROME_EXTRUDER_DIR}"
    else
        echo -e "ERROR: ${ROME_DIR} not found."
        exit 1
    fi
    if [ -d "${ROME_DIR}" ]; then
        echo "Creating rome hotends folder..."
        mkdir "${ROME_HOTENDS_DIR}"
    else
        echo -e "ERROR: ${ROME_DIR} not found."
        exit 1
    fi
    if [ -d "${ROME_DIR}" ]; then
        echo "Creating rome sensors folder..."
        mkdir "${ROME_SENSORS_DIR}"
    else
        echo -e "ERROR: ${ROME_DIR} not found."
        exit 1
    fi
}

function link_rome_macros {
    if [ -d "${KLIPPER_CONFIG_DIR}" ]; then
        if [ -d "${ROME_DIR}" ]; then
            echo "Linking macro files..."

            # Top-level setup configs
            ln -sf "${SRCDIR}/klipper_macro/mmu_splitter.cfg" "${ROME_DIR}/mmu_splitter.cfg"
            ln -sf "${SRCDIR}/klipper_macro/extruder_feeder.cfg" "${ROME_DIR}/extruder_feeder.cfg"

            # Base
            ln -sf "${SRCDIR}/klipper_macro/base/config.cfg" "${ROME_BASE_DIR}/config.cfg"
            ln -sf "${SRCDIR}/klipper_macro/base/macros.cfg" "${ROME_BASE_DIR}/macros.cfg"

            # Extruder
            ln -sf "${SRCDIR}/klipper_macro/extruder/base.cfg" "${ROME_EXTRUDER_DIR}/base.cfg"
            ln -sf "${SRCDIR}/klipper_macro/extruder/orbiter_504.cfg" "${ROME_EXTRUDER_DIR}/orbiter_504.cfg"
            ln -sf "${SRCDIR}/klipper_macro/extruder/orbiter_1004.cfg" "${ROME_EXTRUDER_DIR}/orbiter_1004.cfg"

            # Feeder
            ln -sf "${SRCDIR}/klipper_macro/feeder/feeder_1_orbiter_504.cfg" "${ROME_FEEDER_DIR}/feeder_1_orbiter_504.cfg"
            ln -sf "${SRCDIR}/klipper_macro/feeder/feeder_1_orbiter_1004.cfg" "${ROME_FEEDER_DIR}/feeder_1_orbiter_1004.cfg"
            ln -sf "${SRCDIR}/klipper_macro/feeder/feeder_2_orbiter_504.cfg" "${ROME_FEEDER_DIR}/feeder_2_orbiter_504.cfg"
            ln -sf "${SRCDIR}/klipper_macro/feeder/feeder_2_orbiter_1004.cfg" "${ROME_FEEDER_DIR}/feeder_2_orbiter_1004.cfg"

            # Sensors
            ln -sf "${SRCDIR}/klipper_macro/sensors/y1.cfg" "${ROME_SENSORS_DIR}/y1.cfg"
            ln -sf "${SRCDIR}/klipper_macro/sensors/y2.cfg" "${ROME_SENSORS_DIR}/y2.cfg"
            ln -sf "${SRCDIR}/klipper_macro/sensors/f1.cfg" "${ROME_SENSORS_DIR}/f1.cfg"
            ln -sf "${SRCDIR}/klipper_macro/sensors/f2.cfg" "${ROME_SENSORS_DIR}/f2.cfg"
            ln -sf "${SRCDIR}/klipper_macro/sensors/toolhead.cfg" "${ROME_SENSORS_DIR}/toolhead.cfg"

            # MMU Stepper
            ln -sf "${SRCDIR}/klipper_macro/mmu/idler.cfg" "${ROME_MMU_DIR}/idler.cfg"
            ln -sf "${SRCDIR}/klipper_macro/mmu/pulley.cfg" "${ROME_MMU_DIR}/pulley.cfg"

            # Hotends
            ln -sf "${SRCDIR}/klipper_macro/hotends/chc_pro.cfg" "${ROME_HOTENDS_DIR}/chc_pro.cfg"
            ln -sf "${SRCDIR}/klipper_macro/hotends/rapido_hf.cfg" "${ROME_HOTENDS_DIR}/rapido_hf.cfg"
            ln -sf "${SRCDIR}/klipper_macro/hotends/rapido_uhf.cfg" "${ROME_HOTENDS_DIR}/rapido_uhf.cfg"

        else
            echo -e "ERROR: ${ROME_DIR} not found."
            exit 1
        fi
    else
        echo -e "ERROR: ${KLIPPER_CONFIG_DIR} not found."
        exit 1
    fi
}

function link_printer_custom_configs {
    if [ -d "${KLIPPER_CONFIG_DIR}" ]; then
        echo "Linking printer_custom configs..."
        for cfg in "${PRINTER_CUSTOM_FILES[@]}"; do
            backup_file_once "${KLIPPER_CONFIG_DIR}/${cfg}" "${cfg}"
            ln -sf "${SRCDIR}/printer_custom/${cfg}" "${KLIPPER_CONFIG_DIR}/${cfg}"
        done
        # Keep crowsnest.conf as a regular host-owned file so Pi-specific /dev/v4l/by-id/* camera paths never dirty ~/rome.
        local crowsnest_target="${KLIPPER_CONFIG_DIR}/crowsnest.conf"
        local crowsnest_seed="${SRCDIR}/reference/crowsnest.conf"
        if [ ! -f "${crowsnest_seed}" ]; then
            crowsnest_seed="${SRCDIR}/printer_custom/crowsnest.conf"
        fi
        if [ -L "${crowsnest_target}" ]; then
            echo "Converting symlinked crowsnest.conf into a local host-owned file..."
            rm -f "${crowsnest_target}"
            cp "${crowsnest_seed}" "${crowsnest_target}"
        elif [ ! -e "${crowsnest_target}" ] && [ -f "${crowsnest_seed}" ]; then
            echo "Seeding local host-owned crowsnest.conf..."
            cp "${crowsnest_seed}" "${crowsnest_target}"
        fi
        # Sync pure-LF Mainsail .theme/custom.css (preserving RatOSTheme clean worktree status via --skip-worktree).
        local theme_dir="${KLIPPER_CONFIG_DIR}/.theme"
        local theme_css="${theme_dir}/custom.css"
        local ref_css="${SRCDIR}/reference/custom.css"
        if [ -d "${theme_dir}" ] && [ -f "${ref_css}" ]; then
            backup_file_once "${theme_css}" "theme_custom.css"
            if [ -L "${theme_css}" ]; then
                rm -f "${theme_css}"
            fi
            cp "${ref_css}" "${theme_css}"
            if [ -e "${theme_dir}/.git" ] && command -v git >/dev/null 2>&1; then
                git -C "${theme_dir}" update-index --skip-worktree custom.css 2>/dev/null || true
            fi
        fi
    else
        echo -e "ERROR: ${KLIPPER_CONFIG_DIR} not found."
        exit 1
    fi
}

function link_rome_extras {
    if [ -d "${KLIPPY_EXTRAS}" ]; then
        echo "Linking extra files..."
        ln -sf "${SRCDIR}/klipper_extra/rome.py" "${KLIPPY_EXTRAS}/rome.py"
        ln -sf "${SRCDIR}/klipper_extra/pid_profiles.py" "${KLIPPY_EXTRAS}/pid_profiles.py"
        ln -sf "${SRCDIR}/klipper_extra/save_guard.py" "${KLIPPY_EXTRAS}/save_guard.py"
    else
        echo -e "ERROR: ${KLIPPY_EXTRAS} not found."
        exit 1
    fi
}

### MAIN

# Parse command line arguments
while getopts "c:h" arg; do
    if [ -n "${arg}" ]; then
        case $arg in
            c)
                KLIPPER_CONFIG_DIR=$OPTARG
                break
            ;;
            [?]|h)
                echo -e "\nUsage: ${0} -c /path/to/klipper_config"
                exit 1
            ;;
        esac
    fi
    break
done

# Run steps
get_ratos_version
stop_klipper
backup_existing_local_configs
create_rome_dir
link_rome_macros
link_printer_custom_configs
link_rome_extras
start_klipper

# If something checks status of install
exit 0
