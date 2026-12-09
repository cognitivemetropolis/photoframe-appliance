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

install_file()
{
    source_file=$1
    target_file=$2
    target_dir=$(dirname "$target_file")

    [ -f "$source_file" ] || fail "required source file is missing: $source_file"
    mkdir -p "$target_dir" || fail "could not create directory: $target_dir"
    if [ -f "$target_file" ] || [ -L "$target_file" ]; then
        if ! cmp -s "$source_file" "$target_file"; then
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

for source_file in \
    "$SCRIPT_DIR/photo-frame.default" \
    "$SCRIPT_DIR/journald-photo-frame.conf" \
    "$SCRIPT_DIR/photo-drop.service" \
    "$SCRIPT_DIR/photo-frame-mosaic.service" \
    "$SCRIPT_DIR/pir-monitor.service"
do
    [ -f "$source_file" ] || fail "required source file is missing: $source_file"
done

[ -x /home/timpatrick/PhotoFrame/.venv/bin/python ] || fail '/home/timpatrick/PhotoFrame/.venv/bin/python is missing or not executable; create the virtualenv in the repository first.'

install_file "$SCRIPT_DIR/photo-frame.default" /etc/default/photo-frame
install_file "$SCRIPT_DIR/journald-photo-frame.conf" /etc/systemd/journald.conf.d/photo-frame.conf
install_file "$SCRIPT_DIR/photo-drop.service" /etc/systemd/system/photo-drop.service
install_file "$SCRIPT_DIR/photo-frame-mosaic.service" /etc/systemd/system/photo-frame-mosaic.service
install_file "$SCRIPT_DIR/pir-monitor.service" /etc/systemd/system/pir-monitor.service

systemctl restart systemd-journald || fail 'could not restart systemd-journald'

for appliance_dir in \
    /home/timpatrick/Pictures \
    /home/timpatrick/.cache/photo-drop \
    /home/timpatrick/PhotoFrame/logs
do
    mkdir -p "$appliance_dir" || fail "could not create directory: $appliance_dir"
    chown timpatrick:timpatrick "$appliance_dir" || fail "could not set owner on $appliance_dir"
done

logrotate_tmp=${TMPDIR:-/tmp}/photo-pir.$$.tmp
trap 'rm -f "$logrotate_tmp"' 0
trap 'exit 1' HUP INT TERM
printf '%s\n' \
    '/home/timpatrick/PhotoFrame/logs/pir-events.jsonl {' \
    '    weekly' \
    '    rotate 8' \
    '    compress' \
    '    copytruncate' \
    '    su timpatrick timpatrick' \
    '}' > "$logrotate_tmp" || fail 'could not write logrotate configuration'
install_file "$logrotate_tmp" /etc/logrotate.d/photo-pir
chown root:root /etc/logrotate.d/photo-pir || fail 'could not set owner on /etc/logrotate.d/photo-pir'
chmod 0644 /etc/logrotate.d/photo-pir || fail 'could not set permissions on /etc/logrotate.d/photo-pir'
rm -f "$logrotate_tmp"
trap - 0 HUP INT TERM

# These copies were started by hand before the system units existed. Remove
# them once here so systemd is the only process manager before the units start.
printf '%s\n' 'Stopping hand-started photo-frame processes before starting systemd units.'
ps -eo pid=,args= | while read -r process_pid process_args; do
    [ "$process_pid" = "$$" ] && continue
    case "$process_args" in
        *photoapp/app.py*|*mosaic/mosaic.py*|*pir_monitor.py*)
            kill -TERM "$process_pid" 2>/dev/null || :
            ;;
    esac
done

systemctl daemon-reload || fail 'systemctl daemon-reload failed'
units='photo-drop.service photo-frame-mosaic.service pir-monitor.service'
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

printf '%s\n' 'Listening socket on 8080:'
if command -v ss >/dev/null 2>&1; then
    if ! ss -ltn | grep -E '[:.]8080[[:space:]]'; then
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
