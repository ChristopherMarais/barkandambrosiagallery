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
- Taking a switch away from somebody takes away what includes it: without browsing there are no private samples either.
- Somebody without "See private samples" gets no hint that there are more: a private sample is left out of lists,
  searches, links and numbers.
- A vial is public from a certain day, or not at all. The beetles in it are as public as the vial. One that is no longer at
  the lab is never public.

In the code: whatever shows samples starts at `visible_samples(user)` in `beetlesgallery/lab/visible.py`.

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
