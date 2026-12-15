"""Per-section capture of cross-reference targets and the rows built from it."""
import json
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings

from parody_web.booktargets import (
    caption_for, collect_targets, edition_name, key_for_url, released_editions,
    resolve, search, staff_only_ids, targets_in)
from parody_web.models import Book, BookTarget, Chapter, Section
from parody_web.numbering import number_artifact
from parody_web.signals import book_imported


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

    def test_data_id_is_not_an_id(self):
        html = ('<p data-id="b">x</p><div class="staff-only"><p id="b">y</p>'
                '</div>')
        self.assertEqual(staff_only_ids(html), {"b"})

    def test_titles_lose_backticks_and_math_delimiters(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"Modulo of dividends \(0\)-\(9\)"),
                         "Modulo of dividends 0-9")
        self.assertEqual(_plain("`hello-world`"), "hello-world")
        self.assertEqual(_plain(r"Gain $K_p$ and \[x\]"), "Gain K_p and x")

    def test_titles_lose_tex_commands(self):
        from parody_web.booktargets import _plain
        cases = {
            r"SPI and $\text{I}^2\text{C}$ lines": "SPI and I²C lines",
            "The pole ratio \\(\\lambda_2/\\lambda_1\\) for the overdamped damping ratio \\(\\zeta\\)\u2060.":
                "The pole ratio λ₂/λ₁ for the overdamped damping ratio ζ.",
            "load angular velocity \\(\\Omega_J\\)\u2060.": "load angular velocity Ω_J.",
            r"Power Transistor Amplifiers `\NoCaseChange{Without}`{=latex} Feedback":
                "Power Transistor Amplifiers Without Feedback",
            r"(a) $S = \begin{bmatrix}1 & 0\\0 & 1 \end{bmatrix}$": "(a) S = [1 0; 0 1]",
            r"State transition table. \(\times\): irrelevant input, \(\circ\): no change in output.":
                "State transition table. ×: irrelevant input, ∘: no change in output.",
            r"pulse modulation via $\mathit{run}$ DIO output": "pulse modulation via run DIO output",
            "conversion of \\(x=V_\\text{IN}/V_\\text{ref} = 0.7\\)\u2060.": "conversion of x=V_IN/V_ref = 0.7.",
            r"The $\overline{s}$-plane root locus": "The s\u0305-plane root locus",
            "reference function \\(\\Theta_R(t)\\)\u2060.": "reference function Θ_R(t).",
            r"duty cycle $\delta$": "duty cycle δ",
            r"a phase of $90^\circ$": "a phase of 90°",
            r"a phase of $90^{\circ}$": "a phase of 90°",
            r"Display $$x_{1}$$ here": "Display x₁ here",
        }
        for raw, want in cases.items():
            got = _plain(raw)
            self.assertEqual(got, want)
            self.assertNotIn("\\", got)
            self.assertNotIn("{", got)

    def test_tex_cleanup_leaves_code_and_prose_alone(self):
        from parody_web.booktargets import _plain
        cases = {
            r"Escape sequences like `\n`": r"Escape sequences like \n",
            "Use `TIM_2` and `x_1`": "Use TIM_2 and x_1",
            "The `struct {…}` syntax": "The struct {…} syntax",
            r"Paths like C:\Users": r"Paths like C:\Users",
            "Writing the `printf_lcd` display function":
                "Writing the printf_lcd display function",
        }
        for raw, want in cases.items():
            self.assertEqual(_plain(raw), want)

    def test_more_tex_forms_in_math(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"$\frac{a}{b}$"), "a/b")
        self.assertEqual(_plain(r"$\frac{a+b}{c}$"), "(a+b)/c")
        self.assertEqual(_plain(r"$\sqrt{x}$"), "\u221ax")
        self.assertEqual(_plain(r"$\sqrt{a+b}$"), "\u221a(a+b)")
        self.assertEqual(_plain(r"$\left(x\right)$"), "(x)")
        self.assertEqual(_plain(r"$\left.x\right|$"), "x|")
        self.assertEqual(_plain(r"$a\!b$"), "ab")
        self.assertEqual(_plain(r"$a \\ b$"), "a; b")
        self.assertEqual(_plain(r"$\{a, b\}$"), "{a, b}")
        self.assertEqual(_plain(r"$\overline{\omega_{n}}$"), "\u03c9\u0305\u2099\u0305")

    def test_left_right_with_backslash_delimiters(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"$\left\{x\right\}$"), "{x}")
        self.assertEqual(_plain(r"$\left\|x\right\|$"), "\u2016x\u2016")
        self.assertEqual(_plain(r"$\left\langle x\right\rangle$"), "\u27e8x\u27e9")
        self.assertEqual(_plain(r"$\left\lfloor x\right\rfloor$"), "\u230ax\u230b")

    def test_escaped_dollar_is_not_math(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"Pay \$5 for TIM_2 and $6"), "Pay $5 for TIM_2 and $6")

    def test_structure_does_not_glue_onto_a_command(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"$\omega\frac{a}{b}$"), "\u03c9a/b")
        self.assertEqual(_plain(r"$2\pi\frac{d}{T}$"), "2\u03c0d/T")
        self.assertEqual(_plain(r"$\omega\overline{x}$"), "\u03c9x\u0305")
        self.assertEqual(_plain(r"$\overline{\frac{a}{b}}$"), "a\u0305/\u0305b\u0305")
        for raw in (r"$\omega\frac{a}{b}$", r"$\omega\overline{x}$", r"$\frac\alpha\beta$"):
            self.assertFalse(any(ord(c) < 32 for c in _plain(raw)), raw)

    def test_structure_takes_a_control_word_as_an_argument(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"$\frac\alpha\beta$"), "\u03b1/\u03b2")
        self.assertEqual(_plain(r"$\sqrt\pi$"), "\u221a\u03c0")
        self.assertEqual(_plain(r"$\frac 12$"), "1/2")

    def test_dollars_that_are_not_math(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain("The $35 Pi and the $4 Pico"), "The $35 Pi and the $4 Pico")
        self.assertEqual(_plain("Cost $5 or $6"), "Cost $5 or $6")
        self.assertEqual(_plain("From $5 to $x$"), "From $5 to x")
        self.assertEqual(_plain("$x$5"), "$x$5")
        self.assertEqual(_plain("$ x$ and $x $"), "$ x$ and $x $")

    def test_a_fraction_is_grouped_inside_another_form(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"$\sqrt{\frac{a}{b}}$"), "\u221a(a/b)")
        self.assertEqual(_plain(r"$\frac{\frac{a}{b}}{c}$"), "(a/b)/c")

    def test_more_delimiter_symbols(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain(r"$\left\vert x\right\vert$"), "|x|")
        self.assertEqual(_plain(r"$\left\lbrace x\right\rbrace$"), "{x}")
        self.assertEqual(_plain(r"$\left\lVert x\right\rVert$"), "\u2016x\u2016")
        self.assertEqual(_plain(r"$\left\lvert x\right\rvert$"), "|x|")
        self.assertEqual(_plain(r"$\left\Vert y\right\Vert$"), "\u2016y\u2016")
        self.assertEqual(_plain(r"$S = \lbrace\rbrace$"), "S = {}")

    def test_cut_keeps_combining_marks_with_their_letter(self):
        from parody_web.booktargets import _plain
        self.assertEqual(_plain("$" + r"\overline{s}" * 50 + "$"), "s\u0305" * 39 + "\u2026")


