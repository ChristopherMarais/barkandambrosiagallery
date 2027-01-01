# The lab's samples

The **Samples** section is the lab's sample database inside the gallery (issue #898): what is in each vial, and where,
when and by whom it was collected. The samples are not public. Only people a superuser picks can see the section.

## Who sees what

| Switch (Account, Permissions) | What it gives |
|---|---|
| Browse samples | The section, with the samples that are public |
| See private samples | Also the samples that are not public, the lab notes, and where all samples are kept. Includes browsing |
| Download samples | What a search finds as a table for Excel. Includes seeing private samples, because it has all that is said about them |
| Edit samples | Correct, identify again and remove samples, and from the switch day on also add and move them. Update the places where they are kept. Includes seeing private samples |
| Edit many samples | Add or edit many of them at once with a table, or with one new value for all that a search finds, and undo that. Includes editing and downloading samples |
| Decide names | The page Names: say once which of our species a name of the lab is, for all samples with it. Shows the names of private samples too, and how many there are, but not those samples. Comes with none of the others, and none of them comes with it |
| Load samples | Load a copy of the lab's database, and take all samples out as a file. Includes downloading and seeing private samples, because those files have all of them |
| See downloads | Who downloaded samples, when, and what they searched for. Not the samples themselves. Comes with none of the others, and none of them comes with it |

- At first Samples can be for one superuser alone, until somebody opens it to all of them on Account, Permissions
  ([access.md](access.md), "Samples for one superuser at first").
- Only a superuser can give these, one person at a time. They cannot be opened to every account, and an access request
  cannot give them.
- Taking a switch away from somebody takes away what includes it: without browsing there are no private samples either, and without
  editing or downloading nobody edits many samples at once.
- Somebody without "See private samples" gets no hint that there are more: a private sample is left out of lists,
  searches, links and numbers. The list tells them that they see the samples that are public and whom to ask for the others, whether
  there are any or not.
- The one exception is the page Names. What somebody decides there counts for all samples with a name, so people with "Decide names"
  get all names and how many samples have each. Nothing else about a private sample is on that page.
- A vial is public from a certain day, or not at all. The beetles in it are as public as the vial. One that was removed, here
  or at the lab, is never public.
- The backups of the database, one every night, have all samples in them, the private ones and the lab notes too. Whoever can
  open the folder with the backups can read those. How to bring back only the samples: `docs/backups.md`.

In the code: whatever shows samples starts at `visible_samples(user)` in `beetlesgallery/lab/visible.py`.

How a page works stands behind its info button and not on the page itself: `{% info "How Names works" %}` in
`lab/templatetags/lab_info.py`, for the tips that this person can use. On the page is only what somebody has to know there.

## Finding samples

**Samples** opens the list: one row for each kind of beetle in a vial, newest vial first, 50 a page, with how many there are
and of which sex under the species. A species of our species list links to its page in the gallery. A name that is not in the
list is shown as it was given, marked "not in our list".

- **The search box.** A number finds the vial with that number and the record with that number, the vial first.
  `vial 12` means only the vial, `UFFE 12` only the record. When no vial that they may see has the number, the list says so
  first, and in which vial the record with it is. When the number can be a year too, a link leads to the samples of that year. It says
  how many they are when nothing has that number.
  Several numbers (`12, 13` or `vials 12, 13`) find all of them, and the list says which ones are not there. A vial that was
  looked for by its number opens at the top of its page, and the row of another list at its beetle, with a line around it.
- **Words.** Otherwise every word has to be found somewhere: the name (ours, and as given or on the label), tribe, subfamily, country,
  state, county, place, collectors, host, project, field number, remarks, and field notes. With "See private samples" also
  the lab notes. It looks for the first 20 words; commas between them do not matter. `X. affinis` is every *affinis* of a genus
  that begins with X. When nothing is found, a word that is nowhere in what the filters offer is most likely a typing mistake: the page
  then asks "Did you mean ...?", when that does find something.
- **A species with its author** ("Fictus minor (Nobody, 1900)", as the list shows it) finds all samples of the species: the author and the
  year of a species in our list are left out when they stand behind its name. A year that is not the one of the species is when something was
  collected.
- **A country** in the search box finds its samples by all of its names, "USA" also those from the "United States". A short one like that
  has to be a word of its own, and is not looked for inside other words.
- **A day in the search box.** A day, a month, a year or a time from one to another among the words ("7 Jun 2017",
  `6/14/2017`, `June 2017`, `2017`) finds what was collected then. It is the longest run of words that reads as one. When it
  can be two days (`6/7/2017`), both count, and the list says so. A sample of which only the month is known is found by the
  month and not by a day (the filters below count it). A day in a note is found the way it is written there. The end of a name can look
  like a month ("Costa del Mar 2019"): then that place in 2019 is found too.
- **Filters.** Subfamily, tribe, genus and species of our list, "Not in our species list" or "Not identified", country,
  state, collector, host, project, how it was collected, kept in, collected from and until (written like in the forms; a
  sample counts when its own period overlaps, and a day that cannot be read gives the reason, no list and no file), with
  images here or without, and with "See private samples" "Public": not public, or not yet but from a later day
  (`?private=1`, `?private=later`), "Kept at" (`?storage=Box+13`, see "Storage"), and only the removed ones. With "Edit samples" "Only what I entered or updated"
  (`?mine=1`), and from the page of an uploaded table what it added or updated (`?table=12`). What they offer is only what the person may see. The name of a species in our list finds that species with its
  subspecies, and not another one that begins the same; a part of a name finds everything with those letters.
- **Countries and states** have more than one name: "Papua New Guinea" and "PNG", "Jiwaka" and "Jiwaka Province". Each is in its filter
  once, the way that most samples have it, and finds all of them (`written.meaning`).
- **One collecting event.** `?event=123` shows all samples of the event that record 123 is from. It goes by a record, not
  by the event's own number, because that number can be the one of a private record.
- **One place.** `?place=Old+Mill` shows all samples from exactly this place, whatever its capitals and spaces. The place on the page
  of a vial leads there, together with its state and country.
- **One name of the lab.** `?name=12` shows all samples with that name of the lab's own list. The numbers of samples in
  Samples, Names are links to it, for who may see those samples: "12 samples, 3 public" leads to the three.
- **Order.** Newest or oldest vial, species, collected latest, country, and with "See private samples" "Updated last": by
  the latest save here of the beetle or its vial.
- The search and the filters are in the address, so a list can be bookmarked or sent to somebody.

**The page of a vial** (`/samples/vial/<number>/`) shows, from the top: where, when and by whom it was collected, how many
samples are in it, each of them with what it is said to be and was said to be before, the collecting event, the other vials
from that event and the vial's own fields. People with "See private samples" also get where a beetle was before ("Was in
vial 5", "Taken from record 12"), the "Updates", at the lab and here, and "As the lab wrote it", the lab's own row as it last
came. What came with a copy of the lab's database has the day on which the copy was loaded, not the lab's own time.
The link at the top leads back to the list that somebody came from, with its search, filters, order and page. A script takes them from the
address of the page before, and the browser keeps them while somebody goes on to other vials or edits one.
`/samples/record/<number>/` is the address of one record: it goes to the record on its vial's page, and shows it by itself
when it is not in a vial with a number.

