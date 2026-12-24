"""
The forms to edit samples with (edit_views.py; docs/samples.md, "Editing samples").

What people type becomes as tidy as what came from the lab (at_the_lab.tidy), and what was written before is spelled the same way
again. A form is ready for three surprises. Each time nothing is saved yet, and to save again is an answer:

  - something looks like a mistake: ask() says so, and what it could be instead.
  - somebody else changed the same field since the page was opened: then it says what is there now.
  - it is about something else by now: another identification counts, or other vials are from the event (`subject` and news()).

What they did not touch says what is there now when the page comes back, and what they typed has to go with that.
"""
from copy import copy
from datetime import date, timedelta
from hashlib import sha256

from django import forms
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Count, Min
from django.db.models.functions import Lower
from django.utils import timezone
from django.utils.functional import cached_property

from beetlesgallery.beetles_app.models import Taxon

from . import editing, names, shown
from .at_the_lab import OTHER_NAMES, WORDS, letters, tidy
from .darwin_core import country_code
from .models import Event, Identification, Project, Sample, Vial, days_in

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
        self.run_validators(name)   # before the database sees it
        return (Project.called(name) or Project(name=name)) if name else None

    def prepare_value(self, value):
        return value.name if isinstance(value, Project) else value


def notes():
    return forms.Textarea({"class": INPUT, "rows": 3})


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
        return Text(widget=notes(), **options)
    if isinstance(COLUMNS[name], models.TextField):
        return Text(widget=forms.TextInput(attrs), is_words=name in AGAIN or name == "scientificName", **options)
    lowest, highest = LIMITS.get(name, (0, LARGEST))
    # Not type="number": a browser sends nothing for a typing error in one, and then the field would be empty without a word
    return forms.IntegerField(widget=forms.TextInput(attrs), min_value=lowest, max_value=highest, **options)


# Forms

def fingerprint(*of):
    return sha256(repr(of).encode()).hexdigest()[:16]