def _import(art):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, "a.json")
        p.write_text(json.dumps(art))
        call_command("import_artifact", str(p), "--slug", "b")


class _Receiver:
    def __init__(self, on_call=None):
        self.books, self.on_call = [], on_call

    def __call__(self, sender, book, **kw):
        self.books.append(book)
        if self.on_call:
            self.on_call(book)


@override_settings(BOOK_SLUG="b")
class StoreTargetsTests(TestCase):
    def _connect(self, on_call=None):
        rec = _Receiver(on_call)
        book_imported.connect(rec)
        self.addCleanup(book_imported.disconnect, rec)
        return rec

    def test_import_stores_targets(self):
        _import(_artifact())
        book = Book.objects.get(slug="b")
        _, _, _, rows = _run()
        stored = BookTarget.objects.filter(book=book)
        self.assertEqual(
            [t.key for t in stored.order_by("position")],
            [r["key"] for r in rows])
        fig = stored.get(key="q9x#fig:bode")
        self.assertEqual(fig.section, Section.objects.get(book=book, slug="s1"))
        self.assertEqual(fig.title, "Bode plot of the plant")
        self.assertTrue(stored.get(key="d3f#fig:wip").draft)

    def test_reimport_replaces_targets(self):
        _import(_artifact())
        art = _artifact()
        art["chapters"][0]["sections"][0]["html"] = art["chapters"][0][
            "sections"][0]["html"].replace("Bode plot of the plant", "Nyquist")
        _import(art)
        rows = BookTarget.objects.filter(key="q9x#fig:bode")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows[0].title, "Nyquist")

    def test_import_sends_book_imported_once_per_edition(self):
        rec = self._connect()
        _import(_artifact())
        self.assertEqual(rec.books, [Book.objects.get(slug="b")])

    def test_signal_fires_after_commit(self):
        seen = []
        self._connect(lambda book: seen.append(
            BookTarget.objects.filter(book=book).exists()))
        _import(_artifact())
        self.assertEqual(seen, [True])

    def test_publish_and_unpublish_send_book_imported(self):
        art = _artifact()
        art["edition"] = {"id": "ed1"}
        _import(art)
        rec = self._connect()
        call_command("unpublish_edition", "ed1", "--slug", "b")
        call_command("publish_edition", "ed1", "--slug", "b")
        book = Book.objects.get(slug="b")
        self.assertEqual(rec.books, [book, book])
        self.assertEqual([b.draft for b in rec.books], [True, False])

    def test_reimport_with_item_now_draft_unresolves(self):
        art = _artifact()
        art["edition"] = {"id": "ed1"}
        _import(art)
        key = "q9x#fig:bode"
        self.assertIsNotNone(resolve(key, "ed1", book_slug="b"))
        art = _artifact()
        art["edition"] = {"id": "ed1"}
        art["chapters"][0]["sections"][0]["draft"] = True
        _import(art)
        self.assertIsNone(resolve(key, "ed1", book_slug="b"))
        self.assertNotIn(key, [t.key for t in search("bode", book_slug="b")])


