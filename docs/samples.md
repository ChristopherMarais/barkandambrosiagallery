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
- Taking a switch away from somebody takes away what includes it: without browsing there are no private samples either.
- Somebody without "See private samples" gets no hint that there are more: a private sample is left out of lists,
  searches, links and numbers.
- A vial is public from a certain day, or not at all. The beetles in it are as public as the vial. One that is no longer at
  the lab is never public.
- The backups of the database (`.github/workflows/backup.yaml`) have all samples in them, the private ones and the lab notes
  too. Whoever can open the folder with the backups can read those.

In the code: whatever shows samples starts at `visible_samples(user)` in `beetlesgallery/lab/visible.py`.

## Loading a copy of the lab's database

Until the lab enters its samples here, they come from its own database. Samples, Data, "Load samples" takes an SQLite file of
it, up to 95 MB.

1. **Choose the file.** Only our tables and columns are taken out of it. The lab's passwords and email addresses are not
   copied, and the file itself is not kept: it is in memory while it comes in, never on the disk.
2. **Look at the check.** For every table: how many rows are new, updated, gone or back, and which fields are updated in
   how many samples. Nothing is loaded yet. There is a warning when the file is older than the samples here, when more than
   1 in 100 samples are missing from it, when more than 1 in 5 would be updated, and when the lab has a new column.
3. **Load or discard it.** Loading does all of it or nothing. It compares again, in case something was updated in between.

A new file takes the place of one that is still waiting for an answer.

- The two steps run in the background, in the heavy queue (`tasks.py`), and take less than half a minute each. While one is
  busy its page says "Loading" and opens the result by itself. After 15 minutes it offers to discard it: then the server is busy,
  or the worker was stopped halfway. Stopped halfway means that nothing was loaded.
- Nothing can be loaded on the staging site. It has made-up samples instead (`docs/staging.md`). To get the same ones on your
  own computer: `python manage.py made_up_samples`, while there are no samples yet.
- Tables and columns that we do not copy are listed under "Also in the file, but not copied", or as a warning. To copy one,
  add it to `TABLES` in `at_the_lab.py`. A column we leave out on purpose goes in `left_out` there.
- `dateLastModified` is in UTC in the lab's own exports; its other times are local time.
- A file that could keep the server busy is refused: a value of more than 1 MB, more than 300 million letters in all, or a
  minute to read it. The lab's copy is far from all three (`LONGEST`, `MOST` and `SECONDS` in `loading.py`).
- When the check or the load stops with an error, a report goes to Sentry (`docs/sentry.md`). It says where in the code that was
  and which error, without its text: that could have something of a private sample in it.

### What becomes of a row of the lab

Every row is kept in `lab_row` as it came (only `"7"` and `7.0` become `7`), and `lab_update` keeps what it was before, with
the file it came from. The samples are made from those rows, all of them again with every load (`loading.py`). Their numbers
stay the same.

At the lab, a row is one kind of beetle in one vial, and all about the vial and the collecting is repeated in each row. So
(`at_the_lab.py`):

- The rows of a vial should say the same about it. Where they do not, the first one that says something counts, and the vial
  is listed under "Worth a look".
- Vials share a collecting event when everything about it is the same, and it is known where and when it was and who collected.
- `2017-06-00` becomes `2017-06`. "Collected until" makes it a range. A range the wrong way round is turned round and listed.
- "not recorded" and "unknown" become empty, but a remark stays as it is.
- Values that differ only in capitals and spaces get the most common way of writing, or that of the lab's own list. A space
  between two digits says something: "Plot 1 1" is not "Plot 11".
- A name in place of a user name: "Collected by", "Identified by" and "Entered by" are always people.
- A date that does not exist or a place that is not on Earth is left out and listed. So are the time of a day of collecting, and
  a number in the lab's species list that is not there.
- A vial is public when all its records are marked public and their waiting time after entering is over. When that cannot be
  worked out, it stays private.
- What only says something about the row at the lab, such as who edited it last, stays in `lab_row`.

`lab_values()` turns a sample into a row of the lab again. That is how the tests make sure that nothing gets lost without
being said.

## The tables

The section is its own Django app, `beetlesgallery/lab/` (`models.py`):

    collecting event  1-n  vial  1-n  sample  1-n  identification  n-1  the gallery's species list

| Table | What a row is |
|---|---|
| `lab_event` | One time that somebody collected somewhere: where, when, who and how |
| `lab_vial` | A vial with beetles from one event, with its host, project, owner and lab notes. A pin or a slide is one too, but has no number |
| `lab_sample` | One kind of beetle in a vial: how many, sex, life stage |
| `lab_identification` | What somebody says a sample is. One of them counts, the earlier ones stay |
| `lab_project` | A project of the lab |
| `lab_row` | A row of the lab's own database, exactly as it last came. The tables above are made from these |
| `lab_load`, `lab_update` | Which files were loaded, and what every row of the lab was before |

Two numbers matter. The **vial number** is written on the vial (`Vial_12` on an image). The **record number** belongs to one
kind of beetle (`UFFE 34` on an image): it is the id of the sample, and part of its permanent ID. Neither is ever used again.

Rules for these tables:

1. **Every table starts with `lab_`, and no other table does.** That is what keeps the samples off the staging site
   (`docs/staging.md`). Tables outside this app never point to one of these.
2. **The fields are called what [Darwin Core](https://dwc.tdwg.org/terms/) calls them**, the standard for collections, wherever
   it has a word for it. A test knows the terms, and the few names that are our own.
3. **There is one species list, the gallery's.** An identification holds the species ID, like the images do. When only the
   genus is known, it is the row "Xyleborus sp. undetermined". `scientificName` is the name as it was given at the time.
4. **Everything is written down once.** Two vials from the same event share its row, and the beetles of a vial share the vial.
5. **One way of writing things.** A text that is not filled in is empty, never "not recorded". Dates are as precise as they are
   known: `2017`, `2017-06`, `2017-06-14`, or from one to another, `2017-06-14/2017-06-28` (ISO 8601). For searching, an event
   also has the first and the last day of that.
6. **A whole vial is public or private**: `public_from` is the day from which it is public, and empty when it is not.

## Tests

`python manage.py test beetlesgallery.lab` (in Docker, as in `docs/wiki/Testing.md`). All samples in the tests are made up.
Never put real ones in code, tests, screenshots or pull requests: the repository is public.