class SampleForm(forms.Form):
    """
    A form about a sample. With `edits` it is about something that is there already, and only what the person changes is saved:
    the page brings back what every field said when they opened it. Without, it is about something new.
    """
    edits = True
    sections = ()   # (the title, the fields, and the ones that are rarely filled in)
    only_when = {}  # {a box that is not always asked for: (the field with a choice, the choices that need it)}
    subject = ""    # what else it is about, now. The page brings back what that was when they opened it (seen)

    def __init__(self, sample, data=None):
        super().__init__(data)
        self.sample = sample
        self.questions = {}   # {a field that is not saved yet: what it could be instead}
        self.sure = []        # the questions we asked, to ask each only once
        for _, *some in self.sections:
            for name in " ".join(some).split():
                self.fields[name] = self.field_for(name)
                self.fields[name].show_hidden_initial = self.edits
                self.initial[name] = self.now(name)
                if "\n" in f"{self.initial[name]}{self.data.get(name)}":   # a browser takes the line breaks out of a box for one line
                    self.fields[name].widget = notes()

    def field_for(self, name):
        return field_for(name)

    def now(self, name):
        """What this field says now."""
        raise NotImplementedError

    def parts(self):
        """The sections, for the page. `instead` of a field: what it could be, when there is a question about it. Else None."""
        for title, often, *rarely in self.sections:
            fields, more = ([self[name] for name in " ".join(some).split()] for some in ([often], rarely))
            for field in (*fields, *more):
                field.instead, field.only_when = self.questions.get(field.name), self.only_when.get(field.name)
            yield {"title": title, "fields": fields, "more": more, "is_open": any(field.errors for field in more)}

    def asks_for(self, name, chosen):
        """Whether the page shows this field, with what is `chosen`: {a field with a choice: which one}."""
        choice, choices = self.only_when.get(name, ("", ""))
        return not choice or chosen.get(choice) in choices.split()

    @cached_property
    def changed_data(self):
        """What comes back the way it was is not changed, also when it is something that we cannot read."""
        changed = {name for name in super().changed_data
                   if not self.edits or self.data.get(name) != self.data.get(self.add_initial_prefix(name))}
        for box, (choice, _) in self.only_when.items():   # the two are one thing, and with another choice nobody sees the box
            if not self.asks_for(box, self.data):
                changed.discard(box)
            elif {box, choice} & changed:
                changed |= {box, choice}
        return [name for name in self.fields if name in changed]

    @property
    def to_save(self):
        return self.changed_data if self.edits else [*self.fields]

    def clean(self):
        said, first = self.cleaned_data, self.add_initial_prefix
        self.theirs = {name for name in self.fields if self.edits
                       and self.read(name, self.data.get(first(name))) != self.read(name, self.as_typed(name))}
        self.data = self.data.copy()
        for name in self.fields.keys() - {*self.to_save}:   # it says what is there now, also when nobody could type that here
            self.errors.pop(name, None)
            said[name] = self.initial[name]
            self.data[name] = self.data[first(name)] = self.as_typed(name)
        changed = {name for name in self.changed_data if name in said}
        for name in AGAIN & changed - {"project"}:
            said[name] = spelled(name, said[name], self.initial[name])
        self.look(said, changed)
        for name in changed:
            self.look_who_was_first(name)
        if self.seen != self.subject and (news := self.news({*self.changed_data})):
            self.add_error(None, news)
            self.seen = self.subject   # only when they know: until then this has to be told

    def look(self, said, changed):
        """Look for mistakes in what they changed."""

    @cached_property
    def seen(self):
        """The subject when they opened the page."""
        return self.data.get("seen", "") if self.is_bound else self.subject

    def news(self, changed):
        """What to tell before this is saved, when it is about something else by now. Nothing when that makes no difference to it."""

    def ask(self, name, question, *instead):
        """This looks like a mistake. When they save the same again, and it is still the same question, it is not."""
        this = fingerprint(name, self.data.get(name), question, instead)
        self.sure.append(this)
        if this not in self.data.get("sure", "").split():
            self.questions[name] = instead
            self.add_error(name, question)

    def as_typed(self, name):
        """What this field says now, the way somebody would type it."""
        return self.fields[name].prepare_value(self.initial[name])

    def read(self, name, text):
        """The other way round. What cannot be read stays as it is."""
        try:
            return self.fields[name].to_python(text)
        except ValidationError:
            return text

    def look_who_was_first(self, name):
        """When somebody else changed the same since they opened the page, they have to know. A choice and its box are one thing."""
        box = next((box for box, (choice, _) in self.only_when.items() if choice == name), name)
        if name in self.cleaned_data and self.cleaned_data[name] != self.initial[name] and (
                {name, box} & self.theirs and self.asks_for(name, self.initial)):   # else it is said at the choice
            for one in (name, box):
                self.data[self.add_initial_prefix(one)] = self.as_typed(one)
            now = self.as_typed(box if self.asks_for(box, self.initial) else name)
            now = shown.day(now.isoformat()) if isinstance(now, date) else dict(getattr(self.fields[name], "choices", ())).get(now, now)
            self.questions.setdefault(name, ())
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
         "project associatedTaxa preparations storageLocation fieldNumber public public_day labNotes",
         "rightsHolder ownerInstitutionCode institutionCode collectionCode"))
    IS_PUBLIC = (("no", "No"), ("yes", "Yes"), ("later", "From a later day"))
    only_when = {"public_day": ("public", "later")}

    def __init__(self, sample, data=None):
        self.vial, self.event = sample.vial, sample.vial.event
        super().__init__(sample, data)

    def field_for(self, name):
        if name == "public":
            return forms.ChoiceField(label="Public", choices=self.IS_PUBLIC, widget=forms.Select({"class": f"select-chevron {ONE_LINE}"}))
        if name == "public_day":
            return forms.DateField(label="Public from", required=False, widget=forms.DateInput({"class": ONE_LINE, "type": "date"}, "%Y-%m-%d"))
        return super().field_for(name)

    def now(self, name):
        if name == "public":
            return "no" if self.vial.public_from is None else "yes" if self.vial.is_public else "later"
        if name == "public_day":
            return None if self.vial.is_public else self.vial.public_from
        return getattr(self.event if name in editing.OF_AN_EVENT else self.vial, name)

    @cached_property
    def vials(self):
        """The ids of all vials that are from this event."""
        return sorted(self.event.vials.values_list("pk", flat=True))

    @property
    def only_this(self):
        """Whether what they say about the collecting event is only about this vial, and not about the others from it."""
        return self.data.get("only") == "this"

    @property
    def subject(self):
        return fingerprint(self.vials)

    def news(self, changed):
        if changed & editing.OF_AN_EVENT and not self.only_this:
            if len(self.vials) > 1:
                return f"{len(self.vials)} vials are from this event now. Choose for which of them this is, and save again."
            return "No other vial is from this event any more. Save again if this is for this one alone."

    def look(self, said, changed):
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
        if said.get("public") == "later" and "public_day" in said:
            if not said["public_day"]:
                self.add_error("public_day", "Choose the day.")
            elif "public_day" in changed and said["public_day"] <= timezone.now().date():   # "2026" for 2027
                self.add_error("public_day", "Choose a day after today, or “Yes” to make it public now.")
        if changed & editing.OF_AN_EVENT and not self.errors:
            self.look_at_event(said, changed & editing.OF_AN_EVENT)

    def look_at_event(self, said, changed):
        """When another event says the same, the two become one. After a typing mistake that is not what somebody wants."""
        event = copy(self.event)
        for name in changed:
            setattr(event, name, said[name])
        if twin := editing.twin_of(event):
            (number, record), *others = twin.vials.annotate(record=Min("samples")).values_list("number", "record").order_by("number", "record")
            who = f"Vial {number}" if number else f"Record {record}"   # a pin or a slide has no number, and those come last
            have = f" and {len(others)} other{'s' if len(others) > 1 else ''} have" if others else " has"
            self.ask(next(name for name in self.fields if name in changed),
                     f"{who}{have} exactly the same collecting event. They will share it from now on.")

    def look_at_country(self, country):
        code, used = country_code(country), written_before("country")
        if code:
            usual = next((one for one in used if country_code(one) == code), country)
            if usual != country:
                self.ask("country", "Here it is written another way.", usual)
        elif country and country not in used:
            self.ask("country", "We do not know this country.")

    def changes(self):
        changes, said, now = super().changes(), self.cleaned_data, self.vial.public_from
        changes.pop("public_day", None)
        if changes.pop("public", None):
            changes["public_from"] = (now, {"no": None, "yes": now if self.vial.is_public else timezone.now().date(),
                                            "later": said["public_day"]}[said["public"]])
        return changes

    def save(self, by):
        """Save it, and say what happened."""
        count = editing.save_vial(self.vial.pk, self.changes(), by, only_this=self.only_this)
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
    if_again = "Save again to change that one."

    @property
    def subject(self):
        """The identification that counts."""
        return str(self.sample.current.pk) if self.sample.current else ""

    def news(self, changed):
        now = self.sample.current
        if now and changed & {*editing.OF_AN_IDENTIFICATION}:
            return (f"Somebody else identified it in the meantime: {now.scientificName}{now.identifiedBy and ', '}{now.identifiedBy}. "
                    f"{self.if_again}")

    def field_for(self, name):
        field = super().field_for(name)
        if name == "scientificName":
            field.label = "Species"
        return field

    def look(self, said, changed):
        if "scientificName" in changed and said["scientificName"]:
            self.its_name = its = names.typed_here(said["scientificName"])
            if not its.taxon_id and not its.decided_at:   # nor did anybody say before that it is not in our list
                known = Taxon.objects.in_bulk(its.candidates, field_name="valid_species_id")
                self.ask("scientificName", "This name is not in our species list.",
                         *(names.full_name(known[one]) for one in its.candidates if one in known))
        collected = self.sample.vial.event
        if "dateIdentified" in changed and said["dateIdentified"] and collected.first_day:
            if days_in(said["dateIdentified"])[1] < collected.first_day:
                self.ask("dateIdentified", f"That is before it was collected: {shown.day(collected.eventDate)}.")


