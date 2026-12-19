"""A problem's badge closes its heading, and nothing else changes.

parody's filter.lua puts the badge="…" attribute of an exercise on its box as
data-badge. Here it becomes a chip after the problem's number and title.
"""
from django.test import TestCase

from parody_web.numbering import number_artifact
from parody_web.tests_starred import EXERCISE_HTML


class ExerciseBadgeTests(TestCase):
    def _numbered(self, html, **anchor):
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "html": html, "anchors": [
                {"id": "p1", "type": "exercise", "hash": "p1", **anchor}]}]}]}
        targets = number_artifact(data)
        return targets, data["chapters"][0]["sections"][0]["html"]

    def _box(self, badge, title="Exercise"):
        return EXERCISE_HTML.format(
            id="p1", extra="", extraattr=f'\ndata-badge="{badge}"').replace(
            ">Exercise</h3>", f">{title}</h3>")

    def test_the_badge_follows_the_title(self):
        _, out = self._numbered(self._box("Hardware\nrequired", "your own motor"), lab=True)
        self.assertIn(
            'Problem L1.1 <span class="problem-title">your own motor</span>'
            ' <span class="problem-badge">Hardware required</span></div>', out)

    def test_the_badge_follows_the_number_without_a_title(self):
        _, out = self._numbered(self._box("Hardware required"))
        self.assertIn(
            'Problem 1.1 <span class="problem-badge">Hardware required</span></div>', out)

    def test_the_label_stays_the_same(self):
        targets, _ = self._numbered(self._box("Hardware required"))
        self.assertEqual(targets["p1"]["label"], "Problem 1.1")

    def test_the_badge_stays_escaped(self):
        _, out = self._numbered(self._box("R&amp;D &lt;lab&gt;"))
        self.assertIn('<span class="problem-badge">R&amp;D &lt;lab&gt;</span>', out)

    def test_an_ordinary_problem_has_none(self):
        _, out = self._numbered(EXERCISE_HTML.format(id="p1", extra="", extraattr=""))
        self.assertNotIn("problem-badge", out)
