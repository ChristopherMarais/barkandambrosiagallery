# Morphology

A visual anatomy and trait-verification game at `/game/morphology/`. Players pin externally visible anatomical
structures directly onto validated specimen photos and check morphological character states recorded from the
taxonomic literature. As reliable players agree on where structures sit, their pins converge into consensus anatomy
landmarks displayed on species pages and exportable for research and machine learning.

Nothing shows in the game navigation until at least one species has both an externally visible morphological trait
(`section="traits"`, `predicate="has_character_state"`) and a validated specimen photo with a bounding box (excluding
specimen-label photos).

## Sub-modes

Players can mix both sub-modes or focus on one, optionally filtering by body region (`body`, `head`, `thorax`,
`elytra`, `legs`) and by their taxon focus (`GamePreference`).

### Morphology Map (`check_photo`)

1. The player sees one validated specimen crop, angle-matched to the requested body part (for example, frontal/lateral
   views for head/frons/antennae, posterior/lateral views for elytral declivity, dorsal/lateral views for pronotum and
   elytra, ventral/lateral views for legs and abdomen).
2. If the body part does not yet have a spotlight pin (or is served as a hidden check pin), the player clicks on the
   beetle crop to place a pin in ROI-normalized coordinates `[0..1, 0..1]`.
3. When a settled spotlight pin and contrasting character states exist, the player can answer a multiple-choice trait
   question contrasting the recorded state against other species' states for the same character (never including other
   states of the target species as decoys).
4. **Skip** is always free (0 points). **Not visible in this photo** earns a flat small positive reward
   (`GAME_POINTS_MORPH_NOT_VISIBLE`, default 0.5 pts) on open or agreed `not_visible` photos, and 0 points (never
   positive farmable points) when the part is settled as visible. Parts settled as `not_visible=True` on a given photo
   are skipped in future rounds.

### Morphology Picker (`match_beetle`)

1. The player sees one externally visible morphological description ("Which of these beetles match this description?")
   alongside an adaptive grid of validated specimen crops: **4, 6, or 9 tiles** (strictly capped at 9 so beetle detail
   stays clear). Players start on 4-tile grids, step up `4 -> 6 -> 9` after `GAME_GRID_UP_AFTER` (default 2) good grids
   in a row, and step down one level after a poor grid; characters with fewer eligible species fall back smoothly to 6
   or 4 tiles.
2. Multiple beetles in a grid can match the description (1 up to half the grid: 1 to 2 in a 4-grid, 1 to 3 in a 6-grid,
   1 to 4 in a 9-grid), paired with confirmed-false distractors (explicit negations ranked first, then contrasting
   positive states). Distractor difficulty scales with the player's grid step using both taxonomic closeness and
   `RoiDifficulty`: Step 1 prefers contrasting genera/tribes and easier specimens, Step 2 mixes close and far relatives
   with moderate difficulty, and Step 3 prefers same-genus/same-tribe look-alikes and harder specimens.
3. **Male/female sex filtering**: whenever a morphological fact specifies `male` or `female`, opposite-sex specimens
   (`Beetles.specimen_sex`) are excluded from every tile (targets and distractors alike), preferring matching-sex photos
   and allowing blank/unsexed specimens only as fallback.
4. **Per-tile Not visible & None of the visible beetles match**: players can toggle individual photos as `Not visible`
   if the feature is hidden from that camera angle (recording per-tile visibility feedback for `(beetle_id, body_part)`
   into `MorphPartConsensus`) and can submit **None of the visible beetles match**. Target slots marked `Not visible` are
   never penalized as missed; choosing **None of the visible beetles match** when every target is marked `Not visible`
   earns fair positive credit with zero penalty, and if `MorphPartConsensus` later settles a missed target as
   `not_visible=True`, its penalty is automatically reversed retroactively.

## Externally Visible Anatomy Filter

Internal and concealed structures are automatically excluded from gameplay (`morph_game_rules.is_visible_trait`):

- Allowed regions: `body`, `head`, `antenna`, `thorax`, `scutellum`, `elytra`, `abdomen`, `legs`.
- Excluded regions/terms: `internal`, `genitalia`, `aedeagus`, `spicule`, `proventriculus`, `mycangia`, `spermatheca`,
  `hindwing`, `wing`.

## Spatial Consensus & Curator Gold Seeding

Each `(beetle_id, body_part)` coordinate is stored in `MorphPartConsensus` (keyed by string UUID so media or taxonomy
reloads never drop annotations).

- **Part-scaled tolerance radius** (`morph_game_rules.pin_radius`):
  - Large structures (`elytra`, `pronotum`, `thorax`, `abdomen`): `0.18`
  - Medium structures (`elytral declivity`, `head`, `frons`, `legs`): `0.14`
  - Fine landmarks (`scutellum`, `antenna`, `antennal club`, `eye`, `interstria`, `spine`, `tubercle`, etc.): `0.10`
- **Geometric median** (`morph_game_rules.geometric_median`): pure-Python Weiszfeld iteration computes the outlier-robust
  spatial median `(x, y)` and median radial spread across pins from proven Morphology players.
- **Settling** (`morph_game_rules.settle_pins`): a part settles when a curator seeds it (`curator_verified=True`), or
  when at least `GAME_MORPH_CONSENSUS_MIN_PLAYERS` (default 3) distinct proven players contribute and at least
  `GAME_MORPH_CONSENSUS_SHARE` (default 0.75) either cluster within `pin_radius` of the geometric median or agree that
  the part is `not_visible`. Curator-verified pins always take priority.
