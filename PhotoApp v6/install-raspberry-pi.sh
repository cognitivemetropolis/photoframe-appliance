#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "Run this installer as root: sudo ./install-raspberry-pi.sh" >&2
    exit 1
fi

APP_SOURCE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
APP_DIR=/opt/photo-drop
DATA_DIR=/var/lib/photo-drop/uploads
SERVICE_USER=photo-drop
DESKTOP_USER=${PHOTO_DROP_DESKTOP_USER:-${SUDO_USER:-}}

case "$DESKTOP_USER" in
    ""|root|*[!a-zA-Z0-9._-]*)
        echo "Unable to identify the desktop user." >&2
        echo "Run with sudo, or set PHOTO_DROP_DESKTOP_USER to that username." >&2
        exit 1
        ;;
esac

DESKTOP_HOME=$(getent passwd "$DESKTOP_USER" | cut -d: -f6)
if [ -z "$DESKTOP_HOME" ] || [ ! -d "$DESKTOP_HOME" ]; then
    echo "Desktop user '$DESKTOP_USER' does not have a valid home directory." >&2
    exit 1
fi
DESKTOP_GROUP=$(id -gn "$DESKTOP_USER")
PICTURES_DIR=$DESKTOP_HOME/Pictures

apt-get update

# Debian 13 renamed python-multipart's binary package because the unrelated
# "multipart" project took its old name. Raspberry Pi OS Bookworm still uses
# python3-multipart for the correct project, so select based on apt metadata.
if apt-cache show python3-python-multipart >/dev/null 2>&1; then
    MULTIPART_PACKAGE=python3-python-multipart
    # Remove the incompatible module installed by the previous installer.
    apt-get remove -y python3-multipart
else
    MULTIPART_PACKAGE=python3-multipart
fi

DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3-fastapi \
    "$MULTIPART_PACKAGE" \
    python3-uvicorn \
    libheif-examples \
    acl

if ! getent passwd "$SERVICE_USER" >/dev/null; then
    useradd --system --home-dir /var/lib/photo-drop --create-home \
        --shell /usr/sbin/nologin "$SERVICE_USER"
fi

install -d -m 0755 "$APP_DIR" "$APP_DIR/static"
install -m 0644 "$APP_SOURCE/app.py" "$APP_DIR/app.py"
install -m 0644 "$APP_SOURCE/static/index.html" "$APP_DIR/static/index.html"
install -m 0644 "$APP_SOURCE/static/style.css" "$APP_DIR/static/style.css"
install -m 0644 "$APP_SOURCE/static/app.js" "$APP_DIR/static/app.js"
install -d -o "$SERVICE_USER" -g "$SERVICE_USER" -m 0750 "$DATA_DIR"
install -d -o "$DESKTOP_USER" -g "$DESKTOP_GROUP" -m 0755 "$PICTURES_DIR"
# A 0700 home directory otherwise blocks access before the Pictures ACL is
# reached. Grant traversal only on the home, and full access only on Pictures.
setfacl -m "u:$SERVICE_USER:--x" "$DESKTOP_HOME"
setfacl -m "u:$SERVICE_USER:rwx" "$PICTURES_DIR"

if ! runuser -u "$SERVICE_USER" -- test -r "$PICTURES_DIR" || \
   ! runuser -u "$SERVICE_USER" -- test -w "$PICTURES_DIR" || \
   ! runuser -u "$SERVICE_USER" -- test -x "$PICTURES_DIR"; then
    echo "Failed to grant $SERVICE_USER access to $PICTURES_DIR." >&2
    exit 1
fi

install -d -m 0755 /etc/default
{
    printf 'PHOTO_DROP_UPLOAD_DIR=%s\n' "$DATA_DIR"
    printf 'PHOTO_DROP_FINAL_DIR=%s\n' "$PICTURES_DIR"
} | install -m 0644 /dev/stdin /etc/default/photo-drop

# Fail here with a useful error instead of putting systemd into a restart loop.
PHOTO_DROP_UPLOAD_DIR="$DATA_DIR" PHOTO_DROP_FINAL_DIR="$PICTURES_DIR" \
    /usr/bin/python3 -c \
    "import sys; sys.path.insert(0, '$APP_DIR'); import app"

install -m 0644 "$APP_SOURCE/photo-drop.service" /etc/systemd/system/photo-drop.service
systemctl daemon-reload
systemctl enable photo-drop.service
systemctl restart photo-drop.service

# A successful HTTP upload is not enough to prove that the service is using
# the intended library. Check the actual command line systemd started.
EXPECTED_ARGS="--upload-dir $DATA_DIR --final-dir $PICTURES_DIR"
SERVICE_PID=$(systemctl show --property MainPID --value photo-drop.service)
if [ -z "$SERVICE_PID" ] || [ "$SERVICE_PID" = 0 ]; then
    echo "Photo Drop failed to start; inspect journalctl -u photo-drop." >&2
    exit 1
fi
ACTUAL_CMD=$(tr '\000' ' ' < "/proc/$SERVICE_PID/cmdline")
case "$ACTUAL_CMD" in
    *"$EXPECTED_ARGS"*) ;;
    *)
        echo "Photo Drop started with unexpected storage paths: $ACTUAL_CMD" >&2
        exit 1
        ;;
esac

echo "Photo Drop is installed and running on port 8080."
echo "Uploads are staged in $DATA_DIR and completed photos move to $PICTURES_DIR."
