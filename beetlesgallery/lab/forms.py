"""
The forms to edit samples with (edit_views.py; docs/samples.md, "Editing samples"). Those for the places where they are kept are in storage_forms.py.

What people type becomes as tidy as what came from the lab (at_the_lab.tidy), and what was written before is spelled the same way
again (written.py). A form is ready for three surprises. Each time nothing is saved yet, and to save again is the answer to all that the page says (what
a question offers only comes in the box):

  - something looks like a mistake: ask() says so, and what it could be instead.
  - somebody else changed the same field since the page was opened: then it says what is there now.
  - it is about something else by now: another identification counts, other vials are from the event, other beetles are in the vial,
    or everybody can read it already (`subject` and news()). Nothing becomes public without a word.

What they did not touch says what is there now when the page comes back, and what they typed has to go with that. What they were
told is what they know from then on: when they change their mind, that is a change to what is there now.

A vial or a beetle that is new starts as what editing.py makes of one that is there, and people change that (NewForm).
"""
import re
from copy import copy
from datetime import date, timedelta
from hashlib import sha256
from urllib.parse import urlencode
from uuid import UUID, uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Min
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.html import format_html, format_html_join
from django.utils.text import get_text_list

from beetlesgallery.beetles_app.models import Taxon
from beetlesgallery.beetles_app.templatetags.beetle_tags import digit_groups_text

from . import editing, links, names, places, shown, storage
from .at_the_lab import tidy
from .darwin_core import country_code, full_state, how_many_of_each, share, tidy_sex, ways_to_share, with_a_sex
from .models import Event, Identification, Project, Sample, Update, Vial, days_in
from .templatetags.lab_names import scientific, species
from .written import AGAIN, COLUMNS, PEOPLE, almost, as_others_wrote, written_before

LONGEST = Project._meta.get_field("name").max_length
LONGEST_LINE = 500   # letters. In the lab's records the longest one has 178, and each is compared with all that others wrote
MOST = 9_999_999   # for a number that somebody types. After the largest vial number that a column can hold there is no next one
LIMITS = {"minimumElevationInMeters": (-500, 9000), "maximumElevationInMeters": (-500, 9000), "individualCount": (1, MOST)}
NOT_A_COUNT = {"min_value": "At least 1, or empty when nobody counted them. When none is left, write that in the remarks.",   # 0 would be no beetle
               "invalid": "Write a whole number here. “About” can go in the remarks."}
MANY = 500   # beetles of one kind in a vial. The lab has a few with more
EXAMPLES = {
    "scientificName": "Species or genus", "coordinates": "29.6516, -82.3248", "sex": "1 f, 2 m", "lifeStage": "1 adult, 6 larvae",
    "eventDate": "14 Jun 2017, Jun 2017 or 14-28 Jun 2017", "dateIdentified": "14 Jun 2017, Jun 2017 or 2017",
    "public_day": "14 Jun 2030", "recordedBy": "For example: Doe, Jane", "associatedCollectors": "For example: Roe, Rick; Smith, Pat",
    "identifiedBy": "For example: Doe, Jane", "preparations": "Ethanol, or on a pin", "storageLocation": "The museum, the room or the box",
    "rightsHolder": "Who decides about the data", "ownerInstitutionCode": "The institution they belong to",
    "institutionCode": "The institution that keeps them", "collectionCode": "The collection there that they are in",
    "associatedOccurrences": "For example: UFFE 12; UFFE 34"}
WHO_READS = {"labNotes": "Only for people who may see samples that are not public.", "fieldNotes": "As public as the vial."}
NOT_PUBLIC = {"labNotes", "associatedOccurrences"}   # only people who may see private samples can read these
FAR = 100   # from the highest vial number so far
FIRST_YEAR = 1750   # nobody kept beetles with a date before that

INPUT = "mt-1 block w-full rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-normal text-gray-900"
ONE_LINE = f"{INPUT} h-11"


# Fields. With meant(text), a field says what somebody can mean who has to write it more clearly

class Text(forms.CharField):
    def __init__(self, *, is_words=False, **options):
        self.is_words = is_words
        super().__init__(**options)

    def to_python(self, value):
        text = tidy(value, self.is_words)
        if self.is_words and len(text) > LONGEST_LINE:
            raise ValidationError(f"That is too long: this can have {LONGEST_LINE} letters.")
        return text


class Sexes(Text):
    """"1 f, 2 m", also for who writes it another way. What we cannot read stays as it is."""

    def to_python(self, value):
        text = super().to_python(value)
        return tidy_sex(text) or text


class WholeNumber(forms.IntegerField):
    """Not type="number": a browser sends nothing for a typing error in one, and then the field would be empty without a word."""
    default_error_messages = {"invalid": "Write a whole number."}
    re_decimal = re.compile(r"\.0?\s*$")   # 12.0 is a whole number too, but "1.000" is a thousand for many people
    counted = "beetles?|specimens?|individuals?|adults?|larvae|females?|males?|f|m|or so"   # what can come after the number

    def __init__(self, **options):
        super().__init__(**options)
        limits = f"Write a number from {digit_groups_text(self.min_value)} to {digit_groups_text(self.max_value)}."
        self.error_messages = {"min_value": limits, "max_value": limits} | self.error_messages

    def meant(self, text):
        """20, for "about 20"."""
        number = self.only_number(text, self.counted)
        return [str(number)] if number is not None and not text.strip().isdigit() else []

    @staticmethod
    def only_number(text, *after):
        """The number in "about 1 200 beetles", when only that can come after it. Nothing for "-3", "2 or 3" or "5 dozen"."""
        text = " ".join(text.translate(shown.MARKS).casefold().split())
        text = re.sub(r"(?<![\d.])[1-9]\d{0,2}(?:[ ,.]\d{3})+(?!\d)", lambda found: re.sub("[ ,.]", "", found[0]), text)
        found = re.fullmatch(rf"[^\d-]*(\d{{1,9}})(?: ?(?:{'|'.join(after)}))?[^\w-]*", text)
        return int(found[1]) if found else None


