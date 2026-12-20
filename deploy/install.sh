#!/bin/sh
set -eu

# This runs once per imaged SD card. Keep it safe to rerun so recovery is boring,
# and fail with a clear message so a partial appliance setup is easy to trace.

if [ "$(id -u)" -ne 0 ]; then
    printf '%s\n' 'install: run this script as root (for example, with sudo).' >&2
    exit 1
fi

SCRIPT_DIR=$(CDPATH= cd -P "$(dirname "$0")" && pwd)

fail()
{
    printf 'install: %s\n' "$*" >&2
    exit 1
}

REPO_DIR=$(CDPATH= cd -P "$SCRIPT_DIR/.." 2>/dev/null && pwd) || fail "repository directory is missing: $SCRIPT_DIR/.."
. "$SCRIPT_DIR/../system/photo-frame-account.sh"
if ! resolve_photo_frame_account; then
    fail "$PHOTO_FRAME_ACCOUNT_ERROR"
fi

[ -d "$REPO_DIR" ] || fail "repository directory is missing: $REPO_DIR"
[ -x "$REPO_DIR/.venv/bin/python" ] || fail "$REPO_DIR/.venv/bin/python is missing or not executable; create the virtualenv in the repository first."

RENDER_ONLY=0
if [ "$#" -gt 0 ]; then
    [ "$#" -eq 2 ] && [ "$1" = '--render-only' ] || fail 'usage: install.sh [--render-only DIR]'
    RENDER_ONLY=1
    WORK_DIR=$2
    mkdir -p "$WORK_DIR" || fail "could not create render directory: $WORK_DIR"
else
    WORK_DIR=$(mktemp -d "${TMPDIR:-/tmp}/photo-frame-install.XXXXXX") || fail 'could not create temporary render directory'
    trap 'rm -rf "$WORK_DIR"' 0
    trap 'exit 1' HUP INT TERM
fi

escape_sed_replacement()
{
    printf '%s' "$1" | sed 's/[\\&|]/\\&/g'
}

render_file()
{
    source_file=$1
    target_file=$2

    [ -f "$source_file" ] || fail "required source file is missing: $source_file"
    mkdir -p "$(dirname "$target_file")" || fail "could not create directory: $(dirname "$target_file")"
    sed \
        -e "s|@@USER@@|$(escape_sed_replacement "$PHOTO_FRAME_USER")|g" \
        -e "s|@@HOME@@|$(escape_sed_replacement "$PHOTO_FRAME_HOME")|g" \
        -e "s|@@REPO@@|$(escape_sed_replacement "$REPO_DIR")|g" \
        "$source_file" > "$target_file" || fail "could not render $source_file"
}

render_managed_files()
{
    render_file "$SCRIPT_DIR/photo-frame.default" "$WORK_DIR/etc/default/photo-frame"
    render_file "$SCRIPT_DIR/99-photo-frame.conf" "$WORK_DIR/etc/systemd/journald.conf.d/99-photo-frame.conf"
    render_file "$SCRIPT_DIR/photo-drop.service" "$WORK_DIR/etc/systemd/system/photo-drop.service"
    render_file "$SCRIPT_DIR/photo-mosaic.service" "$WORK_DIR/etc/systemd/system/photo-mosaic.service"
    render_file "$SCRIPT_DIR/photo-pir.service" "$WORK_DIR/etc/systemd/system/photo-pir.service"
    render_file "$SCRIPT_DIR/50-photo-frame.rules" "$WORK_DIR/etc/polkit-1/rules.d/50-photo-frame.rules"
    render_file "$SCRIPT_DIR/photo-pir.logrotate" "$WORK_DIR/etc/logrotate.d/photo-pir"
}

install_file()
{
    source_file=$1
    target_file=$2
    target_dir=$(dirname "$target_file")

    [ -f "$source_file" ] || fail "required source file is missing: $source_file"
    mkdir -p "$target_dir" || fail "could not create directory: $target_dir"
    if [ -f "$target_file" ] || [ -L "$target_file" ]; then
        if ! cmp -s "$source_file" "$target_file"; then
            case "$target_file" in
                /etc/systemd/system/*.service)
                    systemctl stop "${target_file##*/}" >/dev/null 2>&1 || :
                    ;;
            esac
            cp -p "$target_file" "$target_file.bak" || fail "could not back up $target_file"
            cp "$source_file" "$target_file" || fail "could not replace $target_file"
            printf 'Updated %s (previous version saved as %s.bak)\n' "$target_file" "$target_file"
        else
            printf 'Already current: %s\n' "$target_file"
        fi
    else
        cp "$source_file" "$target_file" || fail "could not install $target_file"
        printf 'Installed %s\n' "$target_file"
    fi
}

