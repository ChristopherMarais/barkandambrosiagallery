"""
The forms to edit samples with (edit_views.py; docs/samples.md, "Editing samples").

What people type becomes as tidy as what came from the lab (at_the_lab.tidy), and what was written before is spelled the same way
again. A form is ready for two surprises. Both times nothing is saved yet, and to save again is an answer:

  - something looks like a mistake: ask() says so, and what it could be instead.
  - somebody else changed the same field since the page was opened: then it says what is there now.

A vial or a beetle that is new starts as what editing.py makes of one that is there, and people change that (NewForm).
"""
from datetime import timedelta
from functools import partial
from uuid import UUID, uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Count
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import format_html, format_html_join

from beetlesgallery.beetles_app.models import Taxon

from . import editing, names, shown
from .at_the_lab import OTHER_NAMES, WORDS, letters, tidy
from .darwin_core import country_code
from .models import Event, Identification, Project, Sample, Vial, days_in
from .templatetags.lab_names import species

COLUMNS = {field.name: field for model in (Event, Vial, Sample, Identification) for field in model._meta.concrete_fields}
# What people write again and again. They can choose from what was written before.
AGAIN = {name for name in COLUMNS if OTHER_NAMES.get(name, name) in WORDS} - {"scientificName"} | {"project"}
LARGEST = 2 ** 31 - 1   # that a number column can hold
LONGEST = Project._meta.get_field("name").max_length
LIMITS = {"minimumElevationInMeters": (-500, 9000), "maximumElevationInMeters": (-500, 9000)}
EXAMPLES = {
    "scientificName": "Species or genus", "coordinates": "29.6516, -82.3248", "sex": "1 f, 2 m", "lifeStage": "1 adult, 6 larvae",
    "eventDate": "14 Jun 2017, June 2017, 2017 or 14 to 28 Jun 2017", "dateIdentified": "14 Jun 2017, June 2017 or 2017"}
NEAR = 3   # degrees
FAR = 100   # from the highest vial number so far
FIRST_YEAR = 1750   # nobody kept beetles with a date before that

INPUT = "mt-1 block w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-normal text-gray-900"
ONE_LINE = f"{INPUT} h-11"


# What was written before

def written_before(name):
    """What people wrote in this field so far, the most used first."""
    if name == "project":
        return list(Project.objects.order_by(Lower("name")).values_list("name", flat=True))
    return list(COLUMNS[name].model.objects.exclude(**{name: ""}).values_list(name, flat=True)
                .annotate(times=Count("pk")).order_by("-times", name))


def spelled(name, text, before):
    """This text, but with the capitals and spaces that others used for it. Unless those are what somebody wants to correct."""
    if not text or letters(text) == letters(before):
        return text
    return next((written for written in written_before(name) if letters(written) == letters(text)), text)


# Fields

class Text(forms.CharField):
    def __init__(self, *, is_words=False, **options):
        self.is_words = is_words
        super().__init__(**options)

    def to_python(self, value):
        return tidy(value, self.is_words)


class Day(Text):
    """A day, a month or a year, or from one to another. In the tables it is the ISO way: "2017-06-14/2017-06-28"."""

    def to_python(self, value):
        text = super().to_python(value)
        when = text and shown.read_day(text)
        if when is None:
            raise ValidationError("Write it like 14 Jun 2017, June 2017 or 2017.")
        return when

    def validate(self, when):
        super().validate(when)
        if when:
            first, _ = days_in(when)
            last, _ = days_in(when.split("/")[-1])
            if last > timezone.localdate() + timedelta(days=1):   # it is already tomorrow in Asia
                raise ValidationError("That day is still to come.")
            if first.year < FIRST_YEAR:
                raise ValidationError("That is too long ago.")

    def prepare_value(self, value):
        return shown.day(value or "")


