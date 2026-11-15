#!/bin/sh
# Restore drill: prove a backup is actually restorable, not just present.
#
# 1. Take a fresh one-shot backup into /backups.
# 2. Restore the newest dump into a throwaway database (default:
#    brightloop_drill), replacing any previous drill database.
# 3. Compare row counts of a few core tables between the live database and
#    the restored copy; any mismatch fails the drill.
# 4. Drop the throwaway database.
#
# Exit code 0 = the drill passed. Run from the compose stack:
#   docker compose -f infra/docker-compose.yml --profile backups \
#     exec backup sh /scripts/drill.sh

DRILL_DB="${DRILL_DB:-brightloop_drill}"

echo "[drill] step 1: fresh one-shot backup"
BACKUP_ONESHOT=1 sh /scripts/backup.sh || exit 1

LATEST="$(ls -1t /backups/*.dump | head -n 1)"
echo "[drill] step 2: restoring ${LATEST} into ${DRILL_DB}"
sh /scripts/restore.sh "${LATEST}" "${DRILL_DB}" --replace || exit 1

echo "[drill] step 3: comparing row counts (live vs restored)"
fail=0
for table in users products plans prices subscriptions invoices payments; do
    live=$(psql -d "${PGDATABASE}" -tAc "SELECT count(*) FROM ${table}")
    copy=$(psql -d "${DRILL_DB}" -tAc "SELECT count(*) FROM ${table}")
    if [ "${live}" != "${copy}" ]; then
        echo "[drill] MISMATCH ${table}: live=${live} restored=${copy}"
        fail=1
    else
        echo "[drill] ok ${table}: ${copy} rows"
    fi
done

echo "[drill] step 4: dropping ${DRILL_DB}"
psql -d postgres -c "DROP DATABASE \"${DRILL_DB}\"" >/dev/null

if [ "${fail}" = "1" ]; then
    echo "[drill] FAILED: row counts diverged"
    exit 1
fi
echo "[drill] PASSED"
