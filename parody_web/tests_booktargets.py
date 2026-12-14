"""Per-section capture of cross-reference targets and the rows built from it."""
from django.test import SimpleTestCase

from parody_web.booktargets import (
    caption_for, collect_targets, staff_only_ids)
from parody_web.numbering import number_artifact


def _artifact():
    s1_html = (
        '<h2 id="s1" data-h="q9x">Frequency response</h2>'
        '<figure id="fig:bode" class="figure"><img src="b.png">'
        '<figcaption>Bode plot of the plant</figcaption></figure>'
        '<p><span id="eq:tf">$$G=1$$</span></p>'
        '<h3 id="summary">Summary</h3>'
        '<div class="staff-only"><figure id="fig:secret" class="figure">'
        '<img src="s.png"><figcaption>Secret</figcaption></figure></div>')
    s1 = {"title": "Frequency response", "slug": "s1", "hash": "q9x",
          "html": s1_html,
          "anchors": [
              {"type": "heading", "level": 2, "is_section": True,
               "id": "s1", "hash": "q9x", "title": "Frequency response"},
              {"type": "figure", "id": "fig:bode"},
              {"type": "equation", "id": "eq:tf"},
              {"type": "heading", "level": 3, "id": "summary",
               "title": "Summary"},
              {"type": "figure", "id": "fig:secret"},
              {"type": "figure", "id": "fig:insol", "solution": "ex1"},
          ]}
    s2 = {"title": "Second", "slug": "s2", "hash": "r2d",
          "html": '<h2 id="s2" data-h="r2d">Second</h2>'
                  '<h3 id="summary">Summary</h3>',
          "anchors": [
              {"type": "heading", "level": 2, "is_section": True,
               "id": "s2", "hash": "r2d", "title": "Second"},
              {"type": "heading", "level": 3, "id": "summary",
               "title": "Summary"}]}
    s3 = {"title": "Work", "slug": "s3", "hash": "d3f", "draft": True,
          "html": '<h2 id="s3" data-h="d3f">Work</h2>'
                  '<figure id="fig:wip" class="figure"><img src="w.png">'
                  '<figcaption>Wip</figcaption></figure>',
          "anchors": [
              {"type": "heading", "level": 2, "is_section": True,
               "id": "s3", "hash": "d3f", "title": "Work"},
              {"type": "figure", "id": "fig:wip"}]}
    return {"schema_version": 2, "slug": "b", "title": "B", "author": ["A"],
            "chapters": [{"title": "Signals", "slug": "c1", "hash": "c1h",
                          "sections": [s1, s2, s3]}]}


def _run():
    data = _artifact()
    st = {}
    targets = number_artifact(data, section_targets=st)
    rows = collect_targets(data, targets, st)
    return data, targets, st, rows


class SectionTargetsTests(SimpleTestCase):
    def test_section_targets_are_kept_per_section(self):
        _, _, st, _ = _run()
        a, b = st[("c1", "s1")]["summary"], st[("c1", "s2")]["summary"]
        self.assertIsNot(a, b)
        self.assertNotEqual(a["url"], b["url"])

    def test_return_value_unchanged_without_section_targets(self):
        data = _artifact()
        self.assertEqual(
            set(number_artifact(data)),
            set(_run()[1]))


