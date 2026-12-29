"""
What looks like a mistake only when the rows of a table are next to each other (docs/samples.md, "Many samples at once"). The forms look at each
row alone. Like what they ask, it is told to who uploaded the table, and saved the way it is written.
"""
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from math import isclose

from .cells import A_NUMBER, DAYS, VIAL, as_float, meaning
from .written import AGAIN, typing_mistakes

AT_LEAST = 3   # rows
GOES_UP = "It goes up by one from row to row. Excel does that when you drag a cell down."
ANOTHER_WAY = "Other rows say it another way."
CAN_GO_UP = {VIAL, "fieldNumber", "associatedOccurrences", "individualCount"}   # numbers that people give one after the other
WITH_A_NUMBER = (re.compile(r"(?s)(?P<before>.*?)(?P<number>\d{1,15})(?P<after>)"), re.compile(r"(?s)(?P<before>)(?P<number>\d{1,15})(?P<after>\D.*)"))


def notice(table):
    """Look at all of a table (cells.Table), when the forms have seen its rows."""
    for some in table.cells.values():
        columns = defaultdict(list)
        for cells in some.values():
            for column, cell in cells.items():
                columns[column].append(cell)
        for column, its in columns.items():
            for run in dragged(column, its) if column not in CAN_GO_UP else ():
                for cell in run:
                    table.questions.add(cell, GOES_UP, text=f"{run[0].text} … {run[-1].text}")
    _written_another_way(table)


def dragged(column, cells):
    """
    The runs of cells of one column that go up by one: "Plot 1", "Plot 2", "Plot 3" in rows directly under each other, or 14, 15 and 16 June.
    Who wants to copy a cell in Excel, and drags it down, gets that.
    """
    run = []
    for cell in sorted((cell for cell in cells if cell.line), key=lambda cell: cell.line):   # it has none when it was never in a file
        if run and not (cell.line == run[-1].line + 1 and _is_one_more(column, run[-1].text, cell.text)):
            if len(run) >= AT_LEAST:
                yield run
            run = []
        run.append(cell)
    if len(run) >= AT_LEAST:
        yield run


def _is_one_more(column, before, text):
    """Excel counts with the number at the end of a text, or else with the one at its start."""
    if before == text or abs(len(before) - len(text)) > 1:   # as nearly always
        return False
    if A_NUMBER.fullmatch(before) and A_NUMBER.fullmatch(text):   # 29.1 and 29.2 are steps that somebody took, 29.1 and 30.1 are not
        return isclose(as_float(text) - as_float(before), 1)
    if column in DAYS:
        one, next_one = (meaning(column, said) for said in (before, text))
        return isinstance(one, tuple) and isinstance(next_one, tuple) and not {*map(_day_after, one)}.isdisjoint(next_one)
    for way in WITH_A_NUMBER:
        one, next_one = way.fullmatch(before), way.fullmatch(text)
        if one and next_one:
            return int(next_one["number"]) == int(one["number"]) + 1 and (one["before"], one["after"]) == (next_one["before"], next_one["after"])
    return False


def _day_after(day):
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat() if len(day) == 10 else None


def _written_another_way(table):
    """
    "Old Mil" in one row, when many others say "Old Mill". The forms compare with what is here already, but a place can be new.
    """
    asked = {(column, text) for column, text, *_ in table.questions.found}
    for about, changes in table.changes.items():
        said = defaultdict(Counter)   # {a field: {a text: how many times}}
        for its in changes.values():
            for field in its:
                if field in AGAIN - {"project", "sex"}:
                    said[field][its[field][1]] += 1
        mistakes = {field: found for field, times in said.items() if (found := typing_mistakes(field, times))}
        for which, its in changes.items() if mistakes else ():
            for field, (_, text) in its.items():
                cell, usual = table.cells[about][which].get(field), mistakes[field].get(text) if field in mistakes else None
                if cell and usual and (field, cell.text) not in asked:
                    table.questions.add(cell, ANOTHER_WAY, [usual])
