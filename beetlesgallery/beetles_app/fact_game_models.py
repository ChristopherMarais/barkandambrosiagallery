"""
Fact Check, the reading game on the facts from publications (docs/fact_game.md).

A player gets one statement about a species with one source, reads the source and says whether it states that. Every
statement handed out is a row here, with exactly what was shown, so it can be judged again whenever the fact is updated.

The columns that say what kind of thing was shown and answered are plain text and JSON, with the kinds the game knows
listed here as classes, not as a fixed list on the column: another way to ask (the same fact again later without the
source, as its own row with a higher ``round``) needs new values, not a new table or column.

Rows name facts, sources and taxa by their ids as text, not through foreign keys: loading a release, undoing an update or
uploading a new species list must never be able to delete an answer.
"""
from django.conf import settings
from django.db import models


class FactGameAnswer(models.Model):
    """One statement handed to one player, and what they answered. ``choice`` is empty until they did."""
    class Kind(models.TextChoices):   # what ``kind`` holds today: what the statement was when it was handed out
        REAL = "real", "A fact of ours that is not validated yet"
        MADE = "made", "Made up on purpose: a check"
        SETTLED = "settled", "A validated fact: a check"
        SURE = "sure", "A fact the release is sure of: a check that costs nothing"

    class Choice(models.TextChoices):   # what ``choice`` holds today
        YES = "yes", "Yes, it says this"
        NO = "no", "No, it says something else"
        ABSENT = "absent", "It does not mention this"
        WRONG_OPT = "wrong_opt", "Picked another option"
        SKIP = "skip", "Skipped"
        NO_ACCESS = "no_access", "Could not open the source"

    class Flag(models.TextChoices):   # a denial of a fact of ours is a "Question this" on the fact's page
        SENT = "sent", "Sent to the editors"
        HELD = "held", "Kept here, not sent: too many of the reader's checks were wrong"

    class Settled(models.TextChoices):
        EDITOR = "editor", "Validated by an editor"
        READERS = "readers", "Readers agree"

    class Why(models.TextChoices):
        UPDATED = "updated", "validated or updated by an editor"
        READERS = "readers", "validated by readers"
        RELEASE = "release", "a new release of the facts"
        MOVED = "moved", "other readers' answers changed"

    player = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="fact_game_answers")
    question = models.CharField(max_length=40, help_text="Key of the statement: the taxon, the kind of fact, the source "
                                                           "and the value. Players who got the same statement share it")
    round = models.PositiveSmallIntegerField(default=1, help_text="1: the reading, with the source. A later round asks "
                                                                  "the same player the same statement again, as its own row")
    source_shown = models.BooleanField(default=True, help_text="Whether the player was given the source to read")
    kind = models.CharField(max_length=10, default="real", help_text="What the statement was when it was handed out (Kind)")
    fact_id = models.CharField(max_length=80, blank=True, help_text="KnowledgeFact.fact_id; empty for a made-up statement")
    subject = models.CharField(max_length=120, help_text="species:<valid_species_id>")
    section = models.CharField(max_length=10)
    predicate = models.CharField(max_length=40)
    source_id = models.CharField(max_length=300, help_text="KnowledgeSource.source_id")
    shown = models.JSONField(default=dict, help_text="Exactly what the player saw: the statement (or the names, in "
                                                     "order), the citation, the link")
    choice = models.CharField(max_length=20, blank=True, help_text="The kind of answer (Choice); empty while it waits")
    picked = models.CharField(max_length=500, blank=True, help_text="The value chosen, when the answer picks one")
    text = models.TextField(blank=True, help_text="What the player wrote, when the answer has words of their own")
    paid = models.BooleanField(default=True, help_text="Whether it can earn points: False when too many of the reader's "
                                                       "checks before it were wrong. Decided when it is answered")
    flag = models.CharField(max_length=10, blank=True, help_text="Whether the answer went to the fact's page as a "
                                                                "\"Question this\" (Flag); empty when there was none")
    # How the answer stands at the last scoring (fact_game_scores.rescore)
    right = models.BooleanField(null=True, blank=True, help_text="Agrees with the check, or with how the statement was "
                                                                 "settled; empty while it is open")
    confidence = models.FloatField(null=True, blank=True, help_text="How sure we are of what we take the source to say, 0 to 1")
    settled = models.CharField(max_length=10, blank=True, help_text="Who settled it (Settled); empty while it is open")
    proof = models.BooleanField(null=True, blank=True, help_text="A check, right or wrong by the release and the editors "
                                                                 "alone: what a reader's check rate is made of")
    points_first = models.FloatField(null=True, blank=True, help_text="The points when it was answered")
    points = models.FloatField(default=0, help_text="The points now")
    why = models.CharField(max_length=10, blank=True, help_text="Why the points last changed (Why)")
    created_at = models.DateTimeField(auto_now_add=True)
    answered_at = models.DateTimeField(null=True, blank=True)
    seconds = models.PositiveIntegerField(null=True, blank=True, help_text="How long the player took")

    class Meta:
        db_table = "fact_game_answer"
        constraints = [models.UniqueConstraint(fields=["player", "question", "round"], name="fact_game_one_answer")]
        indexes = [models.Index(fields=["question"], name="fact_game_question"),
                   models.Index(fields=["subject"], name="fact_game_subject"),
                   models.Index(fields=["player", "answered_at"], name="fact_game_player_ans_idx"),
                   models.Index(fields=["player", "choice"], name="fact_game_player_choice_idx"),
                   models.Index(fields=["fact_id"], name="fact_game_fact_id_idx")]

    def __str__(self):
        return f"{self.player_id}: {self.subject} {self.section} ({self.choice or 'open'})"