render_managed_files
if [ "$RENDER_ONLY" -eq 1 ]; then
    for output_file in \
        "$WORK_DIR/etc/default/photo-frame" \
        "$WORK_DIR/etc/systemd/journald.conf.d/99-photo-frame.conf" \
        "$WORK_DIR/etc/systemd/system/photo-drop.service" \
        "$WORK_DIR/etc/systemd/system/photo-mosaic.service" \
        "$WORK_DIR/etc/systemd/system/photo-pir.service" \
        "$WORK_DIR/etc/polkit-1/rules.d/50-photo-frame.rules" \
        "$WORK_DIR/etc/logrotate.d/photo-pir"
    do
        printf 'Rendered %s\n' "$output_file"
    done
    exit 0
fi

if "$REPO_DIR/.venv/bin/python" -c 'import qrcode' >/dev/null 2>&1; then
    printf '%s\n' 'install: qrcode is already present.'
else
    qrcode_wheel=$SCRIPT_DIR/wheels/qrcode-8.2-py3-none-any.whl
    [ -f "$qrcode_wheel" ] || fail "qrcode is missing from the virtualenv and the offline wheel is missing: $qrcode_wheel"
    "$REPO_DIR/.venv/bin/pip" install --no-index --no-deps "$qrcode_wheel" || fail 'could not install qrcode from the offline wheel'
    printf '%s\n' 'install: installed qrcode from the offline wheel.'
fi

install_file "$WORK_DIR/etc/default/photo-frame" /etc/default/photo-frame
install_file "$WORK_DIR/etc/systemd/journald.conf.d/99-photo-frame.conf" /etc/systemd/journald.conf.d/99-photo-frame.conf
install_file "$WORK_DIR/etc/systemd/system/photo-drop.service" /etc/systemd/system/photo-drop.service
install_file "$WORK_DIR/etc/systemd/system/photo-mosaic.service" /etc/systemd/system/photo-mosaic.service
install_file "$WORK_DIR/etc/systemd/system/photo-pir.service" /etc/systemd/system/photo-pir.service
install_file "$WORK_DIR/etc/polkit-1/rules.d/50-photo-frame.rules" /etc/polkit-1/rules.d/50-photo-frame.rules

if ! ap_psk=$(nmcli --show-secrets -g 802-11-wireless-security.psk connection show photoframe-ap 2>/dev/null) || [ -z "$ap_psk" ]; then
    printf '%s\n' 'install: NetworkManager profile photoframe-ap has no password; QR will show text only (kiosk degrades).' >&2
else
    ap_psk_file=/etc/photo-frame/ap.psk
    mkdir -p /etc/photo-frame || fail 'could not create directory: /etc/photo-frame'
    if [ -f "$ap_psk_file" ] && existing_ap_psk=$(cat "$ap_psk_file") && [ "$existing_ap_psk" = "$ap_psk" ]; then
        chown "root:$PHOTO_FRAME_USER" "$ap_psk_file" || fail 'could not set owner on /etc/photo-frame/ap.psk'
        chmod 0640 "$ap_psk_file" || fail 'could not set permissions on /etc/photo-frame/ap.psk'
        printf '%s\n' 'install: access-point password is already current.'
    else
        ap_psk_tmp=$(mktemp /etc/photo-frame/ap.psk.XXXXXX) || fail 'could not create temporary access-point password file'
        if ! printf '%s\n' "$ap_psk" > "$ap_psk_tmp"; then
            rm -f "$ap_psk_tmp"
            fail 'could not write /etc/photo-frame/ap.psk'
        fi
        if ! chown "root:$PHOTO_FRAME_USER" "$ap_psk_tmp"; then
            rm -f "$ap_psk_tmp"
            fail 'could not set owner on /etc/photo-frame/ap.psk'
        fi
        if ! chmod 0640 "$ap_psk_tmp"; then
            rm -f "$ap_psk_tmp"
            fail 'could not set permissions on /etc/photo-frame/ap.psk'
        fi
        if ! mv -f "$ap_psk_tmp" "$ap_psk_file"; then
            rm -f "$ap_psk_tmp"
            fail 'could not install /etc/photo-frame/ap.psk'
        fi
        printf '%s\n' 'install: installed access-point password for the QR code.'
    fi
fi

if systemctl restart polkit; then
    printf '%s\n' 'Restarted polkit.'
else
    printf '%s\n' 'Could not restart polkit (not present or not running); continuing.'
fi

systemctl restart systemd-journald || fail 'could not restart systemd-journald'

for appliance_dir in \
    "$PHOTO_FRAME_HOME/Pictures" \
    "$PHOTO_FRAME_HOME/.cache/photo-drop" \
    "$REPO_DIR/logs"
do
    mkdir -p "$appliance_dir" || fail "could not create directory: $appliance_dir"
    chown "$PHOTO_FRAME_USER:$PHOTO_FRAME_USER" "$appliance_dir" || fail "could not set owner on $appliance_dir"
done