class Metres(WholeNumber):
    """An elevation. On a label it can be in feet."""
    counted = r"(?:m|met(?:er|re)s?)(?: a\.?s\.?l)?"
    IN_FEET = r"(?i)\d ?(?:ft|feet|foot|')"

    def feet(self, text):
        return self.only_number(text, "ft", "feet", "foot", "'") if re.search(self.IN_FEET, text.translate(shown.MARKS)) else None

    def to_python(self, value):
        if feet := self.feet(str(value)):
            raise ValidationError(f"Write it in metres: {feet} ft is {round(feet * 0.3048)} m.")
        return super().to_python(value)

    def meant(self, text):
        feet = self.feet(text)
        return [str(round(feet * 0.3048))] if feet else super().meant(text)


class Day(Text):
    """A day, a month or a year, or from one to another. In the tables it is the ISO way: "2017-06-14/2017-06-28"."""

    def __init__(self, *, like, **options):
        self.like = like
        super().__init__(**options)

    def to_python(self, value):
        text = super().to_python(value)
        when = text and shown.read_day(text)
        if when is None:
            raise ValidationError(shown.why_no_day(text) or f"Write it like {self.like}.")
        return when

    def meant(self, text):
        return [] if shown.read_day(text) else [shown.day(when) for when in shown.days_meant(text)]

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


class DayToCome(Day):
    """One whole day, as a date. The form says when it has to be."""

    def to_python(self, value):
        first, last = days_in(super().to_python(value)) or (None, None)
        if first != last:
            raise ValidationError(f"Write it like {self.like}.")
        return first

    def validate(self, when):
        pass

    def prepare_value(self, value):
        return super().prepare_value(value.isoformat() if isinstance(value, date) else value)


class Coordinates(Text):
    """A place on Earth, as (latitude, longitude)."""

    def to_python(self, value):
        text = super().to_python(value)
        place = shown.read_coordinates(text) if text else None
        if text and not place:
            raise ValidationError("The latitude comes first." if self.meant(text)
                                  else "Write it like 29.6516, -82.3248 or 29°39'06\"N 82°19'29\"W.")
        return place

    def meant(self, text):
        other_way = shown.read_coordinates(",".join(text.split(",")[::-1]))
        return [shown.coordinates(other_way)] if other_way and not shown.read_coordinates(text) else []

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


class InPlace(Text):
    """
    Where something is kept: the whole way to a place, as storage.py has it. People can leave out what the place is in. One that is not on the list yet
    is not put on it yet either.
    """

    @cached_property
    def there(self):
        return storage.places()

    def to_python(self, value):
        text = super().to_python(value)
        if any(len(name) > storage.LONGEST for name in storage.steps_in(text)):
            raise ValidationError("That is too long for a name.")
        ways = self.there.meant(text)
        if len(ways) > 1:
            raise ValidationError(f"There are {len(ways)} places with this name.")
        return ways[0] if ways else ""

    def meant(self, text):
        ways = self.there.meant(tidy(text, self.is_words))
        return ways if len(ways) > 1 else []


def notes():
    """Here a browser may look at the spelling. In all other boxes it may not: it would do that with names too (edit.html)."""
    return forms.Textarea({"class": INPUT, "rows": 3, "spellcheck": "true", "autocorrect": "on"})


def field_for(name):
    """The form field for one of our fields. What people call it is in the tables (models.py)."""
    options = {"label": shown.OURS[name], "required": False}
    attrs = {"class": ONE_LINE, "autocomplete": "off"}
    if name in EXAMPLES:
        attrs["placeholder"] = EXAMPLES[name]
    if name in AGAIN:
        attrs["list"] = f"written-{name}"
    if name in PEOPLE:
        attrs |= {"data-people": "yes", "autocapitalize": "words"}
    if name in ("eventDate", "dateIdentified"):
        return Day(like=EXAMPLES[name], widget=forms.TextInput(attrs), **options)
    if name == "coordinates":
        return Coordinates(widget=forms.TextInput(attrs), **options)
    if name == "sex":
        return Sexes(widget=forms.TextInput(attrs), is_words=True, **options)
    if name == "project":
        return InProject(widget=forms.TextInput(attrs), is_words=True, **options)
    if name == "storageLocation":
        return InPlace(widget=forms.TextInput(attrs), is_words=True, **options)
    if name.endswith(("Notes", "Remarks")):
        return Text(widget=notes(), **options)
    if isinstance(COLUMNS[name], models.TextField):
        return Text(widget=forms.TextInput(attrs), is_words=name in AGAIN or name == "scientificName", **options)
    lowest, highest = LIMITS.get(name, (0, MOST))
    if name == "individualCount":
        options["error_messages"] = NOT_A_COUNT
        attrs["inputmode"] = "numeric"   # on a phone
    return (Metres if name.endswith("InMeters") else WholeNumber)(widget=forms.TextInput(attrs), min_value=lowest, max_value=highest, **options)


def choice(label, choices):
    return forms.ChoiceField(label=label, choices=choices, widget=forms.Select({"class": f"select-chevron {ONE_LINE}"}),
                             error_messages=dict.fromkeys(("required", "invalid_choice"), "Choose one of these."))


def from_one(label, highest=MOST, **options):
    attrs = {"class": ONE_LINE, "autocomplete": "off", "inputmode": "numeric"}
    return WholeNumber(label=label, required=False, min_value=1, max_value=highest, widget=forms.TextInput(attrs), **options)


# Forms

def fingerprint(*of):
    return sha256(repr(of).encode()).hexdigest()[:16]


