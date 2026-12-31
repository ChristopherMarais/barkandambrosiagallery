# Ecological interactions: where the data lives

The Ecological Interactions page is built from the **database** (table `pathogen_interactions`). Its records, the
beetle summary, the reference list, the headline numbers and the category filter are all computed from that table each
time the page loads (`beetles_app/interaction_data.py`). Nothing on the page is read from a fixed file any more.

## How the published dataset (v1.0) gets in

`manage.py import_pathogen_interactions` reads `beetlesgallery/data/interactions/v1.0/bark_beetle_pathogens_master.json` (the published v1.0 file, kept
in git as the baseline; it is deliberately not under `static/`, so it is not served as a public file) and adds every record that is missing. **The deploy runs it after the migrations**
(`pixi run import-interactions`), so a fresh server fills itself and nothing has to be done by hand.

It never changes a row that is already in the database, so **corrections made through the upload page survive every deploy**.
Its options are for a person at a terminal, never for a deploy (a test enforces this):

* `--refresh` overwrites existing rows with the file's values (undoes corrections made since).
* `--clear` deletes the published-dataset rows and reloads them (proposals and uploads are kept).

## Changing the data in production

Sign in as staff or a superuser → **Ecological Interactions → Upload or Update Interactions**.

1. **Download current interactions (CSV)**. It has every row, the published v1.0 rows included, each with its `record_id`.
2. Edit cells, delete the columns you are not changing, or add rows with `record_id` blank (or `NEW`).
3. Upload it. Tick "Check the file only" first to see problems without saving. If any row is wrong nothing is saved and each
   problem is listed with its row number.

Any row can be corrected, including v1.0 rows (they stay marked as the published dataset). An accepted proposal from the
review page becomes a row too. The page shows every change straight away.

## Backups

The interactions are an ordinary table in the database, so they are in every backup of it, with no extra setup (tests check
that a dump is never narrowed to certain tables, and that the `.sql` file is not excluded). There is one every night. After a
large upload, run **Actions → Nightly database backup → Run workflow** to back it up straight away. The published v1.0 file in
git is a second copy of the original dataset.

Which backups there are, and how to bring one back: `docs/backups.md`.

## Who can do what

| | |
|---|---|
| **View** the Ecological Interactions page, its tables and filters | anyone, no account |
| **Download** (CSV of the dataset, validated records, each pathogen group, beetle hosts, references, and the Excel workbook) | any signed-in account (anyone else is sent to sign in first) |
| **Review proposals, upload and update** interactions | staff and superusers (plus anyone given the interactions area) |
| Submit proposals (CSV), reload the dataset with `--refresh`/`--clear` | superusers / a person at a terminal |

The same as the images: free to look at, an account to download, staff to change. Two honest limits: the page's table reads
the same records from `/interactions/data/records.json`, which is public because viewing is free, and the repository itself
is where the original v1.0 file lives. The published files are no longer under `static/`, so they are not served as
ready-made downloads.

## Starting an empty database by hand (the files)

The deploy fills an empty database by itself. If you would rather do it through the site, or want to edit the data first:

* **Upload or Update Interactions → Initial file (published v1.0)**: all 1,015 published records with their Records IDs,
  in the upload format, built on request from the published JSON (`manage.py make_interactions_upload_file` writes the
  same file to disk).
  Upload it once into an empty database (tick "Check the file only" first). Every beetle must be in the species list, so
  load the taxonomy first (the page lists any that are not). The published set has 104 records that share a beetle,
  organism and source with another; the file's `records_id` column marks each as its own numbered record, so they are accepted.
* `static/downloads/interactions_upload_template.csv` (also **Blank template** on that page): the columns with one example row.
* After either way the deploy's loader finds the records already there and adds nothing, so nothing is doubled.

## Not changed

The "About" text that describes v1.0 (1,015 records,
281 publications, the per-group results) is still the published description of v1.0; the numbers in the tiles, tabs and filters
are live.

## What is kept in git

Only what the site needs: `beetlesgallery/data/interactions/v1.0/` holds the published JSON the deploy loads
(`bark_beetle_pathogens_master.json`) and the two summaries the tests compare the page against
(`beetle_hosts_summary.json`, `references.json`). The spreadsheet and CSV exports of the v1.0 release are not
kept; the page's own downloads (CSV and Excel) are built from the database.