- **Curator Seed tool** (`/game/morphology/seed/`, `GAME_ADMIN`): lets curators place gold pins (or mark parts not
  visible) on unseeded single-beetle photos, immediately updating `MorphPartConsensus` and rescoring existing player
  answers on those parts.

## Scoring, Trust & Unified Progression

| Action / Setting | Setting | Default |
|---|---|---|
| Morphology Map open pin base points (medium part) | `GAME_POINTS_MORPH_OPEN_PIN` | 3.0 |
| Morphology Map verified pin check base points (medium part) | `GAME_POINTS_MORPH_CHECK` | 5.0 |
| Consensus / retroactive pin bonus base points (medium part) | `GAME_POINTS_MORPH_BONUS` | 3.0 |
| Morphology Map not visible (flat, open or agreed) | `GAME_POINTS_MORPH_NOT_VISIBLE` | 0.5 |
| Morphology Map wrong legacy trait option | `GAME_POINTS_MORPH_WRONG` | 5.0 |
| Morphology Picker points | `GAME_POINTS_MORPH_MATCH` | 20.0 |
| Proven Morphology annotator thresholds | `GAME_MORPH_PROVEN_MIN_CHECKS`, `GAME_MORPH_PROVEN_ACCURACY` | 5, 0.80 |
| Reliability guard window | `GAME_MORPH_CHECKS_LAST`, `GAME_MORPH_CHECKS_RIGHT`, `GAME_MORPH_CHECKS_GRACE` | 20, 0.80, 5 |

- **Part-difficulty scaling (`part_difficulty_multiplier`)**: Morphology Map pin rewards and penalties scale by
  anatomical target radius and round to the nearest 0.5 pt:
  - Large easy parts (`radius >= 0.18`, e.g. pronotum, elytra, thorax, abdomen): `0.7x` (+2.0 open pin, +3.5 / -3.5 verified check, +2.0 consensus bonus)
  - Medium parts (`0.10 < radius < 0.18`, e.g. head, frons, declivity, legs): `1.0x` (+3.0 open pin, +5.0 / -5.0 verified check, +3.0 consensus bonus)
  - Fine hard parts (`radius <= 0.10`, e.g. scutellum, antennal club, teeth, striae): `1.5x` (+4.5 open pin, +7.5 / -7.5 verified check, +4.5 consensus bonus)
- **Skip**: always `0` points (`right=None`).
- **Not visible**: flat `+0.5` pts on open/unsettled or consensus-agreed `not_visible` photos (when reliable); `0`
  points (with `pin_hit=False` and `proof=False` on pin checks) when the part is settled as visible, preventing farming.
- **Morphology Map**: open anatomy pins earn scaled `open_pin` upfront plus scaled `bonus` retroactively when consensus
  agrees; verified gold or consensus pin checks earn scaled `work` on target or lose scaled `work` on a miss. Honest
  mismatch flags on `real`/`sure` facts earn scaled work points and submit a `KnowledgeVote(agrees=False)` when the
  taxon group is open; picking a spotlight MCQ decoy loses `0.5 × match_pts` on checked items.
- **Morphology Picker**: cautious multi-select scoring awards proportional credit per matching pick
  (`match_pts * right / visible_targets`) and deducts `0.5 × match_pts` per wrong pick (capped at `-match_pts`). Target
  slots marked `Not visible` are never penalized, selecting **None of the visible beetles match** when no target is
  visible earns positive credit (`0.2 × match_pts`) with zero penalty, and missed-target penalties reverse retroactively
  if `MorphPartConsensus` later settles that `(beetle_id, body_part)` as `not_visible=True`.
- **Unified progression**: judged Morphology points join `PlayerScore.score` chronologically (via `game_scoring`,
  `fact_game_scores`, `morph_game_scores`, and `recompute_game_scores`) and count toward daily goals and streaks in
  `game_rewards`. Image naming permissions (`PlayerSkill`) and literature trust (`FactGameReader`, `PlayerFactSkill`)
  stay strictly separate.

## Anti-Cheat & Crop Privacy

- `morph_game.question(row)` never includes `candidate_index`, `target_slot`, `target_slots`, `beetle_id`, `species_id`,
  `species_name`, or `specimen_sex` before answering.
- Specimen crops are served through `/game/morphology/crop/<row_id>/<slot>/<size>/`, which verifies
  `row.player_id == request.user.pk` and maps opaque slot numbers to ROIs server-side.

## Species Page Pins & Data Export

- **Species pages** (`knowledge_views.species_page` + `taxon_glance.html`): settled visible pins on the lead specimen
  photo are joined with that species' KG morphology traits and rendered as an interactive overlay mapped through the
  lead ROI bounding box.
- **Research exports** (`/game/morphology/export.csv` and `/game/morphology/export.json`, `TAXONOMY_DOWNLOAD`, linked
  from **Taxonomy -> Data**): export every settled `MorphPartConsensus` row with ROI coordinates, specimen bounding box,
  whole-image normalized coordinates (`bbox_x + pin_x * bbox_w`, `bbox_y + pin_y * bbox_h`), spread, pin counts,
  curator verification status, and joined KG morphology traits.

## Code Layout

- `morph_game_models.py` — `MorphPartConsensus`, `MorphGameAnswer`, `MorphGamePlayer` (`migrations/0072_morph_game.py`)
- `morph_game_rules.py` — pure Python anatomy filter, tolerance radii, Weiszfeld geometric median, consensus, scoring
- `morph_game_scores.py` — player reliability/proven state, consensus recomputation, retroactive rescoring, score sync
- `morph_game.py` — question generation, answering, mismatch flagging, curator seeding, exports, species-page pins
- `morph_game_views.py` — 11 HTTP/JSON/crop/seed/export views
