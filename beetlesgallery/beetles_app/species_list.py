"""
For parts of the site that keep species IDs outside the gallery's own tables, such as the lab's samples (docs/samples.md).

`species_list_updated` is sent when our species list was updated, in the same transaction. `merged` says which species became
part of another one: {the old species ID: the one it is part of now}, in the order in which that was done.
"""
from django.dispatch import Signal

species_list_updated = Signal()