class FactGameReader(models.Model):
    """A player's totals, always counted again from their answers (never added to), and whether they are a proven reader."""
    player = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, primary_key=True, related_name="fact_game_reader")
    answers = models.PositiveIntegerField(default=0, help_text="Statements answered with yes, no or not mentioned")
    checks = models.PositiveIntegerField(default=0, help_text="Of those, checks (FactGameAnswer.proof)")
    checks_right = models.PositiveIntegerField(default=0)
    points = models.FloatField(default=0)
    proven = models.BooleanField(default=False, help_text="Their answers count toward settling a fact")

    class Meta:
        db_table = "fact_game_reader"

    def __str__(self):
        return f"{self.player_id}: {self.points:g} points"


class PlayerFactSkill(models.Model):
    """
    A player's Literature expertise in one beetle group (subfamily, tribe, or genus), computed strictly from
    Fact Check reading and recall answers (never stored in PlayerSkill so image-label trust stays image-only).
    """
    class Rank(models.TextChoices):
        SUBFAMILY = "subfamily", "Subfamily"
        TRIBE = "tribe", "Tribe"
        GENUS = "genus", "Genus"

    player = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="fact_skills")
    rank = models.CharField(max_length=12, choices=Rank.choices)
    branch = models.CharField(max_length=100)
    checked = models.PositiveIntegerField(default=0, help_text="Sources checked in this group.")
    checks = models.PositiveIntegerField(default=0, help_text="Reading checks answered in this group.")
    checks_right = models.PositiveIntegerField(default=0)
    recall = models.PositiveIntegerField(default=0, help_text="Memory recall checks answered in this group.")
    recall_right = models.PositiveIntegerField(default=0)
    proven = models.BooleanField(default=False, help_text="Literature expert in this beetle group.")
    proven_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "fact_game_player_skill"
        constraints = [models.UniqueConstraint(fields=["player", "rank", "branch"], name="fact_game_skill_uniq")]
        indexes = [models.Index(fields=["rank", "branch", "proven"], name="fact_game_skill_branch")]

    def __str__(self):
        return f"{self.player_id}: {self.rank} {self.branch} ({'expert' if self.proven else 'learning'})"
