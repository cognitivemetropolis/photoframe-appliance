#!/bin/sh
set -eu

# An imaged card is provisioned once, then re-provisioned after every base-image
# security update. Keep every OS step safe to repeat so recovery stays boring.
# Override the time zone when running, for example: sudo PHOTO_TIMEZONE=America/Chicago ./system/provision-os.sh

if [ "$(id -u)" -ne 0 ]; then
    printf '%s\n' 'provision-os: run this script as root (for example, with sudo).' >&2
    exit 1
fi

SCRIPT_DIR=$(CDPATH= cd -P "$(dirname "$0")" && pwd)
REPO_DIR=$(CDPATH= cd -P "$SCRIPT_DIR/.." && pwd)

fail()
{
    printf 'provision-os: %s\n' "$*" >&2
    exit 1
}

. "$SCRIPT_DIR/photo-frame-account.sh"
if ! resolve_photo_frame_account; then
    fail "$PHOTO_FRAME_ACCOUNT_ERROR"
fi
APPLIANCE_USER=$PHOTO_FRAME_USER
VENV_DIR=$REPO_DIR/.venv
PHOTO_TIMEZONE=${PHOTO_TIMEZONE:-America/Denver}

[ -d "$REPO_DIR" ] || fail "repository directory is missing: $REPO_DIR"

sensor_answers()
{
    sensor_scan=$(i2cdetect -y 1 0x5a 0x5a 2>/dev/null) || return 1
    case "$sensor_scan" in
        *' 5a'*|*' UU'*) return 0 ;;
        *) return 1 ;;
    esac
}

# Time zone
printf '\n%s\n' '== Time zone =='
current_timezone=$(timedatectl show -p Timezone --value) || fail 'could not read the current time zone with timedatectl.'
if [ "$current_timezone" = "$PHOTO_TIMEZONE" ]; then
    printf 'Time zone is already correct: %s.\n' "$current_timezone"
else
    printf 'Changing time zone from %s to %s.\n' "$current_timezone" "$PHOTO_TIMEZONE"
    timedatectl set-timezone "$PHOTO_TIMEZONE" || fail "could not set time zone to $PHOTO_TIMEZONE."
fi

# Stage 1: packages
# Install packages by name so apt failures identify the item that needs attention.
# qtwayland5 provides the Qt Wayland platform plugin; without it photo-mosaic crash-loops.
printf '\n%s\n' '== Stage 1/6: packages =='
apt-get update || fail 'apt-get update failed.'

for package in \
    python3-venv \
    python3-pyqt5 \
    qtwayland5 \
    grim \
    wlr-randr \
    i2c-tools \
    logrotate
do
    if ! DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$package"; then
        fail "apt failed to install package: $package"
    fi
done

for package in python3-full python3-dev; do
    if apt-cache show "$package" >/dev/null 2>&1; then
        if ! DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "$package"; then
            fail "apt failed to install package: $package"
        fi
    else
        printf 'Optional package is not available from apt: %s (skipping).\n' "$package"
    fi
done

# Stage 2: groups
# Supplementary groups are applied without replacing the account's existing memberships.
printf '\n%s\n' '== Stage 2/6: groups =='
if ! getent passwd "$APPLIANCE_USER" >/dev/null 2>&1; then
    fail "required user does not exist: $APPLIANCE_USER (this script deliberately does not create users)."
fi

for group in i2c gpio video render dialout audio; do
    if ! getent group "$group" >/dev/null 2>&1; then
        fail "required group does not exist: $group"
    fi
    current_groups=$(id -nG "$APPLIANCE_USER") || fail "could not read groups for $APPLIANCE_USER"
    case " $current_groups " in
        *" $group "*)
            printf '%s is already in group %s.\n' "$APPLIANCE_USER" "$group"
            ;;
        *)
            usermod -a -G "$group" "$APPLIANCE_USER" || fail "could not add $APPLIANCE_USER to group $group"
            printf 'Added %s to group %s.\n' "$APPLIANCE_USER" "$group"
            ;;
    esac
done

# Stage 3: SSH
# The frame is administered through its access point, so SSH must be available on every provisioned unit.
printf '\n%s\n' '== Stage 3/6: SSH =='
if [ "$(systemctl is-enabled ssh 2>/dev/null || true)" = 'enabled' ]; then
    printf '%s\n' 'SSH is already enabled.'
elif systemctl enable --now ssh; then
    printf '%s\n' 'SSH was newly enabled and started.'
