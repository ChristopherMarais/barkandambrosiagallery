# Check the Source

A reading game on the facts from publications, at `/game/source/`. A player gets one statement about a species with
one of its sources, opens the source and says what it states. The answers tell us which facts hold, and the editors see
every denial.

Nothing shows until a release of the facts is loaded and a group is opened for votes: no tile on the game home, no
section in "How the game works", and the page says there is nothing to read yet.

## What a player sees

The species, the kind of fact, the source (citation, the page or section when we have it, a button that opens it in a
new tab) and one statement: "We have: Host plant = *Picea abies*". Then "What does the source say?":

- Yes, it says this
- No, it says something else (with a short note, if they like)
- It does not mention this
- Skip, and I can't open the source: both free, never judged. A source that did not open is not offered again.

## Which statements

Facts of the sections host plants, fungi, enemies and other organisms, distribution and size, never morphology or DNA.
Only facts that plainly say something is so, as the pages show them, about species of the open groups, with a source a
person can open (a paper, an abstract or a website with a web address). Only names the release matched to a known
species or genus, countries and states, and sizes in numbers.

A statement is one of four kinds, and nothing tells them apart before the answer:

| Kind | What it is | "Yes" | "No" or "not mentioned" |
|---|---|---|---|
| real | a fact of ours that is not settled | work points | work points, and a flag on the fact |
| made | made up on purpose: a value of the same kind that no source gives for that species, taken from a relative or from the same source | costs | work points |
| settled | a fact an editor's update made what it is, or that enough proven readers agree on | work points | costs; the reader can flag it after the result |
| sure | a fact the release is sure of (level high), used while there is no settled one to show | work points | nothing: the release can be wrong. Still a flag on the fact |

The last three are checks. A new reader gets a check 30% of the time, a reader with ten checks behind them 15%; half
are made up, half are facts we know. A check that no longer holds (the made-up statement became a fact, the settled
fact was removed) is judged like a real statement.

## Points

| | Setting | Default |
|---|---|---|
| Reading and answering, whatever the answer | `GAME_POINTS_SOURCE_READ` | 50 |
| A check missed where we are certain (made up, or settled) | work points × `game_scoring.wrong_cost()` | −117 |
| Bonus when a statement is settled the way the reader answered | `GAME_POINTS_SOURCE_SETTLED` | 25 |
| Checks looked at for the check rate | `GAME_SOURCE_CHECKS_LAST` | 20 |
| Share of them that must be right | `GAME_SOURCE_CHECKS_RIGHT` | 0.8 |
| Checks a new reader answers before that is asked | `GAME_SOURCE_CHECKS_GRACE` | 5 |
| Checks that make a proven reader, and the share right | `GAME_TRUST_MIN_JUDGED`, `GAME_TRUST_MIN_ACCURACY` | 10, 0.9 |

- Reading costs nothing. Points are taken only for a check missed where we are certain.
- When a statement is settled later, those who answered that way get the bonus. Nobody loses points then.
- While fewer than 80% of a reader's latest 20 checks are right, their answers earn nothing and their flags are kept in
  the answer row (`flag = held`), not sent. A missed check still costs. Whether an answer earns is decided when it is
  given and never changes.
- Source points are a total of their own. They are not part of the game's score, level, leaderboards or badges yet.

## Flags

A "no" or "not mentioned" about a real or sure statement is at once a "Question this" on the fact's page
(`knowledge_people.vote`): reason "Not in the source", or "Something else" with the comment "The source says: ..." when
the reader wrote what it says instead. The card says so before the answer. A settled fact is not flagged by itself; the
result offers the flag. A made-up statement writes nothing to the facts.

## Settling, and proven readers

A statement is settled when an editor's accepted update made the fact what it is (a correction, a new fact, another
source for this very source, a removal), or when at least 3 other proven readers answered and at least 80% of them the
same way. Readers can settle against the release; an editor's decision always wins; settling never changes the fact.

A proven reader has answered at least 10 checks, at least 90% of them right. Only checks that the release and the
editors decide count for that, never what other readers settled, so re-scoring cannot go in a circle.

## Re-scoring

No answer is judged once and for all. `fact_game_scores.rescore()` looks at the pages as they are now and gives the
same result however often and in whatever order it runs. It runs after every answer (for the other answers to that
statement), from one hook at the end of `knowledge_edits.refresh` when an editor accepts or undoes an update or a
release is loaded, and every night for everything (`recompute_game_scores`). `points_first` keeps the first points;
"Your reading" shows both when they differ, and why.

## Tables

`fact_game_answer`: one row per statement handed to a player, with exactly what was shown and what they answered.
Facts, sources and taxa are named by their ids as text, so a new release or species list can never delete an answer.
`round` and `source_shown` are there for a later step that asks the same fact again from memory: `round` 2 and up,
without the source, as its own row. `fact_game_reader`: a player's totals, always counted again from their rows.

## Planned, not built here

Reading points join the one score and level. Who is trusted for image labels stays decided by image answers, who is
trusted for facts by reading answers. Accuracy by kind of fact, steps that open kinds of facts, badges, and a
"Literature expert" mark per group.

Code: `fact_game_rules.py` (the rules, no database), `fact_game_scores.py` (judging again), `fact_game.py` (which
statements), `fact_game_views.py`, `fact_game_models.py`.
