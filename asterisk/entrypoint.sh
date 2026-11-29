#!/bin/bash
# Generate pjsip.conf from template and exec Asterisk in foreground.
set -euo pipefail

: "${ASTERISK_BIND:?ASTERISK_BIND must be set}"
: "${BARSIP_EXTENSION:?BARSIP_EXTENSION must be set}"
: "${BARSIP_PASSWORD:?BARSIP_PASSWORD must be set}"
: "${ASTERISK_AMI_SECRET:?ASTERISK_AMI_SECRET must be set}"
: "${ASTERISK_RTP_RANGE:?ASTERISK_RTP_RANGE must be set}"

ASTERISK_RTP_START="${ASTERISK_RTP_RANGE%-*}"
ASTERISK_RTP_END="${ASTERISK_RTP_RANGE#*-}"
[[ "${ASTERISK_RTP_START}" =~ ^[0-9]+$ && "${ASTERISK_RTP_END}" =~ ^[0-9]+$ ]] \
    || { echo "[entrypoint] FATAL: invalid ASTERISK_RTP_RANGE"; exit 1; }
export ASTERISK_RTP_START ASTERISK_RTP_END

mkdir -p /var/log/asterisk /var/run/asterisk /var/lib/asterisk /var/spool/asterisk

envsubst '${ASTERISK_BIND} ${BARSIP_EXTENSION} ${BARSIP_PASSWORD}' \
    < /etc/asterisk/pjsip.conf.template \
    > /etc/asterisk/pjsip.conf

envsubst '${ASTERISK_AMI_SECRET}' \
    < /etc/asterisk/manager.conf.template \
    > /etc/asterisk/manager.conf

envsubst '${ASTERISK_RTP_START} ${ASTERISK_RTP_END}' \
    < /etc/asterisk/rtp.conf.template \
    > /etc/asterisk/rtp.conf

echo "[entrypoint] pjsip.conf generated"
echo "[entrypoint] bind=${ASTERISK_BIND} ext=${BARSIP_EXTENSION}"
grep -q "^bind=${ASTERISK_BIND}" /etc/asterisk/pjsip.conf \
    || { echo "[entrypoint] FATAL: bind not in pjsip.conf"; exit 1; }

exec /usr/sbin/asterisk -f -vvv