elif command -v raspi-config >/dev/null 2>&1; then
    raspi-config nonint do_ssh 0 || fail 'could not enable SSH with systemctl or raspi-config.'
    printf '%s\n' 'SSH was newly enabled with raspi-config.'
else
    fail 'could not enable and start SSH with systemctl, and raspi-config is unavailable.'
fi

# Stage 4: i2c
# The presence monitor is optional at runtime; missing hardware must not block photo uploads.
printf '\n%s\n' '== Stage 4/6: i2c =='
I2C_CONFIG=/boot/firmware/config.txt
i2c_enabled=0
if [ -f "$I2C_CONFIG" ] && grep -Eq '^[[:space:]]*dtparam=i2c_arm=on([,[:space:]]|$)' "$I2C_CONFIG"; then
    i2c_enabled=1
fi

if [ "$i2c_enabled" -eq 1 ]; then
    printf 'I2C is already enabled in %s.\n' "$I2C_CONFIG"
elif command -v raspi-config >/dev/null 2>&1; then
    raspi-config nonint do_i2c 0 || fail 'raspi-config could not enable I2C.'
    printf '%s\n' 'Enabled I2C with raspi-config.'
else
    [ -f "$I2C_CONFIG" ] || fail "raspi-config is absent and config file is missing: $I2C_CONFIG"
    if grep -Eq '^[[:space:]]*dtparam=i2c_arm=' "$I2C_CONFIG"; then
        fail "raspi-config is absent and $I2C_CONFIG has an existing I2C setting that needs manual review."
    fi
    printf '\n%s\n' 'dtparam=i2c_arm=on' >> "$I2C_CONFIG" || fail "could not update $I2C_CONFIG"
    printf 'Enabled I2C by adding dtparam=i2c_arm=on to %s.\n' "$I2C_CONFIG"
fi

if sensor_answers; then
    printf '%s\n' 'Presence sensor at bus 1 address 0x5A: answering.'
else
    printf '%s\n' 'WARNING: PRESENCE SENSOR NOT DETECTED at bus 1 address 0x5A.' >&2
    printf '%s\n' 'WARNING: the frame can still upload photos; check I2C wiring and sensor power.' >&2
fi

# Stage 5: virtualenv
# Keep PyQt5 visible from the OS packages and keep the repo-local environment owned by its service user.
printf '\n%s\n' '== Stage 5/6: virtualenv =='
if [ ! -d "$VENV_DIR" ]; then
    /usr/bin/python3 -m venv --system-site-packages "$VENV_DIR" || fail "could not create virtualenv: $VENV_DIR"
else
    printf 'Virtualenv already exists: %s\n' "$VENV_DIR"
fi
[ -x "$VENV_DIR/bin/python" ] || fail "virtualenv Python is missing or not executable: $VENV_DIR/bin/python"
chown -R "$APPLIANCE_USER:$APPLIANCE_USER" "$VENV_DIR" || fail "could not set virtualenv ownership to $APPLIANCE_USER"

if ! "$VENV_DIR/bin/python" -m pip install --upgrade pip; then
    fail 'could not upgrade pip in the repository virtualenv.'
fi
if ! "$VENV_DIR/bin/python" -m pip install -r "$REPO_DIR/photoapp/requirements.txt"; then
    fail 'could not install photoapp/requirements.txt in the repository virtualenv.'
fi
if ! "$VENV_DIR/bin/python" -m pip install -r "$REPO_DIR/pir/requirements.txt"; then
    fail 'could not install pir/requirements.txt in the repository virtualenv.'
fi
chown -R "$APPLIANCE_USER:$APPLIANCE_USER" "$VENV_DIR" || fail "could not restore virtualenv ownership to $APPLIANCE_USER"

# Deliberate boundaries: this OS layer does not touch ~/Pictures, create users,
# change the hostname, or install anything under /opt. deploy/install.sh owns the
# systemd handover and its documented application-directory setup.
# Stage 6: handover to the existing systemd installer
printf '\n%s\n' '== Stage 6/6: systemd handover =='
cd "$REPO_DIR" || fail "could not enter repository: $REPO_DIR"
if sudo env PHOTO_FRAME_USER="$APPLIANCE_USER" ./deploy/install.sh; then
    installer_status=0
else
    installer_status=$?
fi

