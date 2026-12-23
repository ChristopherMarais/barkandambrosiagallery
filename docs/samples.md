# The lab's samples

The **Samples** section is the lab's sample database inside the gallery (issue #898): what is in each vial, and where,
when and by whom it was collected. The samples are not public. Only people a superuser picks can see the section.

It is being built in small steps. This page says what is there now.

## Who sees what

| Switch (Account, Permissions) | What it gives |
|---|---|
| Browse samples | The section, with the samples that are public |
| See private samples | Also the samples that are not public, and the lab notes. Includes browsing |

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