class AskingForm(forms.Form):
    """
    A form that is ready for the three surprises. With `edits` it is about something that is there already, and only what the person changes
    is saved: the page brings back what every field said when they opened it. Without, it is about something new.
    """
    edits = True
    sections = ()   # (the title, the fields, and the ones that are rarely filled in)
    only_when = {}  # {a box that is not always asked for: (the field with a choice, the choices that need it)}
    empty_when = {} # {a box that is filled in already: the choice with which that is not right}
    subject = {}
    user = None     # who types: what they may not see is not in a question (edit_views.py)
    help_after = "" # the field after which the page has what helps to say which species it is
    stopped = ""    # why nothing can be saved now, whatever they typed
    ways_on = ()    # (what the page says that they want to do after this, its button)
    then = ""       # which of these it is
    button, done = "Save", "saved"
    if_right = "Or save again to keep what you wrote."   # under a question

    def __init__(self, data=None):
        super().__init__(data)
        self.questions = {}   # {a field that is not saved yet: what it could be instead}
        self.sure = self.data.get("sure", "").split()   # the questions that they know already: we ask each only once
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

    def note(self, name):
        """What the page says under this field."""
        return ""

    def parts(self):
        """
        The sections, for the page. What is wrong with a field can be a question (`is_question`): to save again is an answer to it.
        `instead` is what it could be.
        """
        for title, often, *rarely in self.sections:
            fields, more = ([self[name] for name in " ".join(some).split()] for some in ([often], rarely))
            for field in (*fields, *more):
                field.is_question, field.only_when = field.name in self.questions, self.only_when.get(field.name)
                field.empty_when = self.empty_when.get(field.name)
                field.instead = self.questions.get(field.name) or field.errors and self.meant(field.name)
                field.note = self.note(field.name)
            yield {"title": title, "fields": fields, "more": more, "is_open": any(field.errors for field in more)}

    def to_look_at(self):
        """The fields that have an answer to give before this is saved, from the top of the page to the bottom."""
        return [field for part in self.parts() for field in (*part["fields"], *part["more"]) if field.errors]

    def meant(self, name):
        """What somebody can mean by what they typed, when we cannot read it."""
        return self.fields[name].meant(str(self.data.get(name, ""))) if hasattr(self.fields[name], "meant") else ()

    def asks_for(self, name, chosen):
        """Whether the page shows this field, with what is `chosen`: {a field with a choice: which one}."""
        choice, choices = self.only_when.get(name, ("", ""))
        return not choice or chosen.get(choice) in choices.split()

    @cached_property
    def changed_data(self):
        """
        What comes back the way it was is not changed, also when it is something that we cannot read. But of what they had changed
        when the page came back to them (`touched`), what it was once is a choice too: a change to what is there now.
        """
        changed = {name for name in super().changed_data
                   if not self.edits or self.data.get(name) != self.data.get(self.add_initial_prefix(name))}
        changed |= {name for name in self.data.get("touched", "").split()
                    if name in self.fields and self.read(name, self.data.get(name)) != self.read(name, self.as_typed(name))}
        for box, (choice, _) in self.only_when.items():   # the two are one thing, and with another choice nobody sees the box
            if not self.asks_for(box, self.data):
                changed.discard(box)
            elif {box, choice} & changed:
                changed |= {box, choice}
        return [name for name in self.fields if name in changed]

    @property
    def to_save(self):
        return self.changed_data if self.edits else [name for name in self.fields if self.asks_for(name, self.data)]

    def clean(self):
        if self.stopped:   # nothing else matters until they know
            self.errors.clear()
            raise ValidationError(self.stopped)
        said, first = self.cleaned_data, self.add_initial_prefix
        took_an_offer = any(len(self.data.getlist(name)) > 1 for name in self.fields)   # what they typed, and the button of a question
        self.theirs = {name for name in self.fields if self.edits
                       and self.read(name, self.data.get(first(name))) != self.read(name, self.as_typed(name))}
        self.typed, self.data = self.data, self.data.copy()
        self.answered, self.sure = [] if took_an_offer else self.sure, []   # it says nothing about the other questions
        for name in self.fields.keys() - {*self.to_save}:   # it says what is there now, also when nobody could type that here
            self.errors.pop(name, None)
            said[name] = self.initial[name]
            self.data[name] = self.data[first(name)] = self.as_typed(name)
        self.write_it_the_same_way(said)
        changed = {name for name in said if said[name] != self.initial[name]}
        self.look(said, changed)
        for name in self.changed_data:
            self.look_who_was_first(name)
        for what, now in self.subject.items():
            if self.seen[what] != now and (news := self.news(what, changed | {*self.errors})):
                self.add_error(None, news)
                self.seen[what] = now   # only when they know: until then this has to be told
        if took_an_offer and not self.errors:
            raise ValidationError("Save again if all is right now.")

    def write_it_the_same_way(self, said):
        """Words that others wrote too, the way they did."""

    def look(self, said, changed):
        """Look for mistakes in what will say something else than it does now."""

    @cached_property
    def seen(self):
        """The subject when they opened the page."""
        return {what: self.data.get(f"seen-{what}", "") if self.is_bound else now for what, now in self.subject.items()}

    def news(self, what, changed):
        """
        What to tell before this is saved, when `what` of the subject is something else by now. Nothing when that makes no
        difference to what is `changed`, or wrong.
        """
        return None

    def ask(self, name, question, *instead, hint=""):
        """
        This looks like a mistake. When they save the same again, and it is still the same question, it is not. A `hint` is no part of
        the question.
        """
        this = fingerprint(name, self.data.get(name), question, instead)
        self.sure.append(this)
        if this not in self.answered:
            self.questions[name] = instead
            self.add_error(name, [*([question] if isinstance(question, str) else question), *filter(None, [hint])])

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
        """
        When somebody else changed the same since they opened the page, they have to know. A choice and its box are one thing, and
        this is said about it once: from then on the page takes what is there now for what it was.
        """
        choice = self.only_when.get(name, [name])[0]
        box = next((box for box, (its_choice, _) in self.only_when.items() if its_choice == choice), name)
        can_be_saved = name in self.cleaned_data
        is_the_same = can_be_saved and self.cleaned_data[name] == self.initial[name]
        if {choice, box} & self.theirs and not is_the_same and self.asks_for(name, self.initial):   # else it is said at the choice
            for one in (choice, box):
                self.data[self.add_initial_prefix(one)] = self.as_typed(one)
            now = self.as_typed(box if self.asks_for(box, self.initial) else name)
            now = dict(getattr(self.fields[name], "choices", ())).get(now, now)
            if can_be_saved:
                self.questions.setdefault(name, ())
            self.add_error(name, "This was made empty in the meantime." if now in ("", None)
                           else f"This was changed to “{now}” in the meantime.")

    def changes(self):
        """{field: (what it is now, what it should be)}, as editing.py wants it."""
        return {name: (self.initial[name], self.cleaned_data[name]) for name in self.to_save}


