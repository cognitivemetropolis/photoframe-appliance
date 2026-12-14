#!/bin/sh
set -eu

PHOTO_AP_SSID=${PHOTO_AP_SSID:-PhotoFrame}
PHOTO_AP_PSK=${PHOTO_AP_PSK:-}
PHOTO_AP_ADDRESS=${PHOTO_AP_ADDRESS:-192.168.50.1/24}
# Use a non-public TLD so the guest URL cannot collide with a real site.
PHOTO_AP_HOSTNAME=${PHOTO_AP_HOSTNAME:-photoframe.lan}
PROFILE=photoframe-ap
DNSMASQ_CONFIG_DIR=/etc/NetworkManager/dnsmasq-shared.d
DNSMASQ_CONFIG=$DNSMASQ_CONFIG_DIR/10-photoframe-catchall.conf

fail()
{
    printf 'setup-access-point: %s\n' "$*" >&2
    exit 1
}

if ! printf '%s\n' "$PHOTO_AP_HOSTNAME" | awk '
    NR != 1 { exit 1 }
    length($0) > 253 { exit 1 }
    {
        count = split($0, labels, ".")
        for (i = 1; i <= count; i++) {
            if (length(labels[i]) < 1 || length(labels[i]) > 63 || labels[i] !~ /^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$/) {
                exit 1
            }
        }
    }
'; then
    fail 'PHOTO_AP_HOSTNAME must be a DNS name containing only letters, digits, hyphens, and dots, with valid DNS labels.'
fi

if [ "$(id -u)" -ne 0 ]; then
    printf '%s\n' 'setup-access-point: run this script as root (for example, with sudo).' >&2
    exit 1
fi

case "${1:-}" in
    '') ;;
    --activate) PHOTO_AP_ACTIVATE=1 ;;
    *) fail "unknown argument: $1 (use --activate to bring up the AP)" ;;
esac
[ "$#" -le 1 ] || fail 'too many arguments (only --activate is supported).'

command -v nmcli >/dev/null 2>&1 || fail 'nmcli is not installed.'
nmcli general status >/dev/null 2>&1 || fail 'NetworkManager is not active or nmcli cannot communicate with it.'
command -v dnsmasq >/dev/null 2>&1 || fail 'dnsmasq is not installed (install dnsmasq-base).'

wifi_iface=$(nmcli -t -f DEVICE,TYPE device status | awk -F: '$2 == "wifi" { print $1; exit }') || fail 'could not list network interfaces with nmcli.'
[ -n "$wifi_iface" ] || fail 'no wireless interface is available.'

profile_exists=0
if nmcli connection show "$PROFILE" >/dev/null 2>&1; then
    profile_exists=1
    profile_type=$(nmcli -g connection.type connection show "$PROFILE" 2>/dev/null) || fail "could not read connection profile $PROFILE."
    [ "$profile_type" = '802-11-wireless' ] || fail "connection profile $PROFILE exists but is not a Wi-Fi profile."
fi

if [ -z "$PHOTO_AP_PSK" ] && [ "$profile_exists" -eq 1 ]; then
    PHOTO_AP_PSK=$(nmcli --show-secrets -g 802-11-wireless-security.psk connection show "$PROFILE" 2>/dev/null) || PHOTO_AP_PSK=
fi

if [ -z "$PHOTO_AP_PSK" ]; then
    command -v openssl >/dev/null 2>&1 || fail 'openssl is required to generate a Wi-Fi password.'
    PHOTO_AP_PSK=$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-14) || fail 'could not generate a Wi-Fi password.'
fi