How values are written (dates, places) is in one place, `lab/shown.py`, and the names of species in
`lab/templatetags/lab_names.py`. The search and the filters are in `lab/browse.py`. Lab notes, from when a vial is public, the
updates, the lab's row and "Related samples" (which names other records) are only for people with "See private samples".

## Samples and images

The specimen ID of an image can be a number of the lab: `Vial_12` is what is in vial 12, `UFFE 345` is record 345. Only a
whole match counts. Capitals and zeros in front make no difference, and between the word and the number can be a space, an
underscore, a colon or nothing. `Vial_12a` is not a number of the lab. The two are put together when somebody opens a page,
so nothing is stored.

- **On the page of an image:** the block "Sample", with the vial (or the record, and the vial that it is in), the species at the lab,
  where, when and by whom it was collected, and the host. When a vial has several kinds of beetles, the one of the image comes first
  and the others are under "Also in this vial". When the lab has something else, the block starts with that.
- **On the page of a vial or a record:** its images. The first 24, and the rest after "and ... more". Under an image of a species that is
  none of its beetles stands "The lab has another species".
- **In the list of samples:** a small picture with the number of images, which goes to them, and the filter "With images
  here" (`?images=yes` or `?images=no`). An image of a vial counts for each beetle in it.
- **Samples, Compare:** the beetles that are something else on the other side, one row for each specimen ID. Nothing can be
  changed there.

| List | In the gallery | At the lab |
|---|---|---|
| Different | A species | Another species, or only a group that this species is not in |
| Only at the lab | No name, or only a group | A species |
| Only here | A species | No name, only a group that this species is in, or a name that is not in our list |

Both sides hold entries of our species list, so there is nothing to look up. A species and its subspecies are the same. A
vial with several beetles agrees when one of them has our species. As long as one of them can still be the beetle of the image,
it is not "Different" but "Only here". A name that waits for a decision in Samples, Names counts as not in our list: once
somebody has decided, its rows are right by themselves.

Who sees it:

- Only people with "Browse samples". For everybody else the page of an image is what it was, without a question to the
  database. For the people who do see samples no cache on the way may keep that page (`Cache-Control: no-store`).
- A private sample is not in a block, a row or a number for somebody without "See private samples", and it is not compared.
- Only images that the person may open in the gallery are shown and counted. Without that there is no filter either.
- A sample that was removed is not compared, and not shown on the page of an image.

In the code: `lab/links.py`, `lab/compare_views.py` and `lab/templatetags/lab_links.py`. The images are found by an index that
the gallery already had, so this stays quick with many images.

## Links to the rest of the website

From the samples to the gallery:

- **A species** leads to its page in the Taxonomy Browser, everywhere. On the page of a vial its subfamily, tribe and genus are
  under its name, each a link, with the number of images and of samples there are of that species. An entry of our list
  without genus and species has no link to images.
- **Place, state, country, "how it was collected" and project** on the page of a vial lead to the samples with the same. **Collector
  and host** lead to those that have this text in theirs: a short name is also part of longer ones.
- **A list about one species or group** starts with "More about ...": to the Taxonomy Browser and to its images.
- **The box with the species** in the forms, and everything here opens beside the form. "More about ..." is about the species or group in
  the box, also while somebody types it: its page in the Taxonomy Browser, its images and its samples. "Not sure?" has IBBI-AI, the
  identification key, the Taxonomy Browser, and the images of the vial (or of the record, when it is in no vial). When only the group
  is known, the key and the Taxonomy Browser start there. IBBI-AI opens with "Don't keep my image" ticked (`?keep_image=0`), because
  the photo can be of a sample that is not public.
- **Samples, Names:** each suggested species can be looked at in the Taxonomy Browser first. It decides with its button
  "It is this one", and "Undo" stands beside who decided and when.
- **Images of a vial:** who may upload images or edit samples reads there which specimen ID a photo needs to appear, and where they can
  type it: in the table for an upload, or in Annotate.

From the gallery to the samples, only for people with "Browse samples":

- **Taxonomy Browser:** the page of a species or a group says how many samples there are, from when to when, and how many from
  each country, right under its images. Not where facts are edited, and not for a subtribe, because the list has no filter for it.
- **Images, Image browser:** a specimen ID that is the number of a sample leads to it.
- **Images, Multi-validate:** "At the lab", with what the lab says the beetle is. In the colour of a warning when that is
  another species.
- **Images, Annotate:** what a specimen ID is at the lab, also while somebody types it (`/samples/of/?specimen=Vial_12`). With
  "See private samples" it also says when a vial is empty or a record was removed.

A number on a link is the number of what is behind it, counted in the same way. A link is only there for who may open what is
behind it, and a private sample leaves no trace in the pages of somebody without "See private samples". No cache on the way
may keep a page of the gallery that can hold a sample (`no_cache_with_samples` in `beetles_app/areas.py`).

In the code: `lab/elsewhere.py` for what the gallery has about a species, `lab/templatetags/lab_links.py` for what its pages say
about samples.

## Editing samples

What is written about a sample can be corrected here at any time. New samples are entered at the lab's own site until the **switch
day**. Before that day nobody can add or move a sample here, or give a vial another number, so that no number is used twice. What was
edited here stays when a copy of the lab's database is loaded: see "When both sides were edited".

A superuser decides when the switch day is, in Samples, Data, "Switch day". From that moment on, no copy of the lab's database is loaded
any more, samples are entered here, and new numbers go on from those of the lab. It can be undone as long as nobody has added or moved a
sample here, or given a vial another number.

People with "Edit samples" have these buttons on the page of a vial:

| Button | What it is for |
|---|---|
| Edit, under "Collecting event" and "This vial" | Where, when and by whom it was collected, how it is kept, and whether it is public |
| Edit, under a beetle | To correct what is written about it: the species, who said so, how many, sex, life stage |
| Identify again | Somebody looked at the beetle again. That counts from now on. What it was said to be before stays in the same card, under "Before" |

- **One event, many vials.** What is said about a collecting event is the same for all vials from it, so a change is for all of
  them, unless somebody chooses "Only this one". That vial then gets an event of its own. When a correction makes two events the
  same, and it is known where and when it was and who collected, they become one. The page asks about that first: from then on a
  change is for the vials of both, and a typing mistake can look like this too.
- **Typing less.** Where people write the same things again and again, the page offers what was written before, and a text that
  differs only in capitals, spaces and dots gets the way it was written before (`written.py`). What means the same is offered once, the
  way that most people wrote it, and what is most likely a typing mistake, or a doubt ("Doe?"), is not offered. A state of the United
  States or Australia is written in full ("FL" becomes "Florida"), and "2 males & 1 female" becomes "1 f, 2 m".