class SampleForm(AskingForm):
    """A form about a sample."""
    is_about_the_vial = False   # the one that the sample was in when they opened the page, and not the one that it is in by now
    gives_a_number = False   # to a vial or a record. That can only be done from the switch day on (editing.py)
    can_wait = True   # until a sample that is removed is put back
    ITS_OWN_WAY = {"project", "sex", "storageLocation"}   # these fields see to it themselves that the same is written the same way

    def __init__(self, sample, data=None):
        self.sample, self.vial, self.event, self.said = sample, sample.vial, sample.vial.event, sample.current or Identification()
        self.alike = {}   # {a field with words that nobody wrote before: what was often written, and is almost the same}
        super().__init__(data)

    def now(self, name):
        thing = {Event: self.event, Vial: self.vial, Sample: self.sample, Identification: self.said}[editing.TABLE_OF[name]]
        return getattr(thing, name)

    def note(self, name):
        return WHO_READS.get(name, "")

    def write_it_the_same_way(self, said):
        for name in AGAIN & {*said} - self.ITS_OWN_WAY:
            said[name], self.alike[name] = as_others_wrote(name, said[name], self.initial[name])

    def look(self, said, changed):
        for name, instead in self.alike.items():
            if instead and name != "country":   # there is more to know about countries
                self.ask(name, "Others wrote it another way.", *instead)

    @property
    def subject(self):
        """
        What else it is about, now: {what: a text}. The page brings back what that was when they opened it (seen). For all of them that is
        from which day everybody can read what they write.
        """
        return {"public": self.vial.public_from.isoformat() if self.vial.public_from else ""}

    def news(self, what, changed):
        if what == "public" and not changed & {"public", "public_day"} and changed - NOT_PUBLIC:   # else they say how public it is
            if self.subject[what] and self.subject[what] < (self.seen[what] or "9999"):
                return f"By now {shown.called(self.sample)} is {shown.how_public(self.vial)}, and so is what you write here. Save again if that is right."
        return None


def ask_about_a_new_place(form, name):
    """When the place in this field is not on the list yet, and nobody has written it before."""
    there, its = form.fields[name].there, form.cleaned_data[name]
    if its and not there.called(its) and its not in there.others:
        form.ask(name, "This place is new, and goes on the list.", *there.nearly(its))


