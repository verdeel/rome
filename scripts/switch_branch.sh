#!/usr/bin/env bash
# Switch active branch in ~/rome on the Raspberry Pi cleanly, fast-forward from origin,
# and re-run install.sh to refresh Klipper/ROME symlinks and restart Klipper.
#
# Usage:
#   bash ~/rome/scripts/switch_branch.sh [branch] [--debug]
#   DEBUG_SWITCH=1 bash ~/rome/scripts/switch_branch.sh ratos-2.1

set -euo pipefail

# Easy-to-toggle debug trace flag (override via DEBUG_SWITCH=1 or --debug / -d)
DEBUG_SWITCH="${DEBUG_SWITCH:-0}"

# Prevent running as root so git refs and symlinks under ~/ stay owned by pi
if [ "${EUID:-$(id -u)}" -eq 0 ]; then
    echo "ERROR: Do not run switch_branch.sh as root (run as 'pi'; install.sh uses sudo only for systemctl)." >&2
    exit 1
fi

function usage {
    echo "Usage: $0 [branch] [-d|--debug]"
    echo "  branch        Target remote branch on origin (default: main)"
    echo "  -d, --debug   Enable numbered [SWITCH-DBG-xx] trace output (or set DEBUG_SWITCH=1)"
}

function dbg {
    local step="$1"
    shift
    if [ "${DEBUG_SWITCH}" = "1" ] || [ "${DEBUG_SWITCH}" = "true" ] || [ "${DEBUG_SWITCH}" = "TRUE" ]; then
        printf '[SWITCH-DBG-%02d] %s\n' "${step}" "$*"
    fi
}

TARGET_BRANCH=""
for arg in "$@"; do
    case "${arg}" in
        -d|--debug)
            DEBUG_SWITCH="1"
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        -*)
            echo "ERROR: Unknown option '${arg}'." >&2
            usage >&2
            exit 1
            ;;
        *)
            if [ -n "${TARGET_BRANCH}" ]; then
                echo "ERROR: Multiple branch names provided ('${TARGET_BRANCH}' and '${arg}')." >&2
                usage >&2
                exit 1
            fi
            TARGET_BRANCH="${arg}"
            ;;
    esac
done

TARGET_BRANCH="${TARGET_BRANCH:-main}"

# Resolve ~/rome repository root (prefer ~/rome when present, else parent of scripts/)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -d "${HOME}/rome/.git" ]; then
    REPO_DIR="${HOME}/rome"
else
    REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
fi

if [ ! -d "${REPO_DIR}/.git" ]; then
    echo "ERROR: Git repository not found at '${REPO_DIR}'." >&2
    exit 1
fi

dbg 1 "Target branch='${TARGET_BRANCH}', repository='${REPO_DIR}'."

# Guard against dirty working tree before modifying any branch or symlink
dbg 2 "Checking working tree cleanliness via 'git status --porcelain'..."
DIRTY_TREE="$(git -C "${REPO_DIR}" status --porcelain)"
if [ -n "${DIRTY_TREE}" ]; then
    echo "ERROR: Working tree in '${REPO_DIR}' has uncommitted changes. Commit, stash, or revert before switching branches:" >&2
    echo "${DIRTY_TREE}" >&2
    exit 1
fi

# Fetch latest remote branches from origin
dbg 3 "Running 'git fetch origin'..."
git -C "${REPO_DIR}" fetch origin

# Verify target branch exists on origin before attempting checkout
if ! git -C "${REPO_DIR}" show-ref --verify --quiet "refs/remotes/origin/${TARGET_BRANCH}"; then
    echo "ERROR: Remote branch 'origin/${TARGET_BRANCH}' does not exist." >&2
    exit 1
fi
dbg 4 "Verified remote ref 'refs/remotes/origin/${TARGET_BRANCH}'."

# Check out branch tracking origin/<branch>
if git -C "${REPO_DIR}" show-ref --verify --quiet "refs/heads/${TARGET_BRANCH}"; then
    dbg 5 "Local branch '${TARGET_BRANCH}' exists; checking out and setting upstream to 'origin/${TARGET_BRANCH}'."
    git -C "${REPO_DIR}" checkout "${TARGET_BRANCH}"
    git -C "${REPO_DIR}" branch --set-upstream-to="origin/${TARGET_BRANCH}" "${TARGET_BRANCH}"
else
    dbg 5 "Creating local branch '${TARGET_BRANCH}' tracking 'origin/${TARGET_BRANCH}'."
    git -C "${REPO_DIR}" checkout -b "${TARGET_BRANCH}" --track "origin/${TARGET_BRANCH}"
fi

# Fast-forward to latest origin/<branch>
dbg 6 "Running 'git pull --ff-only origin ${TARGET_BRANCH}'..."
git -C "${REPO_DIR}" pull --ff-only origin "${TARGET_BRANCH}"

# Refresh symlinks and restart Klipper via install.sh
INSTALL_SCRIPT="${REPO_DIR}/install.sh"
if [ ! -f "${INSTALL_SCRIPT}" ]; then
    echo "ERROR: Install script not found at '${INSTALL_SCRIPT}'." >&2
    exit 1
fi
dbg 7 "Running 'bash ${INSTALL_SCRIPT}' to refresh symlinks and restart Klipper..."
bash "${INSTALL_SCRIPT}"

ACTIVE_BRANCH="$(git -C "${REPO_DIR}" rev-parse --abbrev-ref HEAD)"
SHORT_SHA="$(git -C "${REPO_DIR}" rev-parse --short HEAD)"

echo ""
echo "=== ROME Branch Switch Complete ==="
echo "  Repository : ${REPO_DIR}"
echo "  Branch     : ${ACTIVE_BRANCH}"
echo "  Commit     : ${SHORT_SHA}"
echo ""
echo "Reminder: If you plan to keep '${ACTIVE_BRANCH}' (or any non-main branch) active in Mainsail"
echo "Update Manager, update 'primary_branch: ${ACTIVE_BRANCH}' under [update_manager rome] in"
echo "~/printer_data/config/moonraker.conf and restart Moonraker."

