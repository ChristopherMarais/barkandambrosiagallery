"""Reading a dump of the lab's database (dump.py), the way different programs write one. All in them is made up."""
import sqlite3
from unittest import mock

from django.test import SimpleTestCase

from . import dump, files, loading
from .at_the_lab import RECORDS, TABLES
from .models import Identification, Load, Vial
from .test_loading import LoadingCase

# What mysqldump writes: with all its remarks for some servers only, and with a trigger, which is a piece of program
BY_MYSQLDUMP = r"""/*!999999\- enable the sandbox mode */
-- MariaDB dump 10.19  Distrib 10.6.18-MariaDB, for debian-linux-gnu (x86_64)
--
-- Host: localhost    Database: made_up
-- ------------------------------------------------------
/*!40101 SET @OLD_CHARACTER_SET_CLIENT=@@CHARACTER_SET_CLIENT */;
/*!40101 SET NAMES utf8mb4 */;

DROP TABLE IF EXISTS `projects`;
CREATE TABLE `projects` (
  `projectID` int(11) NOT NULL AUTO_INCREMENT,
  `projectName` varchar(64) DEFAULT NULL COMMENT 'its name; (short), please',
  `projectContributors` text DEFAULT NULL,
  `projectNotes` text DEFAULT NULL,
  PRIMARY KEY (`projectID`),
  UNIQUE KEY `projectName` (`projectName`)
) ENGINE=InnoDB AUTO_INCREMENT=4 DEFAULT CHARSET=utf8mb4;

LOCK TABLES `projects` WRITE;
/*!40000 ALTER TABLE `projects` DISABLE KEYS */;
INSERT INTO `projects` VALUES (1,'Old survey',NULL,''),(3,'Doe\'s; INSERT INTO `resources` VALUES (9)','two\r\nlines','a ''b'' \\ \% c');
/*!40000 ALTER TABLE `projects` ENABLE KEYS */;
UNLOCK TABLES;
/*!50003 SET sql_mode = '' */ ;
DELIMITER ;;
/*!50003 CREATE*/ /*!50003 TRIGGER `told` AFTER INSERT ON `projects` FOR EACH ROW BEGIN
  INSERT INTO projects VALUES (99,'from a trigger',NULL,NULL);
END */;;
DELIMITER ;
INSERT INTO `projects` VALUES (4,'After the trigger',NULL,NULL);
-- Dump completed on 2026-12-28 10:11:12
"""


def said(copy, table):
    """The rows of a table in the copy, as {column: value}."""
    copy.row_factory = sqlite3.Row
    return [dict(row) for row in copy.execute(f'SELECT * FROM "{table}"')]


