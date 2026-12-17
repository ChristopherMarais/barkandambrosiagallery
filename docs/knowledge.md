# What the literature says: the facts on the species pages

Every species, genus, tribe and subfamily has a page with its images, its names and what publications say about it:
host plants, fungi, pathogens, parasites and predators, associated organisms, distribution, size, morphology, identification keys and genetic resources. Each fact opens with
its sources. The taxonomy browser is where a taxon is read: pick a species, or a subfamily, tribe or genus (its name on
a wide screen, its "i" button on a phone), and its images and facts show beside the tree.

The facts come from a **release of the knowledge graph** (a folder of `.csv.gz` tables), copied into ordinary tables in
the site's own database. No graph database is needed.

## At a glance

Each page starts with the best photo, a short box (length, looks, main host plants, fungi, and pathogens, parasites and predators, where it lives)
and a map. The full lists come below it, with a bar that stays in view to jump between them. A genus shows a card for
each species, which can be filtered by name, host genus or country; tribes and subfamilies do the same for what is in
them. The search box and the previous/next links go from one page to another.

The box is worked out once, when a release is loaded (`knowledge_glance.py`), so a page does not have to read thousands
of facts. A single odd sentence should not decide what people see first:

* names are ordered by how many works say so, whole species names before genera;
* a country that few works name (under 3% of the best known one, or one work where others have three or more) is light
  grey on the map, and a continent is named only with at least 5% of the works of the first one;
* "introduced" needs more sources than "native", and at least three sources or half of them;
* the first photo is a checked one with the fewest beetles in it.

Nothing is left out of the lists below the box. A release loaded before this existed has no boxes: load it again.

The map (`static/img/world.svg`) is made from Natural Earth's 1:50m map units (public domain), in the Equal Earth
projection, with one shape per country named by its two-letter code. Very small countries are drawn as dots. Borders are
Natural Earth's, not a statement about whose land it is.

## Loading a release

Nothing shows until a release is loaded. Loading is always done by a person, never by the deploy:

    python manage.py load_knowledge <the release's data folder> --release v2.29

It takes a few minutes and about 700 MB in the database. Everything happens in one step: until it is finished, and if it
fails, the pages keep showing what was there. Use only the `data/` folder of a release (the part under CC BY).

**Loading puts the facts in front of everyone with an account**, so load a release only when it may be seen.

## Loading the next release

Run the same command on the new folder. Facts keep their ids from one release to the next:

* a fact that is in both is updated in place;
* a fact the new release dropped is hidden (`in_release = False`), not deleted, and comes back if a later release has it;
* what people changed on the site stays on top of it (see "Updating the facts");
* a kind of fact the site does not know yet stops the load with a message, and nothing changes.

Facts belong to a species through its ID (`species:1733`) or to a group through its name (`genus:Ips`), not through a
link to the species list, so uploading a new species list cannot delete them.

## What a group and its species say about each other

Worked out by the site (`knowledge_shared.py`), never stored as facts, so it cannot be voted on and is not in the CSV.

* **Up.** A genus, tribe or subfamily page has "Shared by its species": what all of its species with records have, or at
  least 80% of them, with the number of species. It takes at least three species with records and a tenth of the group.
  It is said as exactly as they agree: a host species, else its genus, else its family; a country, else a continent.
  A line opens the species behind it.
* **Down.** On a character a species has no record of, its page shows what its genus shares, with a dashed line. Where a
  species has no hosts, fungi, pathogens, parasites and predators, or places, there is one line about its genus.
* What sources say about a group as a whole is **not** passed on to its species. Tested on v2.29 against species that do
  have a record, such a statement held for fewer than two in three species of a genus, and what a genus shares for nine in
  ten. The release's own view `morphology_inherited` does pass them on.

It is made when a release is loaded and again after an update (in the background). A release loaded before this existed
gets it at the first update of a group, or when it is loaded again.

## What people say about the facts

People can agree with a fact or question it, and comment on it. Their votes and comments are in tables of their own, which
loading a release never touches, and a vote never changes the fact. The release stays the master copy; what people say is
there to improve the next one.

* **Everything starts closed.** An editor opens a genus, tribe or subfamily on the Edit side of its page; that opens
  everything in it for votes and comments. Closing it again keeps them.
* Anyone with an account can click Agree or Question this, once per fact, and can change it or take it back. A question
  says what it is about, much like Wikipedia's tags: not in the source, doubtful, needs detail, better source needed, or
  something else.
* Writers can remove their own comments, and nobody can bring those back on the page. Editors can hide anyone's, with a
  reason that everyone sees, and show it again. Nothing is deleted from the database.
* **Editors** are people with the "Facts from publications" box on My account (superusers always have it).
* Editors can download every vote and comment as a CSV, from the page of any genus, tribe or subfamily.
* After an editor corrects a fact, only votes given since then count. The older ones were about what it said before; they
  are kept, and count again when the correction is undone.

## Updating the facts

Only editors update facts. The taxonomy pages have two sides:

* **Reading** is what everyone with an account does, in the taxonomy browser or on a taxon's own page: the facts and
  their sources, Agree and Question this, comments and the downloads. Nothing there changes a fact, for editors too.
