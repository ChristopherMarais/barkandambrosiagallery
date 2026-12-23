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