class ReadingTests(SimpleTestCase):
    def read(self, text):
        copy, self.more = dump.read(text if isinstance(text, bytes) else text.encode(), 60)
        self.addCleanup(copy.close)
        return copy

    def names(self, text):
        return [row["projectName"] for row in said(self.read(text), "projects")]

    def assertUnreadable(self, text, problem):
        with self.assertRaisesMessage(dump.Unreadable, problem):
            self.read(text)

    def test_the_one_of_mysqldump(self):
        self.assertEqual(said(self.read(BY_MYSQLDUMP), "projects"), [
            {"projectID": 1, "projectName": "Old survey", "projectContributors": None, "projectNotes": ""},
            {"projectID": 3, "projectName": "Doe's; INSERT INTO `resources` VALUES (9)", "projectContributors": "two\r\nlines", "projectNotes": "a 'b' \\ \\% c"},
            {"projectID": 4, "projectName": "After the trigger", "projectContributors": None, "projectNotes": None}])

    def test_the_one_of_phpmyadmin(self):
        """It names the columns with each INSERT, writes the keys at the end, and a # is a remark too."""
        self.assertEqual(said(self.read("""
            -- phpMyAdmin SQL Dump
            SET SQL_MODE = "NO_AUTO_VALUE_ON_ZERO";
            START TRANSACTION;
            CREATE TABLE IF NOT EXISTS `made_up`.`projects` (`projectID` int(11) NOT NULL, `projectName` varchar(64), `projectContributors` text, `projectNotes` text) ENGINE=MyISAM;
            # the rows
            INSERT INTO `made_up`.`projects` (`projectName`, `projectID`) VALUES
            ('One', 1), -- the first
            ('Two', 2);
            ALTER TABLE `projects` ADD PRIMARY KEY (`projectID`);
            COMMIT;"""), "projects"), [{"projectID": number, "projectName": name, "projectContributors": None, "projectNotes": None} for number, name in ((1, "One"), (2, "Two"))])

    def test_the_one_of_a_page_of_the_site(self):
        """Such a page writes all values as text, and "" for what is not filled in. The columns say what they are."""
        self.assertEqual(said(self.read("""
            CREATE TABLE things (number int(10) unsigned, size decimal(9,6), day date, words text);
            CREATE TABLE projects (projectID int, projectName text, projectContributors date, projectNotes float);
            INSERT INTO projects VALUES ("1","Say \\"yes\\"","2020-01-02","29.650000");
            INSERT INTO projects VALUES ("","","","");
            INSERT INTO projects VALUES ("2 or 3","7","0000-00-00","-3");"""), "projects"), [
                {"projectID": 1, "projectName": 'Say "yes"', "projectContributors": "2020-01-02", "projectNotes": 29.65},
                {"projectID": None, "projectName": "", "projectContributors": None, "projectNotes": None},
                {"projectID": "2 or 3", "projectName": "7", "projectContributors": "0000-00-00", "projectNotes": -3}])

    def test_the_one_of_sqlite(self):
        r"""There a \ is a letter like all others."""
        self.assertEqual(said(self.read(r"""PRAGMA foreign_keys=OFF;
            BEGIN TRANSACTION;
            CREATE TABLE projects (projectID INTEGER PRIMARY KEY, "projectName" TEXT, [projectContributors] TEXT, projectNotes);
            INSERT INTO projects VALUES(1,'C:\','it''s',NULL);
            INSERT INTO "projects" VALUES(2,'b',X'c3a9',1.5e-05);
            CREATE TABLE sqlite_sequence(name,seq);
            INSERT INTO sqlite_sequence VALUES('projects',2);
            COMMIT;"""), "projects"), [
                {"projectID": 1, "projectName": "C:\\", "projectContributors": "it's", "projectNotes": None},
                {"projectID": 2, "projectName": "b", "projectContributors": "\u00e9", "projectNotes": 1.5e-05}])

    def test_the_ways_to_write_a_value(self):
        for written, value in (
                ("NULL", None), ("null", None), ("-3", -3), ("+4", 4), ("0.5", 0.5), (".5", 0.5), ("1e3", 1000.0), ("true", 1), ("FALSE", 0), ("b'101'", 5),
                ("0x41", "A"), ("_utf8mb4'a'", "a"), ("_binary 'a'", "a"), (r"'\0\t\b\Z\q'", "\0\t\b\x1aq"), ("''", ""), ("''''", "'"), ("'a' /* no */", "a"),
                ("'-- a # /* b'", "-- a # /* b"), ("'),('", "),("), ('"a \'b\'"', "a 'b'")):
            with self.subTest(written):
                copy = self.read(f"CREATE TABLE projects (projectID text, projectName text);\nINSERT INTO projects VALUES ({written},'next'), ('b', 'c');")
                self.assertEqual([tuple(row.values()) for row in said(copy, "projects")], [(value, "next"), ("b", "c")])

    def test_letters_of_an_older_program(self):
        for letters in ("utf-8", "cp1252"):
            self.assertEqual(self.names("CREATE TABLE projects (projectName text); INSERT INTO projects VALUES ('M\u00fcller');".encode(letters)), ["M\u00fcller"])

    def test_a_table_can_have_its_name_in_small_letters(self):
        """On some computers a database writes all of them like that."""
        copy = self.read("CREATE TABLE uffephotos (uffePhotoID int); INSERT INTO uffephotos VALUES (1);")
        self.assertEqual(said(copy, "uffePhotos"), [{"uffePhotoID": 1}])

    def test_nothing_of_a_person_that_is_private(self):
        users = "CREATE TABLE users (id int, userID text, password text, email text, userFullName text); INSERT INTO users VALUES (1,'ab','secret-hash','made.up@example.org','Made Up');"
        copy = self.read(users + "CREATE TABLE logins (word text); INSERT INTO logins VALUES ('secret-word'), ('another');")
        self.assertEqual(said(copy, "users"), [{"id": 1, "userID": "ab", "userFullName": "Made Up"}])
        self.assertEqual(self.more, {"new_columns": [], "other_tables": [["logins", 2]]})   # only how many there are
        everything = "\n".join(copy.iterdump())
        for secret in ("secret-hash", "made.up@example.org", "secret-word"):
            self.assertNotIn(secret, everything)

    def test_what_we_do_not_know(self):
        """It is told, so that nothing new at the lab goes unnoticed. Nothing of it is in the copy."""
        copy = self.read("""CREATE TABLE zoo (a int); INSERT INTO zoo VALUES (1), (2); INSERT INTO other (a, b) VALUES (1, 2); CREATE TABLE empty_one (a int);
            CREATE TABLE users (id int, `shoe size` int, userID text, password text); INSERT INTO users VALUES (1, 44, 'ab', 'x'), (2, 45, 'cd', 'y');
            INSERT INTO projects (projectID, `new``one`, projectName) VALUES (3, 'secret', 'Survey');""")
        self.assertEqual(self.more, {"new_columns": ["projects.new`one", "users.shoe size"], "other_tables": [["other", 1], ["zoo", 2]]})
        self.assertEqual(said(copy, "users"), [{"id": 1, "userID": "ab"}, {"id": 2, "userID": "cd"}])
        self.assertEqual(said(copy, "projects"), [{"projectID": 3, "projectName": "Survey"}])
        self.assertEqual(loading.tables_in(copy), ["projects", "users"])

    def test_a_name_that_wants_to_be_more(self):
        """No name from the file is ever a part of what SQLite is told to do."""
        names = ['x" (a); DROP TABLE projects; --', "x'); DROP TABLE projects; --", "projects; DROP TABLE projects"]
        made = "".join(f"CREATE TABLE `{name}` (`{name}` int); INSERT INTO `{name}` (`{name}`) VALUES (1);" for name in names)
        copy = self.read(f"CREATE TABLE projects (projectID int, {', '.join(f'`{name}` int' for name in names)}); INSERT INTO projects VALUES (1,2,3,4); {made}")
        self.assertEqual((said(copy, "projects"), loading.tables_in(copy)), ([{"projectID": 1}], ["projects"]))
        self.assertEqual(self.more, {"new_columns": [f"projects.{name}" for name in names], "other_tables": sorted([name, 1] for name in names)})

    def test_nothing_in_it_is_run(self):
        copy = self.read("""CREATE TABLE projects (projectName text); INSERT INTO projects VALUES ('here');
            DROP TABLE projects; DELETE FROM projects; UPDATE projects SET projectName = 'no'; ATTACH DATABASE '/tmp/x' AS y;
            CREATE VIEW seen AS SELECT 1; INSERT INTO seen SELECT * FROM projects; TRUNCATE projects;""")
        self.assertEqual(said(copy, "projects"), [{"projectName": "here"}])

    def test_what_belongs_to_somebody_else_is_in_nobodys_way(self):
        """A row that we cannot read, of a table that is not ours."""
        self.assertEqual(self.names("""
            CREATE TABLE places (at point, day datetime); INSERT INTO places VALUES (ST_GeomFromText('POINT(1 2)'), NOW()), (NULL, NOW());
            CREATE TABLE copied LIKE places; INSERT INTO copied SELECT * FROM places;
            CREATE TABLE projects (projectName text); INSERT INTO projects VALUES ('here') ON DUPLICATE KEY UPDATE projectName = 'no';"""), ["here"])

    def test_a_file_that_ends_halfway(self):
        whole = "CREATE TABLE projects (projectID int, projectName text);\nINSERT INTO projects VALUES (1,'One'),(2,'Two; (three)');"
        self.assertEqual(self.names(whole), ["One", "Two; (three)"])
        inside = [*range(24, whole.index(";") - 1), *range(whole.index("(1,"), len(whole) - 1)]   # until all but the last ; is there
        for length in inside:
            with self.subTest(whole[:length]):
                self.assertUnreadable(whole[:length], dump.HALFWAY)
        # mysqldump says when it is done, also when what is missing are whole tables
        self.assertUnreadable(BY_MYSQLDUMP.replace("-- Dump completed on", "-- mysqldump: Error 2013: Lost connection"), dump.HALFWAY)

    def test_what_cannot_be_read(self):
        made = "CREATE TABLE projects (projectID int, projectName text);"
        for text, problem in (
                (f"{made} INSERT INTO projects VALUES (1, UPPER('one'));", "A row of the table projects is written in a way that cannot be read here."),
                (f"{made} INSERT INTO projects VALUES (1);", "A row of the table projects has 1 values for 2 columns."),
                (f"{made} INSERT INTO projects SELECT 1, 'one';", "The rows of the table projects are written in a way that cannot be read here."),
                (f"{made} {made}", "The table projects is in the file twice. Please make a dump of only the lab's database."),
                (f"{made} {made.replace('projects', 'PROJECTS')}", "The table projects is in the file twice."),
                ("CREATE TABLE zoo (a int);" * 2, "The table zoo is in the file twice."),
                ("INSERT INTO projects VALUES (1, 'one');", "The file does not say which columns the table projects has.")):
            with self.subTest(text):
                self.assertUnreadable(text, problem)

    def test_it_can_take_too_long(self):
        with self.assertRaisesMessage(dump.Unreadable, "It takes too long to read the file."):
            dump.read(b"CREATE TABLE projects (projectID int);", -1)

    def test_more_rows_than_go_in_at_once(self):
        with mock.patch.object(dump, "AT_ONCE", 3):
            rows = ",".join(f"({number},'n{number}')" for number in range(10))
            copy = self.read(f"CREATE TABLE projects (projectID int, projectName text); INSERT INTO projects VALUES {rows}; INSERT INTO projects VALUES (10,'n10');")
        self.assertEqual([row["projectID"] for row in said(copy, "projects")], [*range(11)])

    def test_what_looks_like_one(self):
        made = "\nCREATE TABLE x (y int);\n"
        for text in (BY_MYSQLDUMP, f"SET NAMES utf8;{made}", f"-- a remark\n\nDROP TABLE x;{made}", "/* one */ create table x (y int);", f"PRAGMA foreign_keys=OFF;{made}",
                     "BEGIN;\nINSERT INTO x VALUES (1);", "INSERT INTO `x` VALUES (1);", f"USE `made_up`;{made}", f"# a remark\nLOCK TABLES x WRITE;{made}"):
            self.assertTrue(dump.looks_like_one(text.encode()), text)
        for text in ("catalogNumber,vialNumber\n1,2\n", "set,use\n1,2\n", "Use\tKeep\n1\t2\n", "Set number,Drop\n1,2\n", "insert;date\n1;2\n",
                     "Started;Ended\n", "vialNumber\n7\n", "remarks\nCREATE TABLE x (y int)\n", "", "# only a remark"):
            self.assertFalse(dump.looks_like_one(text.encode()), text)


