#!/usr/bin/env bash
# Put the password of the staging site into .env.staging, when it was sent along: the GitHub secret STAGING_PASSWORD
# (docs/staging.md, "The password"). Run by staging_deploy.sh in the staging checkout. It never says what the password is:
# everybody can read the log of a deploy.
set -euo pipefail
[ -n "${STAGING_PASSWORD:-}" ] || exit 0   # nothing was sent: the one that is there stays
LC_ALL=C
if ! [[ "$STAGING_PASSWORD" =~ ^[A-Za-z0-9._-]{16,}$ ]]; then
  echo "STAGING_PASSWORD needs 16 or more letters and digits, and no other signs than . _ and -: stopping, nothing was changed"
  exit 1
fi
umask 077
NEW="$(mktemp .env.staging.XXXXXX)"
trap 'rm -f "$NEW"' EXIT
grep -v '^STAGING_PASSWORD=' .env.staging > "$NEW" || true
printf 'STAGING_PASSWORD=%s\n' "$STAGING_PASSWORD" >> "$NEW"
mv "$NEW" .env.staging
echo "The password of the staging site is the one from the GitHub secret"
