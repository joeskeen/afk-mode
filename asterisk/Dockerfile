# Asterisk via Alpine's prebuilt package — fast, no source-build fragility.
# Alpine 3.20 ships Asterisk 20.9.3, an LTS. pjsip is bundled in main package.
FROM alpine:3.20

RUN apk add --no-cache \
        asterisk \
        asterisk-curl \
        asterisk-opus \
        asterisk-srtp \
        asterisk-sample-config \
        asterisk-sounds-en \
        gettext \
        bash \
        ca-certificates \
    && rm -rf /var/cache/apk/*

# Static config baked into image; entrypoint regenerates pjsip.conf at runtime.
COPY etc /etc/asterisk
COPY entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

# Runtime dirs
RUN mkdir -p /shared_audio /var/log/asterisk /var/run/asterisk /var/lib/asterisk /var/spool/asterisk \
    && ln -s /usr/share/asterisk/sounds /var/lib/asterisk/sounds

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
