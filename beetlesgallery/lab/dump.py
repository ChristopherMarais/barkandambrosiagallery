"""
A dump of the lab's database, the way mysqldump, phpMyAdmin and the export page of a site write one: a text with SQL in it
(docs/samples.md, "Loading a copy of the lab's database").

It is read here, and never run. Of all that is in it only two things are looked at: CREATE TABLE says which columns a table has, and
INSERT has its rows. Whatever else it says is skipped. What comes out is the same as a copy in SQLite: a small database in memory
with our tables, so that all the rest of the way is the same too. Passwords and email addresses do not even get into that one, and of
what is not ours there are only the names and numbers.
"""
import re
import sqlite3
import time
from typing import NamedTuple

from .at_the_lab import TABLES

NAME = rb'(?:`(?:[^`]|``)++`|"(?:[^"]|"")++"|\[[^\]]++\]|[\w$]++)'
SPACE = rb"(?:\s++|--(?=\s)[^\n]*+|#[^\n]*+|/\*(?:[^*]|\*(?!/))*+\*/)*+"   # and comments. What /*! ... */ says is for some servers only
WORDS = rb"'(?:[^'\\]|\\.|'')*+'|\"(?:[^\"\\]|\\.|\"\")*+\""   # a text, with \' or '' for a quote in it
PLAIN_WORDS = rb"'(?:[^']|'')*+'|\"(?:[^\"]|\"\")*+\""         # the same where \ is a letter like all others

START = re.compile(rb"""(?isx)
      create \s++ table \s++ (?: if \s++ not \s++ exists \s++ )? (?P<made> (?: NAME \s*+ \. \s*+ )?+ NAME )
    | (?: insert | replace ) \b (?: \s++ (?: low_priority | delayed | high_priority | ignore ) )*+ \s++ (?: into \s++ )?
      (?P<filled> (?: NAME \s*+ \. \s*+ )?+ NAME )
    | delimiter [ \t]++ (?P<other> \S++ )
    | (?P<sqlite> pragma ) \b""".replace(b"NAME", NAME))
SPACES = re.compile(rb"(?s)" + SPACE)
A_NAME = re.compile(NAME)
VALUES = re.compile(rb"(?is)values?\b")
KEYS = re.compile(rb"(?i)(?:primary|unique|key|index|constraint|foreign|fulltext|spatial|check|period)\b")   # no column
NUMBER = re.compile(rb"(?i)\s*+(?:unsigned\s++)?(?:tiny|small|medium|big)?(?:int(?:eger)?|decimal|dec|numeric|fixed|float|double|real|bit|bool|year)")
DAY = re.compile(rb"(?i)\s*+(?:date|time)")
ESCAPED = re.compile(rb"(?s)\\(.)")
BY_ITS_PROGRAM = re.compile(rb"(?m)^-- (?:MySQL|MariaDB) dump ")   # this one says so at the end too, when it could finish
MEANS = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b"0": b"\0", b"b": b"\b", b"Z": b"\x1a", b"%": rb"\%", b"_": rb"\_"}   # all others: themselves
ITS_OWN = re.compile("(?i)sqlite_")   # tables of SQLite about the others
AT_ONCE = 500   # rows
HALFWAY = "The file ends halfway. Please make the dump again."


class Unreadable(Exception):
    """The text is for the person who uploaded the file."""


class Into(NamedTuple):
    """Where the rows of an INSERT go."""
    start: bytes    # what it says before its rows. Some programs write all of that again for each row
    name: str       # of the table in the file
    table: str      # and here: None when it is not one of ours
    count: int      # how many values a row has
    take: list      # which of them go into the copy, as (their place, what kind the column is)
    line: str       # and how


def looks_like_one(data):
    """
    Whether a text is a dump: after its comments it starts with something that such a file starts with, and it has a table or rows. The
    first heading of a table can be "Use" or "Set" too.
    """
    start = SPACES.match(data[:1_000_000]).end()
    return bool(re.match(rb"(?i)(?:set|use|create|drop|insert|replace|lock|start|begin|pragma|alter|delete|truncate|delimiter|commit)\b|;", data[start:start + 20])
                and re.search(rb"(?im)(?:^|[;/])[ \t]*+(?:create\s++table|insert|replace)\s++[\w`\"\[]", data))