class VialForm(SampleForm):
    """A vial, with all about the collecting event that it is from."""
    is_about_the_vial = True
    sections = (
        ("Collecting event",   # the place first: the rest of where it is can come along with that (places.called)
         "locality country stateProvince county coordinates minimumElevationInMeters eventDate recordedBy associatedCollectors "
         "samplingProtocol trapType trapLure trapSubstrate fieldNotes",
         "coordinateUncertaintyInMeters geodeticDatum maximumElevationInMeters verbatimElevation verbatimEventDate samplingEffort "
         "verbatimCoordinates verbatimCoordinateSystem georeferenceProtocol georeferenceSources georeferenceRemarks"),
        ("This vial",
         "numbered number project associatedTaxa preparations storageLocation fieldNumber public public_day labNotes",
         "rightsHolder ownerInstitutionCode institutionCode collectionCode"))
    CHOICES = {"numbered": ((editing.NEXT, "The next free number"), ("this", "This number"), ("none", "None: a pin or a slide")),
               "public": (("no", "No"), ("yes", "Yes"), ("later", "From a later day"))}
    only_when = {"number": ("numbered", "this"), "public_day": ("public", "later")}

    def __init__(self, sample, data=None):
        if not editing.entered_here():   # until then the lab gives the numbers
            self.sections = [(title, often.removeprefix("numbered number "), *rarely) for title, often, *rarely in self.sections]
        super().__init__(sample, data)

    def field_for(self, name):
        if name in self.CHOICES:
            return choice({"numbered": "Vial number", "public": "Public"}[name], self.CHOICES[name])
        if name == "number":
            return from_one("Number on the vial")
        if name == "public_day":
            like = EXAMPLES[name]
            return DayToCome(label="Public from", required=False, like=like,
                             widget=forms.TextInput({"class": ONE_LINE, "autocomplete": "off", "placeholder": like}))
        return super().field_for(name)

    def note(self, name):
        if name == "storageLocation" and (its := self.fields[name].there.with_number(self.vial.number)):
            return f"By its number: {its.way}"
        return super().note(name)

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
    def vials(self):
        """The ids of all vials that are from this event."""
        return sorted(self.event.vials.values_list("pk", flat=True))

    @cached_property
    def made_public_by(self):
        """
        "Vial 9 is public", when another vial from this event is public before this one is. Everybody can read there what somebody
        writes here about the event.
        """
        others = self.event.vials.exclude(pk=self.vial.pk).exclude(public_from=None).order_by("public_from", "number")
        first = None if self.vial.is_public else others.first()
        if first and (self.vial.public_from is None or first.public_from < self.vial.public_from):
            return f"{f'Vial {first.number}' if first.number else 'Another one'} is {shown.how_public(first)}"
        return ""

    @property
    def only_this(self):
        """Whether what they say about the collecting event is only about this vial, and not about the others from it."""
        return self.data.get("only") == "this"

    @cached_property
    def beetles(self):
        return beetles_in(self.vial)

    @property
    def entries(self):
        """The entry of our species list for each beetle in the vial, or None."""
        return [said and said.taxon for said in said_in(self.vial).values()]

    @property
    def subject(self):
        return {"vials": fingerprint(self.vials, self.made_public_by), "beetles": " ".join(self.what_is_in_it), **super().subject}

    @property
    def what_is_in_it(self):
        """{a word for each beetle in the vial, with what it is said to be: its name}"""
        return {f"{number}-{fingerprint(name)}": name for number, name in self.beetles.items()}

    def news(self, what, changed):
        if what == "vials" and changed & editing.OF_AN_EVENT and not self.only_this:
            if len(self.vials) > 1:
                public = self.made_public_by and f" {self.made_public_by}, and so is what you write about the event."
                return f"{len(self.vials)} vials are from this event now.{public} Choose for which of them this is, and save again."
            return "No other vial is from this event any more. Save again if this is for this one alone."
        if what == "beetles" and {"public", "public_day"} & changed and self.cleaned_data.get("public") != "no":
            came = listed(name for word, name in self.what_is_in_it.items() if word not in self.seen[what].split())
            return came and format_html("By now this is in the vial too: {}{} It will be as public as you say. Save again if that is right.",
                                        came, "" if came.endswith(".") else ".")   # "Fictus sp." has one
        return super().news(what, changed)

    def clean(self):
        said = self.cleaned_data
        if said.get("stateProvince"):
            said["stateProvince"] = full_state(said.get("country", ""), said["stateProvince"])
        super().clean()
        if "number" not in self.fields and any(self.data.get(name) != self.data.get(self.add_initial_prefix(name)) for name in ("numbered", "number")):
            self.add_error(None, "The lab's own site gives the vial numbers again, so this one stays as it is. Save again to save the rest.")

    def look(self, said, changed):
        super().look(said, changed)
        if said.get("numbered") == "this" and {"numbered", "number"} & changed and "number" in said:
            self.look_at_number(said["number"])
        if "country" in changed:
            self.look_at_country(said["country"])
        self.look_at_place(said, changed)
        if "project" in changed and said["project"] and said["project"]._state.adding:
            self.ask("project", "There is no project with this name yet.", *almost(said["project"].name, written_before("project")))
        if "storageLocation" in changed:
            ask_about_a_new_place(self, "storageLocation")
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

    @property
    def itself(self):
        """The id of the event that this is about. It is compared with all the others."""
        return self.event.pk

    def look_at_place(self, said, changed):
        """The place in what is around it, the county in its state, that in its country, and the coordinates. One question for each at a time."""
        for name, around in places.INSIDE:
            where = places.look_around(name, around, said, self.itself) if {name, around} & changed else []
            if where and {*where}.isdisjoint(self.alike.get(around, ())):   # else they know already that others wrote it that way
                # The one that they did not change is most likely the wrong one: it was right for another place
                at, instead = (around, where) if name in changed else (name, [])
                self.ask(at, f"So far {said[name]} was always in {' or '.join(where)}.", *instead)
        before, still, spot = self.initial["locality"], set(), said.get("coordinates")
        if places.is_another(said.get("locality", ""), before):
            still = {name for name in places.OF_ONE_SPOT if said.get(name) not in (None, "")} - changed
        far = places.look_at_distance(said, self.itself) if spot and {"coordinates", "locality", "stateProvince", "country"} & changed else []
        for name in still:
            self.ask(name, f"This is still the same as for {before}.", *(far[1:] if name == "coordinates" else []))
        if spot and said.get("country") and {"coordinates", "country"} & changed and "coordinates" not in self.errors:
            if (instead := places.look_at_country(said["country"], spot, self.itself)) is not None:
                self.ask("coordinates", f"That does not look like a place in {said['country']}.", *map(shown.coordinates, instead))
        if far and "coordinates" not in {*still, *self.errors}:
            self.ask("coordinates", *far)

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

    def look_at_number(self, number):
        highest = editing.highest(but=self.vial)
        if not number:
            self.add_error("number", "Type the number.")
        elif there := Vial.objects.filter(number=number).exclude(pk=self.vial.pk).first():
            self.add_error("number", format_html(
                '<a href="{}" target="_blank" rel="noopener" class="underline hit-area">Vial {}</a> is there already: {}',
                links.page((links.VIAL, number)), number, listed(beetles_in(there).values()) or "it is empty."))
        elif editing.was_taken(number, self.vial):
            self.ask("number", "Another vial had this number before.")
        elif images := links.species_of_vial(number, self.user):   # somebody took the photos before the vial was here, or it is not this vial
            if all(links.compare(image.taxon, self.entries) == links.DIFFERENT for image in images):
                self.ask("number", format_html("Images of a vial with this number show {}.", format_html_join(
                    ", ", '<a href="{}" target="_blank" rel="noopener" class="underline hit-area">{}</a>',
                    ((reverse("beetle_detail", args=[image.pk]), scientific(image.taxon.scientific_name, "species")) for image in images))))
        elif number > highest + FAR:
            self.ask("number", f"The highest number so far is {highest}.")

    def look_at_country(self, country):
        code, used, state = country_code(country), written_before("country"), self.cleaned_data.get("stateProvince", "")
        if (whole := full_state(country, state)) != state:   # "FL", that was there before the country
            self.ask("stateProvince", "Write the whole name.", whole)
        if code:
            usual = next((one for one in used if country_code(one) == code), country)
            if usual != country:
                self.ask("country", "Here it is written another way.", usual)
        elif country and country not in used:
            self.alike["country"] = almost(country, filter(country_code, used), 0.75)   # "Norwya"
            self.ask("country", "We do not know this country.", *self.alike["country"])

    def changes(self):
        changes, said, now = super().changes(), self.cleaned_data, self.vial.public_from
        changes.pop("public_day", None)
        if changes.pop("numbered", None):
            changes["number"] = (self.vial.number, {editing.NEXT: editing.NEXT, "this": said["number"], "none": None}[said["numbered"]])
        if changes.pop("public", None):
            changes["public_from"] = (now, {"no": None, "yes": now if self.vial.is_public else timezone.now().date(),
                                            "later": said["public_day"]}[said["public"]])
        return changes

    def keep_the_place(self, by):
        """Where somebody says that the vial is, is on the list from now on."""
        if "storageLocation" in self.changed_data:
            storage.keep([self.cleaned_data["storageLocation"]], by)

    def save(self, by):
        """Save it, and say what happened."""
        self.keep_the_place(by)
        count = editing.save_vial(self.vial.pk, self.changes(), by, only_this=self.only_this)
        self.vial.refresh_from_db()
        said = f"Saved for all {count} vials of this event." if count > 1 else "Saved." if count else ""
        if others := count and self.others_from_there():
            place, are_more = self.initial["locality"], others > 1
            return format_html('{} {} from {} {} what this one said before. {} the same correction? '
                               '<a href="{}?{}" class="underline hit-area">All samples from there</a>', said,
                               f"{others} other vials" if are_more else "1 other vial", place, "still say" if are_more else "still says",
                               "Do they need" if are_more else "Does it need", reverse("samples"), urlencode({"place": place}))
        return said

    def others_from_there(self):
        """How many vials from the same place, but of another event, still say what this one said before about where that is."""
        was, changed = self.initial, {"locality", *places.AROUND} & {*self.changed_data}
        if not changed or not was["locality"] or self.only_this:
            return 0
        same = {f"event__{name}": was[name] for name in {"locality", "country", "stateProvince", *changed}}
        return Vial.objects.filter(samples__isnull=False, samples__gone_since=None, **same).distinct().count()   # its own event says something else by now