- **A place that is here already.** When only one has this name, its country, state and county are filled in as soon as somebody goes on
  to another box, if those are still empty and in view. The page says so, and "Empty these again" takes them back. Tried with all
  records of the lab, that is right in 99 of 100. Of several places with one name, and for the coordinates, it takes a click;
  coordinates that are filled in stay. When the place becomes another one, all that came along with it goes, also after the page came
  back with questions. What somebody changes or empties stays as they left it, and who presses Save saves what they see. When a question is
  about one of these boxes, the page offers the place again, and one click puts all of them right.
- **Species.** While somebody types, the page offers entries of our list: first those that begin with these letters, and of those what
  most samples are. "X. ferr" is every species of a genus with X that begins with "ferr". The number of beetles and the sex come right
  after the species, because they are asked for each time.
- **Names stay what people typed.** No browser and no phone corrects the spelling, in the forms and in the search. In notes and remarks it
  may. Several people have ";" in between, and who pastes them from several cells or lines of a table gets that by itself.
- **Dates, coordinates and numbers.** 14 Jun 2017, June 2017, 2017, 14-28 Jun 2017, 14.vi.2017 or 6/14/2017. "6/7/2017" is in June for
  some and in July for others, so the page offers both. Coordinates are 29.6516, -82.3248, or N 29.65 W 82.32, or
  29°39'06"N 82°19'29"W. For "about 20" the page offers 20, for "1.000" 1000 (a thousand in many countries), and for an elevation of
  "650 ft" 198, in metres. For "20 Dec" it offers the last one there was, with its year. "Unknown", "n/a" or "?" is the same as an empty
  box.
- **A species with a typing error** is found too, also when it is only half typed ("Xylborus aff"). The page says that nothing was
  found, and what is written almost like it. That was tried with one typing error in 800 of our names: 99 in 100 were found.
- **Nothing gets lost.** Enter goes to the next box, and Ctrl and Enter saves. The bar with the buttons is always in
  view, and lists what still needs an answer. Before a form is sent, the page asks whether the site is there and whether the person is
  still logged in (`/samples/ready/`). As soon as a suggestion does not come because they are not, the page says that too. Who logs in
  again in another tab can go on where they were.
- **Questions.** What looks like a mistake is not saved yet. The page says what it is, and what it could be instead. What it offers
  only comes in the box when somebody takes it. To save again is the answer that all is right, so nothing else saves, and a question
  that was not in view yet is shown first. The questions are about:
  - a word that is almost the same as one that was written at least three times: "Stockhlom". Each of them is asked about once. With
    another number ("Plot 2") or another point of the compass in it ("South Carolina") it is another word;
  - a person who is mostly written another way ("Jane Doe" or "J. Doe" for "Doe, Jane"), and several people without ";" in between
    ("Jane Doe, Rick Roe" or "Doe, Jane / Roe, Rick");
  - a country that is written another way here, or that we do not know;
  - coordinates that would fit the other places in the country with another sign or the other way round, or that are more than 25
    degrees from the country. Where a country is, the time zone database says (`tzdata`, where the names of the countries come from
    too): it has a city for each time zone;
  - a place that was always in another county, state or country so far, a state that was always in another country, or a county that was
    always in another state. The question stands at what nobody changed: most new vials are made like the last one, and then something of
    the last place can stay behind;
  - coordinates or an elevation that are still the same as for the place that was there before;
  - coordinates that are more than 10 km from where this place was so far, or more than 300 km from everything else in the state;
  - the number of a vial that is on images already, when all of these show another species than what is in the vial;
  - a project that is not there yet;
  - a species name that is not in our list, or of which only the genus is, and two names in one box. A name that waits for a decision
    already is only asked about when there is something in our list that it can be;
  - a beetle that was identified before it was collected, more females and males than beetles, a sex that we cannot read, and more than
    500 beetles of one kind in a vial.

  An answer is to that one question: when it became another one, because of what somebody else saved, the page asks again. Which
  questions there are, and how strict they are, was tried with all records of the lab: each has to be right most of the time, or
  people stop to read them.
- **Who can read it.** Nothing becomes public without a word. The page of a vial or a beetle that is not public says so, and the lab
  notes say who can read them. When several vials are from the event, the page says which one is public: everybody can read there what
  somebody writes about the event. When any of this became more public than it was when the page was opened, the page says that before it
  saves.
- **Public from a later day.** That day is after today. An older one is a typing mistake, and would make the vial public at once.
- **Two people at once.** Only the fields that somebody changed are saved, so two people can work on the same vial. When both
  changed the same field, the second one is told what it says now, and decides. The page also says so before it saves when somebody
  identified the beetle again, when other vials are from the event by now, or when another beetle came into a vial that is made
  public, and what is typed is about that. All other fields say what is there now when the page comes back, and who changes their mind
  then changes that. To look at what somebody typed and to save it is one step, and nobody else saves anything in between.
- **How many** is at least 1, or empty when nobody counted them. That none is left goes in the remarks. A 0 that came from the lab
  stays, and says the same as empty.
- **Back in the browser** shows what is there now, and not what somebody chose before (`autocomplete="off"` on the form). A page that
  the browser kept as it was when they saved is fetched again, and a page that came back with questions is never sent once more.
- **After saving**, the page of the vial says what happened. When there are more beetles in it, "Show it" goes to the one that it is about.
- **Names.** What somebody types is looked up in the same way as a name of the lab (see below). A name that is not in our list stays
  as it was typed, and waits in Samples, Names until somebody decides.
- **A mistake that is there more than once.** Who corrects a place, or the country, state or county of it, then reads how many vials of
  other events from there still say what this one said before, with a link to them. Nothing else changes by itself.
- **What nobody touched stays as it is**, also when it is something from the lab that nobody could type here.
- **Updates.** Every save is written down: who, when, and what each field was before. When an account is deleted, the name stays there
  (and beside the tables, the decisions about names, the switch day and the downloads). It is the name that the site shows: of a username
  that is an email address only the part before the @. In the code that is `TheirName` in `models.py`; a test fails when a table has an
  account without one. Nobody can edit or delete what was written down: see "Locked history".

In the code: `forms.py` looks at what people type, `places.py` knows where places are, `editing.py` saves it, and `shown.py` reads
dates and coordinates. A new field of a table goes in one of the forms; a test fails when it is in none.

### Adding samples

From the switch day on, the same people have "Add a vial" in Samples, Browse, and on the page of a vial "Add a beetle" (another kind in
the same vial) and "Add a vial like this". The forms are the ones for editing, with the same questions about what looks like a mistake.

- **One like this.** It is from the same collecting event, and what nearly all vials from one event have in common is filled in: the
  project, the host, how and where it is kept, who it belongs to, whether it is public, and who identified it and when. The species,
  the number of beetles, the field number, the remarks and the lab notes are not: nobody would notice a wrong one that came along by
  itself. As soon as something about the collecting event is changed, the new vial is from another event.
- **What comes next.** "Save, then one like it" goes on with the next vial, and "Save, then another beetle" with the next kind of
  beetle in the same one. From the last beetle of a vial, "Save, then a vial like it" goes on with the next vial.
- **What the page shows is what is saved**, also when somebody changed the other vial in the meantime. Only the collecting event is
  shared: a correction there is right for both.
