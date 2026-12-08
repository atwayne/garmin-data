#!/bin/sh
# Scheduled garmin-data job.
# With arguments, run them once (docker compose run --rm garmin-data sync today).
# With no arguments, run `sync` and then wait GARMIN_SYNC_INTERVAL (default 10m).

set -u

if [ "$#" -gt 0 ]; then
  exec "$@"
fi

interval="${GARMIN_SYNC_INTERVAL:-10m}"

# Accept a bare number of seconds, or one suffix: s, m, h.
case "$interval" in
  *h) seconds=$((${interval%h} * 3600)) ;;
  *m) seconds=$((${interval%m} * 60)) ;;
  *s) seconds="${interval%s}" ;;
  *) seconds="$interval" ;;
esac

if ! [ "$seconds" -gt 0 ] 2>/dev/null; then
  echo "Invalid GARMIN_SYNC_INTERVAL=${interval}" >&2
  exit 1
fi

# GARMIN_SYNC_ARGS is split on purpose so values like "-v" or "today" work.
# shellcheck disable=SC2086
set -- sync ${GARMIN_SYNC_ARGS-}

stopping=0
sleep_pid=""

# Finish the current sync, then exit. Interrupt the wait between runs.
stop() {
  stopping=1
  if [ -n "$sleep_pid" ]; then
    kill "$sleep_pid" 2>/dev/null || true
  fi
}
trap stop TERM INT

while [ "$stopping" -eq 0 ]; do
  echo "garmin-data job: $(date +%Y-%m-%dT%H:%M:%S%z) running: $*"
  "$@" || echo "garmin-data job: command failed with exit $?"
  if [ "$stopping" -eq 1 ]; then
    break
  fi

  echo "garmin-data job: next run in ${seconds}s (GARMIN_SYNC_INTERVAL=${interval})"
  sleep "$seconds" &
  sleep_pid=$!
  wait "$sleep_pid" || true
  sleep_pid=""
done

echo "garmin-data job: stopped"
exit 0