class Coordinates(Text):
    """A place on Earth, as (latitude, longitude)."""

    def to_python(self, value):
        text = super().to_python(value)
        place = shown.read_coordinates(text) if text else None
        if text and not place:
            raise ValidationError("Write it like 29.6516, -82.3248 or 29°39'06\"N 82°19'29\"W.")
        return place

    def prepare_value(self, value):
        return shown.coordinates(value) if isinstance(value, tuple) else value


class InProject(Text):
    """A project, by its name. One that is not there yet is not saved yet either."""

    def to_python(self, value):
        name = super().to_python(value)
        if len(name) > LONGEST:
            raise ValidationError("That is too long for a name.")
        return (Project.objects.filter(name__iexact=name).first() or Project(name=name)) if name else None

    def prepare_value(self, value):
        return value.name if isinstance(value, Project) else value


def field_for(name):
    """The form field for one of our fields. What people call it is in the tables (models.py)."""
    options = {"label": shown.OURS[name], "required": False}
    attrs = {"class": ONE_LINE, "autocomplete": "off"}
    if name in EXAMPLES:
        attrs["placeholder"] = EXAMPLES[name]
    if name in AGAIN:
        attrs["list"] = f"written-{name}"
    if name in ("eventDate", "dateIdentified"):
        return Day(widget=forms.TextInput(attrs), **options)
    if name == "coordinates":
        return Coordinates(widget=forms.TextInput(attrs), **options)
    if name == "project":
        return InProject(widget=forms.TextInput(attrs), is_words=True, **options)
    if name.endswith(("Notes", "Remarks")):
        return Text(widget=forms.Textarea({"class": INPUT, "rows": 3}), **options)
    if isinstance(COLUMNS[name], models.TextField):
        return Text(widget=forms.TextInput(attrs), is_words=name in AGAIN or name == "scientificName", **options)
    lowest, highest = LIMITS.get(name, (0, LARGEST))
    # Not type="number": a browser sends nothing for a typing error in one, and then the field would be empty without a word
    return forms.IntegerField(widget=forms.TextInput(attrs), min_value=lowest, max_value=highest, **options)


def choice(label, choices):
    return forms.ChoiceField(label=label, choices=choices, widget=forms.Select({"class": f"select-chevron {ONE_LINE}"}))


def vial_number():
    return forms.IntegerField(label="Number on the vial", required=False, min_value=1, max_value=LARGEST,
                              widget=forms.TextInput({"class": ONE_LINE, "autocomplete": "off"}))


# Forms