- **An event that is here already.** When all that is typed about it says exactly the same, the new vial is from that event, and the
  page says how many others are.
- **Numbers.** A new vial gets the next free number, or the number that is on it already, or none: then it is a pin or a slide. No two
  vials have the same number. The number of a vial that became a pin or a slide is not given to another one, because it is still on a
  label somewhere, and images can have it. The page asks about such a number, and about one that is more than 100 above the highest.
  The number that the vial itself has now does not count for that: it can be a typing mistake. A number that is on an image already is
  not given out as the next one: a vial with that number is somewhere, and was not entered yet.
- **Gaps.** Nothing has to be filled in, but the page asks once when the country, the day, the collector, the species or the number of
  beetles is still empty. This is the moment that somebody knows. A form that is still empty altogether is not saved.
- **The same once more.** Two vials from one event often say exactly the same, so that is no question. But the page says which other one
  it is after it has saved, for who entered a vial twice.
- **Not public** until somebody says so, unless it is like a vial that is public. Another beetle in a vial is as public as the vial:
  the page says so, and says it again before it saves when that changed in the meantime.
- **Sent twice, added once.** Every form has a key, and `lab_update.once` keeps it. That it is saved already is the first thing that
  the page says then, before anything else that could be wrong.

For many new samples in one go, see "A table with new samples" below.

In the code: `new_vial`, `new_beetle` and `add` in `editing.py`, and `NewForm` in `forms.py`.

### Moving and removing samples

The same people have "Remove" on the page of a vial, under "More" of a beetle, and from the switch day on also "Move to another vial or a
pin".

- **Move.** To a vial that is there, to a new one with the next free number, or out of the vial, to a pin or a slide. Of a vial that
  is there, the page first says what is in it and what becomes different for this beetle: another collecting event, and whether it
  will be public, now or from a later day. A new vial gets all that is said about the old one; only how it is kept is asked for. For a
  pin or a slide that starts empty: it is not in ethanol any more.
- **Some of them.** One record can be about several beetles. When not all of them go, the page asks how many, and of which sex (when that is
  the number of all of them, the whole record goes). Those get
  a record of their own with all that is known about them, also what they were said to be before. The old record has fewer beetles then,
  and the updates of both say what happened. The page names what can be wrong for one of the two now: a sex or a life stage with numbers
  in it that nobody can divide ("2 f, 1 m?"), or a type status. Sent twice, they go once: the page then says which record they are.
- **Images.** The beetle keeps its record number, so images with that number go along. When only some of them go, those images stay with
  the ones that keep the number. Images with the number of the vial do not go along,
  and the page says how many those are.
- **An empty vial** keeps its number, and its updates say where the beetles went. Its page is for people with "See private samples".
  Of a pin or a slide without a beetle nothing is left: what was written about it is with the beetle.
- **Remove.** For one that was entered twice, or is lost. The page asks for the reason. After that it is in no list, number, file or
  comparison, but it keeps its numbers, so that nothing else ever gets them.
- **Finding it again.** Only people with "See private samples" can: at the bottom of the page of its vial, and with the filter "Only
  removed" in Samples, Browse. "Put back" makes it what it was, as public as its vial is now, and the page says so. What the lab
  removed before the switch day is there too.
- **While somebody has a page open for it.** When the beetle was removed in the meantime, the page says so before it saves anything,
  and all that they typed is still there. When it was moved, that goes for a page about the vial (to edit it, to add a beetle to it, or
  to add a vial like it): it stays about that vial, wherever the beetle is now, and says which one to open again. What is typed about
  the beetle itself goes along with it. When the table that a sample came with was undone, the sample is gone. Then nothing can be saved,
  and the page has all that they typed, to copy it.

In the code: `move`, `remove` and `put_back` in `editing.py`, and `MoveForm` and `RemoveForm` in `forms.py`. `visible_samples` leaves
the removed ones out, unless a page asks for them: `visible_samples(user, removed=True)`.

### Many samples at once

People with "Edit many samples" have three ways to do this. The two for samples that are here already work before the switch day too:

| Way | Where | What it does |
|---|---|---|
| A table with new samples | Samples, Data, "Add many samples", from the switch day on | Each row adds one kind of beetle: in a new vial, in one that is here already, or on a pin |
| A table with edits | Samples, Browse, "Download", and then Samples, Data, "Edit many samples" | Each sample gets what the table says about it, after somebody has edited that in Excel |
| One new value for all | Samples, Browse, "Edit all", after a search or a filter | One field gets the same new value in all samples of the list, or is emptied |

First the page says what would be added or updated. Nothing is saved before somebody presses Save there, and "Undo" takes it back.
For both kinds of tables:

- **Which columns.** Those that nobody needs can go, and their order does not matter. A column is known by its name in the download, by
  what the field is called on the pages, and by its name at the lab. What is not used is listed: columns that there are not, and what is
  written in columns that are only to read, such as `taxonID` or `enteredBy`.
- **Which files.** `.xlsx`, `.csv` or another text with a tab or a semicolon between the cells, also zipped, and up to 50 000 rows.
- **What people see in Excel is not always what is in the file.** Merged cells are refused, because only the first of them says something.
  So is a row with more cells than there are headings (in a `.csv`, a text with a comma needs quotation marks), and a ditto mark. Hidden
  rows are read like all others, other sheets are not, and an old `.csv` does not say how its letters are written: then the page says how
  it was read. Letters that nobody can see, such as a soft hyphen, are left out.
- **A vial has one of everything.** What is said about a vial or its collecting event goes for every beetle in it, so one row that says
  it is enough. Two rows that say different things about it are a mistake.
- **Mistakes.** The forms look at every value as if somebody had typed it there. What a form refuses stops the whole table, and the page
  says in which rows that is and what it could be instead, for all mistakes at once. Only a table that cannot be read as it is, such as one
  with two columns about the same, says that first.
- **Worth a look.** What a form would only ask about is saved as it is, and listed. So is what looks wrong next to the other rows: a
  name that most of them write another way, or a value that goes up by one from row to row, because Excel does that when somebody drags
  a cell down.

Checking and saving run in the background, like loading a copy. For a few hundred samples each takes a few seconds, for all samples of the
lab half a minute to two minutes. Nobody else can save a sample just then. Of each person one table of each kind at a time waits to be
saved.

Everybody with this switch can open all tables, and undo them. Data lists the ones that wait and the last 20, and the "Updates" of a vial
lead to the table that something came with, however old that is.

In the code: `tables.py` finds what is different and saves it, and `adding.py` does that for new samples. `sheets.py` reads the files,
`cells.py` knows the columns, `judging.py` lets the forms look at the values, `noticing.py` looks at the rows next to each other, and
`undoing.py` takes a table back. Each update knows the table that it came from (`lab_update.load`).

#### A table with edits

- **Which rows.** Each row is one sample, by its record number (`catalogNumber`), or when that column is not there, by its vial number.
  Rows that nobody needs can go. The number of a vial is not edited in a table: that is "Move".
