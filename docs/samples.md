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

## Finding samples

**Samples** opens the list: one row for each kind of beetle in a vial, newest vial first, 50 a page.

- **The search box.** A number finds the vial with that number and the record with that number, the vial first.
  `vial 12` means only the vial, `UFFE 12` only the record. Otherwise every word has to be found somewhere: species (also
  its genus and tribe), country, state, county, place, collectors, host, project, field number. With "See private
  samples" also the lab notes.
- **Filters.** Species or group, country, state, collector, host, project, how it was collected, kept in, collected from
  and until (a year or a date; a sample counts when its own period overlaps), and with "See private samples" only the
  ones that are not public. What they offer is only what the person may see.
- The search and the filters are in the address, so a list can be bookmarked or sent to somebody.

**The page of a vial** (`/samples/vial/<number>/`) shows on top what its beetles share, then each kind of beetle, with
"All fields" and the "Updates" since it was first loaded. A value that is not the same for all of them is shown at each
one instead. `/samples/record/<number>/` is the address of one record: it goes to the record on its vial's page, and
shows it by itself when it has no vial.

How values are written (dates, names of people, what counts as not filled in) is in one place, `lab/shown.py`; the
search and the filters are in `lab/browse.py`. Lab notes, the public mark, the waiting days and "Related samples" (which
names other records) are only for people with "See private samples", also in the updates.

## Samples and images

The specimen ID of an image can be a number of the lab: `Vial_12` is what is in vial 12, `UFFE 345` is record 345. Only a
whole match counts. Capitals and zeros in front make no difference, and between the word and the number can be a space, an
underscore, a colon or nothing. `Vial_12a` is not a number of the lab. The two are put together when somebody opens a page,
so nothing is stored.

- **On the page of an image:** the block "Sample", with the vial, the species at the lab, where, when and by whom it was
  collected, and the host. When a vial has several kinds of beetles, the one of the image comes first and the others are
  under "Also in this vial". When the lab has another species, the block starts with that.
- **On the page of a vial or a record:** its images, at most 24, and a link to all of them in the image browser.
- **Samples, Names:** the beetles that have another name on the other side, one row for each specimen ID. "Different" has
  those with a species on both sides, "Only at the lab" and "Only here" those with a species on one side: the other side
  has nothing, or only a group such as a genus. Nothing can be changed there.

Who sees it:

- Only people with "Browse samples". For everybody else the page of an image is what it was, without a question to the
  database. For the people who do see samples no cache on the way may keep that page (`Cache-Control: no-store`).
- A private sample is not in a block, a row or a number for somebody without "See private samples". It is not compared
  either: a row that is missing because a private sample has the same name as we do would say that it is there.
- Only images that the person may open in the gallery are shown and counted.
- A sample that is gone at the lab only shows on its own page.

In the code: `lab/links.py`, `lab/templatetags/lab_links.py` and `lab/names_views.py`.

## The lab's names and ours

The lab has a species list of its own. `OurNames().find(name)` in `lab/names.py` says what a row of it is in our list, and
how that was found:

1. **Same name.** Genus and species are the same. Capitals, author, year and subgenus make no difference.
2. **Older name.** It is a synonym in our list, or the accepted or the original name that the lab has for it is in our list.
3. **Written another way.** In the same genus: another ending (*niger*, *nigra*) or a letter more or less. In another genus:
   only in the same tribe, and only when the years are at most two apart.
4. **Not found.** Then the answer is the smallest group of ours that it is in: genus, subtribe, tribe or subfamily. That is
   also the answer for a name that is only a group, or a morphospecies.

`confirm` says that the answer is only a suggestion, and that a person has to look at it. That is always so for "written
another way", and for an answer with several species: an older name of two species, or a name in our list for which the lab
gives another species of ours as the accepted name.

How good the suggestions are was tried with names that are in both lists: hide one, and look for it again. 92 in 100 of the
suggestions were right. Without the rule about the tribe and the years, most of the names of species that we do not have
got a wrong one.

The tab "Names" counts a suggestion as the same species, so that two names of one species are never listed as different.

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
- Nothing can be loaded on the staging site.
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
