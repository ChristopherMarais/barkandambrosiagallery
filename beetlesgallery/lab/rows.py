"""
The lab's own rows, exactly as they last came (docs/samples.md, "What becomes of a row of the lab").

They are an archive: a page asks for a few of them by their numbers, and a load goes through all of them. Each by itself, as JSON,
they take more room than all the samples that are made from them. Up to 50 packed together (models.PackedRows) take less than a
tenth of that. Nothing outside of this file has to know about it.
"""
import json
import zlib
from collections import defaultdict
from datetime import datetime
from typing import NamedTuple

from .models import PackedRows

# With more of them they get hardly smaller, and a page has to unpack all of them for one. It has to stay 50: rows are found by it.
TOGETHER = 50


class Row(NamedTuple):
    """A row of one of the lab's tables."""
    number: int                          # the lab's number of the row
    values: dict                         # {the lab's name of a column: the value}, without what is not filled in there
    gone_since: datetime | None = None   # it is not in the lab's database any more


def rows_with(table, numbers):
    """{number: Row} for these numbers, without those that are not here. `table` is the lab's name of it: "resources" has the samples."""
    numbers = set(numbers)
    packed = PackedRows.objects.filter(table=table, block__in={number // TOGETHER for number in numbers})
    return {row.number: row for some in packed for row in unpack(some.content) if row.number in numbers}


def all_rows(table):
    """All rows of a table, in the order of their numbers. Packed they are small, and only one block at a time is unpacked."""
    for content in PackedRows.objects.filter(table=table).order_by("block").values_list("content", flat=True).iterator():
        yield from unpack(content)


def put_rows(table, rows):
    """Add these rows, and write over the ones that have their numbers. Only a load does this, one at a time (locking.py)."""
    blocks = defaultdict(dict)
    for row in rows:
        blocks[row.number // TOGETHER][row.number] = row
    for here in PackedRows.objects.filter(table=table, block__in=blocks):   # the others in the same block stay
        blocks[here.block] = {row.number: row for row in unpack(here.content)} | blocks[here.block]
    PackedRows.objects.bulk_create(
        [PackedRows(table=table, block=block, content=pack(some.values())) for block, some in blocks.items()],
        update_conflicts=True, unique_fields=["table", "block"], update_fields=["content"])


def pack(rows):
    """JSON gives back what went in, with its type: 12, 12.0 and "12" stay three different things."""
    text = json.dumps(sorted(rows, key=lambda row: row.number), separators=(",", ":"), default=datetime.isoformat)
    return zlib.compress(text.encode())


def unpack(content):
    return [Row(number, values, gone_since and datetime.fromisoformat(gone_since))
            for number, values, gone_since in json.loads(zlib.decompress(content))]
