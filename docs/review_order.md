# Most useful first: which images to review next

Multi-validate and Annotate can list images **most useful first** ("Sort by"), show only the images with one reason
("Why review it"), and say on each image why it is worth a look. Images -> Coverage shows how far we are and links into
that order, and the game asks players about some of its beetles. The code is `beetles_app/review_order.py` (the rule),
`beetles_app/review_coverage.py` (the page) and `beetles_app/game_useful.py` (the game).

It only puts images in order. It never names, boxes or validates anything. Multi-validate opens with it (`DEFAULT_SORT` in
`bulk_validate.py`). Annotate opens with "Newest added", because people look there for what they just uploaded.

## The goal

Decided by the owner on 25 December 2026 (#508, #374): an IBBI-AI that names pests, tells species apart and knows when it
does not know a beetle, and a validated photo of as many species, genera and tribes as possible. First the gaps, then the
pests, then the rest.

## The rule

1. **One image for each genus without a validated beetle.** Genera of a tribe without one come first, then the genus with
   the most images. If somebody named a pest of that genus, that is the one shown.
2. **Pests with fewer than 5 validated specimens** (`PEST_FIRST`), the one with the fewest first. A species that was only
   intercepted at a border counts half (`STOPPED`).
3. **All species in turns**, the one with the fewest validated specimens first, and pests 3 times as often as the others
   (`PEST_TIMES`). Of two species with the same number, the one with the most images waiting comes first.

Each image counts as if it had been validated when the next one is chosen. So the list goes from species to species, and
not through a hundred photos of one.

Of one species, the first photos are those that Multi-validate can take, named by a person, of a specimen that has no
validated photo yet, not small, and of the side with the fewest validated photos.

| What | How |
|---|---|
| Validated | A box whose name somebody validated. Photos of the same specimen (specimen ID, in any capitals) count once |
| A beetle without a name | Counts for the species IBBI-AI gives, when it is at least 50% sure (`AI_SURE`). Without that it has no place and is listed last. Multi-validate lists every image that goes by IBBI-AI's species last: it stores the name people gave, so the species would get no photo. Those images are for Annotate, where somebody can name them |
| A name that stops at the genus ("Ips sp. undetermined") | Not a species. It counts for its genus only, and comes after all species |
| A name that stops at a tribe or subfamily ("Ipini sp. undetermined") | Not a genus either: treated as a beetle without a name. IBBI-AI may only say more, never something else |
| An image with several beetles | Has the place of the beetle that is needed most: one that opens a genus, then a pest, then the species with the fewest |
| Left out | Validated and deleted images, photos of labels, and beetles with an open report ("Flag a wrong label or box") |
| Enough | From 25 validated specimens on (`ENOUGH`) an image shows no reason, unless it is a pest or was intercepted at a border. It keeps its place |

The numbers are constants at the top of `review_order.py`.

## Pests

Never written in the code. A species is a pest when the facts on the site say it is on a pest list ("Regulated in"), or
when a superuser added it on Images -> Coverage (`ReviewPest`: names one per line, old names too). A fact that an editor
removed no longer counts. `ReviewPest` keeps the id of the species and no link to it, so that loading a new species list
cannot delete it.

## Why this rule

Two rules were tried before this was built, on photos whose names were hidden: a longer formula (how rare a species is, how
unsure IBBI-AI is, whether the names disagree) and this one. This one did as well or better, so the simple one was built.
Reviewing what IBBI-AI is least sure of first did worse than reviewing in any order. Pests strictly first would hold up all
other species, so step 2 has a limit.

## When it is worked out

- Every night, as the last step of `manage.py recompute_game_scores` (all images at once; one transaction, so the pages
  show the old order until the new one is complete).
- In the background after a superuser added or removed a pest, or pressed "Work it out now" on Images -> Coverage.
- After the first deploy the table is empty until the first night, or until a superuser presses that button. Until then
  "Most useful first" lists the newest images first.
- An image that came after the last night has no place yet and is listed last. "Newest added" shows it at once.

The order is kept in the table `review_order`, one row per image. It holds nothing that cannot be worked out again. During
the day:

- An image leaves the order as soon as somebody validated it.
- An image whose beetle got a name, another name or a report today keeps its place until the night. It shows no reason, and the
  filter does not find it.
- The numbers in the reason are counted when the page is shown, so they stay right when a photo of the same species was
  validated today. The filter goes by the last night.

## The counts on Coverage

They go by the names people gave, not by IBBI-AI's. An image or a specimen counts once in each group, also when two species of the
genus are on it. "Ready" are the images that Multi-validate can take now, and "Review" opens them there. Without one, it opens
Annotate.

They are counted every night with the order, and again when somebody opens the page and they are more than 10 minutes old. Nobody
waits for that: the page shows the last ones with their time, and the background worker counts (`last_numbers.py`, as for the home
page).

## In the game

A quarter of the beetles in Naming that nobody has validated come from the top of the order and not by chance: 2 in a batch
of 10 (`GAME_USEFUL_SHARE`, on the game's Scoring page; 0 turns it off). New players get about 1, as more of their beetles
are validated ones. The others are picked as before, so a batch is never a row of beetles that are hard to name. The other
games did not change.

| Who | Gets |
|---|---|
| Everybody who plays Naming | Beetles of a genus without a validated photo. A tribe or a subfamily helps there too |
| Naming experts for the species of a genus (`game_trust.is_proven`) | These, and about as many pests and species with few validated photos of that genus |

- A player gets each of them once, and only one photo of a specimen. A beetle that more than 4 others have had
  (`GAME_PEER_MAX_OTHERS`) makes room for the next one, also when they skipped it. For a pest or a rare species, only
  answers that name a species count for this.
- An expert has named most species of the genus, not only the common ones. In a genus where nobody is one yet, pests and
  rare species still come by chance.
- Each kind is picked by itself. IBBI-AI is less sure of a genus it has no photos of. Picked together, by how hard they
  are, the strongest players would get only those.
- With a focus, only beetles in the focus.
- Nothing says that a beetle is one of these before the answer. The review after it does, in one line: "This could be the
  first checked photo of its genus." It goes by the last night. The word "pest" is a fact, so only players who may open the
  taxon pages read it.
- The answers count, score and reach the curators like all others in Naming. Nothing is validated.

## Who sees what

The order and the filter are part of Multi-validate and Annotate, for everybody who may use those pages. Images ->
Coverage has a switch of its own ("Coverage", `docs/access.md`), at "Only people I tick". Only superusers change the pests.