class SampleForm(forms.Form):
    """
    A form about a sample. With `edits` it is about something that is there already, and only what the person changes is saved:
    the page brings back what every field said when they opened it. Without, it is about something new.
    """
    edits = True
    sections = ()   # (the title, the fields, and the ones that are rarely filled in)
    only_when = {}  # {a field that is not always asked for: (the field with a choice, the choices that need it)}
    then = ""       # what they want to do after this
    button, done = "Save", "saved"
    if_right = "Or save again to keep what you wrote."   # under a question
    seen = ""       # what they looked at when they opened the page, for a form that is about just that

    def __init__(self, sample, data=None):
        super().__init__(data)
        self.sample, self.vial, self.event, self.said = sample, sample.vial, sample.vial.event, sample.current or Identification()
        self.questions = {}   # {a field that is not saved yet: what it could be instead}
        self.sure = {}        # {a field we asked about: what they had written}, to ask only once
        for _, *some in self.sections:
            for name in " ".join(some).split():
                self.fields[name] = self.field_for(name)
                self.fields[name].show_hidden_initial = self.edits
                self.initial[name] = self.now(name)

    def field_for(self, name):
        return field_for(name)

    def now(self, name):
        """What this field says now."""
        thing = {Event: self.event, Vial: self.vial, Sample: self.sample, Identification: self.said}[editing.TABLE_OF[name]]
        return getattr(thing, name)

    def parts(self):
        """The sections, for the page. `instead` of a field: what it could be, when there is a question about it. Else None."""
        for title, often, *rarely in self.sections:
            fields, more = ([self[name] for name in " ".join(some).split()] for some in ([often], rarely))
            for field in (*fields, *more):
                field.instead, field.only_when = self.questions.get(field.name), self.only_when.get(field.name)
            yield {"title": title, "fields": fields, "more": more, "is_open": any(field.errors for field in more)}

    def clean(self):
        said = self.cleaned_data
        if self.edits:
            for name in self.errors.keys() - set(self.changed_data):   # what came from the lab like this is not in their way
                del self.errors[name]
        changed = {name for name in self.changed_data if name in said}
        for name in AGAIN & changed - {"project"}:
            said[name] = spelled(name, said[name], self.initial[name])
        self.look(said, changed)
        if self.edits:
            for name in changed:
                self.look_who_was_first(name)

    def look(self, said, changed):
        """Look for mistakes in what they changed."""

    def ask(self, name, question, *instead):
        """This looks like a mistake. When they save the same again it is not."""
        self.sure[name] = written = self.data.get(name, "")
        if self.data.get(f"sure-{name}") != written:
            self.questions[name] = instead
            self.add_error(name, question)

    def look_who_was_first(self, name):
        """When somebody else changed the same field since they opened the page, they have to know."""
        field, its_first = self.fields[name], self.add_initial_prefix(name)
        now = field.prepare_value(self.initial[name])
        if name in self.cleaned_data and self.cleaned_data[name] != self.initial[name] and (
                field.to_python(self.data.get(its_first)) != field.to_python(now)):
            self.data = self.data.copy()
            self.data[its_first] = now
            self.questions.setdefault(name, ())
            now = dict(getattr(field, "choices", ())).get(now, now)
            self.add_error(name, "Somebody else made this empty in the meantime." if now in ("", None)
                           else f"Somebody else changed this to “{now}” in the meantime.")

    def changes(self):
        """{field: (what it is now, what it should be)}, as editing.py wants it."""
        return {name: (self.initial[name], self.cleaned_data[name]) for name in self.changed_data}