def said_in(vial):
    """What is in a vial now: {the record number: the identification that counts, or None}."""
    records = vial.samples.filter(gone_since=None).order_by("pk").values_list("pk", flat=True)
    said = {one.sample_id: one for one in Identification.objects.filter(sample__in=records, is_current=True).select_related("taxon")}
    return {record: said.get(record) for record in records}


def beetles_in(vial):
    """The same in words: {the record number: what it is said to be}."""
    return {record: species(said) or "not identified" for record, said in said_in(vial).items()}


def listed(names):
    """Each of them once: "Fictus minor, not identified"."""
    return format_html_join(", ", "{}", ((name,) for name in dict.fromkeys(names)))


class IdentifyingForm(SampleForm):
    """What a beetle is, and who says so."""
    if_again = "Save again to change that one."

    @cached_property
    def its_name(self):
        """The Name of what they wrote (names.typed_here). None when it is not identified, or that is still the same."""
        written = self.cleaned_data.get("scientificName")
        return names.typed_here(written) if written and written != self.initial["scientificName"] else None

    @property
    def subject(self):
        """The identification that counts."""
        return {"said": str(self.sample.current.pk) if self.sample.current else "", **super().subject}

    def news(self, what, changed):
        now = self.sample.current
        if what == "said" and now and changed & {*editing.OF_AN_IDENTIFICATION}:
            who = ", ".join(filter(None, (now.scientificName, now.identifiedBy)))
            return f"It was identified in the meantime{who and f': {who}'}".rstrip(".") + f". {self.if_again}"
        return super().news(what, changed)

    def field_for(self, name):
        field = super().field_for(name)
        if name == "scientificName":
            field.label = "Species"
        return field

    def look(self, said, changed):
        super().look(said, changed)
        if its := self.its_name:
            if names.are_several(said["scientificName"]):
                self.ask("scientificName", "These look like two kinds of beetle. Write one of them here. With “Add a beetle” the other one "
                                           "gets its own place in the vial.")
            elif not its.taxon_id and not its.decided_at:
                known = Taxon.objects.in_bulk(its.candidates, field_name="valid_species_id")
                instead = [names.full_name(known[one]) for one in its.candidates if one in known] or names.meant_by(said["scientificName"])
                if instead or its._state.adding or not names.is_used(its.pk):   # else it waits for a decision already
                    self.ask("scientificName", "This name is not in our species list.", *instead)
            elif its.found == names.Found.GROUP and not its.decided_at and (instead := names.more_than_its_genus(said["scientificName"])) is not None:
                self.ask("scientificName", "Only the genus of this name is in our species list.", *instead)
        when = said.get("eventDate", self.event.eventDate)
        collected, identified = days_in(when), days_in(said.get("dateIdentified", ""))
        if {"dateIdentified", "eventDate"} & changed and collected and identified and identified[1] < collected[0]:
            self.ask("dateIdentified", f"That is before it was collected: {shown.day(when)}.")


class BeetleForm(IdentifyingForm):
    """One kind of beetle in a vial: what is said to be known about it now. What people know of nearly every one comes first."""
    sections = (("The beetles", "scientificName individualCount sex identifiedBy dateIdentified identificationRemarks occurrenceRemarks",
                 "lifeStage verbatimIdentification typeStatus identificationReferences associatedOccurrences"),)
    help_after = "sex"

    def look(self, said, changed):
        super().look(said, changed)
        if "sex" in changed and said["sex"] and not tidy_sex(said["sex"]):
            self.ask("sex", f"Write it like {EXAMPLES['sex']}.")
        if "individualCount" in changed and (said["individualCount"] or 0) > MANY:
            self.ask("individualCount", f"More than {MANY} in one vial is rare.")
        if {"individualCount", "sex"} & changed and said.get("individualCount") and said.get("sex"):
            if (together := with_a_sex(said["sex"])) > said["individualCount"]:   # of some it is not known: that they are more is fine
                self.ask("individualCount", f"“{said['sex']}” makes {together}.")

    def save(self, by):
        return "Saved." if editing.save_beetle(self.sample.pk, self.changes(), by, name=self.its_name) else ""


class WithAKey:
    """What a form can make only once, also when it is sent twice: it has a key, and the update that says what was made keeps it."""

    @cached_property
    def once(self):
        try:
            return UUID(self.data.get("once", ""))
        except ValueError:
            return uuid4()

    def made_already(self):
        """The sample that this form has made: they pressed the button twice, or went back to the page. What it makes next has another key."""
        before = Update.objects.filter(once=self.once).first()
        if before is None:
            return None
        self.once = uuid4()
        return Sample.objects.select_related("vial").get(pk=before.number)


