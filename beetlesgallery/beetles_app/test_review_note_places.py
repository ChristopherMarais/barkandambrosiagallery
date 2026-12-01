"""
The review card's one line names photos by their image number (player report, 2026-12-01): "Odd ones: 2 · Platypodinae,
7 · Platypodinae, 15 · Platypodinae" read as counts, not as the numbers on the photos. Now "Odd ones: images #2, #7,
#15 · Platypodinae": the odd ones grouped by name, each name once.
"""
from beetlesgallery.beetles_app.test_game_answer_review import ReviewCase
from beetlesgallery.beetles_app.testing import make_taxon


def words(parts):
    return "".join(p if isinstance(p, str) else p.get("name", "") for p in parts)


class NotePlacesTests(ReviewCase):
    def grid(self, tiles, odds, picks, rank):
        item = {"a": str(odds[0].id), "odds": [str(o.id) for o in odds], "b": None, "check": True, "mode": "odd",
                "rank": rank, "tiles": [str(t.id) for t in tiles],
                "group": {"subfamily": "Scolytinae", "tribe": "Xyleborini", "genus": "Xyleborus"}}
        return self.answer(item, {"picks": picks})["grid"]

    def test_odd_ones_of_one_name_are_one_list_of_image_numbers(self):
        rest = [self.roi(self.t_affinis) for _ in range(6)]
        odds = [self.roi(self.t_plat) for _ in range(3)]
        tiles = [rest[0], odds[0], *rest[1:5], odds[1], rest[5], odds[2]]   # odd ones at #2, #7, #9
        grid = self.grid(tiles, odds, [1, 6, 8], "subfamily")
        self.assertEqual(words(grid["note"]), "Odd ones: images #2, #7, #9 · Platypodinae")

    def test_odd_ones_of_different_names_each_get_their_own_numbers(self):
        other = make_taxon(subfamily="Scolytinae", tribe="Xyleborini", genus="Xylosandrus", species="crassiusculus")
        rest = [self.roi(self.t_affinis) for _ in range(6)]
        plat, plat2, xylo = self.roi(self.t_plat), self.roi(self.t_plat), self.roi(other)
        tiles = [plat, *rest[:3], xylo, *rest[3:], plat2]   # Platypus at #1 and #9, Xylosandrus at #5
        grid = self.grid(tiles, [plat, xylo, plat2], [0, 4, 8], "genus")
        self.assertEqual(words(grid["note"]), "Odd ones: images #1, #9 · Platypus; image #5 · Xylosandrus")
