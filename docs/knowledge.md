# What the literature says: the facts on the species pages

Every species, genus, tribe and subfamily has a page with its images, its names and what publications say about it:
host plants, fungi, enemies, distribution, size, morphology, identification keys and DNA records. Each fact opens with
its sources. The same facts show in the taxonomy browser when a species is picked, or a group's "i" button.

The facts come from a **release of the knowledge graph** (a folder of `.csv.gz` tables), copied into ordinary tables in
the site's own database. No graph database is needed.

## At a glance

Each page starts with the best photo, a short box (length, looks, main host plants, fungi and enemies, where it lives)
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
* a kind of fact the site does not know yet stops the load with a message, and nothing changes.

Facts belong to a species through its ID (`species:1733`) or to a group through its name (`genus:Ips`), not through a
link to the species list, so uploading a new species list cannot delete them.

## What people say about the facts

People can agree with a fact or question it, and comment on it. Their votes and comments are in tables of their own, which
loading a release never touches, and a vote never changes the fact. The release stays the master copy; what people say is
there to improve the next one.

* **Voting starts closed.** An editor opens it on the page of a genus, tribe or subfamily; that opens everything in it.
  Closing it again keeps the votes and comments.
* Anyone with an account can click Agree or Question this, once per fact, and can change it or take it back. A question
  says what it is about, much like Wikipedia's tags: not in the source, doubtful, needs detail, better source needed, or
  something else.
* Writers can remove their own comments, and nobody can bring those back on the page. Editors can hide anyone's, with a
  reason that everyone sees, and show it again. Nothing is deleted from the database.
* **Editors** are people with the "Facts from publications" box on My account (superusers always have it).
* Editors can download every vote and comment as a CSV, from the page of any genus, tribe or subfamily.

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
| `knowledge_views.py` | The pages, the pop-up with sources, the CSV |

State and province names are from Natural Earth (public domain), in `data/places/subdivisions.json`.
