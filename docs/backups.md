# Backups

Everything goes to Dropbox, into the folder `Bark_Beetle_Images/barkandambrosiagallery_backups`:

| What | When | Where in that folder | Stays |
|---|---|---|---|
| The whole database, packed | every night | `nightly/database_12-31.dump`, named after the day (in UTC) | one year, until the same day comes again |
| The whole database and the small files | every Sunday | a folder with its date and time, such as `20261227_0855` | until somebody deletes it |
| The same, and all images | on the 1st of the month | the same | the same |

- GitHub starts them, often some hours late: `nightly-backup.yml` the first one, `backup.yaml` the others. To make one now, go to
  Actions, choose the workflow and press "Run workflow".
- When something could not be saved, the job goes red and GitHub sends an email. The one on Sunday also goes red when there is no
  nightly copy from the last 3 days, or when the last copy of the images did not get to its end.
- After 60 days in which nothing happened in the repository GitHub stops all of them, and sends an email. "Enable workflow" on the
  page of the workflow starts them again.
- Each copy has everything in it, also email addresses, private samples and lab notes. Whoever can open the folder can read those.

## Bring back the database

On the server. The copy first goes into a database of its own, so nothing changes on the site before step 3.

**1. Get the copy of that day.** This takes some minutes.

```bash
cd /opt/barkandambrosiagallery
P="docker compose -f docker-compose.yml -f docker-compose.prod.yml"
DAY=12-31
rclone copyto "dropbox:Bark_Beetle_Images/barkandambrosiagallery_backups/nightly/database_$DAY.dump" ~/the_copy.dump
$P exec -T db dropdb -U beetles_user --if-exists the_copy
$P exec -T db createdb -U beetles_user the_copy
$P exec -T db pg_restore -U beetles_user -d the_copy --exit-on-error < ~/the_copy.dump
$P exec -T db vacuumdb -U beetles_user -q --analyze-only the_copy
```

The copy of a Sunday is `db_backup/db_full_backup.sql` in the folder of that day. It is not packed, so for that one the line with
`pg_restore` is `$P exec -T db psql -U beetles_user -d the_copy -q -v ON_ERROR_STOP=1 < ~/db_full_backup.sql`.

**2. Is it the right one?** When somebody last signed in, and how many samples there are, first on the site and then in the copy:

```bash
for D in beetles_db the_copy; do
  $P exec -T db psql -U beetles_user -d $D -c "select (select max(last_login) from auth_user), (select count(*) from lab_sample) as samples"
done
```

**3a. Bring back only the samples.** All the rest stays as it is now, also the list of who downloaded samples. The site stays on.

```bash
bash scripts/samples_from_copy.sh
```

- It first writes the whole database as it is now into a file (`~/before_….dump`). To undo it, do the same with that file, from step 1 on.
- At the end it says which vials were added since the copy. Enter these again first: their numbers stand on tubes, and the site would
  give them to the next new vials.

**3b. Or bring back everything.** The site is away for a minute, and everybody has to sign in again. The database as it was stays
there with the name `before_the_copy`:

```bash
$P stop web worker worker-heavy
$P exec -T db psql -U beetles_user -d postgres -v ON_ERROR_STOP=1 \
  -c "alter database beetles_db rename to before_the_copy" -c "alter database the_copy rename to beetles_db"
$P exec -T redis redis-cli FLUSHALL
$P run --rm --no-deps -T web pixi run migrate
$P up -d --no-deps web worker worker-heavy
```

**4. Clear up**, when all is well for some days:

```bash
rm -f ~/the_copy.dump ~/before_*.dump
$P exec -T db dropdb -U beetles_user --if-exists the_copy
$P exec -T db dropdb -U beetles_user --if-exists before_the_copy
```

## Bring back images

Only what is missing or different is copied. The crops and previews are not in the backups, because the site makes them again.

```bash
rclone copy "dropbox:Bark_Beetle_Images/barkandambrosiagallery_backups/20261201_1758/media/originals" /opt/barkandambrosia_data/media/originals
```