class NewForm(WithAKey, BeetleForm):
    """
    A beetle that is not here yet. It starts as what `start` of editing.py makes of the sample `of`, and what people fill in are
    changes to that. The two share only the collecting event: what somebody corrects there in the meantime is right here too. All the
    rest is saved the way the page shows it.
    """
    start = None
    subject = {}
    is_about_the_vial = gives_a_number = True
    gaps = ("scientificName", "individualCount")   # to ask about when they stay empty: this is the moment that somebody knows
    can_be_blank = False

    def __init__(self, of, data=None):
        self.of = of
        super().__init__(self.start(of and of.pk), data)

    @property
    def then(self):
        """What they want to do after this. A button of the page says so, and the page keeps it while there are questions."""
        return self.data.get("then", "")

    def clean(self):
        if before := self.made_already():
            self.stopped = f"You have saved this already, as {shown.called(before)}. Save again to add one more."
        elif not self.changed_data and not self.can_be_blank:
            self.stopped = "There is nothing to save yet."
        super().clean()

    def look(self, said, changed):
        super().look(said, changed)
        for name in self.gaps:
            is_a_gap_there_too = self.of and name in editing.OF_AN_EVENT and name not in changed
            if name in said and not said[name] and not is_a_gap_there_too:
                self.data[name] = ""   # they can have typed "unknown"
                counted = with_a_sex(said.get("sex", "")) if name == "individualCount" else 0
                self.ask(name, "This is still empty.", *([str(counted)] if counted else []),
                         hint="Empty means unknown here." if self.typed.get(name, "").strip() else "")

    def look_who_was_first(self, name):
        if name in editing.OF_AN_EVENT:
            super().look_who_was_first(name)

    @property
    def to_save(self):
        """
        All that the page shows. But who did not touch the collecting event means that of the other one, whatever it says now, and an
        oddity that came along from there is not in their way.
        """
        as_it_is = {*editing.OF_AN_EVENT, *self.errors} - {*self.changed_data}
        return [name for name in self.fields if name not in as_it_is]

    def save(self, by):
        editing.add(self.sample, self.changes(), by, name=self.its_name, once=self.once)
        number, record = self.sample.vial.number, self.sample.pk
        return f"Saved in vial {number}." if number else f"Saved as record {record}. {write_on(self.sample)}"


class NewBeetleForm(NewForm):
    """Another kind of beetle in the vial that `of` is in."""
    start = staticmethod(editing.new_beetle)
    ways_on = (("beetle", "Save, then another beetle"), ("like", "Save, then a vial like it"))

    @property
    def subject(self):
        """A beetle is as public as its vial."""
        return {"public": shown.how_public(self.vial)}

    def news(self, what, changed):
        return f"By now {shown.called(self.of)} is {self.subject[what]}, and that goes for this beetle too. Save again if that is right."


class NewVialForm(NewForm, VialForm):
    """A vial that is not here yet, with the first beetle in it. When it is `of` a sample, it is like the vial of that one."""
    start = staticmethod(editing.new_vial)
    sections = (*VialForm.sections, *BeetleForm.sections)
    gaps = ("country", "eventDate", "recordedBy", *NewForm.gaps)
    vials = ()   # there is nothing to choose: with another place or day it is another event
    itself = None   # so it is compared with the event of the other vial too
    ways_on = (("like", "Save, then one like it"), ("beetle", "Save, then another beetle in it"))

    @property
    def can_be_blank(self):
        """One like another has something to say already."""
        return self.of is not None

    @property
    def entries(self):
        return [self.its_name and self.its_name.taxon]

    def parts(self):
        """In one like another most of it is filled in already, so what is different comes first."""
        event, vial, *beetle = super().parts()
        return (*beetle, vial, event) if self.of else (event, vial, *beetle)

    def look_at_event(self, said, changed):
        """Many vials are from an event that is here already: no question, but save() says so."""

    def save(self, by):
        self.keep_the_place(by)
        said = super().save(by)
        if number := self.sample.vial.number:
            said = f"Saved as vial {number}." + (" Write this number on it." if self.cleaned_data.get("numbered") == editing.NEXT else "")
            said += where_it_belongs(self.sample.vial)
        others = self.sample.vial.event.vials.count() - 1
        if others and editing.OF_AN_EVENT & {*self.changed_data}:
            said += f" {others} other vial{'s have' if others > 1 else ' has'} the same collecting event."
        if twin := self.twin():   # that is right most of the time, so it is no question
            return format_html('{} The same is in <a href="{}" class="underline hit-area">{}</a> already.', said, links.page_of(twin), shown.called(twin))
        return said

    def twin(self):
        """A sample from the same collecting event that says the same: they may have entered this one twice."""
        said = self.sample.current
        its = said.name_id and Identification.objects.filter(
            is_current=True, name=said.name_id, sample__gone_since=None, sample__vial__event=self.sample.vial.event_id,
            sample__individualCount=self.sample.individualCount, sample__sex=self.sample.sex,
        ).exclude(sample=self.sample.pk).select_related("sample__vial").order_by("sample").first()
        return its and its.sample


class IdentificationForm(IdentifyingForm):
    """What somebody says that it is, who has looked at the beetle again."""
    edits = False
    sections = (("What it is", "scientificName identifiedBy dateIdentified identificationRemarks",
                 "verbatimIdentification typeStatus identificationReferences"),)
    help_after = "dateIdentified"
    if_again = "Save again if yours should count."
    NEEDED = {"scientificName": "Write what it is, or at least which genus.", "identifiedBy": "Write who says so."}

    def field_for(self, name):
        field = super().field_for(name)
        if name in self.NEEDED:
            field.required, field.error_messages["required"] = True, self.NEEDED[name]
        return field

    def now(self, name):
        return timezone.localdate().isoformat() if name == "dateIdentified" else ""

    def save(self, by):
        said = {name: self.cleaned_data[name] for name in self.fields}
        editing.identify_again(self.sample.pk, said, by, name=self.its_name)
        return "Saved."


def write_on(sample):
    """What belongs on the label of a pin or a slide, so that it can be found again."""
    return f"Write {links.for_a_photo((links.RECORD, sample.pk))} on its label."


def where_it_belongs(vial):
    """The box that a vial goes to, when that follows from the number that it has just got."""
    there = storage.places()
    box = there.with_number(vial.number)
    return f" It belongs in {box.way}." if box and box is there.where(vial.number, vial.storageLocation) else ""


def now_it_is_in(vial):
    return f"Now it is {f'in vial {vial.number}' if vial.number else 'not in a vial'}."