- **Only what is different counts.** A cell that still says what is here changes nothing, also when Excel has turned it round (a day, a
  number, TRUE). Nor does an empty cell: `CLEAR`, in capitals, empties a field. "clear" is a word like any other: a sky can be clear.
- **Other vials from the same event.** The page asks whether they get what is new about it too, or the vials in the table get an event of
  their own.
- **A corrected name, or identified again.** When only the name is new, it is a correction. When `identifiedBy` or `dateIdentified` is
  new too, somebody looked at the beetle again: then the identification before stays, as with "Identify again".
- **What somebody else has updated since.** `downloadedOn` says when the table was made. What another person has updated in a field after
  that stays, and the page lists what the table says there. Without that column nobody can tell, and the page says so.
- **Undo** gives each field what it said before, as long as it still says what the table made of it. What somebody has updated since stays,
  and is listed.

#### A table with new samples

The window has an empty table for Excel. Its columns are in the order of the forms, first those that people often fill in, and beside each
cell stands what to write in it. Texts stay the way somebody types them there: "1-2" does not become a day.

`vialNumber` says where a beetle goes:

| In the cell | Where |
|---|---|
| Nothing, "new", "next" or "new tube" | In a new vial, with the next free number. Each such row is a vial of its own |
| "new 1", "new A" or "new trap 3" | In the same new vial as the other rows that say so |
| 4711 | In the vial with that number. When it is not here yet, it is a new one |
| "pin", "slide" or "none" | On a pin or a slide, without a number. Each such row is one of its own |

- **Numbers** are given when the table is saved, in the order of the rows, because somebody else can add a vial after the check. The page
  has them then, and "Open in Browse" shows the new samples (`?table=12`), also to download and print. "new 41" is not a number: the page
  asks to look at it when it could be meant as one, because it is above the highest so far.
- **A vial that is here already** gets another beetle. Whatever else a row says about that vial has to be the same as here: to correct it
  is an edit.
- **What is still empty**, such as the country or the day, is listed under "Worth a look", like the form asks for it. Who a new vial belongs
  to is filled in the way that most vials here have it, unless the table says it. `CLEAR` leaves that empty.
- **The same file again.** People go on with the file of last week, with new rows at the end. Rows that are here already are left out, also
  after somebody has written the numbers of the vials into them, or corrected or removed such a sample here. To add one all the same, write a
  remark in it.
- **A corrected file.** When new rows are nearly the same as those of a table that is saved already, the page asks whether they are new
  samples. If not, what is wrong would stay next to what is right: undo the earlier table first, or correct those samples. It compares them
  with the table that other rows of the file are from, and with those of the last 30 days that have the same name ("catches (1)" and
  "catches_v2" are "catches" too) or that the same person uploaded. For the last of these, 8 in 10 rows have to be alike: next week's
  catches from the same traps look much like those of this week.
- **Undo** takes the samples out again, with all that is said about them. Who added them and who took them out stays written down. Their
  numbers are not given to other vials, because they can be
  written on the vials by now. The page says which ones that are: who writes them into the corrected table gets the same ones again.
- **What somebody has updated since** stays when the table is undone, with all that is in the same new vial, and the table stays saved. Its
  page has a button to remove those samples as well. That is the usual "Remove", so each of them can be put back.
- **The lab's old site.** When a file for it was loaded there before a table is undone, the samples have to be deleted there by hand.

Every new sample keeps the key of its row (`lab_update.once`), made of all that the row says. That is how the same row is known again.

## Storage

Where vials and pins are kept. People make a list of places themselves, as exact as they know them, and a vial is in the box that has its
number. People with "See private samples" see the page **Storage**, and people with "Edit samples" update it.

- **A place** is a room, a freezer, a box or a museum. It can be in another one: `Lab > Freezer 2 > Box 13`. Two places in the same one cannot
  have the same name.
- **Vials by number.** A box can have the vials 1201 to 1300, or single ones like 1201, 1305 and 1410, and every vial with such a number is
  there. Nobody has to write that on each of them. No number is in two places: the database itself sees to that. When somebody gives a
  number to another place, the page says where it is now, and it goes along when they save again.
- **One vial somewhere else.** What a vial says itself, under "Kept at" in its own form, counts before its number. When it only says the
  room or the building that the box is in, it is in the box.
- **"Kept at" is still a text**, with the whole way to the place. So it goes into every file and comes back with it, and loading a copy, the
  tables and Undo know it like every other field. In a form and in a table the end of the way is enough, when only one place ends like that.
  Who types a place that is not on the list puts it there by saving it. Before that the page asks, and offers the one that has nearly the
  same name.
- **Another name.** When a place is renamed, or goes into another one, every vial that says it is there says the new way from then on.
- **Two names for one place**, as the lab's data has for some museums: edit one of them, and give it the name of the other. The page asks, and
  then they are one place. That goes for a place with nothing in it.
- **Not on the list yet** is what vials say that is no place here, for example after a copy of the lab's database was loaded. "Add" puts it on
  the list. Nothing comes there by itself, because some of it is a day or a remark.
- **Many at once.** A line for each place, `Box 13: 1201 to 1300`, or the cells of a table in Excel. `Box 1 to 200: 1 to 20000` makes 200
  boxes with 100 vials each. First the page says what it would add.
- **Removing** a place also removes the ones in it. The samples stay, and so does what the vials say themselves.

The search on the page finds places by their names, and says for the number of a vial where that is. The page of a box shows its vials, the
numbers that no vial has yet, and the vials with one of its numbers that are somewhere else. It also offers to add the next box, with the
next numbers. In Browse the filter "Kept at" finds all that is at a place or in something in it, and "No place yet" the rest. On the page of
a vial each step of the way is a link. The table for Excel has the column `storagePlace` with where each vial is, also when only its number
says that. It is there to read: `storageLocation` is the column to edit.

Who sees only the public samples sees what a public vial says itself, and nothing of the list. The number of a vial would else tell them
where it is.

In the code: `storage.py` knows the list and where each vial is, and `storage_forms.py` and `storage_views.py` are the pages. What happens to
a place is in `lab_update`, like the updates of samples.

## Loading a copy of the lab's database

Until the switch day (see above) the samples come from the lab's own database. Samples, Data, "Load samples" takes a copy of it, up to
95 MB: a dump of the old site's database (`.sql`, the way mysqldump, MariaDB or phpMyAdmin write one), or an SQLite file. Both can be
zipped (`.zip` or `.gz`).

1. **Choose the file.** Only our tables and columns are taken out of it. The lab's passwords and email addresses are not
   copied, and the file itself is not kept: it is in memory while it comes in, never on the disk. A dump is read and never run
   (`dump.py`), and one that ends halfway is refused.
2. **Look at the check.** For every table: how many rows are new, updated, gone or back, and which fields are updated in
   how many samples. Below that: how many samples get an entry of our species list, and how many names somebody has to
   decide about. Nothing is loaded yet. There is a warning when the file is older than the samples here, when more than
   1 in 100 samples are missing from it, when more than 1 in 5 would be updated, and when the lab has a new column.