psk_length=${#PHOTO_AP_PSK}
[ "$psk_length" -ge 8 ] && [ "$psk_length" -le 63 ] || fail 'the Wi-Fi password must be 8 to 63 characters long.'

if [ "$profile_exists" -eq 0 ]; then
    nmcli connection add type wifi ifname "$wifi_iface" con-name "$PROFILE" ssid "$PHOTO_AP_SSID" autoconnect no >/dev/null || fail "could not create connection profile $PROFILE."
    printf 'Created access-point connection profile %s.\n' "$PROFILE"
else
    printf 'Updating access-point connection profile %s.\n' "$PROFILE"
fi

nmcli connection modify "$PROFILE" \
    802-11-wireless.mode ap \
    802-11-wireless.band bg \
    802-11-wireless.ssid "$PHOTO_AP_SSID" \
    wifi-sec.key-mgmt wpa-psk \
    wifi-sec.psk "$PHOTO_AP_PSK" \
    ipv4.method shared \
    ipv4.addresses "$PHOTO_AP_ADDRESS" \
    connection.autoconnect yes \
    connection.autoconnect-priority 20 || fail "could not configure access-point connection profile $PROFILE."

address_without_prefix=${PHOTO_AP_ADDRESS%%/*}
dnsmasq_content=$(printf '%s\n' \
    '# The first address names the frame; the second is the catch-all that makes any typed address land on it.' \
    "address=/$PHOTO_AP_HOSTNAME/$address_without_prefix" \
    "address=/#/$address_without_prefix")
mkdir -p "$DNSMASQ_CONFIG_DIR" || fail "could not create $DNSMASQ_CONFIG_DIR."
current_dnsmasq=
if [ -f "$DNSMASQ_CONFIG" ]; then
    current_dnsmasq=$(cat "$DNSMASQ_CONFIG") || fail "could not read $DNSMASQ_CONFIG."
fi
if [ "$current_dnsmasq" != "$dnsmasq_content" ]; then
    printf '%s\n' "$dnsmasq_content" > "$DNSMASQ_CONFIG" || fail "could not write $DNSMASQ_CONFIG."
    printf 'Wrote shared-DNS catch-all configuration to %s.\n' "$DNSMASQ_CONFIG"
else
    printf 'Shared-DNS catch-all configuration is already correct.\n'
fi

ap_uuid=$(nmcli -g connection.uuid connection show "$PROFILE" 2>/dev/null) || fail "could not read connection UUID for $PROFILE."
connection_list=$(nmcli -t -f UUID,TYPE connection show) || fail 'could not list NetworkManager connection profiles.'
while IFS=: read -r uuid type; do
    [ "$type" = '802-11-wireless' ] || continue
    [ "$uuid" = "$ap_uuid" ] && continue

    autoconnect=$(nmcli -g connection.autoconnect connection show uuid "$uuid" 2>/dev/null) || fail "could not inspect Wi-Fi connection $uuid."
    priority=$(nmcli -g connection.autoconnect-priority connection show uuid "$uuid" 2>/dev/null) || fail "could not inspect Wi-Fi connection $uuid."
    if [ "$autoconnect" != 'no' ] || [ "$priority" != '-10' ]; then
        profile_name=$(nmcli -g connection.id connection show uuid "$uuid" 2>/dev/null) || fail "could not read the name of Wi-Fi connection $uuid."
        nmcli connection modify uuid "$uuid" connection.autoconnect no connection.autoconnect-priority -10 || fail "could not disable autoconnect for Wi-Fi connection $uuid."
        printf 'Disabled autoconnect for Wi-Fi connection %s.\n' "$profile_name"
    fi
done <<EOF
$connection_list
EOF

nmcli connection reload || fail 'could not reload NetworkManager connection profiles.'
active_uuids=$(nmcli -g UUID connection show --active) || fail 'could not determine active NetworkManager connections.'
ap_active=0
while IFS= read -r active_uuid; do
    if [ "$active_uuid" = "$ap_uuid" ]; then
        ap_active=1
    fi
done <<EOF
$active_uuids
EOF
if [ "$ap_active" -eq 1 ]; then
    printf 'Access point %s is already active; it will not be reactivated.\n' "$PROFILE"
fi

printf '\n%s\n' '== Access point summary =='
printf 'SSID: %s\n' "$PHOTO_AP_SSID"
printf 'Wi-Fi password: %s\n' "$PHOTO_AP_PSK"
printf 'Address: %s\n' "$PHOTO_AP_ADDRESS"
printf 'Guest URL: http://%s\n' "$PHOTO_AP_HOSTNAME"
printf '%s\n' 'After the AP is active, run sudo ./deploy/install.sh so the QR code gets the Wi-Fi password.'
printf '%s\n' 'There is no internet on the AP; that is expected.'
if [ "${PHOTO_AP_ACTIVATE:-0}" != 1 ]; then
    printf 'To activate later (this will drop the current network connection): sudo nmcli connection up %s\n' "$PROFILE"
fi

if [ "${PHOTO_AP_ACTIVATE:-0}" = 1 ] && [ "$ap_active" -eq 0 ]; then
    printf '\n%s\n' '!!! WARNING: activating this access point will drop the current network connection. !!!' >&2
    printf '!!! Rejoin the Wi-Fi network %s after activation. !!!\n' "$PHOTO_AP_SSID" >&2
    nmcli connection up "$PROFILE" || fail "could not activate access-point connection profile $PROFILE."
fi