class CollectTests(SimpleTestCase):
    def setUp(self):
        self.data, self.targets, self.st, self.rows = _run()
        self.by_key = {r["key"]: r for r in self.rows}

    def test_collect_keys(self):
        keys = [r["key"] for r in self.rows if r["section_slug"] != "s3"]
        self.assertEqual(
            keys, ["c1h", "q9x", "q9x#fig:bode", "q9x#eq:tf", "q9x#summary",
                   "r2d", "r2d#summary"])
        pos = [r["position"] for r in self.rows]
        self.assertEqual(pos, sorted(set(pos)))

    def test_row_shape(self):
        keys = {"key", "code", "kind", "label", "title", "url",
                "chapter_slug", "section_slug", "position", "draft"}
        for r in self.rows:
            self.assertEqual(set(r), keys)

    def test_collect_kinds_and_titles(self):
        fig = self.by_key["q9x#fig:bode"]
        self.assertEqual(fig["kind"], "figure")
        self.assertEqual(fig["label"], self.targets["fig:bode"]["label"])
        self.assertEqual(fig["title"], "Bode plot of the plant")
        self.assertEqual(self.by_key["q9x#eq:tf"]["title"], "")
        self.assertEqual(self.by_key["q9x#eq:tf"]["kind"], "equation")
        sec = self.by_key["q9x"]
        self.assertEqual((sec["kind"], sec["title"], sec["code"]),
                         ("section", "Frequency response", "q9x"))
        ch = self.by_key["c1h"]
        self.assertEqual((ch["kind"], ch["title"]), ("chapter", "Signals"))

    def test_no_solutions_or_staff_only(self):
        # Each exclusion is proven: the entry reached section_targets, and
        # collect_targets dropped it.
        s1 = self.st[("c1", "s1")]
        self.assertIn("fig:secret", s1)
        self.assertIn("fig:insol", s1)
        self.assertIn("/solutions/", s1["fig:insol"]["url"])
        rows = collect_targets(self.data, self.targets, self.st)
        for r in rows:
            self.assertNotIn("/solutions/", r["url"])
        keys = {r["key"] for r in rows}
        self.assertNotIn("q9x#fig:secret", keys)
        self.assertNotIn("q9x#fig:insol", keys)

    def test_draft_rows_are_marked(self):
        d = [r for r in self.rows if r["section_slug"] == "s3"]
        self.assertTrue(d)
        self.assertTrue(all(r["draft"] for r in d))
        self.assertFalse(any(r["draft"] for r in self.rows
                             if r["section_slug"] != "s3"))

    def test_positions_follow_book_order(self):
        pos = [r["position"] for r in self.rows]
        self.assertEqual(pos, sorted(set(pos)))
        self.assertLess(self.by_key["c1h"]["position"],
                        self.by_key["q9x"]["position"])
        s1 = [r["position"] for r in self.rows if r["section_slug"] == "s1"]
        s2 = [r["position"] for r in self.rows if r["section_slug"] == "s2"]
        self.assertLess(max(s1), min(s2))

    def test_long_keys_are_skipped(self):
        long_id = "x" * 210
        self.data["chapters"][0]["sections"][0]["anchors"].append(
            {"type": "figure", "id": long_id})
        self.st[("c1", "s1")][long_id] = {"label": "Figure 1.9",
                                          "url": f"/c1/s1/#{long_id}"}
        rows = collect_targets(self.data, self.targets, self.st)
        self.assertFalse([r for r in rows if r["key"].endswith(long_id)])

    def test_unlisted_anchor_kind_from_id(self):
        self.st[("c1", "s2")]["lst:main"] = {"label": "Listing 1.1",
                                             "url": "/c1/s2/#lst:main"}
        rows = collect_targets(self.data, self.targets, self.st)
        r = [r for r in rows if r["key"] == "r2d#lst:main"][0]
        self.assertEqual(r["kind"], "listing")


class CaptionTests(SimpleTestCase):
    def test_caption_for(self):
        html = (
            '<figure id="fig:a" class="figure"><img>'
            '<figcaption class="figure-caption"><span class="fignum">'
            'Figure 4.2:</span> Step response</figcaption></figure>'
            '<table id="tbl:x"><caption><span class="fignum">Table 1.1:'
            '</span> Pins</caption><tr><td>1</td></tr></table>'
            '<div id="lst:m" data-caption="Main loop"><pre>x</pre></div>'
            '<span id="eq:q">x</span>')
        self.assertEqual(caption_for(html, "fig:a"), "Step response")
        self.assertEqual(caption_for(html, "tbl:x"), "Pins")
        self.assertEqual(caption_for(html, "lst:m"), "Main loop")
        self.assertEqual(caption_for(html, "eq:q"), "")
        self.assertEqual(caption_for(html, "nope"), "")

    def test_subfigures_use_outer_caption(self):
        html = ('<figure id="fig:m" class="figure subfigures">'
                '<figure class="subfigure"><figcaption>(a) left</figcaption>'
                '</figure><figcaption>Both panels</figcaption></figure>')
        self.assertEqual(caption_for(html, "fig:m"), "Both panels")

    def test_title_is_plain_and_cut(self):
        cap = "<em>Gain</em> &amp; phase " * 12
        html = f'<figure id="fig:l"><figcaption>{cap}</figcaption></figure>'
        t = caption_for(html, "fig:l")
        self.assertLessEqual(len(t), 80)
        self.assertTrue(t.endswith("…"))
        self.assertNotIn("<", t)
        self.assertIn("Gain & phase", t)
        self.assertNotIn("&amp;", t)

    def test_staff_only_ids(self):
        html = ('<p id="a">x</p><div class="staff-only"><p id="b">y</p></div>')
        self.assertEqual(staff_only_ids(html), {"b"})
