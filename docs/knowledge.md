# What the literature says: the facts on the species pages

Every species, genus, tribe and subfamily has a page with its images, its names and what publications say about it:
host plants, fungi, enemies, distribution, size, morphology, identification keys and DNA records. Each fact opens with
its sources. The same facts show in the taxonomy browser when a species is picked, or a group's "i" button.

The facts come from a **release of the knowledge graph** (a folder of `.csv.gz` tables), copied into ordinary tables in
the site's own database. No graph database is needed.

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
| `knowledge.py` | What a page shows |
| `knowledge_views.py` | The pages, the pop-up with sources, the CSV |

State and province names are from Natural Earth (public domain), in `data/places/subdivisions.json`.
