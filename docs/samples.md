# The lab's samples

The **Samples** section is the lab's sample database inside the gallery (issue #898): what is in each vial, and where,
when and by whom it was collected. The samples are not public. Only people a superuser picks can see the section.

It is being built in small steps. This page says what is there now.

## Who sees what

| Switch (Account, Permissions) | What it gives |
|---|---|
| Browse samples | The section, with the samples that are public |
| See private samples | Also the samples that are not public, and the lab notes. Includes browsing |
| Load samples | Load a copy of the lab's database. Includes seeing private samples, because the file has all of them |

- Only a superuser can give these, one person at a time. They cannot be opened to every account, and an access request
  cannot give them.
- Somebody without "See private samples" gets no hint that there are more: a private sample is left out of lists,
  searches, links and numbers.
- A sample is public when the lab marked it public, and its waiting time (some have one: a number of days after it was
  entered) is over. When that cannot be worked out, it stays private.

In the code: whatever shows samples starts at `visible_samples(user)` in `beetlesgallery/lab/visible.py`.

## Loading a copy of the lab's database

Samples, Data, "Load samples". It takes an SQLite file of the lab's database, up to 95 MB.

1. **Choose the file.** Only our tables and columns are taken out of it. The lab's passwords and email addresses are not
   copied, and the file itself is not kept.
2. **Look at the check.** For every table: how many rows are new, updated, gone or back, and which fields are updated in
   how many samples. Nothing is loaded yet. There is a warning when the file is older than the samples here, when more than
   1 in 100 samples are missing from it, when more than 1 in 5 would be updated, and when the lab has a new column.
3. **Load or discard it.** Loading does all of it or nothing. It compares again, in case something was updated in between.

A file with nothing new in it is done at once. A new file takes the place of one that is still waiting for an answer.

What every row was before is kept in `lab_update`: the table, the number of the row, what happened, and for each field the
old and the new value. `lab_load` says which file it came from, who loaded it and when.

- The two steps run in the background, in the heavy queue (`tasks.py`). While one is busy its page says "Loading" and opens
  the result by itself. After 15 minutes it offers to discard it: then the server is busy, or the worker was stopped halfway.
  Stopped halfway means that nothing was loaded.
- Nothing can be loaded on the staging site. It has made-up samples instead (`docs/staging.md`). To get the same ones on your
  own computer: `python manage.py made_up_samples`, while there are no samples yet.
- Tables and columns that we do not copy are listed under "Also in the file, but not copied", or as a warning. To copy one,
  add it to `models.py` with a migration. A column we leave out on purpose goes in `LAB_LEFT_OUT`.
- `dateLastModified` is in UTC in the lab's own exports; its other times are local time.

In the code: `beetlesgallery/lab/loading.py`. The check and the loading are the same walk through the rows, so what is loaded
is what the check said.

## The tables

The section is its own Django app, `beetlesgallery/lab/`. Each table of the lab's database that is in use there has one
here (`models.py`):

| Table | What a row is |
|---|---|
| `lab_sample` | One kind of beetle in one vial. This is the main table |
| `lab_taxon` | A name in the lab's species list |
| `lab_project`, `lab_protocol`, `lab_country` | The lab's fixed lists |
| `lab_person` | Who the user names in the samples are. Names only: no passwords, no email addresses |
| `lab_photo` | What the lab knows about a photo. The picture itself is not here |
| `lab_load`, `lab_update` | Ours, not the lab's: which files were loaded, and what every row was before |

Rules for these tables:

1. **Every table starts with `lab_`, and no other table does.** That is what keeps the samples off the staging site
   (`docs/staging.md`). Tables outside this app never point to one of these.
2. **The field names are the lab's own**, mostly from [Darwin Core](https://dwc.tdwg.org/terms/), the standard for
   collections. So a field here is easy to find at the lab, and the other way round.
3. **Every value stays exactly as the lab has it.** Dates are text, because the lab writes `2017-06-00` when it does not
   know the day. "Not filled in" and "filled in with nothing" are kept apart.
4. **Our own columns are worked out from the lab's values**, by `Sample.derive()`: the first and last day it can have been
   collected, from when it is public, and the row in the species list.
5. **Nothing is deleted because it is gone at the lab.** The row is marked with the day (`gone_since`).

Two numbers matter: the **vial number** (`uffeVialID`) is written on the vial, and the **record number** (`uffeID`) belongs
to one kind of beetle in it. Some samples have no vial.

The numbers of the lab's species list have nothing to do with the gallery's species IDs.

## Tests

`python manage.py test beetlesgallery.lab` (in Docker, as in `docs/wiki/Testing.md`). All samples in the tests are made up.
Never put real ones in code, tests, screenshots or pull requests: the repository is public.