class VialForm(SampleForm):
    """A vial, with all about the collecting event that it is from."""
    sections = (
        ("Collecting event",
         "country stateProvince county locality coordinates minimumElevationInMeters eventDate recordedBy associatedCollectors "
         "samplingProtocol trapType trapLure trapSubstrate fieldNotes",
         "coordinateUncertaintyInMeters geodeticDatum maximumElevationInMeters verbatimElevation verbatimEventDate samplingEffort "
         "verbatimCoordinates verbatimCoordinateSystem georeferenceProtocol georeferenceSources georeferenceRemarks"),
        ("This vial",
         "numbered number project associatedTaxa preparations storageLocation fieldNumber public public_day labNotes",
         "rightsHolder ownerInstitutionCode institutionCode collectionCode"))
    CHOICES = {"numbered": ((editing.NEXT, "The next free number"), ("this", "This number"), ("none", "None: a pin or a slide")),
               "public": (("no", "No"), ("yes", "Yes"), ("later", "From a later day"))}

    only_when = {"number": ("numbered", "this"), "public_day": ("public", "later")}

    def field_for(self, name):
        if name in self.CHOICES:
            return choice({"numbered": "Vial number", "public": "Public"}[name], self.CHOICES[name])
        if name == "number":
            return vial_number()
        if name == "public_day":
            return forms.DateField(label="Public from", required=False, widget=forms.DateInput({"class": ONE_LINE, "type": "date"}, "%Y-%m-%d"))
        return super().field_for(name)

    def now(self, name):
        if name == "numbered":
            return editing.NEXT if self.vial.number == editing.NEXT else "this" if self.vial.number else "none"
        if name == "number":
            return None if self.vial.number == editing.NEXT else self.vial.number
        if name == "public":
            return "no" if self.vial.public_from is None else "yes" if self.vial.is_public else "later"
        if name == "public_day":
            return None if self.vial.is_public else self.vial.public_from
        return super().now(name)

    @cached_property
    def vials_of_the_event(self):
        return self.event.vials.count()

    @property
    def only_this(self):
        """Whether what they say about the collecting event is only about this vial, and not about the others from it."""
        return self.data.get("only") == "this"

    def look(self, said, changed):
        super().look(said, changed)
        if said.get("numbered") == "this" and {"numbered", "number"} & changed and "number" in said:
            self.look_at_number(said["number"])
        if "country" in changed:
            self.look_at_country(said["country"])
        if {"coordinates", "country"} & changed and said.get("coordinates") and said.get("country"):
            if other := other_way_round(said["country"], said["coordinates"], but=self.event):
                self.ask("coordinates", f"That is far from the other places in {said['country']}.", shown.coordinates(other))
        if "project" in changed and said["project"] and said["project"]._state.adding:
            self.ask("project", "There is no project with this name yet.")
        lowest, highest = said.get("minimumElevationInMeters"), said.get("maximumElevationInMeters")
        if {"minimumElevationInMeters", "maximumElevationInMeters"} & changed and None not in (lowest, highest) and lowest > highest:
            self.add_error("maximumElevationInMeters", "This is lower than the elevation.")
        if said.get("public") == "later" and "public_day" in said and not said["public_day"]:
            self.add_error("public_day", "Choose the day.")

    def look_at_number(self, number):
        highest = editing.highest()
        if not number:
            self.add_error("number", "Type the number.")
        elif editing.is_taken(number, self.vial):
            self.add_error("number", "Another vial has this number.")
        elif number > highest + FAR:
            self.ask("number", f"The highest number so far is {highest}.")

    def look_at_country(self, country):
        code, used = country_code(country), written_before("country")
        if code:
            usual = next((one for one in used if country_code(one) == code), country)
            if usual != country:
                self.ask("country", "Here it is written another way.", usual)
        elif country and country not in used:
            self.ask("country", "We do not know this country.")

    def changes(self):
        changes, numbered, public, now = super().changes(), self.cleaned_data["numbered"], self.cleaned_data["public"], self.vial.public_from
        is_other, other_number = changes.pop("numbered", None), changes.pop("number", None)
        if is_other or numbered == "this" and other_number:
            changes["number"] = (self.vial.number, {"this": self.cleaned_data["number"], "none": None}.get(numbered, numbered))
        is_other, other_day = changes.pop("public", None), changes.pop("public_day", None)
        if is_other or public == "later" and other_day:   # the day says nothing when it is public, or not at all
            changes["public_from"] = (now, {"no": None, "yes": now if self.vial.is_public else timezone.now().date(),
                                            "later": self.cleaned_data["public_day"]}[public])
        return changes

    def save(self, by):
        """Save it, and say what happened."""
        count = editing.save_vial(self.vial.pk, self.changes(), by, only_this=self.only_this)
        self.vial.refresh_from_db()
        return f"Saved for all {count} vials of this event." if count > 1 else "Saved." if count else ""


def other_way_round(country, place, but):
    """
    The same numbers with another sign or in the other order, when that is where the other places of this country are, and what was
    typed is not. These are the mistakes that people make most with coordinates; GBIF looks for them too.
    """
    others = Event.objects.filter(country=country).exclude(pk=but.pk)

    def places_near(latitude, longitude):
        return others.filter(decimalLatitude__range=(latitude - NEAR, latitude + NEAR),
                             decimalLongitude__range=(longitude - NEAR, longitude + NEAR)).count()

    latitude, longitude = place
    best = max(((latitude, -longitude), (-latitude, longitude), (-latitude, -longitude), (longitude, latitude)),
               key=lambda one: places_near(*one))
    return best if places_near(*best) > places_near(*place) else None


WHAT_IT_IS = ("What it is", "scientificName identifiedBy dateIdentified identificationRemarks",
              "verbatimIdentification typeStatus identificationReferences")