@override_settings(BOOK_SLUG="rtc")
class LookupTests(TestCase):
    def setUp(self):
        self.ed1 = Book.objects.create(
            slug="rtc", edition_id="ed1", edition_default=True, edition_order=0,
            edition_title="First edition (myRIO)", title="RTC")
        self.ed2 = Book.objects.create(
            slug="rtc", edition_id="ed2", edition_order=1,
            edition_title="Second edition (T2)", title="RTC")
        self.pos = 0
        self.secs = {}
        for b in (self.ed1, self.ed2):
            ch = Chapter.objects.create(book=b, slug="ch4", title="Four")
            self.secs[b.edition_id] = Section.objects.create(
                book=b, chapter=ch, slug="freq", title="Frequency", hash="q9x")
        s1, s2 = self.secs["ed1"], self.secs["ed2"]
        self.bode1 = self._t(self.ed1, "q9x#fig:bode", "Figure 4.2",
                             "Bode plot of the plant", "figure", s1)
        self.bode2 = self._t(self.ed2, "q9x#fig:bode", "Figure 5.1",
                             "Bode plot of the plant", "figure", s2)
        self._t(self.ed1, "q9x#eq:tf", "Equation (4.3)", "", "equation", s1)
        self._t(self.ed1, "q9x", "Section 4.2", "Frequency response",
                "section", s1)
        self._t(self.ed1, "q9x#fig:wip", "Figure 4.9", "Work in progress",
                "figure", s1, draft=True)
        self._t(self.ed2, "t2k#fig:t2", "Figure 5.2", "T2 board", "figure", None)
        self._t(self.ed1, "h7k", "Section 3.2", "Interrupts", "section", None,
                code="h7k")

    def _t(self, book, key, label, title, kind, section, draft=False, code=""):
        self.pos += 1
        return BookTarget.objects.create(
            book=book, section=section, key=key, label=label, title=title,
            kind=kind, url="/x/", position=self.pos, draft=draft, code=code)

    def test_resolve_in_its_edition(self):
        self.assertEqual(resolve("q9x#fig:bode", "ed1").label, "Figure 4.2")
        self.assertEqual(resolve("q9x#fig:bode", "ed2").label, "Figure 5.1")

    def test_resolve_no_edition_means_default(self):
        self.assertEqual(resolve("q9x#fig:bode").book.edition_id, "ed1")

    def test_resolve_falls_back_to_newest_released(self):
        self.assertEqual(resolve("t2k#fig:t2", "ed1").book.edition_id, "ed2")
        self.ed2.draft = True
        self.ed2.save()
        self.assertEqual(
            resolve("q9x#fig:bode", "ed2").book.edition_id, "ed1")

    def test_resolve_is_few_queries(self):
        with self.assertNumQueries(1):
            t = resolve("q9x#fig:bode", "ed1")
            t.book.edition_id, edition_name(t.book)
        with self.assertNumQueries(2):   # the fallback to a newer edition
            t = resolve("t2k#fig:t2", "ed1")
            t.book.edition_id, edition_name(t.book)
        with self.assertNumQueries(2):
            self.assertIsNone(resolve("nope", "ed1"))

    def test_lookups_do_not_load_the_heavy_book_fields(self):
        heavy = {"book_metadata", "videos", "apocrypha", "parts", "errata"}
        for t in (resolve("q9x#fig:bode", "ed1"), *search("fig")):
            self.assertTrue(heavy <= t.book.get_deferred_fields(), t)
        for b in released_editions():
            self.assertTrue(heavy <= b.get_deferred_fields())
            self.assertTrue(b.edition_id)
            self.assertTrue(b.edition_title)

    def test_search_is_one_query_however_many_rows(self):
        with self.assertNumQueries(1):
            found = search("fig")
            self.assertGreater(len(found), 1)
            for t in found:
                t.book.edition_id, t.book.edition_title, edition_name(t.book)

    def test_key_for_url_is_lean(self):
        with self.assertNumQueries(3):
            self.assertEqual(key_for_url("/ch4/freq/", "", "fig:bode"),
                             ("q9x#fig:bode", "ed1"))

    def test_drafts_never_resolve(self):
        self.assertIsNone(resolve("q9x#fig:wip", "ed1"))
        for q in ("fig", "wip"):
            self.assertNotIn("q9x#fig:wip", [t.key for t in search(q)])

    def test_search_examples(self):
        self.assertTrue(search("figu")[0].label.startswith("Figure"))
        self.assertEqual(search("fig4.2")[0].label, "Figure 4.2")
        first = search("4.2")[0]
        self.assertIn(first.label, ("Figure 4.2", "Section 4.2"))
        self.assertEqual(first.book.edition_id, "ed1")
        self.assertIn("Figure 4.2", [t.label for t in search("bode")])
        self.assertIn("Equation (4.3)", [t.label for t in search("eq4")])
        res = search("sec")
        self.assertTrue(res)
        self.assertTrue(all(t.label.startswith("Section") for t in res))
        self.assertEqual(search(""), [])
        self.assertEqual(search("   "), [])
        self.assertLessEqual(len(search("f", limit=8)), 8)

    def test_search_default_edition_first(self):
        eds = [t.book.edition_id for t in search("bode")]
        self.assertEqual(eds, ["ed1", "ed2"])

    def test_released_editions(self):
        self.assertEqual(released_editions(), [self.ed1, self.ed2])
        self.ed2.draft = True
        self.ed2.save()
        self.assertEqual(released_editions(), [self.ed1])

    def test_edition_name(self):
        self.assertEqual(edition_name(self.ed1), "myRIO")
        self.assertEqual(edition_name(self.ed2), "T2")
        self.ed1.edition_title = "Plain"
        self.assertEqual(edition_name(self.ed1), "Plain")
        self.ed1.edition_title = ""
        self.assertEqual(edition_name(self.ed1), "ed1")

    def test_targets_in(self):
        # Draft rows are never offered, so the draft key is absent.
        self.assertEqual(
            sorted(targets_in(self.secs["ed1"])),
            ["q9x", "q9x#eq:tf", "q9x#fig:bode"])

    def test_key_for_url(self):
        self.assertEqual(key_for_url("/ch4/freq/"), ("q9x", "ed1"))
        self.assertEqual(key_for_url("/ch4/freq/", "ed=ed2", "fig:bode"),
                         ("q9x#fig:bode", "ed2"))
        self.assertEqual(key_for_url("/ch4/freq/", "", "nope"), ("q9x", "ed1"))
        self.assertEqual(key_for_url("/h7k"), ("h7k", "ed1"))
        self.assertIsNone(key_for_url("/ch4/freq/solutions/ex1/"))
        self.assertIsNone(key_for_url("/nothing/here/"))