3. **Answer the questions**, when the lab and somebody here have updated the same field (see "When both sides were edited").
4. **Load or discard it.** Loading does all of it or nothing. It compares again, in case something was updated in between.

A new file takes the place of one that is still waiting for an answer.

- The two steps run in the background, in the heavy queue (`tasks.py`), and take about half a minute each. While one is
  busy its page says "Loading" and opens the result by itself. After 15 minutes it offers to discard it: then the server is busy,
  or the worker was stopped halfway. Stopped halfway means that nothing was loaded.
- Every load makes all samples again, and Postgres keeps the room that the old ones took. So right after it the tables are made
  small again (`tidy_up()` in `tasks.py`), and a page that needs one of them just then waits a moment. While somebody takes samples
  out, which can take longer than that, the room stays until the next load.
- On the staging site a copy can only be loaded when its password is not public. Else it has made-up samples
  (`docs/staging.md`). To get those on your own computer: `python manage.py made_up_samples`, while there are no samples yet.
- Tables and columns that we do not copy are listed under "Also in the file, but not copied", or as a warning. To copy one,
  add it to `TABLES` in `at_the_lab.py`. A column we leave out on purpose goes in `left_out` there.
- `dateLastModified` is in UTC in the lab's own exports; its other times are local time.
- A file that could keep the server busy is refused: a value of more than 1 MB, more than 300 million letters in all, or a
  minute to read it. The lab's copy is far from all three (`LONGEST`, `MOST` and `SECONDS` in `loading.py`).
- When the check or the load stops with an error, a report goes to Sentry (`docs/sentry.md`). It says where in the code that was
  and which error, without its text: that could have something of a private sample in it.

### When both sides were edited

Until the switch day the lab works at its own site while people here correct what is written about its samples. A new copy brings what is
new at the lab, and keeps what was edited here, field by field:

| In the new copy | Edited here | What it says from then on |
|---|---|---|
| The same as in the copy before | Yes | What was edited here |
| Something new | No | What is new at the lab |
| Something new | Yes | What a person chooses before the copy is loaded |

- What a beetle is, who said so and when belong together: that is one choice.
- The same update in many samples is asked about once. The page has at most 200 questions at a time, and buttons to give all of them the
  same answer.
- When the lab and somebody here wrote the same, there is nothing to choose, also when it is written with other capitals or spaces.
- What was edited about a vial goes along with its beetles, also when the lab has given them another number. When the lab has put them in
  different vials that were there already, it does not count any more, and the page lists it. It is still under "Updates" of the first beetle.
- Removed here, or put back here: that stays too. A beetle that somebody here looked at again keeps that next to what the lab says.
- The answers are in the history of each sample, with who gave them.

In the code: `merging.py`. It reads the lab's row of the copy before once more with the rules of now, so a new rule or another way of
writing is not taken for something that the lab has updated.

### What becomes of a row of the lab

Every row is kept as it came (only `"7"` and `7.0` become `7`), in `lab_packedrows`. Up to 50 of them are packed together there,
which takes a tenth of the room, and only `rows.py` has to know about it. `lab_update` keeps what happened to a row after that, and
in which file: what was updated and what it was before, that it is gone, or back. That it is new is only counted, in the report of
the load.

The samples are made from the lab's rows, all of them again with every load (`loading.py`). Their numbers stay the same.

At the lab, a row is one kind of beetle in one vial, and all about the vial and the collecting is repeated in each row. So
(`at_the_lab.py`):

- The rows of a vial should say the same about it. Where they do not, the first one that says something counts, and the vial
  is listed under "Worth a look".
- Vials share a collecting event when everything about it is the same, and it is known where and when it was and who collected.
- `2017-06-00` becomes `2017-06`. "Collected until" makes it a range. A range the wrong way round is turned round and listed.
- "not recorded" and "unknown" become empty, but a remark stays as it is.
- Values that differ only in capitals and spaces get the most common way of writing, or that of the lab's own list. A space
  between two digits says something: "Plot 1 1" is not "Plot 11".
- A name in place of a user name: "Collected by", "Identified by" and "Entered by" are always people.
- A date that does not exist or a place that is not on Earth is left out and listed. So are the time of a day of collecting, and
  a number in the lab's species list that is not there.
- A vial is public when all its records are marked public and their waiting time after entering is over. When that cannot be
  worked out, it stays private.
- What only says something about the row at the lab, such as who edited it last, stays in that row.

`lab_values()` turns a sample into a row of the lab again. That is how the tests make sure that nothing gets lost without
being said.

## The lab's names and ours

There is one species list, the gallery's. The lab has a list of its own, and its numbers say nothing about ours. So with every
load, each name of the lab is looked up in our list (`names.py`), and so is a name that somebody types here. The answer is kept
with the name, in `lab_name`, and all samples with that name follow. Our own list never gets anything from the samples by itself.

| What is found | What happens |
|---|---|
| The same name, or an older name of one species | That is the entry. The year may be 2 off, because books do not agree on it |
| Only a genus, subtribe, tribe or subfamily | The entry is that group's row in our list: "Xyleborus sp. undetermined" |
| The same name with another year | A person decides: it can be another beetle with the same name |
| An older name of several species, or one that the lab itself has under another species of ours | A person decides |
| Almost the same: another ending, a typing error, or another genus of the same tribe | A person decides |
| Nothing | A person decides. The only suggestion is the group that the lab has it in |

A comma or a semicolon around a word, a full stop behind a whole word and letters that nobody can see are no part of a name.

**Samples, Names** has these names in three lists: To decide, Decided and Found. It takes the switch "Decide names", and works as
soon as a copy is loaded, also before the switch day.

- One answer for each name: a suggestion, an entry found with "Search our list", or "Not in our list". It can be undone, and
  what was found for sure can be changed too. Who decided what, and when, is kept (`lab_historicalname`).
- What a person decided stays, also with the next copy of the lab's database. What was found for sure stays as well, even
  when that species gets another name here: the samples hold its species ID.
- A name is asked again when its entry is gone from our list. After "Not in our list" it is asked again when there is
  something new in our list that it can be.
- A name that no sample has is not asked about.
- When our list is updated, in the species editor or as a whole new table, all names are looked up again right after it.
  Samples of a species that becomes part of another one follow at once (`beetles_app/species_list.py`).
- Nobody can decide while a copy is checked or loaded, or while all names are looked up again. That is less than half a
  minute, and the page says so (`locking.py`).
- A name that somebody decides about stays in its place until the list is opened anew. So "Next" goes on where the page ended.

How good the suggestions are was tried on our own list. Each of the 5 625 older names in it was hidden in turn: 56 in 100 got
a suggestion, and in 87 in 100 of those the right species was among them. Of 3 000 names with a typing error in it, 96 in 100
got a suggestion, nearly always the right one. That is why a person looks at them, and nothing is taken over by itself.

## Labels for vials

The page Labels has small labels to print: the vial number, a code to scan that opens the page of the vial, and where, when and by whom it
was collected. It is for people with "Edit samples". They get there with "Label" on the page of a vial, with "Labels" above the list, for
all vials that the list finds, and with "Labels" on the page of a table with new samples, once it is saved.

