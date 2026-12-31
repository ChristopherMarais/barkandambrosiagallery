#!/usr/bin/env bash
# Bring back only the samples from a backup (docs/backups.md): every table that starts with lab_ gets the rows it has in the
# database "the_copy". The rest of the site stays as it is, and can stay on. So does lab_download, or nobody would know any more who
# downloaded samples since the copy was made.
# All of it happens, or nothing: when anything goes wrong, the samples stay as they were.
set -euo pipefail
umask 077
cd /opt/barkandambrosiagallery
COMPOSE="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
DB="$COMPOSE exec -T db"
BEFORE=~/before_$(date -u +%m-%d_%H%M).dump
SAMPLES=$(mktemp)
trap 'rm -f "$SAMPLES"' EXIT

ask() { $DB psql -U beetles_user -d "$1" -v ON_ERROR_STOP=1 -Atc "$2"; }

echo "Giving the copy the tables that the site has now..."
$COMPOSE run --rm --no-deps -T -e POSTGRES_DB=the_copy web sh -c \
  '[ -z "${DATABASE_URL:-}" ] || export DATABASE_URL="${DATABASE_URL%/*}/the_copy"; pixi run migrate' > /dev/null
IN_THE_COPY=$(ask the_copy "select count(*) from lab_sample")
[ "$IN_THE_COPY" -gt 0 ] || { echo "❌ There are no samples in the copy"; exit 1; }
TABLES=$(ask the_copy "select string_agg(tablename, ', ') from pg_tables where schemaname = 'public' and tablename like 'lab\_%' and tablename <> 'lab_download'")
VIALS="select number from lab_vial where number is not null order by number"
GONE=$(grep -vxF -f <(ask the_copy "$VIALS") <(ask beetles_db "$VIALS") | paste -sd ' ' || true)

echo "Keeping the whole database as it is now, in $BEFORE..."
$DB pg_dump -U beetles_user -Fc beetles_db > "$BEFORE"

echo "Bringing back the samples..."
# First into a file, so a dump that breaks off half way never gets as far as the site
$DB pg_dump -U beetles_user --data-only --table='lab_*' --exclude-table='lab_download*' the_copy > "$SAMPLES"
{
  echo "create temp table counters as select sequencename, last_value from pg_sequences where schemaname = 'public' and sequencename like 'lab\_%';"
  echo "set local lab.unlocked = 'yes';"   # or the database keeps what was written down about samples (docs/samples.md, "Locked history")
  echo "truncate $TABLES;"
  cat "$SAMPLES"
  cat <<'SQL'
set search_path = public;
-- The counters never go back: a number that was given out since then can stand on an image already
select setval(sequencename::regclass, greatest(counters.last_value, now.last_value)) from counters join pg_sequences now using (sequencename) where now.schemaname = 'public';
-- Somebody whose account was deleted after the copy was made: what they did comes back, without the link to the account
do $$ declare link record; begin
  for link in select conrelid::regclass as in_table, attname as in_column from pg_constraint
              join pg_attribute on attrelid = conrelid and attnum = conkey[1]
              where contype = 'f' and confrelid = 'auth_user'::regclass and conrelid::regclass::text like 'lab\_%' loop
    execute format('update %s set %I = null where %I not in (select id from auth_user)', link.in_table, link.in_column, link.in_column);
  end loop;
end $$;
SQL
  echo "analyze $TABLES;"
} | $DB psql -U beetles_user -d beetles_db -q -v ON_ERROR_STOP=1 --single-transaction -f - > /dev/null
echo "✅ The samples are as they were in the copy"
[ -z "$GONE" ] || echo "These vials were added since then. They are gone, and their numbers will be given out again: $GONE"