def read(data, seconds):
    """Our tables in the dump, as a database in memory (sqlite3), and what else is in it (loading.about). In at most so many seconds."""
    stop_at = time.monotonic() + seconds
    copy = sqlite3.connect(":memory:")
    try:
        return copy, _Dump(data, copy, stop_at).read()
    except BaseException:
        copy.close()
        raise


class _Dump:
    def __init__(self, data, copy, stop_at):
        self.data, self.copy, self.stop_at = data, copy, stop_at
        self.columns = {}   # {a table in the file: its columns, as [(name, what kind it is)]}
        self.new_columns = {}   # {a table of ours that is in the copy: its columns in the file that we do not know}
        self.other_tables = {}  # {a table that is not ours: how many rows it has}
        self.into, self.rows = None, []   # the last INSERT, and what is not in the copy yet
        self.letters(plain=b"NO_BACKSLASH_ESCAPES" in data[:100_000])

    def letters(self, plain):
        """How this dump writes a text. In one of SQLite's own, a \\ is a letter like all others."""
        words = PLAIN_WORDS if plain else WORDS
        self.plain = plain
        self.value = re.compile(rb"(?is)(?:(?P<none>null)|(?P<number>[-+]?+(?:\d++(?:\.\d*+)?+|\.\d++)(?:e[-+]?+\d++)?+)|(?:_\w++\s*+)?+(?P<words>"
                                + words + rb")|0x(?P<hex>[0-9a-f]++)|x'(?P<hexed>[0-9a-f]*+)'|b'(?P<bits>[01]*+)'|(?P<yes>true)|(?P<no>false))(?=[\s,)/#-])")
        self.rest = re.compile(rb"(?s)(?:[^;'\"`#/-]++|" + words + rb"|`(?:[^`]|``)*+`|--(?=\s)[^\n]*+|#[^\n]*+|/\*(?:[^*]|\*(?!/))*+\*/|[/-]|['\"`])*+")
        self.piece = re.compile(rb"(?s)(?:[^,()'\"`#/-]++|" + words + rb"|`(?:[^`]|``)*+`|--(?=\s)[^\n]*+|#[^\n]*+|/\*(?:[^*]|\*(?!/))*+\*/|[/-])++")

    def after_space(self, at):
        return SPACES.match(self.data, at).end()

    def read(self):
        """All of it goes into the copy. Gives back what does not."""
        at, end = self.after_space(0), len(self.data)
        if BY_ITS_PROGRAM.search(self.data[:1000]) and b"-- Dump completed" not in self.data[-1000:]:
            raise Unreadable(HALFWAY)
        while at < end:
            found = None
            if self.into and self.data.startswith(self.into.start, at):
                at = self.fill(at + len(self.into.start))
            elif (found := START.match(self.data, at)) and found["made"]:
                at = self.make(called(found["made"]), found.end())
            elif found and found["filled"]:
                at = self.find_into(called(found["filled"]), at, found.end())
            elif found and found["other"] and found["other"] != b";":   # a piece of program of the lab's database: until it says ; again
                back = re.compile(rb"(?i)\n[ \t]*+delimiter[ \t]++;").search(self.data, found.end())
                at = back.end() if back else end
            elif found and found["other"]:
                at = found.end()
            else:
                if found and found["sqlite"] and not self.columns:
                    self.letters(plain=True)
                at = self.rest.match(self.data, at).end()   # until the next ;
            if at < end and self.data[at:at + 1] == b";":
                at += 1
            at = self.after_space(at)
        self.keep()
        return {"new_columns": [f"{table}.{column}" for table, columns in sorted(self.new_columns.items()) for column in columns],
                "other_tables": [[name, rows] for name, rows in sorted(self.other_tables.items()) if rows]}

    # CREATE TABLE

    def make(self, name, at):
        """Its columns, from what is between the brackets."""
        at = self.after_space(at)
        if self.data[at:at + 1] != b"(":   # CREATE TABLE one LIKE another
            return self.rest.match(self.data, at).end()
        columns, at, first, depth = [], at + 1, True, 1
        while depth:
            at = self.after_space(at)
            if first and depth == 1:   # the start of a line: a column, or a key
                first = False
                its_name = A_NAME.match(self.data, at)
                if its_name and not KEYS.match(self.data, at):
                    kind = b"number" if NUMBER.match(self.data, its_name.end()) else b"day" if DAY.match(self.data, its_name.end()) else b"words"
                    columns.append((unquoted(its_name[0]), kind))
                    at = its_name.end()
                    continue
            letter = self.data[at:at + 1]
            if letter in (b"(", b")"):
                depth += 1 if letter == b"(" else -1
                at += 1
            elif letter == b",":
                first = depth == 1
                at += 1
            elif more := self.piece.match(self.data, at):
                at = more.end()
            else:
                raise Unreadable(HALFWAY)
        if ITS_OWN.match(name):
            return self.rest.match(self.data, at).end()
        if self.is_there(name):
            raise Unreadable(f"The table {ours(name) or name} is in the file twice. Please make a dump of only the lab's database.")
        self.keep()
        self.columns[name], self.into = columns, None
        self.into_copy(name, [column for column, _ in columns])
        return self.rest.match(self.data, at).end()

    def is_there(self, name):
        return name in self.other_tables or ours(name) in self.new_columns

    def into_copy(self, name, columns):
        """The same table in the copy, when it is one of ours. No name from the file is ever a part of what SQLite is told to do."""
        table = ours(name)
        if not table:
            self.other_tables[name] = 0
            return
        self.new_columns[table] = [column for column in columns if column not in OUR_COLUMNS[table] and column not in TABLES[table].left_out]
        its_columns = [OUR_COLUMNS[table][column] for column in columns if column in OUR_COLUMNS[table]]
        self.copy.execute(f"""CREATE TABLE "{table}" ({', '.join(f'"{column}"' for column in its_columns or ["nothing"])})""")

    # INSERT

    def find_into(self, name, start, at):
        """What an INSERT says before its rows. A column says what a value is, because some programs write every number as a text."""
        table, at, kinds = ours(name), self.after_space(at), dict(self.columns.get(name, ()))   # None for a table that is not ours
        columns = list(kinds)
        if self.data[at:at + 1] == b"(":   # it names them itself
            columns, at = [], at + 1
            while (at := self.after_space(at)) < len(self.data) and self.data[at:at + 1] != b")":
                its_name = A_NAME.match(self.data, at)
                if its_name:
                    columns.append(unquoted(its_name[0]))
                at = its_name.end() if its_name else at + 1   # a comma
            at = self.after_space(at + 1)
        values = VALUES.match(self.data, at)
        if ITS_OWN.match(name):
            return self.rest.match(self.data, at).end()
        if table and not values:
            raise Unreadable(f"The rows of the table {table} are written in a way that cannot be read here.")
        if table and not columns:
            raise Unreadable(f"The file does not say which columns the table {table} has. Please make the dump with the structure of the tables.")
        if not self.is_there(name):
            self.into_copy(name, columns)
        if not values:
            return self.rest.match(self.data, at).end()
        self.keep()
        known = OUR_COLUMNS.get(table, {})
        names = [known[column] for column in columns if column in known]
        self.into = Into(
            self.data[start:values.end()], name, table, len(columns),
            [(place, kinds.get(column, b"words")) for place, column in enumerate(columns) if column in known],
            f"""INSERT INTO "{table}" ({', '.join(f'"{column}"' for column in names)}) VALUES ({', '.join('?' * len(names))})""" if names
            else f'INSERT INTO "{table}" VALUES (NULL)')
        return self.fill(values.end())

    def fill(self, at):
        """The rows, from here to the end of the INSERT."""
        into = self.into
        while True:
            row, at = self.row(self.after_space(at))
            if row is None:
                if self.ends_in(at):
                    raise Unreadable(HALFWAY)
                if into.table:
                    raise Unreadable(f"A row of the table {into.table} is written in a way that cannot be read here.")
                return self.rest.match(self.data, at).end()
            if not into.table:
                self.other_tables[into.name] += 1
            elif len(row) != into.count:
                raise Unreadable(f"A row of the table {into.table} has {len(row)} values for {into.count} columns.")
            else:
                self.rows.append([self.meant(row[place], kind) for place, kind in into.take])
                if len(self.rows) >= AT_ONCE:
                    self.keep()
            at = self.after_space(at)
            if self.data[at:at + 1] != b",":
                at = self.rest.match(self.data, at).end()   # ON DUPLICATE KEY UPDATE ...
                if at >= len(self.data):   # without its ; there can be more rows that did not make it into the file
                    raise Unreadable(HALFWAY)
                return at
            at += 1

    def ends_in(self, at):
        """Whether the file ends in the middle of the value that starts here: a text without a quote at its end, or half a number."""
        more = self.piece.match(self.data, at)
        return self.data[more.end() if more else at:][:1] in (b"", b"'", b'"', b"`")

    def keep(self):
        if time.monotonic() > self.stop_at:
            raise Unreadable("It takes too long to read the file.")
        if self.rows:
            self.copy.executemany(self.into.line, self.rows)
            self.rows = []

    def row(self, at):
        """The values between two brackets, as they are found, and where they end. None, and where it is, when we cannot read it."""
        found, data, value = [], self.data, self.value
        if data[at:at + 1] != b"(":
            return None, at
        while True:
            at = self.after_space(at + 1)
            one = value.match(data, at)
            if not one:
                return None, at
            found.append(one)
            at = one.end()
            letter = data[at:at + 1]
            if letter not in (b",", b")"):
                at = self.after_space(at)
                letter = data[at:at + 1]
            if letter == b")":
                return found, at + 1
            if letter != b",":
                return None, at

    def meant(self, found, kind):
        """The value itself: None, a number or a text."""
        what = found.lastgroup
        if what == "none":
            return None
        if what == "number":
            return a_number(found["number"])
        if what in ("yes", "no"):
            return int(what == "yes")
        if what == "bits":
            return int(found["bits"] or b"0", 2)
        if what in ("hex", "hexed"):
            raw = bytes.fromhex((found["hex"] or found["hexed"] or b"").decode())
            return int.from_bytes(raw, "big") if kind == b"number" and len(raw) <= 8 else in_letters(raw)
        said, quote = found["words"][1:-1], found["words"][:1]
        said = said.replace(quote * 2, quote) if self.plain else self.without_marks(said, quote)
        if kind != b"words" and not said.strip():   # "" for a number or a day: some programs write that for what is not filled in
            return None
        if kind == b"number":
            try:
                return a_number(said.strip())
            except ValueError:
                pass
        return in_letters(said)

    @staticmethod
    def without_marks(said, quote):
        """What a text says: "it''s" and "it\\'s" are both it's."""
        if b"\\" not in said:
            return said.replace(quote * 2, quote)
        parts, at = [], 0
        for mark in ESCAPED.finditer(said):
            parts += [said[at:mark.start()].replace(quote * 2, quote), MEANS.get(mark[1], mark[1])]
            at = mark.end()
        return b"".join([*parts, said[at:].replace(quote * 2, quote)])


def a_number(text):
    """29.650000 is 29.65, and 7 stays a whole number."""
    return int(text) if text.lstrip(b"+-").isdigit() else float(text)


def in_letters(raw):
    """A value that is not UTF-8 is from an older program: then it is the way Windows wrote it."""
    for way in ("utf-8", "cp1252"):
        try:
            return raw.decode(way)
        except UnicodeDecodeError:
            pass
    return raw.decode("latin-1")


def unquoted(name):
    mark = name[:1]
    if mark in (b"`", b'"'):
        name = name[1:-1].replace(mark * 2, mark)
    return in_letters(name.strip(b"[]") if mark == b"[" else name).replace("\0", " ")


def called(name):
    """A table, without the name of the database in front of it."""
    return unquoted(re.findall(NAME, name)[-1])


BY_LETTERS = {name.lower(): name for name in TABLES}
OUR_COLUMNS = {name: {column: column for column in (table.number, *table.columns)} for name, table in TABLES.items()}


def ours(name):
    """What a table of ours is called here: on some computers a database writes all of these in small letters. None for all others."""
    return BY_LETTERS.get(name.lower())
