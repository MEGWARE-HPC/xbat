#!/bin/bash
# Script to generate ClickHouse user configuration from xbat.conf

source <(/usr/local/share/xbat/conf-to-env.sh --stdout)

if [[ ! -d "/etc/xbat/clickhouse" ]]; then
    echo "Warning: /etc/xbat/clickhouse not found, assuming no-db option. Skipping ClickHouse configuration." >&2
    exit 0
fi

USER_IN_FILE="/etc/xbat/clickhouse/users/users.xml.in"
USER_OUT_FILE="/etc/xbat/clickhouse/users/users.xml"

if [[ -f "$USER_IN_FILE" ]]; then
    # the generated file contains credentials and must only be readable by the service user (owner of xbat.conf)
    OWNER=$(stat -c '%U:%G' /etc/xbat/xbat.conf)
    touch "$USER_OUT_FILE" && chown "$OWNER" "$USER_OUT_FILE" && chmod 640 "$USER_OUT_FILE"

    sed -e "s/#PASSWORD#/${CLICKHOUSE_PASSWORD}/g" \
        -e "s/#DAEMON_PASSWORD#/${CLICKHOUSE_DAEMON_PASSWORD}/g" \
        "$USER_IN_FILE" > "$USER_OUT_FILE"
    
    echo "ClickHouse user configuration written to $USER_OUT_FILE"
else
    echo "Error: ClickHouse user template file $USER_IN_FILE does not exist." >&2
    exit 1
fi