class MoveForm(WithAKey, SampleForm):
    """Which vial a beetle goes to. When there are more of its kind, some of them can go, to a record of their own."""
    edits = False
    gives_a_number = True
    button, done = "Move", "moved"
    if_right = "If that is the right one, press Move again."
    only_when = {"individualCount": ("which", "some"), "sex": ("which", "some"),
                 "number": ("numbered", "this"), "preparations": ("numbered", f"{editing.NEXT} none")}
    WHERE = {"this": "To another vial", editing.NEXT: "To a new vial, with the next free number"}

    @property
    def empty_when(self):
        """What was kept in ethanol is not any more. But what is on a pin already stays on one."""
        return {"preparations": "none"} if self.vial.number else {}

    @property
    def count(self):
        return self.sample.individualCount or 0

    @property
    def sections(self):
        which = "which individualCount" + (" sex" if self.sample.sex else "")
        return (*([("What goes", which)] if self.count > 1 else []), ("Where it goes", "numbered number preparations"))

    def field_for(self, name):
        if name == "which":
            return choice("Move", (("all", f"All {self.count}"), ("some", "Some of them")))
        if name == "numbered":
            out = "Out of the vial, to a pin or a slide" if self.vial.number else "To a pin or a slide of their own" if self.count > 1 else ""
            where = self.WHERE if self.vial.number else self.WHERE | {"this": "To a vial that is there already"}
            return choice("Move it" if self.count < 2 else "Where to", [*where.items(), *([("none", out)] if out else [])])
        if name == "number":
            return from_one("Number on the vial")
        if name == "individualCount":
            return from_one("How many", self.count, error_messages={"max_value": f"There are {self.count} in all."})
        field = super().field_for(name)
        if name == "sex":
            field.label = "Their sex"
        return field

    def now(self, name):
        return super().now(name) if name == "preparations" else None

    @property
    def some(self):
        """(how many, their sex) of the ones that go, when not all of them do."""
        said = self.cleaned_data
        return (said["individualCount"], said.get("sex", "")) if said.get("which") == "some" else None

    @property
    def subject(self):
        """The vial that it is in, and how many there are."""
        return {"vial": str(self.vial.pk), "many": f"{self.count} {self.sample.sex}"}

    def news(self, what, changed):
        if what == "vial":
            return f"It was moved in the meantime. {now_it_is_in(self.vial)}"
        if self.data.get("which") != "some":   # all of them are still all of them
            return None
        if self.count > 1:
            return f"By now there are {self.count} in all{self.sample.sex and f': {self.sample.sex}'}. If your number is still right, press Move again."
        return "By now this record does not say that there are several. Press Move again to move all of it."

    def meant(self, name):
        if name != "sex":
            return super().meant(name)
        many = self.cleaned_data.get("individualCount")   # it is not there when we cannot read it
        return ways_to_share(self.sample.sex, self.count, many) if many else []

    def clean(self):
        if before := self.made_already():
            many, left = before.individualCount, self.count
            self.stopped = " ".join(filter(None, (
                f"You have moved {many} of them already: now {'it is' if many == 1 else 'they are'} record {before.pk}"
                f"{f', in vial {before.vial.number}' if before.vial.number else ''}.",
                left and f"{left} {'is' if left == 1 else 'are'} left{self.sample.sex and f': {self.sample.sex}'}.",
                f"Press Move again to move {'it' if left == 1 else 'more of them'} too.")))
            self.seen["many"] = self.subject["many"]   # they know that now
        super().clean()

    def look(self, said, changed):
        super().look(said, changed)
        if said.get("individualCount") == self.count and (not said.get("sex") or share(self.sample.sex, self.count, self.count, said["sex"])):
            said["which"] = "all"   # who types that number means all of them
        if said.get("which") != "some":
            if said.get("numbered") == "none" and not self.vial.number:
                self.add_error("numbered", "It is not in a vial now.")
        elif "individualCount" in said:
            together = with_a_sex(said.get("sex", ""))
            if not said["individualCount"]:
                self.add_error("individualCount", "Type how many.")
            elif "sex" in said and not share(self.sample.sex, self.count, *self.some):
                self.add_error("sex", f"Which ones? There are {self.sample.sex}.")
            elif together > said["individualCount"]:
                self.add_error("sex", f"“{said['sex']}” makes {together}.")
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
        yield format_html("In vial {}: {}", to.number, listed(beetles_in(to).values()) or "nothing")   # nothing comes after it: a name can end with a full stop
        if to.event_id != self.vial.event_id:
            about = ", ".join(filter(None, (shown.place(to.event), shown.day(to.event.eventDate), to.event.recordedBy)))
            yield f"It is from another collecting event: {about or 'nothing is written down about it'}"
        if (becomes := shown.how_public(to)) != (now := shown.how_public(self.vial)):
            yield f"This beetle will be {becomes}, like that vial. Now it is {now}."

    def save(self, by):
        said, before = self.cleaned_data, self.sample
        to = {"this": said["number"], editing.NEXT: editing.NEXT, "none": None}[said["numbered"]]
        self.sample = editing.move(before.pk, to, by, preparations=said["preparations"], some=self.some, once=self.once)
        moved = f"Moved to vial {self.sample.vial.number}." if to else f"Moved. {write_on(self.sample)}"
        if to == editing.NEXT:
            moved += f" Write this number on it.{where_it_belongs(self.sample.vial)}"
        if self.some:
            left = before.individualCount - self.some[0]
            moved += f" {left} {'is' if left == 1 else 'are'} still in {shown.called(before)}."
            is_with_both = before.sex if how_many_of_each(before.sex) is None else ""   # "2 f, 1 m?"
            if check := [label for label, text in (("sex", re.search(r"\d", is_with_both)), ("life stage", re.search(r"\d", before.lifeStage)),
                                                   ("type status", before.current and before.current.typeStatus)) if text]:
                moved += f" Please look whether the {get_text_list(check, 'and')} {'is' if len(check) == 1 else 'are'} right for both."
        return moved


class RemoveForm(SampleForm):
    """Why a sample is taken out."""
    edits = can_wait = False
    subject = {}
    button, done = "Remove", "removed"
    sections = (("Reason", "why"),)

    def field_for(self, name):
        return Text(label="Why it is removed", error_messages={"required": "Write why it is removed."}, widget=forms.TextInput(
            {"class": ONE_LINE, "autocomplete": "off", "placeholder": "For example: entered twice"}))

    def now(self, name):
        return ""

    def save(self, by):
        editing.remove(self.sample.pk, self.cleaned_data["why"], by)
        return "Removed."