class LoadingADumpTests(LoadingCase):
    """The whole way: a dump says the same as a copy in SQLite."""
    rows = {"resources": "(12,34,5,'Fictus minor','Old Mill',29.650000,-82.3,'2017-06-00','zebra\\'s wood',1,0),(13,34,NULL,NULL,'Old Mill',NULL,NULL,NULL,NULL,1,0)",
            "taxa": "(5,'Fictus minor')", "users": "(1,'ab','Made Up','secret-hash','made.up@example.org')"}
    columns = {"resources": "uffeID uffeVialID taxonID scientificName locality decimalLatitude decimalLongitude eventDate uffeLabNotes uffeIsPublic uffeDaysUntilPublic",
               "taxa": "taxonID scientificName", "users": "id userID userFullName password email"}

    def dump(self):
        """All tables, with all their columns, and the rows only name the ones that have something in them."""
        text = "SET NAMES utf8mb4;\n"
        for name, table in TABLES.items():
            columns = {table.number, *table.columns, *table.left_out, *self.columns.get(name, "").split()}
            text += f"CREATE TABLE `{name}` ({', '.join(f'`{column}` text' for column in sorted(columns))});\n"
            if name in self.rows:
                text += f"INSERT INTO `{name}` ({', '.join(self.columns[name].split())}) VALUES {self.rows[name]};\n"
        return text.encode()

    def test_the_whole_way(self):
        kind, data = files.opened(self.dump())
        self.assertEqual(kind, files.DUMP)
        with self.captureOnCommitCallbacks(execute=False):
            load = loading.receive("dump.sql", data, self.user, kind)
        self.assertNotIn(b"secret", bytes(load.content))
        loading.check(load.pk)
        Load.move(load.pk, [Load.State.CHECKED], Load.State.LOADING)
        loading.bring_in(load.pk)
        load.refresh_from_db()
        self.assertEqual((load.state, load.problem, load.report["new_columns"], load.report["other_tables"]), ("loaded", "", [], []))
        vial = Vial.objects.select_related("event").get()
        self.assertEqual((vial.number, vial.event.locality, vial.event.coordinates, vial.event.eventDate, vial.labNotes, vial.samples.count()),
                         (34, "Old Mill", (29.65, -82.3), "2017-06", "zebra's wood", 2))
        self.assertEqual((Identification.objects.get().sample_id, Identification.objects.get().name_id), (12, 5))

    def test_what_is_wrong_with_it(self):
        for change, problem in ((lambda text: text.replace(b"CREATE TABLE `taxa`", b"CREATE TABLE `other`").replace(b"INTO `taxa`", b"INTO `other`"), "The table taxa is not in the file."),
                                (lambda text: text.replace(b"`locality` text, ", b"").replace(b"locality ", b"").replace(b"locality, ", b"").replace(b"'Old Mill',", b""),
                                 f"The table {RECORDS} in the file has no locality."),
                                (lambda text: text[:text.index(b"zebra")], dump.HALFWAY)):
            with self.subTest(problem), self.assertRaisesMessage(loading.Unusable, problem):
                loading.receive("dump.sql", change(self.dump()), self.user, files.DUMP)
        self.assertFalse(Load.objects.exists())
