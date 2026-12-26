# ROME & V-Core 3.1 Workspace Rules

## 1. Folder Boundaries
- `rc3_snapshot_ref/` is a strictly read-only backup of the live printer `printer_data/config/` directory. Do not edit, rename, or delete any file inside `rc3_snapshot_ref/`.
- Editable source files live inside `rome/` (our unified V-Core 3.1 + ROME repository):
  - `rome/klipper_extra/` — Klipper Python extra (`rome.py`), symlinked into `~/klipper/klippy/extras/`.
  - `rome/klipper_macro/` — ROME base, feeder, hotend, sensor, and MMU configs, symlinked into `~/printer_data/config/rome/`.
  - `rome/printer_custom/` — Active V-Core 3.1 printer & service overrides (`customconfig.cfg`, `custommacros.cfg`, `customutils.cfg`, `custombeacon.cfg`, `buttons.cfg`, `rome.cfg`, `crowsnest.conf`), symlinked into `~/printer_data/config/` by `install.sh` after backing up any existing local non-symlink files once into `~/printer_data/config/pre_git_backup/`.
  - `rome/reference/` — Sanitized disaster-recovery snapshots of `printer.cfg` and `moonraker.conf` (never symlinked by `install.sh`). Keep `printer.cfg` local on the Pi so Klipper `SAVE_CONFIG` stays writable. Never commit passwords, API keys, tokens, webhooks, or private credentials.

## 2. Shared Macros, `SAVE_CONFIG` Boundaries & Non-Breaking Changes
- Several macros, variables, pins, and hooks in `rome/printer_custom/` (`custom*.cfg`, `buttons.cfg`, `rome.cfg`) and live `printer.cfg` are shared between ROME and unrelated printer features.
- Before editing, moving, or refactoring any macro, G-code command, variable, or RatOS hook, search across `rome/klipper_extra/`, `rome/klipper_macro/`, `rome/printer_custom/`, and `rc3_snapshot_ref/config/` for every caller.
- Keep existing macro names, G-code command names, and variable names unchanged unless explicitly asked to rename them.
- Never duplicate sections managed by Klipper's `SAVE_CONFIG` block (`[beacon model default]`, saved `[bed_mesh ...]` profiles, `[skew_correction ...]` profiles) inside `rome/printer_custom/*.cfg`. Note that Klipper `SAVE_CONFIG` cannot rewrite PID or `[input_shaper]` keys stored in included files (`customconfig.cfg`).

## 3. Workflow & Agent Discipline
- Make one focused change at a time. Present findings or a concise plan and wait for user approval before applying multi-file edits.
- Do not spawn subagents or perform silent bulk rewrites.
- Keep `rome/CODEBASE_MAP.md` synchronized whenever files, commands, macros, pins, or dependencies change.

## 4. Commenting & Documentation Standards
- Comment every Python class, method, reactor callback, and G-code handler in `klipper_extra/rome.py` with its purpose, expected machine state, parameters, and side effects.
- Comment every G-code macro and variable block edited in `klipper_macro/` and `printer_custom/` clearly, noting external callers if shared outside ROME.

## 5. Python Diagnostic Output (`klipper_extra/rome.py`)
- Wrap non-error diagnostic console/log messages in easy-to-disable boolean flags (for example `if DEBUG_LOAD:` or `if DEBUG_SYNC:`) using sequential numbered prefixes (such as `[ROME-DBG-01] ...`) via `self.gcode.respond_info(...)` so execution order and payloads can be verified and toggled off cleanly.
- Provide or maintain an inspectable G-code status/debug helper command so current internal state variables can be queried from the Mainsail console on demand.
- Leave error and fault messages unwrapped so failures remain visible.
