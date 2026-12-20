#!/bin/sh

resolve_photo_frame_account()
{
    PHOTO_FRAME_USER=${PHOTO_FRAME_USER:-${SUDO_USER:-}}
    if [ -z "$PHOTO_FRAME_USER" ]; then
        PHOTO_FRAME_ACCOUNT_ERROR='set PHOTO_FRAME_USER or run with sudo so SUDO_USER is set.'
        return 1
    fi

    passwd_entry=$(getent passwd "$PHOTO_FRAME_USER") || {
        PHOTO_FRAME_ACCOUNT_ERROR="user does not exist in the password database: $PHOTO_FRAME_USER"
        return 1
    }
    IFS=: read -r passwd_name passwd_password passwd_uid passwd_gid passwd_gecos PHOTO_FRAME_HOME passwd_shell <<EOF
$passwd_entry
EOF
    if [ "$passwd_name" != "$PHOTO_FRAME_USER" ] || [ -z "$PHOTO_FRAME_HOME" ]; then
        PHOTO_FRAME_ACCOUNT_ERROR="could not resolve a home directory for user: $PHOTO_FRAME_USER"
        return 1
    fi
    if [ ! -d "$PHOTO_FRAME_HOME" ]; then
        PHOTO_FRAME_ACCOUNT_ERROR="home directory is missing for user $PHOTO_FRAME_USER: $PHOTO_FRAME_HOME"
        return 1
    fi
    return 0
}