- **To print and cut by hand**, on any printer and any paper. The labels lie side by side with thin lines between them, so one cut goes
  through a whole row. A small one is 30 × 13 mm, a large one 47 × 23 mm. Both fit on Letter and on A4. They get these sizes only when the
  browser prints at 100 %, and the page says so.
- **The place** begins with the country, as on the labels of insects: of a long one only the end is cut off.
- **Which vials.** Each vial once, in the order of the numbers. A sample that is not in a vial has no number and gets no label. One page of
  the site has up to 456 small or 396 large labels, which are 4 or 9 full sheets of Letter.
- **The code** holds the short address `https://barkandambrosiagallery.org/V/12345`, also when somebody prints on staging. It leads to the
  page of the vial, and that one asks who you are, as always.
- **That address is printed, so it must never go away.** The labels lie in the vials for decades. When the page of a vial gets another
  address, `/V/<number>` has to lead there, and the gallery has to keep its name on the internet. `test_short_address.py` keeps watch.
- Somebody who prints labels takes no samples out as a file, so that is not in the list "Downloads".

In the code: `lab/labels.py`, and the sizes in `templates/lab/labels.html`. The library `segno` works out the code. It has 25 squares
across, as few as possible, so that they are large enough for a cheap printer and a phone. That is enough for 47 capitals and digits, and
the address with the longest number there can be has just as many: a longer address would make the squares smaller.

## Taking samples out

| What | Where | Who, and what for |
|---|---|---|
| A table for Excel | Samples, Browse, "Download" | People with "Download samples": to count, sort or print what a search found |
| A Darwin Core Archive | Samples, Data | People with "Load samples": for GBIF, iDigBio and other collections |
| A file for the lab's old site | Samples, Data | People with "Load samples": see "The lab's old site" |

Each of them is made when somebody asks for it, from what the samples say at that one moment. The last two are made while you wait: for all
samples of the lab that takes 10 to 15 seconds. That somebody took it is kept: see "Downloads".

### A table for Excel

"Download" above the list of samples gives an Excel file of what the list shows, with all of its pages and in the same order. It has
one row for each sample with everything that is said about it, the lab notes too. So it is not to be passed on. It has a switch of
its own, because a file gets around more easily than a page.

- The columns are called what the fields are called here, so most of them are terms of Darwin Core. The second sheet, "Columns",
  says what each of them is.
- `scientificName` is the accepted name of our species list with its author. A name that is not in the list is written as it was
  given, and then `taxonID` is empty.
- It has what a sample is said to be now. The earlier identifications are in the Darwin Core Archive.
- `nameAsGiven` is what somebody said that it is, and the column to edit. `public` is yes, no, or the day from which it is.
- `downloadedOn` is when the table was made, in UTC. It can be edited and uploaded again: see "Many samples at once".
- A number is a number. Everything else is a text, also when it looks like a formula, a link or a date.
- Samples that were removed are in it only when the list shows those.

A table of up to 10 000 samples comes at once: that takes about a second. A longer one is made in the background while people go on working,
and all samples of the lab take a few seconds. A line on Samples and on Data says how far it is, and when it is ready it downloads by itself
if one of these pages is still open. Else "Download" is there for a day.

- It is private, so it is kept in the cache only (Redis, which is in no backup), and never in a folder, a bucket or the database. Each person
  has one: the next one takes its place. It stays for a day, and for ten minutes after they took it.
- Only the person who asked for it gets it. What they may do is looked at again then: who may not download samples any more gets nothing, and
  the table is thrown away.
- It goes through the queue of the loads, one job at a time. The line says so when it waits for another job, and when the table could not be
  made or nobody has made it: after an hour of waiting, or five minutes of work. Asking again while it waits starts a new job in its place.
- Without a background worker, as when developing (`TAXONOMY_WARM_IN_BACKGROUND`), each table is made at once.

In the code: `lab/table.py`, and `lab/making.py` for what goes on in the background. A field that is added to one of the tables gets a column
by itself.

### A Darwin Core Archive