* **Edit** is for editors only: the same page with everything that updates it (correct a fact, add a source, remove a
  fact, add a fact), the box that opens or closes a group, and the editor's buttons on updates and comments. For the
  taxonomy browser, the Edit side is the list of updates, `/taxonomy/edits/`.

Editors move between the two with the Browse and Edit tabs, and with the "Edit" link beside "Open as a page" in the
browser's panel. On a taxon's own page, Browse leads to the browser opened at that taxon. The Edit side of a page is its
address with `?edit=1`; it has a link to the list of updates, and says so when no facts are loaded yet.
The address alone gives it to nobody: without the access the page reads as always, and the forms behind it refuse (403).
An editor updates facts in any group, open or not, and what they write is on the page at once. Other accounts question
a fact or comment on it; they no longer suggest updates on the pages.

| Update | What it needs |
| --- | --- |
| Correct a fact | What it should say, and why (or a source) |
| Add a source to a fact | A DOI or web address, or a full citation |
| Remove a fact | Why |
| Add a fact | A source. What somebody saw themselves belongs in a comment |

* Plants, fungi, countries and body parts are matched to the names the release uses, so "picea abies" becomes the plant
  that is already listed, and a new country shows on the map. Countries and body parts must be in the lists.
* Genetic resources, pest lists and interceptions can only be removed, not corrected.
* `/taxonomy/edits/` lists every update with who made it and why, for everyone with an account. An update can still
  wait for an editor, who accepts or declines it there (many at once if they like; declining needs a reason, which the
  writer sees), but no page makes a waiting update now.
* For editors that page also has a list **Questioned**: the facts on the pages that people question, the most questioned
  first, with the reasons and how many agree. Each opens on its taxon's page, ready for editing.
* Any accepted update can be undone, and accepted again. Nothing is deleted. When two corrections of a fact build on each
  other, the last one is undone first.
* The length in the box at the top is the release's own estimate. Changing a size in the list does not change it.

**How it is stored.** The release's own rows never change. Each change is a row in `knowledge_edit`, and a page puts the
accepted ones on top of the release when it is made, with one small query. Added facts and added sources get rows of their
own, marked as people's. The short box at the top of a page is made again for the species right away, and for its genus,
tribe and subfamily a moment later by the background worker.

**When the next release is loaded**, each accepted change is compared with it:

* the release now says the same: the change is done with, and shows as "In the knowledge graph". Should a later release go
  back on it, the change counts again;
* the release has a fact that people had added: its sources, votes and comments move to the release's fact;
* the release changed the same fact in another way, dropped it, or has the corrected fact of its own as well: the change is
  listed under "Check again" for an editor;
* otherwise it simply stays on top.

Editors can download all updates as a CSV from `/taxonomy/edits/`, to bring them into the next release.

### Many updates at once

On Data management, people with the "Bulk update facts" box on My account (superusers always have it) can update many facts
at once. It is a permission of its own: being an editor is not enough. They download the facts of a species, genus or tribe
as a CSV, change it in a spreadsheet and upload it again. The page explains how to fill it in. An empty cell changes nothing;
`CLEAR` empties one.

1. The whole file is checked. If any row has a problem, nothing is saved, and the page lists the rows and what is wrong.
2. Otherwise the page shows every update. Nothing is on the species pages yet: the updates are kept as drafts until they
   are applied or cancelled. A person has one draft at a time; a new upload replaces it.
3. Applying is the same as accepting each update, so each one is in the list of updates and an editor can undo it by
   itself. The whole upload can be undone too, and applied again.

The column `check` holds a short code of what the row said when the sheet was made. That is how unchanged rows are skipped,
and how a row is refused when somebody changed the fact on the site in the meantime. One file can update 5,000 facts; that
takes about 10 seconds to check and 15 to apply.

A spreadsheet that uses a comma for decimals turns `1.25` into a date when it opens a CSV. Such cells are noticed: the fact
stays as it is, and the preview says so.

## What is left out or tidied

* Of the disagreements in a release only those between sources are shown. Works that give two values themselves, and
  species that differ from their genus, are not disagreements.
* Border interceptions and pest lists are kept apart from where a species lives.
* Keys to other animals (such as the mites on a beetle) are left out.
* A year in place of a page number is not shown as a page.

## Where the code is

| File (`beetles_app/`) | What it does |
| --- | --- |
| `knowledge_models.py` | The tables |
| `knowledge_load.py`, `management/commands/load_knowledge.py` | Reading a release |
| `knowledge_glance.py` | The box, map and cards, worked out while loading |
| `knowledge.py` | What a page shows |
| `knowledge_people.py` | Votes, comments, and which groups are open |
| `knowledge_words.py` | Checking what people type and matching it to the release's names |
| `knowledge_edits.py` | Suggesting, accepting and undoing changes, and putting them on the facts |
| `knowledge_sheet.py` | Many updates at once: writing and reading the sheet, and applying an upload |
| `knowledge_views.py`, `knowledge_edit_views.py`, `knowledge_sheet_views.py` | The pages, the pop-up with sources, the forms, the CSVs |

State and province names are from Natural Earth (public domain), in `data/places/subdivisions.json`.