install_file "$WORK_DIR/etc/logrotate.d/photo-pir" /etc/logrotate.d/photo-pir
chown root:root /etc/logrotate.d/photo-pir || fail 'could not set owner on /etc/logrotate.d/photo-pir'
chmod 0644 /etc/logrotate.d/photo-pir || fail 'could not set permissions on /etc/logrotate.d/photo-pir'

systemctl daemon-reload || fail 'systemctl daemon-reload failed'
# An imaged card may carry the previous names; two units drawing the same kiosk
# is exactly the failure this script exists to prevent.
for old_unit in photo-frame-mosaic.service pir-monitor.service; do
    old_unit_file=/etc/systemd/system/$old_unit
    if systemctl cat "$old_unit" >/dev/null 2>&1 || [ -e "$old_unit_file" ] || [ -L "$old_unit_file" ]; then
        # Stop first: disabling alone does not cancel a Restart= job.
        systemctl stop "$old_unit" >/dev/null 2>&1 || :
        if systemctl disable "$old_unit" >/dev/null 2>&1; then
            disable_result='disabled'
        else
            disable_result='disable failed'
        fi
        if [ -e "$old_unit_file" ] || [ -L "$old_unit_file" ]; then
            rm -f "$old_unit_file" || fail "could not remove old unit file: $old_unit_file"
            file_result='removed unit file'
        else
            file_result='no unit file to remove'
        fi
        systemctl reset-failed "$old_unit" >/dev/null 2>&1 || :
        printf 'Old unit %s: %s; %s.\n' "$old_unit" "$disable_result" "$file_result"
    fi
done
old_journald_file=/etc/systemd/journald.conf.d/photo-frame.conf
if [ -e "$old_journald_file" ] || [ -L "$old_journald_file" ]; then
    rm -f "$old_journald_file" || fail "could not remove stale journald drop-in: $old_journald_file"
    printf 'Removed stale journald drop-in: %s\n' "$old_journald_file"
    systemctl restart systemd-journald || fail 'could not restart systemd-journald after removing stale drop-in'
fi
systemctl daemon-reload || fail 'systemctl daemon-reload failed after removing old units'

# Stop the appliance units before sweeping only hand-started copies; they will
# start again with the installed code when enable --now runs below.
for unit in photo-drop.service photo-mosaic.service photo-pir.service; do
    if systemctl stop "$unit" >/dev/null 2>&1; then
        printf 'Stopped %s.\n' "$unit"
    else
        printf 'Could not stop %s (not present or not loaded); continuing.\n' "$unit"
    fi
done

# These copies were started by hand before the system units existed. Remove
# only those hand-started copies before the system units start again.
printf '%s\n' 'Stopping hand-started photo-frame processes before starting systemd units.'
ps -eo pid=,args= | while read -r process_pid process_args; do
    [ "$process_pid" = "$$" ] && continue
    case "$process_args" in
        *photoapp/app.py*|*mosaic/mosaic.py*|*pir_monitor.py*)
            kill -TERM "$process_pid" 2>/dev/null || :
            ;;
    esac
done

for process_pattern in 'photoapp/app.py' 'mosaic/mosaic.py' 'pir_monitor.py'; do
    if pgrep -f "$process_pattern" >/dev/null 2>&1; then
        fail "process matching $process_pattern is still running; run systemctl stop photo-drop photo-mosaic photo-pir and re-run."
    fi
done

units='photo-drop.service photo-mosaic.service photo-pir.service'
units_failed=0
for unit in $units; do
    if ! systemctl enable --now "$unit"; then
        printf 'install: could not enable and start %s\n' "$unit" >&2
        units_failed=1
    fi
done

printf '%s\n' 'Unit status:'
for unit in $units; do
    if enabled=$(systemctl is-enabled "$unit" 2>&1); then
        :
    fi
    if active=$(systemctl is-active "$unit" 2>&1); then
        :
    else
        units_failed=1
    fi
    printf '  %s: enabled=%s active=%s\n' "$unit" "$enabled" "$active"
done

unset PHOTO_DROP_PORT
. /etc/default/photo-frame
photo_drop_port=${PHOTO_DROP_PORT:-80}
printf 'Listening socket on %s:\n' "$photo_drop_port"
if command -v ss >/dev/null 2>&1; then
    if ! ss -ltn | grep -E "[:.]${photo_drop_port}[[:space:]]"; then
        printf '%s\n' '  (not listening)'
    fi
else
    printf '%s\n' '  ss is not installed; socket status unavailable.'
fi

if [ -e /run/user/1000/wayland-0 ]; then
    printf '%s\n' 'Wayland socket /run/user/1000/wayland-0: exists'
else
    printf '%s\n' 'Wayland socket /run/user/1000/wayland-0: missing'
fi

printf '\n%s\n' 'Operator commands:'
for unit in $units; do
    printf '  journalctl -u %s -f\n' "$unit"
done
for unit in $units; do
    printf '  systemctl restart %s\n' "$unit"
done

[ "$units_failed" -eq 0 ] || exit 1
exit 0