# The installer reports its own unit and socket status; repeat the checks here
# with the sensor so this provisioning run ends with one complete verification.
printf '\n%s\n' '== Verification =='
units_failed=0
wayland_failed=0
sensor_import_failed=0
for unit in photo-drop photo-mosaic photo-pir; do
    if unit_status=$(systemctl is-active "$unit" 2>&1); then
        :
    else
        units_failed=1
    fi
    printf '  %s: %s\n' "$unit" "$unit_status"
done

if "$VENV_DIR/bin/python" -c 'import board, adafruit_sths34pf80' >/dev/null 2>&1; then
    printf '%s\n' '  Sensor stack import: passed.'
else
    printf '%s\n' '  Sensor stack import: FAILED (likely gpiod/Blinka version mismatch).' >&2
    printf '  Fix with: %s -m pip install --upgrade "gpiod>=2.2.2,<3"\n' "$VENV_DIR/bin/python" >&2
    sensor_import_failed=1
fi

qt_platforms_dir=
if qt_plugins_dir=$("$VENV_DIR/bin/python" -c 'from PyQt5.QtCore import QLibraryInfo; print(QLibraryInfo.location(QLibraryInfo.PluginsPath))' 2>/dev/null) && [ -n "$qt_plugins_dir" ]; then
    qt_platforms_dir=$qt_plugins_dir/platforms
    printf '  Qt platform plugin directory (Qt): %s\n' "$qt_platforms_dir"
    if [ ! -d "$qt_platforms_dir" ]; then
        printf '%s\n' '  Qt platform plugin directory is unavailable; checking system fallback.'
        qt_platforms_dir=
    fi
else
    printf '%s\n' '  Qt plugin path query failed; checking system fallback.'
fi

wayland_directory_found=0
wayland_plugin_found=0
if [ -n "$qt_platforms_dir" ]; then
    wayland_directory_found=1
    for plugin in "$qt_platforms_dir"/libqwayland*.so; do
        if [ -f "$plugin" ]; then
            wayland_plugin_found=1
            break
        fi
    done
else
    for candidate_dir in /usr/lib/*/qt5/plugins/platforms; do
        [ -d "$candidate_dir" ] || continue
        wayland_directory_found=1
        printf '  Qt platform plugin directory (system fallback): %s\n' "$candidate_dir"
        for plugin in "$candidate_dir"/libqwayland*.so; do
            if [ -f "$plugin" ]; then
                wayland_plugin_found=1
                break
            fi
        done
    done
fi

if [ "$wayland_directory_found" -eq 0 ]; then
    printf '%s\n' '  Qt Wayland plugin: no Qt5 platforms directory could be found; install qtwayland5.'
    wayland_failed=1
elif [ "$wayland_plugin_found" -eq 0 ]; then
    printf '%s\n' '  Qt Wayland plugin: missing; install qtwayland5.'
    wayland_failed=1
else
    printf '%s\n' '  Qt Wayland plugin: found.'
fi

# The uploader now listens on port 80; guests do not specify a port when uploading.
if command -v ss >/dev/null 2>&1; then
    if ss -ltn 2>/dev/null | grep -Eq '[:.]80[[:space:]]'; then
        printf '%s\n' '  :80 listening: yes'
    else
        printf '%s\n' '  :80 listening: no'
    fi
else
    printf '%s\n' '  :80 listening: unavailable (ss is not installed)'
fi

# Report AP status without blocking provisioning when the profile has not been activated yet.
active_ap_device=
if active_ap_connections=$(nmcli -t -f NAME,DEVICE,STATE connection show --active 2>/dev/null); then
    while IFS=: read -r active_ap_name active_ap_connection_device active_ap_state; do
        if [ "$active_ap_name" = 'photoframe-ap' ]; then
            active_ap_device=$active_ap_connection_device
            break
        fi
    done <<EOF
$active_ap_connections
EOF
fi
if [ -n "$active_ap_device" ]; then
    printf '  wifi access point: active on %s\n' "$active_ap_device"
else
    printf '%s\n' '  wifi access point: not active (run system/setup-access-point.sh)'
fi

if sensor_answers; then
    printf '%s\n' '  presence sensor at bus 1 address 0x5A: answering'
else
    printf '%s\n' '  presence sensor at bus 1 address 0x5A: not answering (photo uploads remain available)'
fi

[ "$units_failed" -eq 0 ] || exit 1
[ "$wayland_failed" -eq 0 ] || exit 1
[ "$sensor_import_failed" -eq 0 ] || exit 1
[ "$installer_status" -eq 0 ] || exit "$installer_status"
exit 0