class BeetleForm(IdentifyingForm):
    """One kind of beetle in a vial: what is said to be known about it now."""
    sections = (WHAT_IT_IS, ("The beetles", "individualCount sex lifeStage occurrenceRemarks", "associatedOccurrences"))

    def __init__(self, sample, data=None):
        self.said = sample.current or Identification()
        super().__init__(sample, data)

    def now(self, name):
        return getattr(self.said if name in editing.OF_AN_IDENTIFICATION else self.sample, name)

    def save(self, by):
        return "Saved." if editing.save_beetle(self.sample.pk, self.changes(), by, name=self.its_name) else ""


class IdentificationForm(IdentifyingForm):
    """What somebody says that it is, who has looked at the beetle again."""
    edits = False
    sections = (WHAT_IT_IS,)
    if_again = "Save again if yours should count."

    def field_for(self, name):
        field = super().field_for(name)
        field.required = name in ("scientificName", "identifiedBy")
        return field

    def now(self, name):
        return timezone.localdate().isoformat() if name == "dateIdentified" else ""

    def save(self, by):
        said = {name: self.cleaned_data[name] for name in self.fields}
        editing.identify_again(self.sample.pk, said, by, name=self.its_name)
        return "Saved. What it was said to be before is under “Earlier identifications”." if self.sample.current else "Saved."
