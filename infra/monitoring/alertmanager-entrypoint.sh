#!/bin/sh
# Choose the Alertmanager config at container start.
#
# 1. If ALERT_WEBHOOK_URL and ALERT_WEBHOOK_TOKEN are both set, render the
#    webhook template: alerts are POSTed to the backend's alert log
#    (POST /api/v1/alerts/webhook, replayable at GET /api/v1/admin/alerts).
# 2. Else if ALERT_EMAIL_TO and ALERT_SMTP_SMARTHOST are set, render the email
#    template (used by the staging stack with Mailpit, and by any real
#    deployment that sets a provider).
# 3. Otherwise fall back to the shipped no-op receiver, so "alerts are not
#    delivered" stays true and visible instead of silently failing.
#
# Half-configured pairs (only one variable set) keep falling through: a
# missing delivery target stays visible instead of silently dropping alerts.
# Templates are rendered to /tmp because the mounted config is read-only.

set -eu

CONFIG=/tmp/alertmanager.yml

if [ -n "${ALERT_WEBHOOK_URL:-}" ] && [ -n "${ALERT_WEBHOOK_TOKEN:-}" ]; then
    sed \
        -e "s|__ALERT_WEBHOOK_URL__|${ALERT_WEBHOOK_URL}|g" \
        -e "s|__ALERT_WEBHOOK_TOKEN__|${ALERT_WEBHOOK_TOKEN}|g" \
        /etc/alertmanager/alertmanager-webhook.tmpl.yml > "${CONFIG}"
    echo "[alertmanager] webhook delivery enabled -> ${ALERT_WEBHOOK_URL}"
elif [ -n "${ALERT_EMAIL_TO:-}" ] && [ -n "${ALERT_SMTP_SMARTHOST:-}" ]; then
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
