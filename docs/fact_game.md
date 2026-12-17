# Fact Check

A reading game on the facts from publications, at `/game/source/`. A player gets a species with one of its sources,
opens the source, and verifies or spots what it states. The answers tell us which facts hold, and the editors see every
denial.

Nothing shows until a release of the facts is loaded and a group is opened for votes: no link in the Play mode bar, no
section in "How the game works", and the page says there is nothing to read yet.

## What a player sees

Fact Check is a single unified multiple-choice reading game (with spaced-repetition memory recall checks mixed in when due):

- **The source**: citation, locator (`Where:`) when available, and **Open the source** link button. (If all non-skipped sources are exhausted and an earlier skipped source reappears, a brief neutral notice explains why.)
- **Which of these does the source state?**:
  - Up to four randomly shuffled full-sentence fact options (e.g. `*Ips pini* has host plant *Pinus strobus*`, `*Ips pini* occurs in Germany`, `*Ips pini* (female) has body length 3.5–4.2 mm`), with scientific names italicized.
  - **None of the above are in the source** (selecting it reveals an optional note input and flags our candidate fact & source for editor review).
  - **Skip** — right inside the multiple-choice list. **Skip should only be used when you cannot access the source**: it costs nothing and defers that source in the database so neither the skipped fact nor any other fact from that source reappears unless no other sources remain under the current Focus.
- **Similarity-grounded, non-repeating distractors**: false options are verified against the KG (never a recorded fact for that species) and draw across five generators — same species / different value, same partner / different species, same species / different fact type, same-source cross-paired facts, and popular wrong picks (`WRONG_OPT`) — adapting difficulty to player level (easier mix at Levels 1–2, balanced at Level 3, closer/same-source/popular-wrong at Level 4+) while avoiding repeating false facts already shown to the same user.
- **Focus**: lives behind a compact **Focus** button beside the mode bar (and on `/game/unlocks/`), combining **Read about** (fact type) and **Taxon focus** (synced with `GamePreference` when unlocked).
- Historical `verify`-style `FactGameAnswer` rows remain supported for judging and rescoring.

## Which statements

Facts of the sections host plants, fungi, pathogens, parasites and predators, distribution and size, never morphology or genetic resources.
Only facts that plainly say something is so, as the pages show them, about species of the open groups, with a source a
person can open (a paper, an abstract or a website with a web address). Only names the release matched to a known
species or genus, countries and states, and sizes in numbers.

A statement is one of four kinds, and nothing tells them apart before the answer (cards expose only option indices and
display sentence parts — never `candidate_index`, `kind`, or `fact_id`):

| Kind | What it is | Confirmed (`yes` / candidate option) | Denied (`no` / `absent` / `none`) | Distractor picked (`wrong_opt`) |
|---|---|---|---|---|
| real | a fact of ours that is not settled | work points | work points, and a flag on the fact | 0 points, no flag, excluded from settling |
| made | made up on purpose: no source gives any of the options for those species (all decoys) | costs | work points | costs (certain check failed) |
| settled | a fact an editor's update made what it is, or that enough proven readers agree on | work points | costs; the reader can flag it after the result | costs (certain check failed) |
| sure | a fact the release is sure of (level high), used while there is no settled one to show | work points | nothing: the release can be wrong. Still a flag on the fact | 0 points (fairly sure check missed) |

The last three are checks. A new reader gets a check 30% of the time, a reader with ten checks behind them 15%; half
are made up, half are facts we know. A check that no longer holds (the made-up statement became a fact, the settled
fact was removed) is judged like a real statement.

## Points

| | Setting | Default |
|---|---|---|
| Reading and answering, whatever the answer | `GAME_POINTS_SOURCE_READ` | 15 |
| A check missed where we are certain (made up, or settled) | work points × `game_scoring.wrong_cost()` | −35 |
| Bonus when a statement is settled the way the reader answered | `GAME_POINTS_SOURCE_SETTLED` | 5 |
| Memory recall check answered right without the source | `GAME_POINTS_SOURCE_RECALL` | 10 |
| Days before a settled reading can return as a memory recall check | `GAME_SOURCE_RECALL_DAYS` | 3 |
| Checks looked at for the check rate | `GAME_SOURCE_CHECKS_LAST` | 20 |
| Share of them that must be right | `GAME_SOURCE_CHECKS_RIGHT` | 0.8 |
| Checks a new reader answers before that is asked | `GAME_SOURCE_CHECKS_GRACE` | 5 |
| Checks that make a proven reader, and the share right | `GAME_TRUST_MIN_JUDGED`, `GAME_TRUST_MIN_ACCURACY` | 10, 0.9 |

- Reading costs nothing. Points are taken only for a check missed where we are certain.
- When a statement is settled later, those who answered that way get the bonus (+5, for +20 total). Nobody loses points then.
- Memory recall checks earn +10 when right and 0 when wrong, and are served automatically by the server's spaced-repetition cadence after `GAME_SOURCE_RECALL_DAYS` days (never on demand).
- While fewer than 80% of a reader's latest 20 checks are right, their answers (both reading and memory recall) earn nothing and their flags are kept in the answer row (`flag = held`), not sent. A missed reading check still costs. Whether an answer earns is decided when it is given and never changes.
- Source points join the unified `PlayerScore` (overall score, level, leaderboards, badges, daily goal, and streak), while image accuracy, rating, and naming permissions stay strictly separate.

## Flags

A "None of the above are in the source" (or legacy "no" / "not mentioned") about a real or sure statement is at once a
"Question this" on the fact's page (`knowledge_people.vote`): reason "Not in the source", or "Something else" with the
comment "The source says: ..." when the reader wrote what it says instead. The card says so before the answer. A settled
fact is not flagged by itself; the result offers the flag. A made-up statement writes nothing to the facts.

## Settling, and proven readers

A statement is settled when an editor's accepted update made the fact what it is (a correction, a new fact, another
source for this very source, a removal), or when at least 3 distinct other proven readers answered and at least 80% of
their weighted answers agree. Distractor picks (`wrong_opt`) are excluded from YES/NO settling tallies. Literature
experts in the beetle's group carry 2× weight toward the 80% agreement share, while the minimum of 3 distinct proven
readers always applies. Readers can settle against the release; an editor's decision always wins; settling never changes
the fact.

A proven reader has answered at least 10 reading checks, at least 90% of them right. Only checks that the release and
the editors decide count for that, never what other readers settled and never binary memory recall checks, so
re-scoring cannot go in a circle and Literature expertise stays strictly source-verified.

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

## Unified progression and expertise

Reading and recall points count towards `PlayerScore`, level progression, leaderboards (All / Reading tabs), badges,
daily goal, and streak. Who is trusted for image labels stays decided strictly by image answers (`PlayerSkill`), and
who is trusted for facts by source-verified reading answers (`FactGameReader` and `PlayerFactSkill`). Progressive level
unlocks open fact kinds (`Size` at Level 2, `Fungi`, `Pathogens, parasites and predators`, and group focus at Level 3, harder
disputed facts at Level 4). Holding Naming, Distinction, and Literature expertise in the same group earns Complete
expert status.

Code: `fact_game_rules.py` (the rules, no database), `fact_game_scores.py` (judging again), `fact_game.py` (which
statements), `fact_game_views.py`, `fact_game_models.py`.
