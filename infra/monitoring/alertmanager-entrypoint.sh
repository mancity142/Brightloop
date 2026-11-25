#!/bin/sh
# Choose the Alertmanager config at container start.
#
# - If ALERT_EMAIL_TO and ALERT_SMTP_SMARTHOST are set, render the email
#   template (used by the staging stack with Mailpit, and by any real
#   deployment that sets a provider).
# - Otherwise fall back to the shipped no-op receiver, so "alerts are not
#   delivered" stays true and visible instead of silently failing.
#
# The template is rendered to /tmp because the mounted config is read-only.

set -eu

CONFIG=/tmp/alertmanager.yml

if [ -n "${ALERT_EMAIL_TO:-}" ] && [ -n "${ALERT_SMTP_SMARTHOST:-}" ]; then
    sed \
        -e "s|__ALERT_SMTP_SMARTHOST__|${ALERT_SMTP_SMARTHOST}|g" \
        -e "s|__ALERT_EMAIL_FROM__|${ALERT_EMAIL_FROM:-alerts@brightloop.invalid}|g" \
        -e "s|__ALERT_EMAIL_TO__|${ALERT_EMAIL_TO}|g" \
        /etc/alertmanager/alertmanager-email.tmpl.yml > "${CONFIG}"
    echo "[alertmanager] email delivery enabled -> ${ALERT_EMAIL_TO} via ${ALERT_SMTP_SMARTHOST}"
else
    cp /etc/alertmanager/alertmanager.yml "${CONFIG}"
    echo "[alertmanager] no receiver configured; using the deliberate no-op receiver"
fi

exec /bin/alertmanager \
    --config.file="${CONFIG}" \
    --storage.path=/alertmanager \
    "$@"
