"""A table can be undone for as long as somebody can find it: on Data, and in the history of what it updated (load_views.py, views.py)."""
import re

from django.urls import reverse

from beetlesgallery.beetles_app.areas import SAMPLES_EDIT, SAMPLES_LOAD

from .load_views import EARLIER
from .models import Load, Update
from .test_table_pages import TablePageCase
from .testing import make_sample, person

State, Kind = Load.State, Load.Kind


class ListTests(TablePageCase):
    def make(self, name, state=State.LOADED, by=None, kind=Kind.TABLE, times=1):
        for _ in range(times):
            load = Load.objects.create(kind=kind, file_name=name, state=state, by=by or self.superuser)
        return load

    def listed(self, what="edit-many-before"):
        """The files in a list on Data."""
        found = re.search(rf'data-testid="{what}".*?</ul>', self.client.get(reverse("samples_data")).content.decode(), re.S)
        return re.findall(r'<span class="block font-medium[^>]*>(.*?)</span>', found[0]) if found else []

    def at_the_top(self):
        return re.findall(r"<strong>([^<]*)</strong>: ", self.client.get(reverse("samples_data")).content.decode())

    def test_what_was_not_saved_pushes_nothing_out(self):
        self.make("saved.csv")
        self.make("undone.csv", State.UNDONE)
        for state in (State.DISCARDED, State.FAILED, State.CHECKED):
            self.make("noise.csv", state, times=EARLIER + 1)
        self.assertEqual(self.listed(), ["undone.csv", "saved.csv"])

    def test_the_last_one_that_could_not_be_used_is_there_for_who_uploaded_it(self):
        self.make("older.csv", State.FAILED, self.by)
        self.make("mine.csv", State.FAILED, self.by)
        self.make("saved.csv")
        self.assertEqual(self.listed(), ["saved.csv", "mine.csv"])
        self.make("corrected.csv", State.LOADED, self.by)   # then nobody needs the wrong one
        self.assertEqual(self.listed(), ["corrected.csv", "saved.csv"])

    def test_one_that_waits_stays_at_the_top_however_many_others_upload(self):
        self.make("mine.csv", State.CHECKED, self.by)
        self.make("new ones.csv", State.CHECKING, self.by, Kind.NEW)
        self.make("saved.csv", times=EARLIER + 1)
        self.make("theirs.csv", State.CHECKED)
        self.make("copy.sqlite", State.CHECKED, kind=Kind.COPY)
        self.assertEqual(self.at_the_top(), ["new ones.csv", "mine.csv"])
        self.assertEqual(len(self.listed()), EARLIER)
        self.client.force_login(person("loader", SAMPLES_LOAD))
        self.assertEqual(self.at_the_top(), ["copy.sqlite"])

    def test_the_copies_of_the_lab_too(self):
        self.client.force_login(self.superuser)
        self.make("loaded.sqlite", kind=Kind.COPY)
        self.make("wrong.sqlite", State.FAILED, self.by, Kind.COPY, times=EARLIER + 1)
        self.make("discarded.sqlite", State.DISCARDED, kind=Kind.COPY)
        self.assertEqual(self.listed("earlier-loads"), ["loaded.sqlite"])


class HistoryTests(TablePageCase):
    def test_the_history_of_a_vial_leads_to_the_table(self):
        sample = make_sample(12, country="Norwya", sex="f")
        self.upload(f"catalogNumber,country,sex\n{sample.pk},Norway,m", name="corrections <1>.csv")
        self.press("save")
        load = Load.objects.get()
        link = f'<a href="{load.page}" class="underline hit-area">Table: corrections &lt;1&gt;.csv</a>'
        page = reverse("samples_vial", args=[12])
        self.assertContains(self.client.get(page), link, count=2)   # what it says about the vial, and about the beetle
        self.press("undo")
        self.assertContains(self.client.get(page), link.replace("Table:", "Undone:"), count=2)
        self.client.force_login(person("editor", SAMPLES_EDIT))   # may not open it
        answer = self.client.get(page)
        self.assertContains(answer, "Table: corrections &lt;1&gt;.csv", count=2)
        self.assertNotContains(answer, load.page)

    def test_a_copy_of_the_lab_is_no_table(self):
        """That page is for who loads them."""
        sample = make_sample(12, country="Norway")
        load = Load.objects.create(kind=Kind.COPY, file_name="copy.sqlite", state=State.LOADED, by=self.superuser)
        Update.objects.create(table=Update.VIAL, number=sample.vial_id, kind=Update.Kind.UPDATED, load=load, why="At the lab", values={"country": ["Norwya", "Norway"]})
        page = self.client.get(reverse("samples_vial", args=[12]))
        self.assertContains(page, "At the lab")
        self.assertNotContains(page, load.page)