class IdentifyingForm(SampleForm):
    """What a beetle is, and who says so."""
    its_name = None   # the Name of what they wrote (names.typed_here); None when it is not identified

    def field_for(self, name):
        field = super().field_for(name)
        if name == "scientificName":
            field.label = "Species"
        return field

    def look(self, said, changed):
        super().look(said, changed)
        if "scientificName" in changed and said["scientificName"]:
            self.its_name = its = names.typed_here(said["scientificName"])
            if not its.taxon_id and not its.decided_at:   # nor did anybody say before that it is not in our list
                known = Taxon.objects.in_bulk(its.candidates, field_name="valid_species_id")
                self.ask("scientificName", "This name is not in our species list.",
                         *(names.full_name(known[one]) for one in its.candidates if one in known))
        collected, identified = said.get("eventDate", self.event.eventDate), said.get("dateIdentified")
        if {"dateIdentified", "eventDate"} & changed and identified and days_in(collected) and days_in(identified)[1] < days_in(collected)[0]:
            self.ask("dateIdentified", f"That is before it was collected: {shown.day(collected)}.")


class BeetleForm(IdentifyingForm):
    """One kind of beetle in a vial: what is said to be known about it now."""
    sections = (WHAT_IT_IS, ("The beetles", "individualCount sex lifeStage occurrenceRemarks", "associatedOccurrences"))

    def save(self, by):
        return "Saved." if editing.save_beetle(self.sample.pk, self.changes(), by, name=self.its_name) else ""


class NewForm(BeetleForm):
    """
    A beetle that is not here yet. It starts as what `start` of editing.py makes of the sample `of`, and what people fill in are
    changes to that.
    """
    start = None
    gaps = ("scientificName",)   # to ask about when it stays empty: this is the moment that somebody knows

    def __init__(self, of, data=None):
        self.of, self.start = of, partial(self.start, of and of.pk)
        super().__init__(self.start(), data)

    @cached_property
    def once(self):
        """The key of this form, for when it is sent twice."""
        try:
            return UUID(self.data.get("once", ""))
        except ValueError:
            return uuid4()

    def look(self, said, changed):
        super().look(said, changed)
        for name in self.gaps:
            is_a_gap_there_too = self.of and name in editing.OF_AN_EVENT and name not in changed
            if name in said and not said[name] and not is_a_gap_there_too:
                self.ask(name, "This is still empty.")

    def save(self, by):
        self.sample = editing.add(self.start, self.changes(), by, name=self.its_name, once=self.once)
        return f"Saved as record {self.sample.pk}."


class NewBeetleForm(NewForm):
    """Another kind of beetle in the vial that `of` is in."""
    start = staticmethod(editing.new_beetle)


class NewVialForm(NewForm, VialForm):
    """A vial that is not here yet, with the first beetle in it. When it is `of` a sample, it is like the vial of that one."""
    start = staticmethod(editing.new_vial)
    sections = (*VialForm.sections, *BeetleForm.sections)
    gaps = ("country", "eventDate", "recordedBy", *NewForm.gaps)
    vials_of_the_event = 0   # there is nothing to choose: with another place or day it is another event
    can_repeat = True

    def parts(self):
        """In one like another most of it is filled in already, so what is different comes first."""
        event, vial, *beetle = super().parts()
        return (*beetle, vial, event) if self.of else (event, vial, *beetle)

    @property
    def then(self):
        """"like" when the next one is like this one. A button of the page says so, and the page keeps it while there are questions."""
        return self.data.get("then", "")

    def save(self, by):
        said = super().save(by)
        if number := self.sample.vial.number:
            said = f"Saved as vial {number}." + (" Write this number on it." if self.cleaned_data["numbered"] == editing.NEXT else "")
        return said


