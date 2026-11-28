#!/usr/bin/env bash
# Health check for the My Work Pal Activepieces hub.
# Usage: ./health-check.sh [base-url]
#   base-url defaults to $AP_FRONTEND_URL, then http://localhost:8080
# Exits 0 only when the instance answers on both probes.
set -u
BASE="${1:-${AP_FRONTEND_URL:-http://localhost:8080}}"
BASE="${BASE%/}"

fail=0
for path in "/" "/api/v1/flags"; do
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$BASE$path" || echo 000)"
  case "$code" in
    200|301|302) echo "OK   $BASE$path -> HTTP $code" ;;
    *) echo "FAIL $BASE$path -> HTTP $code"; fail=1 ;;
  esac
done

if [ "$fail" -eq 0 ]; then
  echo "Hub is answering at $BASE"
else
  echo "Hub is NOT healthy at $BASE"
fi
exit "$fail"