Samples, Data, "Darwin Core Archive" downloads a zip in the form that GBIF, iDigBio and other collections read
(<https://dwc.tdwg.org/text/>).

- **Public samples**: what somebody without "See private samples" sees. This is the one to pass on. Nothing in it points to a
  private sample: "Related samples" is left out, because those can be private ones.
- **All samples**: the private ones too, with `accessRights` "Not public". For the lab's own use.

A sample that was removed is in neither. In the zip: `occurrence.txt` (one line per sample), `identification.txt`
(every identification, the earlier ones too), `meta.xml` and `eml.xml`. Both files are tab-separated UTF-8; a tab or line break
inside a value becomes a space.

What goes in which column (`darwin_core.py`; a new field is not exported until it is listed there):

- A field with a Darwin Core name keeps it.
- `occurrenceID` is `UFIFAS:UFFE:<record number>`, `catalogNumber` the record number, `otherCatalogNumbers` "Vial 12", and
  `eventID` `UFIFAS:UFFE:Event:<number>`, the lowest record number that the event has in the file. So it can become another one
  when the lab corrects where or when something was collected, or when an earlier sample becomes public. Our own number of
  the event is not used: that can be the record number of a private sample.
- `scientificName` is the accepted name of our species list with its author, and the classification comes from there too. A
  name that is not in the list is written as it was given, without a classification.
- `verbatimIdentification` is the name on the label, or else the name as given. When both are there and the name as given is
  neither of the two names written, it is in `dynamicProperties`.
- `sex` and `lifeStage` have the standard words: "2 f, 1 m" becomes "female | male", which GBIF reads as mixed, and "1 adult,
  6 larvae" becomes "adult | larva". What the lab wrote is then in `dynamicProperties`. A text with anything else in it, such
  as a question mark, stays as it is.
- `individualCount` is left out when it is 0. For Darwin Core that would mean that the species was looked for and not found.
- `recordedBy` is the collector and then the others, with ` | ` between them.
- `countryCode` is worked out from the country's name, and left empty when we do not know it (`country_code`).
- Trap, lure, liquid, the others who collected (as the lab wrote them), project and where the vial is kept have no Darwin Core
  term: they are in `dynamicProperties`.
- Lab notes, who entered a sample and the day from which it is public are never in it.

### Downloads

Samples, Data, "Downloads" lists every time that somebody took samples out as one of these files: when, who, what they searched for, how
many samples that were, and how many of them were not public on that day. It is for people with "See downloads".

- The line is written before the file goes. Without the line there is no file. A table that was made in the background gets its line when it
  goes to the person, each time that they take it, with the numbers from when it was made.
- It has the search and the numbers, not the samples one by one: the same search can find others by now.
- What somebody reads or prints from a page is not in it, and neither is the empty table for new samples.
- Nobody can edit or delete a line on the site, and bringing back the samples from a backup leaves the list as it is.

In the code: `lab/downloads.py`. A new view that sends samples calls `write_down` before it answers; a test fails when one does not.

## The lab's old site

Samples, Data, "The lab's old site" downloads a file with everything that was added, updated or removed here and that the lab's own site
does not have. It is for the people with "Load samples".

- **Before the switch day** the lab works at its own site, and gets there what was corrected here. The next copy of its database then has
  that too, so nobody has to choose. Until that day the file adds no species to the lab's list: the lab goes on counting there.
- **After the switch day** nobody enters samples there any more, but people can go on looking things up.

**Loading it.** The file is SQL for the lab's own database (MariaDB or MySQL), so somebody who can reach that database has to do it:

1. Make a backup of the lab's database.
2. `mysql --default-character-set=utf8mb4 <its name> < samples_for_the_old_site_2027-01-15.sql`
3. When it lists numbers at the end, look those samples up: see "Somebody goes on working there".

All of it is loaded or nothing (`START TRANSACTION`, `COMMIT`), when its tables are of the usual kind (InnoDB). It can be loaded more
than once, and every new file has all that the earlier ones had, so only the newest one matters. Should an older one be loaded after
it, then what was updated here since stays. But it can bring back a sample that was added here and removed again, a species name from
before somebody decided about it, and a vial that was not public yet. Load the newest one once more, and all is right again.

**What is in it.** It has private samples and lab notes, so it is not to be passed on.

- Only what somebody touched here. A sample that says the same here as in the last copy of the lab's database is not in the file.
- What the lab wrote stays the way the lab wrote it, as long as it says the same as what is here: "unknown", `2017-06-00`, two
  spaces, a place that is not on Earth. Only what is different becomes what the gallery says.
- A sample that was added here has the record number that it has here. "Last updated by" is `gallery`.
- A species is the lab's own entry for it, also when the lab writes it another way. One that the lab does not have is added to its
  list, under its genus, with the remark "Added in the gallery".
- Earlier identifications are in `previousIdentifications`, with ` | ` between them.
- A sample that was removed here is deleted there. When it is put back here, the next file brings it back, with all that the lab
  had written about it.
- A vial that is public from a later day is private there until a file is loaded that was made after that day.

**Somebody goes on working there.** Then both sites can use the same number for something else, or have another value for the same
sample. No sample that they added or edited is overwritten or deleted, and a sample of theirs that they have deleted does not come
back: the file goes by who edited a sample last, and when. At the end it lists the numbers that it has left alone. What was entered
there has to be entered here too, because no copy of the lab's database is loaded any more after the switch day. When they gave the
number of a species of ours to another one, our samples of it have its name there, but no number in the species list.

What was added here belongs to the gallery. A sample comes back with the next file, also when they have deleted it. A species says
what the gallery says again, as long as it has the remark "Added in the gallery".

**What does not fit.** The lab's columns have a certain width, and a longer text is cut off there: 32, 64, 100 or 255 letters. When
its tables have the older kind of text (`utf8mb3`), an emoji becomes a question mark. The tables that the lab's site has made from
its species list (`taxonChildLookup`, `taxaNestedSets` and so on) are not touched, and neither are its accounts and photos.

In the code: `lab/old_site.py`. A field that is added here is in the file by itself when it has a column at the lab
(`at_the_lab.py`).

## The tables

The section is its own Django app, `beetlesgallery/lab/` (`models.py`):

    collecting event  1-n  vial  1-n  sample  1-n  identification  n-1  the gallery's species list

| Table | What a row is |
|---|---|
| `lab_event` | One time that somebody collected somewhere: where, when, who and how |
| `lab_vial` | A vial with beetles from one event, with its host, project, owner and lab notes. A pin or a slide is one too, but has no number |
| `lab_sample` | One kind of beetle in a vial: how many, sex, life stage |
| `lab_identification` | What somebody says a sample is. One of them counts, the earlier ones stay |
| `lab_name`, `lab_historicalname` | A name in the lab's own species list, or one that somebody typed here, which entry of ours it is, and who said so |
| `lab_project` | A project of the lab |
| `lab_storageplace`, `lab_storagenumbers` | A place where samples are kept, and which numbers of vials belong there |
| `lab_packedrows` | Up to 50 rows of the lab's own database, exactly as they last came. The tables above are made from these |
| `lab_load`, `lab_update` | Which copies and tables were uploaded, and everything that was updated, at the lab and here, with what it was before |
| `lab_switchday` | Since when samples are entered here. One row, or none |
| `lab_download` | One time that somebody took samples out as a file |

Two numbers matter. The **vial number** is written on the vial (`Vial_12` on an image). The **record number** belongs to one
kind of beetle (`UFFE 34` on an image): it is the id of the sample, and part of its permanent ID. Neither is ever given to something else,
also when a table with new samples is undone.

Rules for these tables:

1. **Every table starts with `lab_`, and no other table does.** That is how the staging site leaves the live site's samples
   behind, and how it empties its own when anybody may get in there (`docs/staging.md`). Tables outside this app never point to
   one of these.
2. **The fields are called what [Darwin Core](https://dwc.tdwg.org/terms/) calls them**, the standard for collections, wherever
   it has a word for it. A test knows the terms, and the few names that are our own.
3. **There is one species list, the gallery's.** An identification holds the species ID, like the images do. When only the
   genus is known, it is the row "Xyleborus sp. undetermined". `scientificName` is the name as it was given at the time, and
   it stays the way it was written.
4. **Everything is written down once.** Two vials from the same event share its row, and the beetles of a vial share the vial.
5. **One way of writing things.** A text that is not filled in is empty, never "not recorded". Dates are as precise as they are
   known: `2017`, `2017-06`, `2017-06-14`, or from one to another, `2017-06-14/2017-06-28` (ISO 8601). For searching, an event
   also has the first and the last day of that.
6. **A whole vial is public or private**: `public_from` is the day from which it is public, and empty when it is not.
7. **An index only where a page is clearly faster with it.** Django gives one to every link to another table by itself, so most of
   those say `db_index=False`. A test knows which ones there are.

### Locked history

The database itself refuses to change or delete what was written down about samples, whoever asks: a page, a mistake in the code, or somebody
who types SQL (migration 0006).

| Table | What can still happen to a row |
|---|---|
| `lab_update` | What it is about can get another number, because a copy of the lab's database can number a vial anew. The link to an account goes with the account, and the name stays |
| `lab_download`, `lab_historicalname` | The link to the account goes with the account |
| `lab_load` | Everything until it is saved or discarded. After that it can be undone, and no more |

- A column that is added later is locked by itself.
- When a table with new samples is undone, its updates stay as `undone vial` and `undone beetle`: another one can get their ids when the switch
  day is undone too.
- Two things open the lock, each for one transaction: `staging_prepare`, which empties all tables of Samples on staging, and
  `scripts/samples_from_copy.sh`, which puts those of a backup in their place. A test does it with `locking.unlocked()`.
- It keeps out mistakes. Whoever runs the server can still take it off, so the copies of every night are the second safeguard (`docs/backups.md`).

## Tests

`python manage.py test beetlesgallery.lab` (in Docker, as in `docs/wiki/Testing.md`). All samples in the tests are made up.
Never put real ones in code, tests, screenshots or pull requests: the repository is public.