class IdentificationForm(IdentifyingForm):
    """What somebody says that it is, who has looked at the beetle again."""
    edits = False
    sections = (WHAT_IT_IS,)

    def field_for(self, name):
        field = super().field_for(name)
        field.required = name in ("scientificName", "identifiedBy")
        return field

    def now(self, name):
        return timezone.localdate().isoformat() if name == "dateIdentified" else ""

    @property
    def seen(self):
        """The identification that counted when they opened the page. After a question about it: the one that counts now."""
        return str(self.sample.current.pk) if self.sample.current else ""

    def clean(self):
        super().clean()
        if self.data.get("seen", "") != self.seen:
            now = self.sample.current
            self.add_error(None, f"Somebody else identified it in the meantime: {now.scientificName}{now.identifiedBy and ', '}{now.identifiedBy}. "
                                 "Save again if yours should count.")

    def save(self, by):
        said = {name: self.cleaned_data[name] for name in self.fields}
        editing.identify_again(self.sample.pk, said, by, name=self.its_name, seen=int(self.seen) if self.seen else None)
        return "Saved. What it was said to be before is under “Earlier identifications”." if self.seen else "Saved."


class MoveForm(SampleForm):
    """Which vial a beetle goes to."""
    edits = False
    button, done = "Move", "moved"
    if_right = "If that is the right one, press Move again."
    sections = (("Where it goes", "numbered number preparations"),)
    only_when = {"number": ("numbered", "this"), "preparations": ("numbered", f"{editing.NEXT} none")}
    WHERE = (("this", "To another vial"), (editing.NEXT, "To a new vial, with the next free number"), ("none", "Out of the vial, to a pin or a slide"))

    def field_for(self, name):
        if name == "numbered":
            return choice("Move it", self.WHERE if self.vial.number else self.WHERE[:2])
        return vial_number() if name == "number" else super().field_for(name)

    def now(self, name):
        return super().now(name) if name == "preparations" else None

    @property
    def seen(self):
        """The vial that it was in when they opened the page. After a question about it: the one it is in now."""
        return str(self.vial.pk)

    def look(self, said, changed):
        super().look(said, changed)
        if said.get("numbered") != "this" or "number" not in said:
            return
        to = Vial.objects.select_related("event").filter(number=said["number"]).first()
        if not said["number"]:
            self.add_error("number", "Type the number.")
        elif to is None:
            self.add_error("number", "There is no vial with this number.")
        elif to == self.vial:
            self.add_error("number", "It is in this vial already.")
        else:
            self.ask("number", list(self.about(to)))

    def about(self, to):
        """What somebody has to know about a vial to see whether it is the right one, and what the beetle gets from it."""
        its = [species(sample.current) or "not identified" for sample in to.samples.filter(gone_since=None).order_by("pk")]
        yield format_html("In vial {}: {}", to.number, format_html_join(", ", "{}", ((one,) for one in its)) or "nothing")   # a name can end with a full stop
        if to.event_id != self.vial.event_id:
            about = ", ".join(filter(None, (shown.place(to.event), shown.day(to.event.eventDate), to.event.recordedBy)))
            yield f"It is from another collecting event: {about or 'nothing is written down about it'}"
        if to.is_public != self.vial.is_public:
            yield "It is public, so this beetle will be public too." if to.is_public else "It is not public, so this beetle will not be public any more."

    def clean(self):
        super().clean()
        if self.data.get("seen", "") != self.seen:
            self.add_error(None, f"Somebody else moved it in the meantime. Now it is {f'in vial {self.vial.number}' if self.vial.number else 'not in a vial'}.")

    def save(self, by):
        said = self.cleaned_data
        to = said["number"] if said["numbered"] == "this" else editing.NEXT if said["numbered"] == editing.NEXT else None
        self.sample = editing.move(self.sample.pk, to, by, seen=int(self.seen), preparations=said["preparations"])
        if to is None:
            return "Moved. It is not in a vial any more."
        return f"Moved to vial {self.sample.vial.number}." + (" Write this number on it." if to == editing.NEXT else "")


class RemoveForm(SampleForm):
    """Why a sample is taken out."""
    edits = False
    button, done = "Remove", "removed"
    sections = (("Reason", "why"),)

    def field_for(self, name):
        return Text(label="Why it is removed", widget=forms.TextInput({"class": ONE_LINE, "autocomplete": "off", "placeholder": "Entered twice"}))

    def now(self, name):
        return ""

    def save(self, by):
        editing.remove(self.sample.pk, self.cleaned_data["why"], by)
        return "Removed."
