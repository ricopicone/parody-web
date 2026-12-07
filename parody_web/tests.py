"""Book-host: artifact import, native Django rendering, and auth gating.

The host imports the FULL artifact; the public sees only online-only sections,
the private parts are gated behind login (only the owner has an account)."""
import json
import re
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.http import Http404
from django.test import (Client, RequestFactory, SimpleTestCase, TestCase,
                         override_settings)

from parody_web.access import DefaultPolicy, get_policy, validate_policy
from parody_web.books import resolve_slug, validate_resolver
from parody_web.models import Book, Section
from parody_web.numbering import number_artifact, _num_components, _consecutive
from parody_web.theme import theme_css, validate_theme
from parody_web.templatetags.parody_web import render_book

ARTIFACT = {
    "schema_version": 2,
    "slug": "demo-book",
    "title": "Demo Book",
    "author": ["A. Author"],
    "book": {"name": "Demo", "editions": [{"id": "0", "isbn": "978-test"}]},
    "chapters": [{
        "title": "Hardware", "slug": "hardware", "hash": "h1",
        "sections": [
            {"title": "Hardware", "slug": "lead-in", "hash": "li",
             "online_only": True,
             "html": "<p>This chapter introduces the LEADINPROSE.</p>"},
            {"title": "Specific T1 (public)", "slug": "specific-t1", "hash": "ef",
             "online_only": True,
             "html": '<p>The myRIO via {% media \'notebooks/x.jpg\' %}.</p>'
                     '<details><summary>Specs</summary>'
                     '<div class="version-list-item">SoC: Xilinx</div></details>',
             "online_resources": '<p>Extra: {% cite \'knuth1997\' %}.</p>'},
            {"title": "Licensed Chapter (private)", "slug": "licensed", "hash": "lz",
             "preview": True, "html": "<p>Copyrighted prose.</p>"},
        ],
    }],
}


def _import(slug="demo-book"):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, "a.json")
        p.write_text(json.dumps(ARTIFACT))
        call_command("import_artifact", str(p), "--slug", slug)


class RenderBookFilterTests(TestCase):
    def test_resolves_media_and_strips_unknown(self):
        out = render_book("<img src=\"{% media 'a/b.png' %}\"> {% csrf_token %}")
        self.assertIn("/media/a/b.png", out)
        self.assertNotIn("{%", out)

    def test_cite_and_details_pass_through(self):
        out = render_book("{% cite 'k' %} <details><summary>s</summary>x</details>")
        self.assertIn('class="citation"', out)
        self.assertIn("<details>", out)

    def test_math_braces_do_not_break_page_render(self):
        # LaTeX like \sqrt{\frac{{K_M}^2+BR}{JL}} contains "{{…}}" which Django
        # would parse as a variable tag; without shielding it raises
        # TemplateSyntaxError and every {% media %} on the page stays literal.
        body = (
            "<img src=\"{% media 'a.svg' %}\">"
            '<span class="math display">\\[ \\sqrt{\\frac{{K_M}^2 + B R}{J L}} \\]</span>'
            "<img src=\"{% media 'b.svg' %}\">"
        )
        out = render_book(body)
        self.assertIn("/media/a.svg", out)
        self.assertIn("/media/b.svg", out)
        self.assertNotIn("{%", out)
        self.assertNotIn("book-host: unresolved", out)
        # math text is preserved verbatim for client-side MathJax
        self.assertIn("\\sqrt{\\frac{{K_M}^2 + B R}{J L}}", out)

    def test_code_spans_wraps_backticks_and_escapes(self):
        from parody_web.templatetags.parody_web import code_spans
        out = code_spans("Function `sos2header()` for <C>")
        self.assertEqual(out, "Function <code>sos2header()</code> for &lt;C&gt;")
        # titles with no backticks are just escaped, unchanged otherwise
        self.assertEqual(code_spans("Plain title"), "Plain title")


class CrossRefResolutionTests(TestCase):
    """number_artifact resolves hashref spans, including the comma-separated
    multi-target form ([a,b,c]{.hashref}) the print build emits for \\cref{a,b,c}."""

    def _book(self):
        # two chapters so chapter hashes resolve to "Chapter 1"/"Chapter 2"
        return {
            "chapters": [
                {"title": "One", "slug": "one", "hash": "c1",
                 "sections": [{"title": "S", "slug": "s1", "hash": "s1",
                               "anchors": [], "html": ""}]},
                {"title": "Two", "slug": "two", "hash": "c2",
                 "sections": [{"title": "T", "slug": "t1", "hash": "t1",
                               "anchors": [], "html": ""}]},
            ]
        }

    def test_single_hashref_resolves(self):
        data = self._book()
        data["chapters"][0]["sections"][0]["html"] = (
            '<p>see <span class="hashref">c2</span></p>')
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        # .hashref keeps the label lower-case (task #296); hash-keyed refs
        # (chapters, sections) follow the same rule as typed [@fig:x] refs.
        self.assertIn('<a class="xref" href="/two/t1/">chapter 2</a>', html)

    def test_hashrefs_resolve_inside_problems_and_solutions(self):
        # Problem and solution bodies are lifted out of section html by the
        # build, so this pass never saw them and a cross-reference written
        # inside an exercise printed its own label on the page.
        data = self._book()
        sec = data["chapters"][0]["sections"][0]
        sec["problems"] = {"exe:a": {"title": "A", "content":
                                     '<p>see <span class="hashref">c2</span></p>'}}
        sec["solutions"] = {"exe:a": {"title": "A", "content":
                                      '<p>see <span class="hashref">c2</span></p>'}}
        number_artifact(data)
        for bucket in ("problems", "solutions"):
            body = sec[bucket]["exe:a"]["content"]
            self.assertIn('<a class="xref" href="/two/t1/">chapter 2</a>', body)
            self.assertNotIn('class="hashref"', body)

    def test_typed_crossrefs_resolve_inside_problems_and_solutions(self):
        # A cross-reference typed [@eq:x] reaches the artifact as a pandoc
        # citation span, not a hashref, and the bucket pass resolved hashrefs
        # only — so a solution printed the raw "[@eq:M-through-exponential]"
        # that the same reference in section prose resolved (task #772).
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:euler", "type": "equation"}], "html": "<p>x</p>"}]}]}
        sec = data["chapters"][0]["sections"][0]
        body = ('<p>by <span class="citation" data-cites="eq:euler">'
                '[@eq:euler]</span>, or <span class="citation" '
                'data-cites="eq:euler">[Equation @eq:euler]</span>, '
                '<span class="math inline">\\(\\tag{\\cref{eq:euler}}\\)</span></p>')
        sec["problems"] = {"exe:a": {"title": "A", "content": body}}
        sec["solutions"] = {"exe:a": {"title": "A", "content": body}}
        number_artifact(data)
        for bucket in ("problems", "solutions"):
            out = sec[bucket]["exe:a"]["content"]
            self.assertIn('href="/c/s/#eq:euler">equation (1.1)</a>', out)
            self.assertIn('or Equation <a class="xref"', out)
            self.assertNotIn("@eq:euler", out)
            self.assertNotIn("\\cref", out)

    def test_a_bibliography_citation_in_a_bucket_reads_as_text(self):
        # A solution page carries no References list for an Author (Year) link
        # to land on, and a section must not be credited with a citation that
        # is not in its prose — so a bucket sets the label as unlinked text,
        # locator included. "[@lynch2017, ex. 4.5]" shipped raw on a problem.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [],
                          "html": "<p>x</p>"}]}]}
        sec = data["chapters"][0]["sections"][0]
        sec["solutions"] = {"exe:a": {"title": "A", "content":
            '<p><span class="citation" data-cites="k11">[@k11]</span> and '
            '<span class="citation" data-cites="k11">[@k11, ex. 4.5]</span></p>'}}
        number_artifact(data, references={"k11": {"label": "Kreyszig (2011)",
                                                  "full": "Kreyszig, E. 2011."}})
        out = sec["solutions"]["exe:a"]["content"]
        self.assertIn('<span class="cite">Kreyszig (2011)</span> and '
                      '<span class="cite">Kreyszig (2011, ex. 4.5)</span>', out)
        self.assertNotIn("@k11", out)
        self.assertNotIn("href", out)
        self.assertNotIn("References", sec["html"])

    def test_a_citation_locator_survives_in_prose(self):
        # [@k11, sec. 2.1] rendered "Kreyszig (2011)" — the section the reader
        # was sent to vanished. 96 of these on the Robotics notes.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [], "html":
                '<p>see <span class="citation" data-cites="k11 k12">'
                '[@k11, sec. 2.1; @k12]</span></p>'}]}]}
        number_artifact(data, references={
            "k11": {"label": "Kreyszig (2011)", "full": "Kreyszig, E. 2011."},
            "k12": {"label": "Strang (2016)", "full": "Strang, G. 2016."}})
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<a class="cite" href="#ref-k11">Kreyszig (2011, sec. 2.1)'
                      '</a>, <a class="cite" href="#ref-k12">Strang (2016)</a>',
                      html)

    def test_bucket_resolution_tolerates_odd_shapes(self):
        # Buckets are artifact-supplied, so a missing/blank content field or a
        # non-dict entry must not take the whole numbering pass down.
        data = self._book()
        sec = data["chapters"][0]["sections"][0]
        sec["problems"] = {"a": {"title": "no content"}, "b": "not a dict",
                           "c": {"title": "t", "content": ""}}
        sec["solutions"] = None
        number_artifact(data)  # must not raise

    def test_hashref_case_follows_class_and_key(self):
        # .Hashref capitalizes for a sentence start; an upper-case key letter
        # ([C2], not the bare hash c2) capitalizes too.
        for ref, expect in (('<span class="Hashref">c2</span>', "Chapter 2"),
                            ('<span class="hashref">C2</span>', "Chapter 2"),
                            ('<span class="hashref">c2</span>', "chapter 2")):
            data = self._book()
            data["chapters"][0]["sections"][0]["html"] = f"<p>{ref}</p>"
            number_artifact(data)
            self.assertIn(f'>{expect}</a>',
                          data["chapters"][0]["sections"][0]["html"])

    def test_comma_multitarget_groups_and_links_each(self):
        data = self._book()
        data["chapters"][0]["sections"][0]["html"] = (
            '<p>see <span class="hashref">c1,c2</span></p>')
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        # shared word factored out + pluralized, each number a link, "and" join;
        # .hashref keeps it lower-case ("chapters", not "Chapters").
        self.assertIn('chapters <a class="xref" href="/one/s1/">1</a> and '
                      '<a class="xref" href="/two/t1/">2</a>', html)

    def _eq_section(self, n):
        # a section carrying n numbered equations eq:e1…eq:en (1.1 … 1.n)
        anchors = [{"id": f"eq:e{i}", "type": "equation"} for i in range(1, n + 1)]
        return {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": anchors,
                          "html": ""}]}]}

    def _refs(self, n, keys, cite=True):
        data = self._eq_section(n)
        if cite:
            cites = " ".join(keys)
            at = ";".join("@" + k for k in keys)
            span = f'<span class="citation" data-cites="{cites}">[{at}]</span>'
        else:
            span = f'<span class="hashref">{",".join(keys)}</span>'
        data["chapters"][0]["sections"][0]["html"] = f"<p>see {span}</p>"
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        return re.sub(r'<a[^>]*>(.*?)</a>', r'\1', html)  # drop links for clarity

    def test_two_consecutive_refs_join_with_and(self):
        self.assertIn("equations (1.4) and (1.5)",
                      self._refs(5, ["eq:e4", "eq:e5"]))

    def test_three_consecutive_refs_compress_to_range(self):
        self.assertIn("equations (1.7) to (1.9)",
                      self._refs(9, ["eq:e7", "eq:e8", "eq:e9"]))

    def test_non_consecutive_refs_listed_with_oxford_and(self):
        self.assertIn("equations (1.1), (1.3), and (1.5)",
                      self._refs(5, ["eq:e1", "eq:e3", "eq:e5"]))

    def test_run_and_gap_mix_range_with_list(self):
        self.assertIn("equations (1.1) and (1.6) to (1.8)",
                      self._refs(8, ["eq:e1", "eq:e6", "eq:e7", "eq:e8"]))

    def test_out_of_order_refs_are_sorted_then_compressed(self):
        # cleveref sort&compress: order in the source doesn't matter
        self.assertIn("equations (1.1) to (1.7)",
                      self._refs(7, ["eq:e3", "eq:e1", "eq:e2", "eq:e7",
                                     "eq:e5", "eq:e4", "eq:e6"]))

    def test_hashref_comma_form_also_compresses(self):
        # the \cref{a,b,c} (comma) carrier gets the same treatment as [@a;@b;@c]
        self.assertIn("equations (1.4) to (1.6)",
                      self._refs(6, ["eq:e4", "eq:e5", "eq:e6"], cite=False))

    def test_links_preserved_on_range_endpoints(self):
        # the endpoints of a range are still real links (middle is implied)
        data = self._eq_section(9)
        data["chapters"][0]["sections"][0]["html"] = (
            '<p>see <span class="citation" data-cites="eq:e7 eq:e8 eq:e9">'
            '[@eq:e7;@eq:e8;@eq:e9]</span></p>')
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<a class="xref" href="/c/s/#eq:e7">(1.7)</a> to '
                      '<a class="xref" href="/c/s/#eq:e9">(1.9)</a>', html)
        self.assertNotIn("#eq:e8", html)  # interior reference is not shown

    def test_edition_query_baked_into_xref_urls(self):
        # a non-default edition bakes ?ed=<id> into its cross-ref links so
        # in-edition navigation stays on that edition.
        data = self._book()
        data["chapters"][0]["sections"][0]["html"] = (
            '<p>see <span class="hashref">c2</span></p>')
        number_artifact(data, edition_query="?ed=ed1")
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('href="/two/t1/?ed=ed1"', html)

    def test_partial_multitarget_left_as_is(self):
        # if any member is unresolved we don't render a half-broken ref
        data = self._book()
        data["chapters"][0]["sections"][0]["html"] = (
            '<p>see <span class="hashref">c1,zz</span></p>')
        number_artifact(data)
        self.assertIn('<span class="hashref">c1,zz</span>',
                      data["chapters"][0]["sections"][0]["html"])

    def test_subfigure_float_shares_number_with_lettered_panels(self):
        # ::: {.subfigures #fig:multi} → one "Figure 1.2", panels (a)/(b);
        # a plain figure before it takes 1.1 (panels aren't counted as figures).
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "fig:solo", "type": "figure"},
                {"id": "fig:multi", "type": "figure"},
                {"id": "fig:pa", "type": "figure"},
                {"id": "fig:pb", "type": "figure"},
            ], "html":
                '<figure id="fig:solo" class="figure"><img>'
                '<figcaption class="figure-caption">Solo.</figcaption></figure>'
                '<p>see <span class="hashref">fig:multi</span> and '
                '<span class="hashref">fig:pb</span></p>'
                '<figure id="fig:multi" class="figure subfigures" data-rows="1">'
                '<figure id="fig:pa" class="subfigure"><img>'
                '<figcaption>First.</figcaption></figure>'
                '<figure id="fig:pb" class="subfigure"><img>'
                '<figcaption>Second.</figcaption></figure>'
                '<figcaption class="subfigures-caption">Both.</figcaption></figure>'}]}]}
        targets = number_artifact(data)
        self.assertEqual(targets["fig:solo"]["label"], "Figure 1.1")
        self.assertEqual(targets["fig:multi"]["label"], "Figure 1.2")
        self.assertEqual(targets["fig:pa"]["label"], "Figure 1.2a")
        self.assertEqual(targets["fig:pb"]["label"], "Figure 1.2b")
        html = data["chapters"][0]["sections"][0]["html"]
        # refs resolve; captions get the shared number + panel letters injected.
        # lowercase keys ([fig:…]) render lowercase labels (task #296).
        self.assertIn('<a class="xref" href="/c/s/#fig:multi">figure 1.2</a>', html)
        self.assertIn('<a class="xref" href="/c/s/#fig:pb">figure 1.2b</a>', html)
        self.assertIn('<span class="fignum">Figure 1.2:</span>', html)
        self.assertIn('<span class="subfignum">(a)</span> First.', html)

    def test_synthesized_section_anchor_is_not_a_subsection(self):
        # The artifact writer synthesizes the section's own cross-reference
        # anchor when no heading carries the frontmatter id, marking it
        # is_section but declaring level 2 (the ## it stands in for). Reading
        # the level alone made it the *first subsection*: it took C.m.1 and
        # pushed every real ## down one, so no section had a .1 (#573).
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [
                # a preceding numbered section, so the one under test is 1.2 and
                # a stray trailing ".1" cannot be mistaken for a correct "1.1"
                {"title": "One", "slug": "one", "hash": "s1", "anchors": [
                    {"id": "one", "type": "heading", "level": 1, "title": "One",
                     "hash": "s1"},
                ], "html": ""},
                {"title": "Two", "slug": "two", "hash": "s2", "anchors": [
                    {"id": "two", "type": "heading", "level": 2, "title": "Two",
                     "is_section": True, "hash": "s2"},
                    {"id": "alpha", "type": "heading", "level": 2, "title": "Alpha",
                     "hash": "a1"},
                    {"id": "beta", "type": "heading", "level": 2, "title": "Beta",
                     "hash": "b1"},
                ], "html": ""},
            ]}]}
        targets = number_artifact(data)
        # the section is the section — two parts, no trailing .1
        self.assertEqual(targets["s2"]["label"], "Section 1.2")
        self.assertEqual(targets["s2"]["url"], "/c/two/")
        # and it consumes no subsection number: the first ## is .1
        self.assertEqual(targets["a1"]["label"], "Section 1.2.1")
        self.assertEqual(targets["b1"]["label"], "Section 1.2.2")

    def test_example_gets_numbered_label_injected(self):
        # ::: {.example} → numbered per chapter; pass 2 injects an "Example N.n"
        # label at the top of the box (CSS draws the corner-bracket frame). The
        # label lands on the outer .example div only, never .example-solution.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "exa-a", "type": "example", "hash": "e9"},
                {"id": "exa-b", "type": "example", "hash": "y4"},
            ], "html":
                '<div id="exa-a" class="example" data-h="e9"><div>'
                '<p>Problem one.</p></div>'
                '<div class="example-solution"><p>Solution one.</p></div></div>'
                '<p>see <span class="hashref">exa-b</span></p>'
                '<div id="exa-b" data-env-type="example" class="example" '
                'data-h="y4"><p>Problem two.</p></div>'}]}]}
        targets = number_artifact(data)
        self.assertEqual(targets["exa-a"]["label"], "Example 1.1")
        self.assertEqual(targets["exa-b"]["label"], "Example 1.2")
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<div id="exa-a" class="example" data-h="e9">'
                      '<div class="example-label">Example 1.1</div>', html)
        # works regardless of attribute order (id before/after class)
        self.assertIn('<div class="example-label">Example 1.2</div>'
                      '<p>Problem two.</p>', html)
        # the label is injected once per example, not into .example-solution
        self.assertEqual(html.count('class="example-label"'), 2)
        self.assertIn('<a class="xref" href="/c/s/#exa-b">example 1.2</a>', html)

    def test_problems_and_lab_problems_use_separate_counters(self):
        # ::: {.exercise} → "Problem C.n"; ::: {.exercise .lab} → "Problem LC.k"
        # on its own counter. Headings say "Problem" for both (the book's
        # exercise-name); cross-refs say "problem" / "lab problem" (its
        # crefnames). Task #499.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "p1", "type": "exercise", "hash": "p1"},
                {"id": "l1", "type": "exercise", "hash": "l1", "lab": True},
                {"id": "p2", "type": "exercise", "hash": "p2"},
                {"id": "l2", "type": "exercise", "hash": "l2", "lab": True},
            ], "html": ""}]}]}
        targets = number_artifact(data)
        self.assertEqual(targets["p1"]["label"], "Problem 1.1")
        self.assertEqual(targets["p2"]["label"], "Problem 1.2")
        self.assertEqual(targets["l1"]["label"], "Lab problem L1.1")
        self.assertEqual(targets["l2"]["label"], "Lab problem L1.2")

    def test_problem_counters_persist_across_sections_reset_at_chapter(self):
        # the per-chapter counters must persist across sections within a
        # chapter (not reset per-section) and reset only at the chapter
        # boundary — the existing counter tests only cover a single
        # chapter/section, so this was untested (task #499 F5).
        data = {"chapters": [
            {"title": "One", "slug": "one", "hash": "c1", "sections": [
                {"title": "A", "slug": "a", "anchors": [
                    {"id": "p1", "type": "exercise", "hash": "p1"},
                    {"id": "l1", "type": "exercise", "hash": "l1", "lab": True},
                ], "html": ""},
                {"title": "B", "slug": "b", "anchors": [
                    {"id": "p2", "type": "exercise", "hash": "p2"},
                    {"id": "l2", "type": "exercise", "hash": "l2", "lab": True},
                ], "html": ""},
            ]},
            {"title": "Two", "slug": "two", "hash": "c2", "sections": [
                {"title": "A", "slug": "a2", "anchors": [
                    {"id": "p3", "type": "exercise", "hash": "p3"},
                    {"id": "l3", "type": "exercise", "hash": "l3", "lab": True},
                ], "html": ""},
            ]},
        ]}
        targets = number_artifact(data)
        # chapter 1, section A: first of each
        self.assertEqual(targets["p1"]["label"], "Problem 1.1")
        self.assertEqual(targets["l1"]["label"], "Lab problem L1.1")
        # chapter 1, section B: counters persist across the section boundary
        self.assertEqual(targets["p2"]["label"], "Problem 1.2")
        self.assertEqual(targets["l2"]["label"], "Lab problem L1.2")
        # chapter 2: counters reset at the chapter boundary
        self.assertEqual(targets["p3"]["label"], "Problem 2.1")
        self.assertEqual(targets["l3"]["label"], "Lab problem L2.1")

    def test_lab_problem_multirefs_sort_and_compress(self):
        # _num_components used to return None for "L4.1" (the "L4" component
        # matched neither the arabic nor the appendix-letter form), so a
        # multi-target ref to lab problems fell back to document order with no
        # ranges. Task #499 F4: it should sort&compress exactly like every
        # other numbered kind.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": f"l{i}", "type": "exercise", "hash": f"l{i}", "lab": True}
                for i in range(1, 4)
            ], "html":
                '<p>see <span class="hashref">l3,l1,l2</span></p>'}]}]}
        number_artifact(data)
        html = re.sub(r'<a[^>]*>(.*?)</a>', r'\1',
                      data["chapters"][0]["sections"][0]["html"])
        # out-of-order refs sorted, and a run of 3 compresses to a range
        self.assertIn("lab problems L1.1 to L1.3", html)

    def test_lab_and_nonlab_numbers_never_compress_together(self):
        # L4.1 and 4.1 collide on their digits but must stay in separate sort
        # domains, at the _num_components/_consecutive level that
        # _compress_refs relies on (task #499 F4).
        lab, arabic = _num_components("L4.1"), _num_components("4.1")
        self.assertIsNotNone(lab)
        self.assertIsNotNone(arabic)
        self.assertNotEqual(lab, arabic)
        self.assertFalse(_consecutive(lab, _num_components("4.2")))
        self.assertFalse(_consecutive(arabic, _num_components("L4.2")))

    def test_problem_crossrefs_follow_reference_site_case(self):
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "p1", "type": "exercise", "hash": "p1"},
                {"id": "l1", "type": "exercise", "hash": "l1", "lab": True},
            ], "html": '<p><span class="hashref">p1</span> '
                       '<span class="Hashref">l1</span></p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('>problem 1.1</a>', html)
        self.assertIn('>Lab problem L1.1</a>', html)

    def test_chapter_start_zero_offsets_numbering(self):
        # chapter_start: 0 (RTC) → first chapter is "0"; its section, figure and
        # the chapter cross-ref all inherit it (0.1, Figure 0.1, "Chapter 0").
        # The next chapter is "1"; appendix chapters stay lettered (A).
        data = {"chapter_start": 0, "chapters": [
            {"title": "Zero", "slug": "zero", "hash": "z1", "sections": [
                {"title": "Intro", "slug": "intro", "hash": "i1", "anchors": [
                    {"id": "intro", "type": "heading", "level": 1, "hash": "i1"},
                    {"id": "fig:a", "type": "figure"}],
                 "html": '<figure id="fig:a" class="figure"><img>'
                         '<figcaption class="figure-caption">A.</figcaption></figure>'}]},
            {"title": "One", "slug": "one", "hash": "o1", "sections": [
                {"title": "More", "slug": "more", "anchors": [], "html": ""}]},
            {"title": "App", "slug": "app", "hash": "a1", "appendix": True,
             "sections": [{"title": "X", "slug": "x", "anchors": [], "html": ""}]},
        ]}
        targets = number_artifact(data)
        self.assertEqual(data["chapters"][0]["number"], "0")
        self.assertEqual(data["chapters"][1]["number"], "1")
        self.assertEqual(data["chapters"][2]["number"], "A")  # appendix unaffected
        self.assertEqual(targets["z1"]["label"], "Chapter 0")
        self.assertEqual(data["chapters"][0]["sections"][0]["number"], "0.1")
        self.assertEqual(targets["i1"]["label"], "Section 0.1")
        self.assertEqual(targets["fig:a"]["label"], "Figure 0.1")

    def test_chapter_start_defaults_to_one(self):
        # No chapter_start in the artifact → first chapter numbers from 1.
        data = {"chapters": [
            {"title": "One", "slug": "one", "hash": "c1",
             "sections": [{"title": "S", "slug": "s", "anchors": [], "html": ""}]}]}
        number_artifact(data)
        self.assertEqual(data["chapters"][0]["number"], "1")

    def test_ref_label_follows_key_case(self):
        # task #296: lookup is case-insensitive but the label follows the key's
        # case — [@fig:x] -> "figure 1.1", [@Fig:x] -> "Figure 1.1". The
        # capitalized citation must resolve at all (it didn't before: the
        # target is keyed lowercase, so a case-sensitive .get missed it).
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "fig:plot", "type": "figure"}], "html":
                '<figure id="fig:plot"><img><figcaption>A plot.</figcaption>'
                '</figure>'
                '<p>lower <span class="citation" data-cites="fig:plot">'
                '[@fig:plot]</span>, upper <span class="citation" '
                'data-cites="Fig:plot">[@Fig:plot]</span>, hashref '
                '<span class="hashref">Fig:plot</span>.</p>'}]}]}
        targets = number_artifact(data)
        # the stored label is canonical (capitalized); case is applied per-ref
        self.assertEqual(targets["fig:plot"]["label"], "Figure 1.1")
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('href="/c/s/#fig:plot">figure 1.1</a>', html)  # [@fig:…]
        self.assertIn('href="/c/s/#fig:plot">Figure 1.1</a>', html)  # [@Fig:…]

    def test_equation_refs_are_parenthesized(self):
        # task #296 follow-up: equation cross-refs read "equation (3.2)".
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:euler", "type": "equation"}], "html":
                '<p>see <span class="citation" data-cites="eq:euler">'
                '[@eq:euler]</span> and <span class="citation" '
                'data-cites="Eq:euler">[@Eq:euler]</span>.</p>'}]}]}
        targets = number_artifact(data)
        self.assertEqual(targets["eq:euler"]["label"], "Equation (1.1)")
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('href="/c/s/#eq:euler">equation (1.1)</a>', html)
        self.assertIn('href="/c/s/#eq:euler">Equation (1.1)</a>', html)

    def test_heading_refs_resolve_by_id_as_well_as_hash(self):
        # task #500: headings registered cross-ref targets under their 2-char
        # hash ONLY, unlike figures/tables/equations/infoboxes, which register
        # both id and hash. A ref written with the heading's id
        # ([@sec:character-codes]) therefore found no target and fell through
        # raw, even though the heading and its id are in the artifact.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [
                {"title": "S", "slug": "s", "hash": "s1", "anchors": [
                    {"id": "sec:memory", "type": "heading", "level": 1,
                     "hash": "s1"},
                    {"id": "sec:character-codes", "type": "heading", "level": 2,
                     "title": "Character codes", "hash": "76"}],
                 "html": ""},
                {"title": "T", "slug": "t", "hash": "t1", "anchors": [],
                 "html":
                    '<p>cite <span class="citation" data-cites="sec:character-codes">'
                    '[@sec:character-codes]</span>, upper <span class="citation" '
                    'data-cites="Sec:character-codes">[@Sec:character-codes]</span>, '
                    'hashref <span class="hashref">sec:character-codes</span>, '
                    'top <span class="hashref">sec:memory</span>.</p>'}]}]}
        targets = number_artifact(data)
        # id and hash address the same target, with the same label/url
        self.assertEqual(targets["sec:character-codes"], targets["76"])
        self.assertEqual(targets["sec:memory"], targets["s1"])
        self.assertEqual(targets["sec:character-codes"]["label"], "Section 1.1.1")
        html = data["chapters"][0]["sections"][1]["html"]
        self.assertNotIn("[@sec:character-codes]", html)
        self.assertIn('href="/c/s/#sec:character-codes">section 1.1.1</a>', html)
        self.assertIn('href="/c/s/#sec:character-codes">Section 1.1.1</a>', html)
        self.assertIn('href="/c/s/">section 1.1</a>', html)

    def _rights_book(self, preview):
        return {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "preview": preview, "anchors": [
                {"id": "fig:ni", "type": "figure"}], "html":
                '<figure id="fig:ni" class="figure" data-permission="permission">'
                "<img src='/media/ni.svg'>"
                '<figcaption class="figure-caption">NI figure.</figcaption></figure>'}]}]}

    def test_rights_figure_placeholdered_on_public_page(self):
        data = self._rights_book(preview=None)  # public-facing section
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertNotIn("<img", html)               # image withheld
        self.assertIn("rights-placeholder", html)
        self.assertIn('<span class="fignum">Figure 1.1:</span>', html)  # still numbered

    def test_rights_figure_shown_on_preview_page(self):
        data = self._rights_book(preview=True)       # gated section → show normally
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn("<img", html)
        self.assertNotIn("rights-placeholder", html)

    def test_captionless_figure_promoted_to_numbered_figure(self):
        # a caption-less standalone figure renders as a bare <img id="fig:x">
        # (no <figure>); it should be promoted to a numbered <figure>.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s",
                "anchors": [{"id": "fig:x", "type": "figure"}],
                "html": '<div class="center"><p>'
                        '<img src="/m/x.svg" id="fig:x" class="figure-img"></p></div>'
                        '<p>see <span class="hashref">fig:x</span></p>'}]}]}
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["fig:x"]["label"], "Figure 1.1")
        self.assertIn('<figure id="fig:x" class="figure">', html)
        self.assertIn('<span class="fignum">Figure 1.1:</span>', html)
        self.assertIn('<a class="xref" href="/c/s/#fig:x">figure 1.1</a>', html)

    # Figures and tables are numbered as print numbers them: every float the
    # page shows, in document order, id or not (task #741, Rico: the read-along
    # said "definition 3.11" where the PDF prints 3.16; figures drifted too).
    @staticmethod
    def _one_section(html, anchors):
        return {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": anchors,
                          "html": html}]}]}

    def test_idless_captioned_figure_is_numbered_and_counted(self):
        # Pandoc gives `![A circuit.](x.svg)` a <figure> with a caption and no
        # id. Print numbers it; the web numbered only anchors, so it had no
        # number and every later figure in the chapter sat one behind the PDF
        # (electronics 1.5 and 1.6, System Dynamics 8.3 and 13.1).
        data = self._one_section(
            '<figure id="fig:a"><img><figcaption>First.</figcaption></figure>'
            '<figure><img><figcaption>No id.</figcaption></figure>'
            '<figure id="fig:b"><img><figcaption>Third.</figcaption></figure>'
            '<p>see <span class="hashref">fig:b</span></p>',
            [{"id": "fig:a", "type": "figure"}, {"id": "fig:b", "type": "figure"}])
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["fig:a"]["label"], "Figure 1.1")
        self.assertEqual(targets["fig:b"]["label"], "Figure 1.3")
        self.assertEqual(re.findall(r'<span class="fignum">([^<]*)</span>', html),
                         ["Figure 1.1:", "Figure 1.2:", "Figure 1.3:"])
        self.assertIn('<figcaption><span class="fignum">Figure 1.2:</span> No id.',
                      html)
        self.assertIn('href="/c/s/#fig:b">figure 1.3</a>', html)

    def test_a_figure_the_page_never_shows_takes_no_number(self):
        # Robotics wrote a figure inside a footnote: the build anchors it, but
        # no page shows it and print does not number it, so the web's chapter 1
        # figures ran one ahead of the PDF.
        data = self._one_section(
            '<p>Text with a footnote.</p>'
            '<figure id="fig:a"><img><figcaption>Shown.</figcaption></figure>',
            [{"id": "fig:in-footnote", "type": "figure"},
             {"id": "fig:a", "type": "figure"}])
        targets = number_artifact(data)
        self.assertEqual(targets["fig:a"]["label"], "Figure 1.1")
        self.assertNotIn("fig:in-footnote", targets)

    def test_figures_count_in_page_order_with_bare_images_and_subfigures(self):
        # An id-less figure, a caption-less <img id="fig:…"> (print numbers it,
        # the web promotes it), a subfigure float whose panels share its
        # number, and an algorithm on its own series.
        data = self._one_section(
            '<figure><img><figcaption>No id.</figcaption></figure>'
            '<p><img src="/m/x.svg" id="fig:bare" class="figure-img"></p>'
            '<figure id="alg:a"><img><figcaption>An algorithm.</figcaption></figure>'
            '<figure id="fig:multi" class="figure subfigures" data-rows="1">'
            '<figure class="subfigure"><img><figcaption>Panel.</figcaption></figure>'
            '<figure id="fig:pb" class="subfigure"><img>'
            '<figcaption>Panel b.</figcaption></figure>'
            '<figcaption class="subfigures-caption">Both.</figcaption></figure>'
            '<figure id="fig:last"><img><figcaption>Last.</figcaption></figure>',
            [{"id": "fig:bare", "type": "figure"},
             {"id": "fig:multi", "type": "figure"},
             {"id": "fig:pb", "type": "figure"},
             {"id": "fig:last", "type": "figure"}])
        targets = number_artifact(data)
        self.assertEqual(targets["fig:bare"]["label"], "Figure 1.2")
        self.assertEqual(targets["fig:multi"]["label"], "Figure 1.3")
        self.assertEqual(targets["fig:last"]["label"], "Figure 1.4")
        self.assertEqual(targets["alg:a"]["label"], "Algorithm 1.1")

    def test_an_algorithm_is_not_a_figure(self):
        # The build anchors <figure id="alg:…"> as a figure, so every
        # algorithm also stepped the figure counter: the maths notes' simplex
        # figure read "Figure 10.5" where the PDF prints 10.3.
        data = self._one_section(
            '<figure id="alg:a"><img><figcaption>Descent.</figcaption></figure>',
            [{"id": "alg:a", "type": "figure"}])
        data["chapters"][0]["sections"].append(
            {"title": "T", "slug": "t", "anchors": [{"id": "fig:b", "type": "figure"}],
             "html": '<figure id="fig:b"><img><figcaption>A plot.</figcaption></figure>'})
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["fig:b"]["label"], "Figure 1.1")
        self.assertEqual(targets["alg:a"]["label"], "Algorithm 1.1")
        self.assertIn('<span class="fignum">Algorithm 1.1:</span> Descent.', html)

    def test_an_anchored_bare_image_counts_where_it_stands(self):
        # The maths notes anchor bare <img id="cummerbund_1"> (no fig: prefix)
        # between captioned figures; each takes its number in page order.
        data = self._one_section(
            '<p><img src="/m/a.png" id="a1" class="figure-img"></p>'
            '<figure><img><figcaption>No id.</figcaption></figure>'
            '<p><img src="/m/b.png" id="a2" class="figure-img"></p>',
            [{"id": "a1", "type": "figure"}, {"id": "a2", "type": "figure"}])
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["a1"]["label"], "Figure 1.1")
        self.assertEqual(targets["a2"]["label"], "Figure 1.3")
        self.assertEqual(re.findall(r'<span class="fignum">([^<]*)</span>', html),
                         ["Figure 1.1:", "Figure 1.2:", "Figure 1.3:"])

    def test_an_id_on_two_elements_counts_once(self):
        # rtc keeps a web-only copy (a {=markdown} block print drops) beside a
        # subfigure float, under the same id: counting both put every later
        # figure one ahead and showed the first number nowhere.
        data = self._one_section(
            '<div id="fig:a"><p><img></p><p>Twin.</p></div>'
            '<figure id="fig:a" class="figure subfigures">'
            '<figure id="fig:a1" class="subfigure"><img><figcaption>P</figcaption>'
            '</figure><figcaption class="subfigures-caption">Main</figcaption></figure>'
            '<figure id="fig:b"><img><figcaption>N</figcaption></figure>',
            [{"id": "fig:a", "type": "figure"}, {"id": "fig:a1", "type": "figure"},
             {"id": "fig:b", "type": "figure"}])
        targets = number_artifact(data)
        self.assertEqual([targets[k]["label"] for k in ("fig:a", "fig:a1", "fig:b")],
                         ["Figure 1.1", "Figure 1.1a", "Figure 1.2"])

    def test_an_anchored_image_in_a_layout_table_counts_where_it_stands(self):
        # A caption-less, id-less table is a layout grid, not a float: what it
        # holds still counts, in page order.
        data = self._one_section(
            '<table><tr><td><p><img id="fig:a" class="figure-img"></p></td></tr></table>'
            '<figure id="fig:b"><img><figcaption>B</figcaption></figure>',
            [{"id": "fig:a", "type": "figure"}, {"id": "fig:b", "type": "figure"}])
        targets = number_artifact(data)
        self.assertEqual(targets["fig:a"]["label"], "Figure 1.1")
        self.assertEqual(targets["fig:b"]["label"], "Figure 1.2")

    def test_idless_captioned_table_is_numbered_and_counted(self):
        # A pipe table with a caption and no {#tbl:} id: print numbers it, the
        # web did not (System Dynamics chapters 1 and 2). An uncaptioned table
        # is a layout grid in both and takes no number.
        data = self._one_section(
            '<table><tbody><tr><td>grid</td></tr></tbody></table>'
            '<table><caption>No id.</caption><tbody><tr><td>1</td></tr></tbody></table>'
            '<table id="tbl:x"><caption>Has id.</caption>'
            '<tbody><tr><td>2</td></tr></tbody></table>',
            [{"id": "tbl:x", "type": "table"}])
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["tbl:x"]["label"], "Table 1.2")
        self.assertIn('<caption><span class="fignum">Table 1.1:</span> No id.', html)
        self.assertEqual(html.count('class="fignum"'), 2)

    def test_idless_floats_and_boxes_in_same_named_sections_keep_their_chapter(self):
        # Section slugs repeat across chapters ("problems", "lead-in"); the
        # positional labels for id-less boxes and floats were kept per slug,
        # so chapter 2's problems took chapter 1's numbers.
        example = ('<div class="example" data-env-type="example"><section>'
                   '<h3>Example</h3></section><p>x</p></div>')
        figure = '<figure><img><figcaption>No id.</figcaption></figure>'
        data = {"chapters": [
            {"title": c, "slug": c, "hash": c + "h", "sections": [
                {"title": "Problems", "slug": "problems", "anchors": [],
                 "html": example + figure}]}
            for c in ("one", "two")]}
        number_artifact(data)
        second = data["chapters"][1]["sections"][0]["html"]
        self.assertIn('<div class="example-label">Example 2.1</div>', second)
        self.assertIn('<span class="fignum">Figure 2.1:</span>', second)

    def test_table_gets_numbered_caption(self):
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s",
                "anchors": [{"id": "tbl:x", "type": "table"}],
                "html": '<table id="tbl:x" class="notes-table"><caption>Demo.</caption>'
                        '<tbody><tr><td>1</td></tr></tbody></table>'
                        '<p>see <span class="hashref">tbl:x</span></p>'}]}]}
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["tbl:x"]["label"], "Table 1.1")
        self.assertIn('<caption><span class="fignum">Table 1.1:</span> Demo.', html)

    def test_table_rendered_as_image_gets_numbered_caption(self):
        # a tbl:-id table that is actually an image renders as <figure>; the
        # "Table C.n:" prefix should land in its <figcaption>.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s",
                "anchors": [{"id": "tbl:img", "type": "table"}],
                "html": '<figure id="tbl:img"><img src="/m/x.svg">'
                        '<figcaption>A picture table.</figcaption></figure>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<figcaption><span class="fignum">Table 1.1:</span> '
                      'A picture table.', html)

    def test_subtable_float_shares_number_with_lettered_panels(self):
        # ::: {.subtables #tbl:m} → one "Table 1.1", panels (a)/(b) in each
        # sub-table's own <caption>; panels not counted as separate tables.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s",
                "anchors": [{"id": "tbl:m", "type": "table"},
                            {"id": "tbl:a", "type": "table"},
                            {"id": "tbl:b", "type": "table"},
                            {"id": "tbl:after", "type": "table"}],
                "html":
                    '<figure id="tbl:m" class="subtables" style="--st-cols:2">'
                    '<div class="subtable"><table id="tbl:a"><caption>BE.</caption>'
                    '<tbody><tr><td>1</td></tr></tbody></table></div>'
                    '<div class="subtable"><table id="tbl:b"><caption>LE.</caption>'
                    '<tbody><tr><td>2</td></tr></tbody></table></div>'
                    '<figcaption class="subtables-caption">Both.</figcaption></figure>'
                    '<table id="tbl:after" class="notes-table"><caption>Next.</caption>'
                    '<tbody><tr><td>3</td></tr></tbody></table>'
                    '<p>see <span class="hashref">tbl:b</span></p>'}]}]}
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["tbl:m"]["label"], "Table 1.1")
        self.assertEqual(targets["tbl:a"]["label"], "Table 1.1a")
        self.assertEqual(targets["tbl:b"]["label"], "Table 1.1b")
        # the table after the float is 1.2 — panels didn't inflate the count
        self.assertEqual(targets["tbl:after"]["label"], "Table 1.2")
        self.assertIn('<span class="fignum">Table 1.1:</span> Both.', html)
        self.assertIn('<caption><span class="subfignum">(a)</span> BE.', html)
        self.assertIn('<a class="xref" href="/c/s/#tbl:b">table 1.1b</a>', html)

    def test_equation_numbered_and_ref_resolves(self):
        # \label{eq:..} display equations are anchored build-side; numbering
        # numbers them per chapter and parenthesizes the ref ("equation (1.2)").
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:one", "type": "equation"},
                {"id": "eq:two", "type": "equation"},
            ], "html":
                '<span class="math display">\\[x\\]</span><span id="eq:one"></span>'
                '<span class="math display">\\[y\\]</span><span id="eq:two"></span>'
                '<p>see <span class="hashref">eq:two</span></p>'}]}]}
        targets = number_artifact(data)
        self.assertEqual(targets["eq:two"]["label"], "Equation (1.2)")
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<a class="xref" href="/c/s/#eq:two">equation (1.2)</a>', html)
        # the number is also shown on the equation itself, as a MathJax \tag
        # injected before the closing \] (MathJax renders it "(C.n)" right-aligned).
        # the scroll anchor is relocated to just BEFORE the math (see below).
        self.assertIn('<span class="eqanchor" id="eq:one"></span>'
                      '<span class="math display">\\[x\\tag{1.1}\\]</span>', html)
        self.assertIn('<span class="eqanchor" id="eq:two"></span>'
                      '<span class="math display">\\[y\\tag{1.2}\\]</span>', html)

    def test_equation_tag_injected_with_whitespace_before_anchor(self):
        # real pandoc output leaves a space between the math span and the
        # {#eq:..}-derived anchor; the \tag must still attach to the equation.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:law", "type": "equation"},
            ], "html":
                '<p><span class="math display">\\[ F = ma \\]</span> '
                '<span id="eq:law"></span></p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('\\[ F = ma \\tag{1.1}\\]</span>', html)
        # scroll anchor kept, relocated to just before the math (lands ON the eq)
        self.assertIn('<span class="eqanchor" id="eq:law"></span>'
                      '<span class="math display">\\[ F = ma', html)

    def test_multilabel_align_tags_each_row(self):
        # a multi-line align keeps a raw \label per numbered row (build-side);
        # numbering swaps each \label for its own \tag so every row is numbered,
        # and the trailing anchors stay as scroll/cross-ref targets.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:kp", "type": "equation"},
                {"id": "eq:ki", "type": "equation"},
            ], "html":
                '<span class="math display">\\[\\begin{align}\n'
                'K_P &= a \\label{eq:kp}\\\\\n'
                'K_I &= b \\label{eq:ki}\n'
                '\\end{align}\\]</span>'
                '<span id="eq:kp"></span><span id="eq:ki"></span>'
                '<p>see <span class="hashref">eq:ki</span></p>'}]}]}
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(targets["eq:ki"]["label"], "Equation (1.2)")
        self.assertIn('K_P &= a \\tag{1.1}', html)
        self.assertIn('K_I &= b \\tag{1.2}', html)
        self.assertNotIn('\\label{', html)               # all labels consumed
        # both row anchors kept, relocated ahead of the block (scroll lands on it)
        self.assertIn('<span class="eqanchor" id="eq:kp"></span>'
                      '<span class="eqanchor" id="eq:ki"></span>'
                      '<span class="math display">', html)
        self.assertIn('<a class="xref" href="/c/s/#eq:ki">equation (1.2)</a>', html)

    def test_subequations_lettered_and_counts_once(self):
        # a subequations <div> consumes ONE equation number (the parent); each row
        # is lettered "N a", "N b", … (even rows with no \label); a plain equation
        # after the group continues at the NEXT number, not skipping the letters.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:grp", "type": "equation"},
                {"id": "eq:row2", "type": "equation"},
                {"id": "eq:after", "type": "equation"},
            ], "html":
                '<div id="eq:grp" class="subequations">'
                '<p><span class="math display">\\[\\begin{align}\n'
                'E &= R - Y \\\\\n'
                '&= R - GE. \\label{eq:row2}\n'
                '\\end{align}\\]</span><span id="eq:row2"></span></p></div>'
                '<p><span class="math display">\\[ z = w \\]</span> '
                '<span id="eq:after"></span></p>'
                '<p>see <span class="hashref">eq:grp</span>, '
                '<span class="hashref">eq:row2</span>, '
                '<span class="hashref">eq:after</span></p>'}]}]}
        targets = number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        # group parent = (1.1); rows lettered a, b; after = (1.2) (group took one)
        self.assertEqual(targets["eq:grp"]["label"], "Equation (1.1)")
        self.assertEqual(targets["eq:row2"]["label"], "Equation (1.1b)")
        self.assertEqual(targets["eq:after"]["label"], "Equation (1.2)")
        self.assertIn('E &= R - Y \\tag{1.1a}', html)
        self.assertIn('&= R - GE. \\tag{1.1b}', html)
        self.assertIn('\\[ z = w \\tag{1.2}\\]', html)   # plain eq still tagged
        self.assertNotIn('\\label{', html)               # label became a \tag
        # row anchor kept, relocated ahead of the math inside the subequations div
        self.assertIn('<span class="eqanchor" id="eq:row2"></span>'
                      '<span class="math display">', html)
        self.assertIn('<a class="xref" href="/c/s/#eq:grp">equation (1.1)</a>', html)
        self.assertIn('<a class="xref" href="/c/s/#eq:row2">equation (1.1b)</a>', html)

    def test_aligned_block_promoted_to_align_when_tagged(self):
        # REAL pandoc emits the INNER \begin{aligned} (the rtc source uses it),
        # where MathJax forbids \tag ("\tag not allowed in aligned environment").
        # Once numbering drops per-row \tags, the block must be promoted to the
        # tag-permitting top-level \begin{align} (and the \[ \] delimiters dropped).
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:a", "type": "equation"},
                {"id": "eq:b", "type": "equation"},
            ], "html":
                '<span class="math display">\\[\\begin{aligned}\n'
                'K_P &= a \\label{eq:a}\\\\\n'
                'K_I &= b \\label{eq:b}\n'
                '\\end{aligned}\\]</span>'
                '<span id="eq:a"></span><span id="eq:b"></span>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('\\begin{align}', html)            # promoted to outer env
        self.assertNotIn('aligned', html)                # inner env fully gone
        self.assertNotIn('\\[', html)                    # display delimiters dropped
        self.assertIn('K_P &= a \\tag{1.1}', html)
        self.assertIn('K_I &= b \\tag{1.2}', html)

    def test_author_tag_in_aligned_promoted_even_without_numbering(self):
        # an author-written \tag{KVL} sits in \begin{aligned} too; it must be
        # promoted even when the block carries no \label and no equation number,
        # so the manual tag does not choke MathJax.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [],
            "html":
                '<span class="math display">\\[\\begin{aligned}\n'
                'a &= b \\tag{KVL}\\\\\n'
                '&= c\n'
                '\\end{aligned}\\]</span>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('\\begin{align}', html)
        self.assertNotIn('aligned', html)
        self.assertIn('a &= b \\tag{KVL}', html)

    def test_untagged_aligned_block_left_untouched(self):
        # a plain (unnumbered, untagged) aligned block must NOT be promoted —
        # only blocks that actually carry a \tag are rewritten.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [],
            "html":
                '<span class="math display">\\[\\begin{aligned}\n'
                'a &= b\\\\ &= c\n\\end{aligned}\\]</span>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('\\begin{aligned}', html)          # untouched
        self.assertNotIn('\\begin{align}', html)

    def test_eq_anchor_relocated_before_math_for_scroll(self):
        # the build appends the scroll anchor AFTER the math, so a cross-ref jump
        # lands just past the equation; numbering moves it to immediately BEFORE
        # the math (as .eqanchor) so the jump lands ON the equation. Whitespace
        # between math and the trailing anchor (real pandoc) is absorbed.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:one", "type": "equation"},
            ], "html":
                '<p><span class="math display">\\[x\\]</span> '
                '<span id="eq:one"></span></p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<span class="eqanchor" id="eq:one"></span>'
                      '<span class="math display">', html)
        self.assertNotIn('</span> <span id="eq:one">', html)  # not left trailing
        self.assertNotIn('<span id="eq:one"></span>', html)   # only the classed one

    def test_definition_resolves_via_def_prefix(self):
        # definitions are anchored on their bare id (::: {#magnitude .definition})
        # but referenced [def:magnitude]{.hashref}; the prefix is stripped on lookup.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "magnitude", "type": "definition"},
            ], "html":
                '<div id="magnitude" class="definition">D.</div>'
                '<p>see <span class="hashref">def:magnitude</span></p>'}]}]}
        number_artifact(data)
        self.assertIn('<a class="xref" href="/c/s/#magnitude">definition 1.1</a>',
                      data["chapters"][0]["sections"][0]["html"])

    def test_a_lemma_is_numbered_and_labelled_like_a_theorem(self):
        # print has boxed .lemma from the start; the web had no branch for it,
        # so the Calculus of Variations' five lemmas were bare divs. They are
        # numbered on their own counter, as amsthm gives them.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "fundamental-cov", "type": "lemma"},
            ], "html":
                '<div id="fundamental-cov" class="lemma numbered-environment"'
                ' data-env-type="lemma"><div class="px-4 py-2"><h3>Fundamental'
                ' Lemma</h3></div><div class="px-4 py-3"><p>L.</p></div></div>'
                '<p>see <span class="hashref">lem:fundamental-cov</span></p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn("lemma 1.1", html)

    def test_cref_inside_maths_resolves_to_the_label(self):
        # a migrated derivation annotates rows with \tag{\cref{eq:x}}. MathJax
        # has no \cref and an undefined macro there typesets its own NAME, so
        # the row read "cref" on the page. Six of them in the maths notes.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:one", "type": "equation"},
            ], "html":
                '<p><span class="math display">\\[x\\]</span>'
                '<span id="eq:one"></span></p>'
                '<p><span class="math display">\\[y = x + \\cref{eq:one}'
                '\\]</span></p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn("\\text{equation (1.1)}", html)   # maths mode: wrapped
        self.assertNotIn("\\cref", html)

    def test_a_cref_inside_a_tag_is_not_wrapped_in_text(self):
        # \tag{…} is already text mode; a nested \text is an error there and
        # MathJax abandons the block — five of the six live inside \tag/\text.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:one", "type": "equation"},
            ], "html":
                '<p><span class="math display">\\[x\\]</span>'
                '<span id="eq:one"></span></p>'
                '<p><span class="math display">\\[\\begin{align}y &= x'
                ' \\tag{see \\cref{eq:one}}\\end{align}\\]</span></p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn("\\tag{see equation (1.1)}", html)

    def test_dollar_math_in_a_code_block_is_left_alone(self):
        # a notebook's own repr output is text, not an equation
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [], "html":
                "<pre><code>Text(0, 0.5, '$g(x_1)=\\int f$')</code></pre>"}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertNotIn('class="math', html)

    def test_multi_line_dollar_maths_in_a_table_cell_converts(self):
        # A raw-HTML table cell may hold an \begin{aligned} block written
        # across several lines (electronics, circuit-analysis/methodology-for-
        # analyzing-circuits). The cell's $…$ must be rescued the same as a
        # one-line cell's: MathJax typesets the environment on its own either
        # way, so leaving the delimiters literal puts a stray "$" line above
        # and below the equations instead of nothing at all.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [], "html":
                "<table>\n<tr>\n"
                "<td>$\\begin{aligned}[t]\n"
                "  \\frac{d v_C} {d t} &= \\frac{1} {C} i_C\\\\\n"
                "  v_R &= i_R R\n"
                "  \\end{aligned}$</td>\n"
                "</tr>\n</table>"}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertNotIn("$", html)
        self.assertIn('<span class="math inline">\\(\\begin{aligned}[t]', html)

    def test_dollar_rescue_in_a_table_does_not_reach_across_cells(self):
        # Widening the cell rescue to span newlines must not let a lone $ in
        # one cell pair with a lone $ in the next — the markup between them
        # keeps the run inside a single cell.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [], "html":
                "<table>\n<tr>\n<td>costs $5</td>\n"
                "<td>or $6</td>\n</tr>\n</table>"}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertNotIn('class="math', html)
        self.assertIn("costs $5", html)
        self.assertIn("or $6", html)

    def test_an_unresolvable_cref_in_maths_is_left_alone(self):
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [], "html":
                '<p><span class="math inline">\\(a \\cref{nope}\\)</span></p>'}]}]}
        number_artifact(data)
        self.assertIn("\\cref{nope}",
                      data["chapters"][0]["sections"][0]["html"])

    def test_lemma_resolves_via_lem_prefix(self):
        # same shape as def:/thm:/cmt: — the Calculus of Variations refers to
        # [lem:fundamental-cov]{.hashref} and the lemma is anchored bare.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "fundamental-cov", "type": "theorem"},
            ], "html":
                '<div id="fundamental-cov" class="theorem">L.</div>'
                '<p>see <span class="hashref">lem:fundamental-cov</span></p>'}]}]}
        number_artifact(data)
        self.assertIn('href="/c/s/#fundamental-cov"',
                      data["chapters"][0]["sections"][0]["html"])

    def test_an_author_in_text_citation_resolves(self):
        # `@kreyszig2011` with no brackets is pandoc's author-in-text form and
        # was reaching the page as literal "@kreyszig2011" — 69 times across
        # the maths notes.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [], "html":
                '<p>see <span class="citation" data-cites="k11">@k11</span>'
                ' for more</p>'}]}]}
        number_artifact(data, references={"k11": {"label": "Kreyszig (2011)",
                                                  "full": "Kreyszig, E. 2011."}})
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<a class="cite" href="#ref-k11">Kreyszig (2011)</a>', html)
        self.assertNotIn("@k11", html)

    def test_a_prefix_phrase_reference_keeps_the_phrase_and_drops_the_word(self):
        # pandoc-crossref's "[Equation @eq:ioode]" arrives as ONE citation span
        # whose body is the whole phrase. It should read "Equation (1.1)" —
        # neither "[Equation @eq:ioode]" (what shipped) nor "Equation equation
        # (1.1)". Eleven of these in Ordinary Differential Equations.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "eq:ioode", "type": "equation"}], "html":
                '<p><span class="math display">\\[x\\]</span>'
                '<span id="eq:ioode"></span></p>'
                '<p>see <span class="citation" data-cites="eq:ioode">'
                '[Equation @eq:ioode]</span> above</p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('see Equation <a class="xref"', html)
        self.assertIn('>(1.1)</a> above', html)
        self.assertNotIn("@eq:ioode", html)

    def test_an_unplaceable_key_leaves_its_span_alone(self):
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [], "html":
                '<p><span class="citation" data-cites="nope">'
                '[Equation @nope]</span></p>'}]}]}
        number_artifact(data)
        self.assertIn("[Equation @nope]",
                      data["chapters"][0]["sections"][0]["html"])

    def test_exercise_resolves_via_exe_prefix(self):
        # an exercise div is anchored on its bare id (::: {#horticulture
        # .exercise}); pandoc-crossref's prefix for one is exe:
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "Problems", "slug": "problems", "anchors": [
                {"id": "horticulture", "type": "exercise"},
            ], "html":
                '<div id="horticulture" class="exercise">Do it.</div>'
                '<p>see <span class="citation" data-cites="exe:horticulture">'
                '[@exe:horticulture]</span></p>'}]}]}
        number_artifact(data)
        self.assertIn('href="/c/problems/#horticulture"',
                      data["chapters"][0]["sections"][0]["html"])

    def test_a_table_referred_to_as_tab_still_resolves(self):
        # LaTeX spells a table label tab:, pandoc-crossref spells it tbl:, and a
        # migrated book carries both. The Laplace chapter points at
        # [tab:fourier_transforms]{.hashref}; the table is anchored tbl:.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "tbl:fourier_transforms", "type": "table"},
            ], "html":
                '<table id="tbl:fourier_transforms"><caption>T</caption></table>'
                '<p>see <span class="hashref">tab:fourier_transforms</span></p>'}]}]}
        number_artifact(data)
        self.assertIn('href="/c/s/#tbl:fourier_transforms"',
                      data["chapters"][0]["sections"][0]["html"])

    def test_infobox_resolves_by_title_keeping_case(self):
        # infoboxes are labelled by their proper-noun title, which a .hashref
        # ref must NOT lower-case the way it recases a numbered "Figure 1.1".
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "box:design", "type": "infobox",
                 "title": "Control System Design Problem"},
            ], "html":
                '<div id="box:design" class="infobox">B.</div>'
                '<p>see <span class="hashref">box:design</span></p>'}]}]}
        targets = number_artifact(data)
        self.assertEqual(targets["box:design"]["label"],
                         "Control System Design Problem")
        self.assertIn('<a class="xref" href="/c/s/#box:design">'
                      'Control System Design Problem</a>',
                      data["chapters"][0]["sections"][0]["html"])

    def test_xsim_namespaced_ref_resolves_to_leaf(self):
        # xsim namespaces a label declared inside an exercise/solution; the float
        # keeps only the leaf id. 'ex' appears as a segment whether the label
        # leads with a type (fig:ex:..:fig:leaf) or not (ex:..:tab:leaf), and a
        # LaTeX 'tab:' leaf maps to pandoc-crossref's 'tbl:'.
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "fig:leaf", "type": "figure"},
                {"id": "tbl:leaf", "type": "table"},
            ], "html":
                '<figure id="fig:leaf" class="figure"><img>'
                '<figcaption class="figure-caption">F.</figcaption></figure>'
                '<table id="tbl:leaf"><caption>T.</caption></table>'
                '<p>see <span class="hashref">fig:ex:fsm1:sol:fig:leaf</span> '
                'and <span class="hashref">ex:fsm1:tab:leaf</span></p>'}]}]}
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<a class="xref" href="/c/s/#fig:leaf">figure 1.1</a>', html)
        self.assertIn('<a class="xref" href="/c/s/#tbl:leaf">table 1.1</a>', html)

    def test_lab_section_number_is_its_chapter_number(self):
        # The book titles lab sections "Lab 0" … "Lab 8" — the lab number IS the
        # chapter number, so its problems can read "Problem L4.1". parody-web
        # used a running 1-based count, which is off by one for any book with
        # chapter_start: 0 (RTC). Task #499.
        def lab_section():
            return {"title": "Lab", "slug": "lab", "hash": "lb", "anchors": [],
                    "html": '<h1 data-h="lb" class="lab">Lab</h1>'}
        data = {"chapter_start": 0, "chapters": [
            {"title": "Zero", "slug": "zero", "hash": "c0",
             "sections": [lab_section()]},
            {"title": "One", "slug": "one", "hash": "c1",
             "sections": [lab_section()]},
        ]}
        number_artifact(data)
        self.assertEqual(data["chapters"][0]["sections"][0]["number"],
                         "Lab exercise 0")
        self.assertEqual(data["chapters"][1]["sections"][0]["number"],
                         "Lab exercise 1")

    EXERCISE_HTML = (
        '<div id="{id}"\n'
        'class="exercise numbered-environment rounded border border-green-400'
        ' shadow-md my-4 bg-white scroll-mt-20{lab}"\n'
        'data-h="{id}" data-env-type="exercise"{labattr}>\n'
        '<section\n'
        'class="text-lg font-semibold text-green-900 px-4 py-2 border-b'
        ' border-green-400 bg-green-50 rounded-t">\n'
        '<h3 class="text-lg font-semibold text-green-900">Exercise</h3>\n'
        '</section>\n'
        '<div class="px-4 py-3 text-sm text-gray-700">\n'
        '<p>Body of {id}.</p>\n'
        '</div>\n'
        '</div>\n'
    )

    def test_problem_label_replaces_legacy_exercise_chrome(self):
        # The filter's box is Tailwind markup for homepage-django; the book site
        # renders a run-in "Problem N.n" heading instead, like print. Task #499.
        html = (self.EXERCISE_HTML.format(id="p1", lab="", labattr="")
                + self.EXERCISE_HTML.format(id="l1", lab=" lab",
                                            labattr=' data-lab="1"'))
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "p1", "type": "exercise", "hash": "p1"},
                {"id": "l1", "type": "exercise", "hash": "l1", "lab": True},
            ], "html": html}]}]}
        number_artifact(data)
        out = data["chapters"][0]["sections"][0]["html"]
        # dead Tailwind chrome gone, semantic classes in
        self.assertNotIn("border-green-400", out)
        self.assertNotIn("text-gray-700", out)
        self.assertNotIn("<h3", out)
        self.assertIn('<div id="p1" class="exercise" data-h="p1" '
                      'data-env-type="exercise">'
                      '<div class="problem-label">Problem 1.1</div>', out)
        self.assertIn('class="exercise lab"', out)
        self.assertIn('<div class="problem-label">Problem L1.1</div>', out)
        self.assertEqual(out.count('class="problem-body"'), 2)
        # the bodies survive
        self.assertIn("<p>Body of p1.</p>", out)
        self.assertIn("<p>Body of l1.</p>", out)

    TITLED_EXERCISE_HTML = (
        '<div id="{id}"\n'
        'class="exercise numbered-environment rounded border border-green-400'
        ' shadow-md my-4 bg-white scroll-mt-20"\n'
        'data-h="{id}" data-env-type="exercise">\n'
        '<section\n'
        'class="text-lg font-semibold text-green-900 px-4 py-2 border-b'
        ' border-green-400 bg-green-50 rounded-t">\n'
        '<h3 class="text-lg font-semibold text-green-900">{title}</h3>\n'
        '</section>\n'
        '<div class="px-4 py-3 text-sm text-gray-700">\n'
        '<p>Body of {id}.</p>\n'
        '</div>\n'
        '</div>\n'
    )

    def test_titled_exercise_keeps_its_title(self):
        # filter.lua renders a title= attribute into the legacy <h3>; that data
        # reaches the renderer (artifact.py records it, filter.lua emits it) but
        # _rewrite_exercise_box used to discard the whole header unconditionally.
        # A real title must survive, appended after the number (task #499 F2).
        html = self.TITLED_EXERCISE_HTML.format(id="p1", title="Root locus")
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "p1", "type": "exercise", "hash": "p1"},
            ], "html": html}]}]}
        number_artifact(data)
        out = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<div class="problem-label">Problem 1.1 '
                      '<span class="problem-title">Root locus</span></div>', out)

    def test_untitled_exercise_has_no_stray_title_span(self):
        # the default <h3>Exercise</h3> filter.lua emits when no title= is given
        # is discarded, not rendered as a literal "Exercise" title, and no empty
        # .problem-title span is left behind.
        html = self.EXERCISE_HTML.format(id="p1", lab="", labattr="")
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": [
                {"id": "p1", "type": "exercise", "hash": "p1"},
            ], "html": html}]}]}
        number_artifact(data)
        out = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('<div class="problem-label">Problem 1.1</div>', out)
        self.assertNotIn("problem-title", out)
        self.assertNotIn("Exercise", out)


class HeadingNumberTests(TestCase):
    """Section/subsection/subsubsection numbers in the rendered headings (#576).

    Numbering used to be driven entirely by the ``anchors`` list and keyed on
    ``data-h``, so a heading the author left unlabelled — ``### Determining
    $R_e$``, no ``{#id h=..}`` — was invisible to it: no number, and, worse, it
    never advanced the counters, so the numbers around it were wrong too. The
    rendered html is the honest record of what the reader sees, so number off
    that, and let the anchors carry the cross-reference targets.
    """

    def _one_section(self, html, anchors=None):
        # Every fixture opens with the section's own anchor, as the writer
        # synthesizes it: a section carrying no anchors at all reads to
        # _section_kind as a chapter lead-in, and lead-ins are unnumbered.
        anchors = [{"id": "s", "type": "heading", "level": 2, "hash": "s1",
                    "title": "S", "is_section": True}] + (anchors or [])
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "hash": "s1",
                          "anchors": anchors, "html": html}]}]}
        targets = number_artifact(data)
        return data["chapters"][0]["sections"][0]["html"], targets

    def test_unlabelled_headings_are_numbered_and_counted(self):
        # h2 = subsection (C.m.k), h3 = subsubsection (C.m.k.j). Neither h3 here
        # carries an id the author wrote; both are still the reader's headings.
        html, _ = self._one_section(
            '<h2 data-h="qc" id="thevenin">Thévenin</h2>'
            '<h3 id="determining-r_e">Determining R_e</h3>'
            '<h3 id="determining-v_e">Determining V_e</h3>'
            '<h2 data-h="ws" id="norton">Norton</h2>',
            [{"id": "thevenin", "type": "heading", "level": 2, "hash": "qc"},
             {"id": "norton", "type": "heading", "level": 2, "hash": "ws"}])
        self.assertIn('<h2 data-h="qc" id="thevenin">'
                      '<span class="secnum">1.1.1</span> Thévenin</h2>', html)
        self.assertIn('<h3 id="determining-r_e">'
                      '<span class="secnum">1.1.1.1</span> Determining R_e</h3>', html)
        self.assertIn('<h3 id="determining-v_e">'
                      '<span class="secnum">1.1.1.2</span> Determining V_e</h3>', html)
        # the counter kept running past the h3s, and past the *anchorless* one
        self.assertIn('<span class="secnum">1.1.2</span> Norton', html)

    def test_a_heading_with_no_anchor_still_shifts_its_siblings(self):
        # the bug in miniature: drop the first h2's anchor (a non-ASCII id used
        # to do exactly this on the build side) and the second h2 took its
        # number. The heading is in the html, so it counts.
        html, _ = self._one_section(
            '<h2 id="thévenin">Thévenin</h2>'
            '<h2 data-h="ws" id="norton">Norton</h2>',
            [{"id": "norton", "type": "heading", "level": 2, "hash": "ws"}])
        self.assertIn('<span class="secnum">1.1.1</span> Thévenin', html)
        self.assertIn('<span class="secnum">1.1.2</span> Norton', html)

    def test_numbering_stops_below_subsubsection(self):
        html, _ = self._one_section(
            '<h2 id="a">A</h2><h3 id="b">B</h3><h4 id="c">C</h4>')
        self.assertIn('<span class="secnum">1.1.1</span> A', html)
        self.assertIn('<span class="secnum">1.1.1.1</span> B', html)
        self.assertIn('<h4 id="c">C</h4>', html)

    def test_environment_box_headers_are_not_headings(self):
        # filter.lua builds each boxed environment's title as a class-only
        # <h3> (no id, no data-h). Those are furniture, not sections.
        html, _ = self._one_section(
            '<h2 id="a">A</h2>'
            '<h3 class="text-lg font-semibold text-cyan-900">Charge</h3>'
            '<h2 id="b">B</h2>')
        self.assertIn('<span class="secnum">1.1.1</span> A', html)
        self.assertIn('<h3 class="text-lg font-semibold text-cyan-900">Charge</h3>',
                      html)
        self.assertIn('<span class="secnum">1.1.2</span> B', html)

    def test_cross_refs_use_the_numbers_the_headings_show(self):
        # one number per heading: what the reader sees at the heading and what a
        # reference to it says must not be computed twice.
        html, targets = self._one_section(
            '<h2 id="thévenin">Thévenin</h2>'
            '<h2 data-h="ws" id="norton">Norton</h2>'
            '<p>see <span class="hashref">norton</span>.</p>',
            [{"id": "norton", "type": "heading", "level": 2, "hash": "ws",
              "title": "Norton"}])
        self.assertEqual(targets["norton"]["label"], "Section 1.1.2")
        self.assertEqual(targets["ws"]["label"], "Section 1.1.2")
        self.assertIn("section 1.1.2</a>", html)

    def test_a_section_written_as_h2_is_the_section_not_its_first_subsection(self):
        # rtc's "The Eclipse workspace and hello-world" is authored as a ##
        # carrying the section's own id, so its title heading reaches the html
        # as an <h2> — one whose short hash IS the section's. Read by level
        # alone it looked like the first subsection and took C.m.1, while the
        # template printed the same title again above it, bare.
        html, targets = self._one_section(
            '<h2 data-h="s1" id="workspace">Eclipse workspace</h2>'
            '<h2 data-h="q4" id="first">First real subsection</h2>'
            '<h3 data-h="q5" id="deeper">Deeper</h3>',
            [{"id": "first", "type": "heading", "level": 2, "hash": "q4"}])
        self.assertIn('<h2 data-h="s1" id="workspace">'
                      '<span class="secnum">1.1</span> Eclipse workspace</h2>', html)
        # its siblings are measured from it, so the next h2 is the FIRST
        # subsection — not the second
        self.assertIn('<span class="secnum">1.1.1</span> First real subsection', html)
        self.assertIn('<span class="secnum">1.1.1.1</span> Deeper', html)
        self.assertEqual(targets["q4"]["label"], "Section 1.1.1")

    def test_an_h2_section_title_suppresses_the_template_title(self):
        # …and because the title is in the html, the template must not print it
        # a second time.
        book = Book.objects.create(slug="b", title="B")
        ch = book.chapters.create(slug="c", title="C", order=1, number="1")
        ch.sections.create(book=book, slug="s", title="Eclipse workspace",
                           order=1, number="1.3", hash="xa",
                           html='<h2 data-h="xa" id="workspace">'
                                '<span class="secnum">1.3</span> Eclipse workspace</h2>')
        body = Client().get("/c/s/").content.decode()
        self.assertEqual(body.count("Eclipse workspace</h"), 1)
        self.assertNotIn("<h1>Eclipse workspace</h1>", body)

    def test_same_section_slug_in_two_chapters_keeps_its_own_numbers(self):
        # Books repeat section slugs ("summary", "problems") chapter to chapter,
        # and a pandoc auto-id is only unique within its own file — so the
        # per-section number map has to be keyed by chapter as well, or one
        # chapter's summary renders the other's numbers.
        def chapter(slug, hid):
            return {"title": slug, "slug": slug, "hash": slug[:2],
                    "sections": [{"title": "Summary", "slug": "summary",
                                  "hash": slug[:2] + "s",
                                  "anchors": [{"id": "summary", "type": "heading",
                                               "level": 2, "is_section": True,
                                               "hash": slug[:2] + "s"}],
                                  "html": f'<h2 id="{hid}">Recap</h2>'}]}
        data = {"chapters": [chapter("one", "recap"), chapter("two", "recap")]}
        number_artifact(data)
        self.assertIn('<span class="secnum">1.1.1</span> Recap',
                      data["chapters"][0]["sections"][0]["html"])
        self.assertIn('<span class="secnum">2.1.1</span> Recap',
                      data["chapters"][1]["sections"][0]["html"])

    def test_section_title_rendered_by_the_template_carries_its_number(self):
        # A section whose markdown does not open with its own heading has its
        # title rendered by section.html instead. That h1 never went through the
        # numbering pass, so every such page read "Voltage dividers" while the
        # contents beside it read "1.2 Voltage dividers".
        book = Book.objects.create(slug="b", title="B")
        ch = book.chapters.create(slug="c", title="C", order=1, number="1")
        ch.sections.create(book=book, slug="s", title="Voltage dividers",
                           order=1, number="1.2", html="<p>body</p>")
        resp = Client().get("/c/s/")
        self.assertContains(
            resp, '<h1><span class="secnum">1.2</span> Voltage dividers</h1>')

    def test_template_title_of_an_unnumbered_section_gets_no_number(self):
        # "Problems" and chapter lead-ins carry number "" — no stray empty span.
        book = Book.objects.create(slug="b", title="B")
        ch = book.chapters.create(slug="c", title="C", order=1, number="1")
        ch.sections.create(book=book, slug="p", title="Problems", order=1,
                           number="", html="<p>body</p>")
        resp = Client().get("/c/p/")
        self.assertContains(resp, "<h1>Problems</h1>")
        self.assertNotContains(resp, '<h1><span class="secnum">')


class ListItemRefTests(TestCase):
    """Cross-references to a numbered list item ([it:foo]{.hashref}, task #574).

    The meta-era `\\label` inside an `enumerate` migrates to an empty anchor span
    in the item ([]{#it:foo}). The anchor always reached the DOM, but nothing
    registered a target for it, so every such reference rendered as the literal
    key. Like algorithms and listings, these aren't in `anchors` — the number is
    a property of the rendered list, so it is read back off the html.

    The label matches what the print build already prints: cleveref types these
    `enumi`, whose default name is "item", and numbers them off the rendered
    list, not off the legacy letter in the label name."""

    def _book(self, html, **sec):
        sec = {"title": "S", "slug": "s", "anchors": [], "html": html, **sec}
        return {"chapters": [
            {"title": "C", "slug": "c", "hash": "c1", "sections": [sec]}]}

    def test_list_item_ref_resolves_to_its_marker(self):
        data = self._book(
            '<ol type="1">\n'
            '<li><p>First. <span id="it:a"></span></p></li>\n'
            '<li><p>Second.</p></li>\n'
            '</ol>\n'
            '<p>see <span class="hashref">it:a</span></p>')
        targets = number_artifact(data)
        self.assertEqual(targets["it:a"]["label"], "Item 1")
        self.assertEqual(targets["it:a"]["url"], "/c/s/#it:a")
        self.assertIn('<a class="xref" href="/c/s/#it:a">item 1</a>',
                      data["chapters"][0]["sections"][0]["html"])

    def test_start_attribute_offsets_the_number(self):
        # Pandoc splits a list at an intervening paragraph, so the continuation
        # is a fresh <ol start="3">. Counting position-within-the-<ol> would
        # call this "item 1" — it is the third item of the list the reader sees.
        data = self._book(
            '<ol type="1">\n<li><p>One.</p></li>\n<li><p>Two.</p></li>\n</ol>\n'
            '<p>An aside.</p>\n'
            '<ol start="3" type="1">\n'
            '<li><p>Three. <span id="it:c"></span></p></li>\n</ol>\n'
            '<p>see <span class="hashref">it:c</span></p>')
        targets = number_artifact(data)
        self.assertEqual(targets["it:c"]["label"], "Item 3")

    def test_marker_follows_the_rendered_ol_type(self):
        # The number the reader sees is the one the reference must name, so the
        # numeral style comes from <ol type>, whatever the label happens to be
        # called (these ids are named for the letters the meta-era book used).
        data = self._book(
            '<ol type="a">\n<li><p>a</p></li>\n'
            '<li><p>b <span id="it:alpha"></span></p></li>\n</ol>\n'
            '<ol start="4" type="I">\n'
            '<li><p>iv <span id="it:roman"></span></p></li>\n</ol>\n'
            '<ol type="A">\n<li><p>A <span id="it:upper"></span></p></li>\n</ol>')
        targets = number_artifact(data)
        self.assertEqual(targets["it:alpha"]["label"], "Item b")
        self.assertEqual(targets["it:roman"]["label"], "Item IV")
        self.assertEqual(targets["it:upper"]["label"], "Item A")

    def test_untyped_ol_numbers_arabic(self):
        data = self._book(
            '<ol>\n<li><p>one</p></li>\n'
            '<li><p>two <span id="it:x"></span></p></li>\n</ol>')
        self.assertEqual(number_artifact(data)["it:x"]["label"], "Item 2")

    def test_nesting_does_not_corrupt_the_outer_count(self):
        # A nested list's <li>s must not be counted against the outer list, and
        # an anchor inside one takes the innermost marker.
        data = self._book(
            '<ol type="1">\n'
            '<li><p>One.</p></li>\n'
            '<li><p>Two.</p>\n<ol type="a">\n'
            '<li><p>inner a</p></li>\n'
            '<li><p>inner b <span id="it:inner"></span></p></li>\n'
            '</ol>\n</li>\n'
            '<li><p>Three. <span id="it:outer"></span></p></li>\n'
            '</ol>')
        targets = number_artifact(data)
        self.assertEqual(targets["it:inner"]["label"], "Item b")
        self.assertEqual(targets["it:outer"]["label"], "Item 3")

    def test_bullet_list_item_registers_nothing(self):
        # An unnumbered item has no marker to name. Leave the reference
        # unresolved rather than invent a number for it.
        data = self._book(
            '<ul>\n<li><p>a <span id="it:u"></span></p></li>\n</ul>\n'
            '<p>see <span class="hashref">it:u</span></p>')
        targets = number_artifact(data)
        self.assertNotIn("it:u", targets)
        self.assertIn('<span class="hashref">it:u</span>',
                      data["chapters"][0]["sections"][0]["html"])

    def test_anchor_outside_any_list_registers_nothing(self):
        data = self._book('<p>loose <span id="it:loose"></span></p>')
        self.assertNotIn("it:loose", number_artifact(data))

    def test_several_item_refs_group_and_compress(self):
        # The shared label word is factored out and pluralized like any other
        # multi-target ref ("items 3 and 4").
        data = self._book(
            '<ol type="1">\n<li><p>1</p></li>\n<li><p>2</p></li>\n'
            '<li><p>3 <span id="it:fo"></span></p></li>\n'
            '<li><p>4 <span id="it:fr"></span></p></li>\n</ol>\n'
            '<p>see <span class="hashref">it:fo,it:fr</span></p>')
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn("items ", html)
        self.assertIn('href="/c/s/#it:fo">3</a>', html)
        self.assertIn('href="/c/s/#it:fr">4</a>', html)

    def test_item_ref_resolves_inside_a_problem_bucket(self):
        # The real shape: the list and the reference both live in a problem
        # body, which the build lifts out of section html into a bucket. The
        # numbers still come off `html`, which retains the full list structure.
        html = ('<ol type="1">\n'
                '<li><p>Bode plot. <span id="it:a"></span></p></li>\n</ol>')
        data = self._book(html, problems={"exe:t": {"title": "T", "content":
                          html + '<p>from <span class="hashref">it:a</span></p>'}})
        number_artifact(data)
        body = data["chapters"][0]["sections"][0]["problems"]["exe:t"]["content"]
        self.assertIn('<a class="xref" href="/c/s/#it:a">item 1</a>', body)
        self.assertNotIn('class="hashref"', body)

    def test_capitalized_reference_site_capitalizes_the_label(self):
        data = self._book(
            '<ol type="1">\n<li><p>1 <span id="it:a"></span></p></li>\n</ol>\n'
            '<p><span class="Hashref">it:a</span> shows it.</p>')
        number_artifact(data)
        self.assertIn('>Item 1</a>', data["chapters"][0]["sections"][0]["html"])


class BoxedEnvironmentTests(TestCase):
    """Definitions, theorems, comments and infoboxes are drawn as boxes.

    filter.lua emits each as a Tailwind-styled wrapper/header/body for
    homepage-django's sake; nothing here ships Tailwind, so every one of them
    rendered as undecorated prose until task #565. numbering.py rewrites the
    header into a semantic .env-head and content.css draws the box.
    """

    ENV_HTML = (
        '<div id="{id}"\n'
        'class="{env} numbered-environment rounded border border-cyan-400'
        ' shadow-md my-4 bg-white scroll-mt-20"\n'
        'data-env-type="{env}">\n'
        '<section\n'
        'class="text-lg font-semibold text-cyan-900 px-4 py-2 border-b'
        ' border-cyan-400 bg-cyan-50 rounded-t">\n'
        '<h3 class="text-lg font-semibold text-cyan-900">{title}</h3>\n'
        '</section>\n'
        '<div class="px-4 py-3 text-sm text-gray-700">\n'
        '<p>Body of {id}.</p>\n'
        '</div>\n'
        '</div>\n'
    )
    INFOBOX_HTML = (
        '<div id="{id}"\n'
        'class="infobox rounded border border-gray-300 shadow-md my-4 bg-white">\n'
        '<section\n'
        'class="text-lg font-semibold text-gray-800 px-4 py-2 border-b'
        ' border-gray-300 bg-gray-100 rounded-t">\n'
        '<h3 class="text-lg font-semibold text-gray-800">{title}</h3>\n'
        '</section>\n'
        '<div class="px-4 py-3 text-sm text-gray-700">\n'
        '<p>Body of {id}.</p>\n'
        '</div>\n'
        '</div>\n'
    )

    def render(self, html, anchors):
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": anchors,
                          "html": html}]}]}
        targets = number_artifact(data)
        return data["chapters"][0]["sections"][0]["html"], targets

    def test_header_carries_the_number_the_crossrefs_promise(self):
        # The box header read a bare "Theorem" while the reference that brought
        # the reader there said "Theorem 1.1". Fold the number into the header.
        html = (self.ENV_HTML.format(id="thm:a", env="theorem", title="Theorem")
                + self.ENV_HTML.format(id="def:a", env="definition",
                                       title="Definition"))
        out, targets = self.render(html, [
            {"id": "thm:a", "type": "theorem"},
            {"id": "def:a", "type": "definition"}])
        self.assertIn('<div class="env-head">'
                      '<span class="env-num">Theorem 1.1</span></div>', out)
        # definitions and theorems SHARE a counter, as print's thmctr does
        self.assertIn('<div class="env-head">'
                      '<span class="env-num">Definition 1.2</span></div>', out)
        # the header agrees with the cross-ref label, which is the whole point
        self.assertEqual(targets["thm:a"]["label"], "Theorem 1.1")
        # the dead Tailwind header is gone; the body survives untouched
        self.assertNotIn("<h3", out)
        self.assertNotIn("<section", out)
        self.assertIn("<p>Body of thm:a.</p>", out)

    def test_theorem_like_envs_share_one_counter_as_print_does(self):
        # Every print profile steps ONE thmctr for definition, theorem, lemma,
        # corollary and proposition, so the web read "Definition 1.1" where
        # the PDF read "Definition 1.2". Comments are not theorem-like (print
        # never numbers them) and keep their own series; so do solutions'
        # S-numbers, which share among themselves the same way.
        types = ["definition", "theorem", "lemma", "definition",
                 "corollary", "proposition", "comment"]
        anchors = [{"id": f"x{i}", "type": t} for i, t in enumerate(types)]
        anchors.append({"id": "s0", "type": "theorem", "solution": "p1"})
        anchors.append({"id": "s1", "type": "definition", "solution": "p1"})
        _, targets = self.render("", anchors)
        self.assertEqual(
            [targets[f"x{i}"]["label"] for i in range(len(types))],
            ["Definition 1.1", "Theorem 1.2", "Lemma 1.3", "Definition 1.4",
             "Corollary 1.5", "Proposition 1.6", "Comment 1.1"])
        self.assertEqual(targets["s0"]["label"], "Theorem S1.1")
        self.assertEqual(targets["s1"]["label"], "Definition S1.2")

    EXAMPLE_HTML = (
        '<div{idattr}\n'
        'class="example numbered-environment rounded border border-amber-400'
        ' shadow-md my-4 bg-white scroll-mt-20"\n'
        'data-env-type="example">\n'
        '<section\n'
        'class="px-4 py-2 border-b border-amber-400 bg-amber-50 rounded-t">\n'
        '<h3 class="text-lg font-semibold text-amber-900">Example</h3>\n'
        '</section>\n'
        '<div class="px-4 py-3 text-sm text-gray-700">\n'
        '<p>An example.</p>\n'
        '</div>\n'
        '</div>\n'
    )

    def idless(self, env):
        return self.ENV_HTML.format(id="", env=env, title=env.title()).replace(
            '<div id=""\n', '<div\n', 1)

    def test_idless_definition_is_numbered_and_counted_as_print_counts_it(self):
        # A bare `::: definition` has no id, so the build gives it no anchor —
        # but print steps thmctr for it all the same. Counting anchors left it
        # unnumbered and put every later theorem one behind the PDF (Thevenin
        # read "Theorem 1.9" on the web and "Theorem 1.11" in print).
        html = (self.ENV_HTML.format(id="def:a", env="definition",
                                     title="Definition")
                + self.idless("definition")
                + self.ENV_HTML.format(id="thm:b", env="theorem",
                                       title="Theorem"))
        out, targets = self.render(html, [
            {"id": "def:a", "type": "definition"},
            {"id": "thm:b", "type": "theorem"}])
        heads = re.findall(r'<span class="env-num">([^<]*)</span>', out)
        self.assertEqual(heads, ["Definition 1.1", "Definition 1.2",
                                 "Theorem 1.3"])
        self.assertEqual(targets["thm:b"]["label"], "Theorem 1.3")

    def test_idless_example_is_labelled_and_counted(self):
        # `::: {.example}` with neither #id nor h= reaches the page with no id:
        # it had no label, and the next example took its number.
        html = (self.EXAMPLE_HTML.format(idattr="")
                + self.EXAMPLE_HTML.format(idattr=' id="ex:b"')
                + self.EXAMPLE_HTML.format(idattr=""))
        out, targets = self.render(html, [{"id": "ex:b", "type": "example"}])
        self.assertEqual(
            re.findall(r'<div class="example-label">([^<]*)</div>', out),
            ["Example 1.1", "Example 1.2", "Example 1.3"])
        self.assertEqual(targets["ex:b"]["label"], "Example 1.2")
        self.assertNotIn("<h3", out)

    def test_box_whose_id_the_build_did_not_anchor_still_counts(self):
        # An example whose id the build's prefix scan read as something else
        # (id="eq:…") has no example anchor; print numbers the box regardless.
        html = (self.EXAMPLE_HTML.format(idattr=' id="eq:looks-like-eq"')
                + self.EXAMPLE_HTML.format(idattr=' id="ex:b"'))
        out, targets = self.render(html, [{"id": "ex:b", "type": "example"}])
        self.assertEqual(
            re.findall(r'<div class="example-label">([^<]*)</div>', out),
            ["Example 1.1", "Example 1.2"])
        self.assertEqual(targets["ex:b"]["label"], "Example 1.2")

    def test_an_anchor_that_is_not_a_box_on_the_page_takes_no_number(self):
        # Print numbers boxes, not anchors. System Dynamics anchors an example
        # that no page shows, and robotics a plain <div id="def:intelligence">
        # the build took for a definition: each took a number the PDF never
        # prints, and the MRFM example read "Example 6.2" against print's 6.1.
        html = ('<p>Intelligence is hard to define.</p>'
                '<div id="def:intelligence" class="intelligence"><p>It is.</p></div>'
                + self.EXAMPLE_HTML.format(idattr=' id="ex:shown"'))
        _, targets = self.render(html, [
            {"id": "ex:gone", "type": "example"},
            {"id": "def:intelligence", "type": "definition"},
            {"id": "ex:shown", "type": "example"}])
        self.assertEqual(targets["ex:shown"]["label"], "Example 1.1")
        self.assertNotIn("ex:gone", targets)
        self.assertNotIn("def:intelligence", targets)

    def test_a_box_written_with_only_a_hash_keeps_its_target(self):
        # filter.lua gives a theorem-like box an id only from #id, so
        # `::: {.definition h="8t"}` reaches the page id-less while the build
        # anchors it as 8t. The anchor is that box: it takes the box's number.
        html = self.idless("definition") + '<p>see <span class="hashref">8t</span></p>'
        out, targets = self.render(html, [
            {"id": "8t", "hash": "8t", "type": "definition"}])
        self.assertEqual(targets["8t"]["label"], "Definition 1.1")
        self.assertIn('<span class="env-num">Definition 1.1</span>', out)

    def test_a_box_known_only_by_its_class_does_not_take_the_next_label(self):
        # Before parody 0.52 a lemma rendered as <div class="lemma"> with no
        # data-env-type. It is counted, as print counts it, but its header is
        # never rewritten, so its label must not slide to the next box.
        html = '<div class="lemma"><p>x</p></div>' + self.idless("theorem")
        out, _ = self.render(html, [])
        self.assertEqual(re.findall(r'<span class="env-num">([^<]*)</span>', out),
                         ["Theorem 1.2"])

    def test_author_title_survives_beside_the_number(self):
        html = self.ENV_HTML.format(id="cmt:a", env="comment",
                                    title="Designing Cost Functions")
        out, _ = self.render(html, [{"id": "cmt:a", "type": "comment"}])
        self.assertIn('<div class="env-head">'
                      '<span class="env-num">Comment 1.1</span>'
                      '<span class="env-title">Designing Cost Functions</span>'
                      '</div>', out)

    def test_idless_definition_takes_its_number_not_the_type_word(self):
        # A definition written without an #id is never referenced, but print
        # numbers it all the same (task #741) — so it shows its number, not the
        # bare type word it used to. An empty id="" is no id.
        html = self.ENV_HTML.format(id="", env="definition", title="Definition")
        out, _ = self.render(html, [])
        self.assertIn('<div class="env-head">'
                      '<span class="env-num">Definition 1.1</span></div>', out)

    def test_unnumbered_environment_keeps_the_type_word_as_its_label(self):
        # A comment written without an #id is never numbered (print does not
        # number comments at all). filter.lua's default <h3>Comment</h3> is
        # then the only label the box has: promote it rather than drop it, or
        # the box draws with no header at all.
        html = self.ENV_HTML.format(id="", env="comment", title="Comment")
        out, _ = self.render(html, [])
        self.assertIn('<div class="env-head">'
                      '<span class="env-num">Comment</span></div>', out)

    def test_infobox_shows_its_title_and_is_never_numbered(self):
        # infoboxes are cross-referenced by title, not by number (numbering.py's
        # infobox branch), so the header is the title alone.
        html = self.INFOBOX_HTML.format(id="box:d", title="Terminological Note")
        out, targets = self.render(html, [
            {"id": "box:d", "type": "infobox", "title": "Terminological Note"}])
        self.assertIn('<div class="env-head">'
                      '<span class="env-title">Terminological Note</span></div>',
                      out)
        self.assertNotIn("env-num", out)
        self.assertEqual(targets["box:d"]["label"], "Terminological Note")

    def test_untitled_infobox_drops_the_header_rather_than_draw_it_empty(self):
        # The raw-LaTeX \begin{infobox}{name}{contents} form migrates with an
        # EMPTY <h3> and its title inside the body. An empty .env-head would
        # draw as a blank header band.
        html = self.INFOBOX_HTML.format(id="box:e", title="")
        out, _ = self.render(html, [])
        self.assertNotIn("env-head", out)
        self.assertNotIn("<h3", out)
        self.assertIn("<p>Body of box:e.</p>", out)

    def test_comments_are_numbered_and_referenceable(self):
        # _lookup_target has always stripped a "cmt:" prefix, but "comment" was
        # missing from _TYPE_LABELS, so comments were never numbered and every
        # [cmt:…]{.hashref} fell through unresolved.
        html = (self.ENV_HTML.format(id="cost", env="comment", title="Comment")
                + '<p>see <span class="hashref">cmt:cost</span></p>')
        out, targets = self.render(html, [{"id": "cost", "type": "comment"}])
        self.assertEqual(targets["cost"]["label"], "Comment 1.1")
        self.assertIn('<a class="xref" href="/c/s/#cost">comment 1.1</a>', out)

    def test_example_box_states_its_type_once(self):
        # Task #318 injected the "Example N.n" label but left filter.lua's
        # header band in place, so every example drew its type word twice: the
        # label, then a bare "Example" as a plain <h3> under it.
        html = self.ENV_HTML.format(id="exa", env="example", title="Example")
        out, _ = self.render(html, [{"id": "exa", "type": "example",
                                     "hash": "exa"}])
        self.assertIn('<div class="example-label">Example 1.1</div>', out)
        self.assertNotIn("<h3", out)
        self.assertNotIn("<section", out)
        self.assertEqual(out.count("Example"), 1)
        self.assertIn("<p>Body of exa.</p>", out)

    def test_titled_example_keeps_its_title(self):
        # the header band is the only carrier of an author's title=, so
        # consuming it must not silently drop one
        html = self.ENV_HTML.format(id="exa", env="example",
                                    title="Voltage divider")
        out, _ = self.render(html, [{"id": "exa", "type": "example",
                                     "hash": "exa"}])
        self.assertIn('<div class="example-label">Example 1.1 '
                      '<span class="example-title">Voltage divider</span></div>',
                      out)

    def test_example_and_exercise_keep_their_own_presentation(self):
        # Both are boxed environments too, but each has a web presentation of
        # its own (corner brackets / a run-in "Problem N.n" heading). The
        # generic rewrite must not reach them.
        html = (self.ENV_HTML.format(id="exa", env="example", title="Example")
                + self.ENV_HTML.format(id="exe", env="exercise", title="Exercise"))
        out, _ = self.render(html, [
            {"id": "exa", "type": "example", "hash": "exa"},
            {"id": "exe", "type": "exercise", "hash": "exe"}])
        self.assertNotIn("env-head", out)
        self.assertIn('<div class="example-label">Example 1.1</div>', out)
        self.assertIn('<div class="problem-label">Problem 1.1</div>', out)


class BoxedEnvironmentStyleTests(SimpleTestCase):
    """A CSS-level guard against the drift that caused task #565.

    Task #318 reimplemented .example as real CSS and left the other five
    environments on Tailwind utilities that resolve to nothing here — for two
    releases a theorem rendered as bare prose. Nothing failed, because no test
    connected the environments filter.lua emits to the stylesheet that has to
    draw them. This is that connection.
    """

    #: Every environment parody's filter.lua boxes (its infoboxer/definition/
    #: comment/theorem/exercise/example handlers). Adding one there without a
    #: treatment here should fail loudly rather than ship as unstyled prose.
    FILTER_ENVIRONMENTS = ("infobox", "definition", "comment", "theorem",
                           "exercise", "example")

    def css(self):
        path = (Path(__file__).resolve().parent / "static" / "parody_web"
                / "css" / "content.css")
        return path.read_text()

    def test_every_boxed_environment_has_a_treatment(self):
        css = self.css()
        # the generic rule boxes anything carrying data-env-type, so an
        # environment is covered either by it or by a rule naming it
        generic = "[data-env-type]:not([data-env-type=" in css
        self.assertTrue(generic, "the generic boxed-environment rule is gone; "
                                 "every environment now needs its own rule")
        for env in self.FILTER_ENVIRONMENTS:
            with self.subTest(env=env):
                opted_out = f'[data-env-type="{env}"])' in css
                named = re.search(rf'^\.[\w .\-\[\]="]*\b{env}\b', css,
                                  re.M) is not None
                self.assertTrue(named or not opted_out,
                                f".{env} opts out of the generic box rule but "
                                f"has no rule of its own in content.css")
                self.assertTrue(named or generic,
                                f".{env} has no styling in content.css")

    def test_environment_hues_are_defined_for_both_themes(self):
        # a hue defined only in :root leaves dark mode with a light-theme
        # colour; the site's dark mode is an explicit attribute AND a media
        # query, and both must carry every token (see tokens.css).
        css = self.css()
        for env in ("definition", "theorem", "comment", "infobox"):
            with self.subTest(env=env):
                self.assertEqual(css.count(f"--env-{env}:"), 3,
                                 f"--env-{env} must be defined three times: "
                                 ":root, [data-theme=dark] and the "
                                 "prefers-color-scheme media query")


class FurtherReadingTests(TestCase):
    """Further-reading boxes (::: {.freadinglist}) get a title and lay their
    .plaincite entries out as a bulleted list of bibliography labels + notes
    (task #319, bulleted-list refinement)."""

    REFS = {"kr1988": {"label": "Kernighan and Ritchie (1988)",
                       "full": "Kernighan, B. W. and Ritchie, D.. C. 1988."},
            "prata2013": {"label": "Prata (2013)",
                          "full": "Prata, Stephen. C Primer Plus. 2013."}}

    def _book(self, html):
        return {"chapters": [{"title": "One", "slug": "one", "hash": "c1",
                "sections": [{"title": "S", "slug": "s1", "hash": "s1",
                              "anchors": [], "html": html}]}]}

    def _render(self, html):
        data = self._book(html)
        number_artifact(data, references=self.REFS)
        return data["chapters"][0]["sections"][0]["html"]

    def test_plaincite_resolves_label_and_post_note_as_list_item(self):
        html = self._render(
            '<div class="freadinglist">'
            '<p><span class="plaincite" data-post="chapters 1--4">kr1988</span></p>'
            '</div>')
        # bib key -> linked "Author (Year)" label, note en-dashed, wrapped in <li>
        self.assertIn('<li><a class="cite" href="#ref-kr1988">'
                      'Kernighan and Ritchie (1988)</a>, chapters 1–4</li>', html)
        self.assertNotIn('plaincite', html)

    def test_freading_box_gets_title_and_ul(self):
        html = self._render(
            '<div class="freadinglist">'
            '<p><span class="plaincite">kr1988</span></p></div>')
        self.assertIn('<div class="freading-label">Further Reading</div><ul>', html)

    def test_each_source_is_its_own_list_item(self):
        html = self._render(
            '<div class="freadinglist">'
            '<p><span class="plaincite" data-post="ch 1, on X">kr1988</span>, '
            '<span class="plaincite" data-post="ch 2">prata2013</span></p></div>')
        # two sources -> exactly two <li> items inside one <ul> (commas in a
        # note don't split the list); the inter-span source comma is dropped.
        self.assertEqual(html.count('<li>'), 2)
        self.assertIn('Kernighan and Ritchie (1988)</a>, ch 1, on X</li>', html)
        self.assertIn('Prata (2013)</a>, ch 2</li>', html)

    def test_postpost_note_attribute_is_shown(self):
        html = self._render(
            '<div class="freadinglist">'
            '<p><span class="plaincite" data-postpost="for the C guide">kr1988</span>'
            '</p></div>')
        self.assertIn('Kernighan and Ritchie (1988)</a>, for the C guide</li>', html)

    def test_plaincite_added_to_references_list(self):
        html = self._render(
            '<div class="freadinglist">'
            '<p><span class="plaincite" data-post="ch 1">kr1988</span>, '
            '<span class="plaincite" data-post="ch 2">prata2013</span></p></div>')
        self.assertIn('<section class="references">', html)
        self.assertIn('<li id="ref-kr1988">', html)
        self.assertIn('<li id="ref-prata2013">', html)

    def test_unknown_key_falls_back_to_bare_key(self):
        html = self._render(
            '<div class="freadinglist">'
            '<p><span class="plaincite" data-post="see all">mystery1</span></p></div>')
        self.assertIn('<li>mystery1, see all</li>', html)
        self.assertNotIn('<section class="references">', html)


@override_settings(BOOK_SLUG="demo-book")
class BookHostGatingTests(TestCase):
    def setUp(self):
        _import()
        self.owner = get_user_model().objects.create_superuser(
            "owner", "owner@example.com", "pw")
        self.anon = Client()
        self.signed_in = Client()
        self.signed_in.force_login(self.owner)

    def test_import_stored_fields(self):
        book = Book.objects.get(slug="demo-book")
        self.assertEqual(book.book_metadata["editions"][0]["isbn"], "978-test")
        self.assertTrue(Section.objects.get(slug="specific-t1").online_only)
        self.assertFalse(Section.objects.get(slug="licensed").online_only)

    def test_public_index_lists_all_sections(self):
        # The full TOC is public; gating is per-section at view time (a preview
        # section is teased, not hidden from the index).
        r = self.anon.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Specific T1 (public)")
        self.assertContains(r, "Licensed Chapter (private)")
        self.assertContains(r, "preview")  # the preview section is flagged

    def test_owner_index_lists_everything(self):
        r = self.signed_in.get("/")
        self.assertContains(r, "Specific T1 (public)")
        self.assertContains(r, "Licensed Chapter (private)")

    def test_public_section_renders_with_tags_resolved(self):
        r = self.anon.get("/hardware/specific-t1/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("/media/notebooks/x.jpg", html)
        self.assertNotIn("{%", html)
        self.assertIn("<details>", html)
        self.assertIn("Online resources", html)  # online_resources rendered

    def test_empty_host_partials_emit_nothing(self):
        # The four host-injection partials ship empty for a host to shadow. They
        # must render to nothing — Django strips {# #} only on a single line, so
        # a multi-line comment in one of them prints its own documentation onto
        # every section page for any deployment that has not shadowed it.
        r = self.anon.get("/hardware/specific-t1/")
        html = r.content.decode()
        self.assertNotIn("Host injection point", html)
        # Not a blanket "{#" check: the MathJax macro block legitimately
        # contains {\boldsymbol{#1}} and friends.
        self.assertNotIn("{% comment %}", html)

    def test_page_typesets_with_the_shared_macro_list(self):
        # The page's MathJax config is rendered from parody_web.mathjax, the
        # list read-along speaks with. Read it back out of a served page and
        # parse it: equal to MACROS means the page and the voice agree, and
        # parsing proves the tag emitted a well-formed object, not just text.
        from parody_web.mathjax import MACROS
        html = self.anon.get("/hardware/specific-t1/").content.decode()
        config = html.split("window.MathJax = {", 1)[1].split("</script>", 1)[0]
        literal = config.split("macros: ", 1)[1].rsplit("}", 2)[0]
        self.assertEqual(json.loads(literal), MACROS)
        self.assertEqual(json.loads(literal)["bm"], ["{\\boldsymbol{#1}}", 1])

    def test_section_breadcrumb_includes_chapter_rung(self):
        # On a section page the breadcrumb shows the chapter level, linking back
        # to the chapter landing page, and marks it truncatable so a long title
        # ellipsizes instead of overflowing.
        r = self.anon.get("/hardware/specific-t1/")
        html = r.content.decode()
        self.assertIn('class="crumbs has-chapter"', html)
        self.assertIn('class="crumb-trunc" href="/hardware/"', html)
        self.assertIn(">Hardware</a>", html)

    def test_preview_section_gates_anonymous(self):
        # A preview section shows the public a teaser + sign-in gate (200, not a
        # redirect); the owner sees the full text.
        r = self.anon.get("/hardware/licensed/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "This is a preview")
        self.assertContains(r, "Instructor login")

    def test_owner_sees_private_section(self):
        r = self.signed_in.get("/hardware/licensed/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Copyrighted prose")

    def test_reimport_is_idempotent(self):
        before = Section.objects.count()
        _import()
        self.assertEqual(Section.objects.count(), before)

    def test_index_links_chapter_and_omits_leadin_line(self):
        # The chapter heading links to its landing page, and the lead-in is no
        # longer a TOC line under the chapter.
        r = self.anon.get("/")
        self.assertContains(r, 'href="/hardware/"')
        self.assertNotContains(r, 'href="/hardware/lead-in/"')

    def test_chapter_page_shows_leadin_contents_and_continue(self):
        r = self.anon.get("/hardware/")
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("LEADINPROSE", html)               # lead-in prose shown
        self.assertIn("Specific T1 (public)", html)      # contents listed
        self.assertNotIn("{%", html)                     # tags resolved
        # continue button into the first content section
        self.assertIn('class="continue-button"', html)
        self.assertIn('href="/hardware/specific-t1/"', html)

    def test_chapter_page_404_for_unknown_slug(self):
        self.assertEqual(self.anon.get("/no-such-chapter/").status_code, 404)


def _edition_artifact(edition_id, title, default, *, body, extra_section=False):
    sections = [{"title": "Overview", "slug": "overview", "hash": "o" + edition_id,
                 "html": f"<p>{body}</p>"}]
    if extra_section:
        sections.append({"title": "What's new", "slug": "whatsnew",
                         "hash": "w" + edition_id, "html": "<p>new here</p>"})
    return {
        "schema_version": 2, "slug": "vbook", "title": "V Book",
        "author": ["A. Author"],
        "edition": {"id": edition_id, "title": title,
                    "tracks": {"ts": edition_id.upper()}, "default": default},
        "editions": [{"id": "ed1", "title": "First", "default": False},
                     {"id": "ed2", "title": "Second", "default": True}],
        "chapters": [{"title": "Ch", "slug": "ch", "hash": "c1",
                      "sections": sections}],
    }


def _import_edition(art):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, "a.json")
        p.write_text(json.dumps(art))
        call_command("import_artifact", str(p), "--slug", "vbook")


@override_settings(BOOK_SLUG="vbook")
class EditionTests(TestCase):
    def setUp(self):
        _import_edition(_edition_artifact("ed1", "First", False, body="ed1 body"))
        _import_edition(_edition_artifact("ed2", "Second", True, body="ed2 body",
                                          extra_section=True))
        self.client = Client()

    def test_each_edition_is_its_own_book_row(self):
        self.assertEqual(Book.objects.filter(slug="vbook").count(), 2)
        ed2 = Book.objects.get(slug="vbook", edition_id="ed2")
        self.assertTrue(ed2.edition_default)
        self.assertEqual(ed2.edition_title, "Second")

    def test_root_serves_default_edition(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        # default = ed2 (latest); its extra section appears in the TOC
        self.assertContains(r, "What&#x27;s new")

    def test_default_section_at_root(self):
        r = self.client.get("/ch/overview/")
        self.assertContains(r, "ed2 body")
        self.assertNotContains(r, "ed1 body")

    def test_non_default_edition_via_query(self):
        r = self.client.get("/?ed=ed1")
        self.assertEqual(r.status_code, 200)
        rs = self.client.get("/ch/overview/?ed=ed1")
        self.assertContains(rs, "ed1 body")

    def test_edition_only_section_absent_from_other_edition(self):
        self.assertEqual(self.client.get("/ch/whatsnew/").status_code, 200)
        self.assertEqual(
            self.client.get("/ch/whatsnew/?ed=ed1").status_code, 404)

    def test_unknown_edition_404(self):
        self.assertEqual(self.client.get("/?ed=nope").status_code, 404)

    def test_switcher_links_to_other_edition(self):
        r = self.client.get("/")
        self.assertContains(r, "edition-switcher")
        self.assertContains(r, '?ed=ed1')

    def test_query_pages_keep_edition_in_links(self):
        # breadcrumb + TOC links from an ed1 page stay on ?ed=ed1
        r = self.client.get("/ch/overview/?ed=ed1")
        self.assertContains(r, 'href="/?ed=ed1"')  # breadcrumb to ed1 TOC

    def test_sitemap_includes_all_editions(self):
        r = self.client.get("/sitemap.xml")
        body = r.content.decode()
        self.assertIn("/ch/overview/", body)            # default at root
        self.assertIn("/ch/overview/?ed=ed1", body)

    # ---- printed short codes (/q9-style QR targets) ----------------------
    def test_code_resolves_to_latest_edition_that_has_it(self):
        # ed2 is the default (latest); its overview hash → bare URL
        r = self.client.get("/oed2")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/ch/overview/")

    def test_code_only_in_older_edition_keeps_ed_query(self):
        # oed1 exists only in ed1 (non-default) → resolves with ?ed=ed1
        r = self.client.get("/oed1")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/ch/overview/?ed=ed1")

    def test_code_lookup_is_case_insensitive(self):
        self.assertEqual(
            self.client.get("/OED1")["Location"], "/ch/overview/?ed=ed1")

    def test_chapter_hash_code_resolves_to_chapter_page(self):
        # chapter hash c1 is in both editions → latest (ed2, default)
        self.assertEqual(self.client.get("/c1")["Location"], "/ch/")

    def test_code_with_trailing_slash_also_resolves(self):
        self.assertEqual(self.client.get("/oed1/")["Location"],
                         "/ch/overview/?ed=ed1")

    def test_unknown_code_404(self):
        self.assertEqual(self.client.get("/zzzz").status_code, 404)

    def test_bare_chapter_without_slash_redirects_to_chapter_page(self):
        # /ch (no code match, but a real chapter slug) behaves like /ch/
        r = self.client.get("/ch")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/ch/")

    def test_go_box_redirects_to_resolved_code(self):
        r = self.client.get("/go/?code=oed1")
        self.assertEqual(r["Location"], "/ch/overview/?ed=ed1")

    def test_go_box_bounces_to_index_on_miss(self):
        self.assertEqual(self.client.get("/go/?code=nope")["Location"], "/")

    def test_single_edition_book_unprefixed(self):
        # a book with no edition metadata keeps the bare root URLs
        _import()  # demo-book, no edition
        with override_settings(BOOK_SLUG="demo-book"):
            self.assertEqual(self.client.get("/").status_code, 200)
            book = Book.objects.get(slug="demo-book")
            self.assertTrue(book.is_default_edition)
            self.assertEqual(book.edition_id, "")


@override_settings(BOOK_SLUG="abook")
class CodeAnchorTests(TestCase):
    """A code can be a sub-section / figure / exercise anchor inside a section;
    it resolves to the section URL plus a #fragment to scroll to."""

    def setUp(self):
        art = {
            "schema_version": 2, "slug": "abook", "title": "A Book",
            "chapters": [{"title": "Ch", "slug": "ch", "hash": "c1", "sections": [
                {"title": "S", "slug": "sec", "hash": "se",
                 "anchors": [{"id": "fig:bode", "type": "figure", "hash": "fb"}],
                 "html": '<figure id="fig:bode" class="figure"><img>'
                         '<figcaption class="figure-caption">Bode.</figcaption>'
                         '</figure>'}]}],
        }
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json")
            p.write_text(json.dumps(art))
            call_command("import_artifact", str(p), "--slug", "abook")
        self.client = Client()

    def test_anchor_hash_resolves_to_fragment(self):
        self.assertEqual(self.client.get("/fb")["Location"], "/ch/sec/#fig:bode")

    def test_anchor_id_resolves_to_fragment(self):
        self.assertEqual(
            self.client.get("/fig:bode")["Location"], "/ch/sec/#fig:bode")

    def test_section_hash_resolves_without_fragment(self):
        self.assertEqual(self.client.get("/se")["Location"], "/ch/sec/")


PARTS_ARTIFACT = {
    "schema_version": 2, "slug": "pbook", "title": "P Book",
    "author": ["A. Author"],
    "parts": [{
        "track": "ts", "version": "T1", "title": "T1 target system",
        "description": "The T1 system.",
        "components": [{
            "subsystem": "target-computer", "subsystem_title": "Target computer",
            "name": "NI myRIO 1900", "kind": "single-board computer",
            "description": "An SBC.", "hash": "tc", "quantity": "1",
            "specs": [["System on a chip (SoC)", "Xilinx Z-7010"]],
            "suppliers": [{"name": "NI", "url": "https://ni.com"}],
            "choices": [{"kind": "specific", "name": "Grayhill 88BB2",
                         "description": "A keypad.", "hash": "g8", "fields": [],
                         "suppliers": [{"name": "Digi-Key",
                                        "url": "https://digikey.com/x"}]}],
        }],
    }],
    "chapters": [{"title": "Ch", "slug": "ch", "hash": "c1", "sections": [
        {"title": "Overview", "slug": "overview", "hash": "o1",
         "html": "<p>body</p>"}]}],
}


@override_settings(BOOK_SLUG="pbook")
class SystemsTests(TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json")
            p.write_text(json.dumps(PARTS_ARTIFACT))
            call_command("import_artifact", str(p), "--slug", "pbook")
        self.client = Client()

    def test_parts_stored_on_book(self):
        book = Book.objects.get(slug="pbook")
        self.assertEqual(book.parts[0]["version"], "T1")

    def test_systems_page_renders_components_and_suppliers(self):
        r = self.client.get("/systems/T1/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "NI myRIO 1900")
        self.assertContains(r, "Xilinx Z-7010")
        self.assertContains(r, "https://ni.com")
        # specific device choice + its supplier link
        self.assertContains(r, "Grayhill 88BB2")
        self.assertContains(r, "https://digikey.com/x")

    def test_unknown_system_404(self):
        self.assertEqual(self.client.get("/systems/T9/").status_code, 404)

    def test_index_links_to_systems(self):
        r = self.client.get("/")
        self.assertContains(r, '<h2 class="toc-cap" id="home-systems-cap">Systems</h2>', html=True)
        self.assertNotContains(r, "Hardware systems")
        self.assertContains(r, "/systems/T1/")

    def test_sitemap_includes_systems(self):
        r = self.client.get("/sitemap.xml")
        self.assertIn("/systems/T1/", r.content.decode())

    def test_book_without_parts_has_no_systems_section(self):
        _import()  # demo-book, no parts
        with override_settings(BOOK_SLUG="demo-book"):
            r = self.client.get("/")
            self.assertNotContains(r, 'id="home-systems-cap"')
            self.assertEqual(self.client.get("/systems/T1/").status_code, 404)


MARKUP_PARTS_ARTIFACT = json.loads(json.dumps(PARTS_ARTIFACT))
_mc = MARKUP_PARTS_ARTIFACT["parts"][0]["components"][0]
_mc["description"] = "Keys in a $4 \\times 4$ matrix. <script>x()</script>"
_mc["specs"] = [
    ["Datasheet", "[link](https://example.com/ds.pdf)"],
    ["Breakout board", "Motherboard [486400](https://example.com/mb){target=\"_blank\"}"],
    ["Rotor inertia (kg$\\cdot$m$^2$)", "11e-7"],
    ["Max current (A, $< 4$ seconds)", "6"],
    ["Variable name", "`display_baud`"],
    ["Bad link", "[click](javascript:alert(1))"],
]
_mc["choices"][0]["fields"] = [["Setup", "[instructions](/ef#grayhill-88bb2-setup)"]]


@override_settings(BOOK_SLUG="pbook")
class SystemsMarkupTests(TestCase):
    """versions.yaml writes links, math and code in markdown: the systems
    page shows them as links, math and code, and escapes everything else."""

    def setUp(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json")
            p.write_text(json.dumps(MARKUP_PARTS_ARTIFACT))
            call_command("import_artifact", str(p), "--slug", "pbook")
        self.r = Client().get("/systems/T1/")

    def test_markdown_links_are_links(self):
        self.assertContains(self.r, '<a href="https://example.com/ds.pdf">link</a>', html=True)
        self.assertContains(self.r, '<a href="/ef#grayhill-88bb2-setup">instructions</a>', html=True)
        self.assertNotContains(self.r, "](https://example.com/ds.pdf)")

    def test_link_attributes_are_dropped(self):
        self.assertContains(self.r, '<a href="https://example.com/mb">486400</a>', html=True)
        self.assertNotContains(self.r, "_blank&quot;}")
        self.assertNotContains(self.r, '{target=')

    def test_math_is_delimited_for_mathjax(self):
        self.assertContains(self.r, r"\(4 \times 4\)")
        self.assertContains(self.r, r"Rotor inertia (kg\(\cdot\)m\(^2\))")
        self.assertContains(self.r, r"\(&lt; 4\)")

    def test_code_is_code(self):
        self.assertContains(self.r, "<code>display_baud</code>", html=True)

    def test_html_stays_escaped(self):
        self.assertNotContains(self.r, "<script>x()</script>")
        self.assertContains(self.r, "&lt;script&gt;x()&lt;/script&gt;")

    def test_a_javascript_link_is_not_a_link(self):
        self.assertNotContains(self.r, 'href="javascript:')


def _draft_artifact(edition_id, title, default, draft, body):
    return {
        "schema_version": 2, "slug": "dbook", "title": "D Book",
        "author": ["A. Author"],
        "edition": {"id": edition_id, "title": title, "default": default,
                    "draft": draft},
        "editions": [{"id": "ed1", "title": "First", "default": True,
                      "draft": False},
                     {"id": "ed2", "title": "Second", "default": False,
                      "draft": True}],
        "chapters": [{"title": "Ch", "slug": "ch", "hash": "c1", "sections": [
            {"title": "Overview", "slug": "overview", "hash": "o" + edition_id,
             "html": f"<p>{body}</p>"}]}],
    }


@override_settings(BOOK_SLUG="dbook")
class DraftEditionTests(TestCase):
    def setUp(self):
        for art in (_draft_artifact("ed1", "First", True, False, "ed1 body"),
                    _draft_artifact("ed2", "Second", False, True, "ed2 body")):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d, "a.json")
                p.write_text(json.dumps(art))
                call_command("import_artifact", str(p), "--slug", "dbook")
        self.owner = get_user_model().objects.create_superuser(
            "owner", "owner@example.com", "pw")
        self.anon = Client()
        self.signed_in = Client()
        self.signed_in.force_login(self.owner)

    def test_draft_flag_stored(self):
        self.assertTrue(Book.objects.get(slug="dbook", edition_id="ed2").draft)
        self.assertFalse(Book.objects.get(slug="dbook", edition_id="ed1").draft)

    def test_public_cannot_see_draft(self):
        # the default (public) edition is served at the root; draft is hidden
        self.assertContains(self.anon.get("/ch/overview/"), "ed1 body")
        self.assertNotContains(self.anon.get("/"), "(in development)")
        # draft pages 404 for the public
        self.assertEqual(self.anon.get("/?ed=ed2").status_code, 404)
        self.assertEqual(
            self.anon.get("/ch/overview/?ed=ed2").status_code, 404)

    def test_owner_can_see_draft(self):
        r = self.signed_in.get("/?ed=ed2")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "in development")    # banner
        self.assertContains(r, "(in development)")  # switcher flag
        # and the draft edition's actual content
        self.assertContains(
            self.signed_in.get("/ch/overview/?ed=ed2"), "ed2 body")

    def test_sitemap_excludes_draft(self):
        body = self.anon.get("/sitemap.xml").content.decode()
        self.assertIn("/ch/overview/", body)         # ed1 (default, root)
        self.assertNotIn("ed=ed2", body)

    def test_publish_edition_command_makes_it_public(self):
        call_command("publish_edition", "ed2", "--slug", "dbook")
        self.assertFalse(Book.objects.get(slug="dbook", edition_id="ed2").draft)
        self.assertEqual(self.anon.get("/?ed=ed2").status_code, 200)

    def test_unpublish_edition_command_hides_it(self):
        call_command("publish_edition", "ed2", "--slug", "dbook")
        call_command("unpublish_edition", "ed2", "--slug", "dbook")
        self.assertTrue(Book.objects.get(slug="dbook", edition_id="ed2").draft)
        self.assertEqual(self.anon.get("/?ed=ed2").status_code, 404)


class BookIndexTests(TestCase):
    def setUp(self):
        art = {
            "schema_version": 2, "slug": "ixbook", "title": "Ix Book",
            "book": {"name": "Ix", "editions": [{"id": "0"}]},
            "chapters": [{"title": "Ch", "slug": "ch", "hash": "h1", "sections": [
                {"title": "One", "slug": "one", "hash": "a1", "online_only": True,
                 "html": '<p>a<span class="index">Memory</span>'
                         '<span class="index">Memory!addresses</span></p>'},
                {"title": "Two", "slug": "two", "hash": "a2", "online_only": True,
                 "html": '<p><span class="index">Bus</span>'
                         '<span class="index start">Memory</span></p>'},
            ]}],
        }
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json"); p.write_text(json.dumps(art))
            call_command("import_artifact", str(p), "--slug", "ixbook")
        self.client = Client()

    def test_index_lists_entries_and_dedupes_locations(self):
        r = self.client.get("/index/")
        self.assertEqual(r.status_code, 200)
        for term in ("Memory", "addresses", "Bus"):
            self.assertContains(r, term)
        # Memory is in both sections -> two location links (one per section)
        import re
        block = re.search(r"index-term\">Memory<.*?</p>", r.content.decode(), re.S)
        self.assertIsNotNone(block)
        self.assertEqual(block.group(0).count('class="xref"'), 2)
        # deep-links to the in-section anchor, not just the section
        self.assertIn("#ix-", block.group(0))

    def test_section_html_carries_index_anchors(self):
        r = self.client.get("/ch/one/")
        self.assertIn('id="ix-', r.content.decode())


class SolutionSeriesNumberingTests(SimpleTestCase):
    """Labelled items inside a solution number on their own S-series.

    They used to have no target at all: the html a section ships has the
    solutions stripped out, so a figure that lives in one could never be
    referenced — 27 of System Dynamics' unresolved references pointed at one,
    most of them from inside another solution.
    """

    def _book(self):
        return {"chapters": [{
            "title": "Four", "slug": "four", "hash": "c4", "sections": [{
                "title": "Problems", "slug": "problems", "hash": "p1",
                "anchors": [
                    {"id": "fig:in-section", "type": "figure"},
                    {"id": "fig:worked", "type": "figure", "solution": "alpha"},
                    {"id": "eq:worked", "type": "equation", "solution": "alpha"},
                ],
                "html": '<p>see <span class="hashref">fig:worked</span> and '
                        '<span class="hashref">fig:in-section</span></p>'
                        '<figure id="fig:in-section"><figcaption>A</figcaption></figure>',
                "solutions": {"alpha": {"content":
                    '<p>as <span class="hashref">fig:worked</span> shows</p>'
                    '<figure id="fig:worked"><figcaption>B</figcaption></figure>'
                    '<span class="math display">\\[x = 1\\]</span>'
                    '<span id="eq:worked"></span>'}},
            }]}]}

    def test_a_reference_reads_the_S_series(self):
        data = self._book()
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn("figure S1.1", html)
        self.assertNotIn('class="hashref"', html)

    def test_the_reference_links_to_the_solutions_page(self):
        data = self._book()
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn('href="/four/problems/solutions/alpha/#fig:worked"', html)

    def test_the_section_series_is_not_consumed_by_the_solution(self):
        # A reader without the solutions must not see the figures skip a number.
        data = self._book()
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertIn("figure 1.1", html)          # the in-section one
        self.assertIn("Figure 1.1:", html)         # and its caption

    def test_the_solution_caption_carries_the_number(self):
        data = self._book()
        number_artifact(data)
        body = data["chapters"][0]["sections"][0]["solutions"]["alpha"]["content"]
        self.assertIn("Figure S1.1:", body)

    def test_a_reference_inside_the_solution_resolves_too(self):
        data = self._book()
        number_artifact(data)
        body = data["chapters"][0]["sections"][0]["solutions"]["alpha"]["content"]
        self.assertIn("figure S1.1", body)
        self.assertNotIn('class="hashref"', body)

    def test_an_equation_in_a_solution_is_tagged_on_the_S_series(self):
        data = self._book()
        number_artifact(data)
        body = data["chapters"][0]["sections"][0]["solutions"]["alpha"]["content"]
        self.assertIn(r"\tag{S1.1}", body)

    def test_a_solution_heading_does_not_renumber_the_section(self):
        data = self._book()
        sec = data["chapters"][0]["sections"][0]
        sec["anchors"].insert(0, {"id": "part-b", "type": "heading",
                                  "level": 2, "solution": "alpha"})
        number_artifact(data)
        self.assertIn("figure 1.1", sec["html"])


class KeywordIndexFallbackTests(TestCase):
    """A book with no .index spans indexes its KEYWORDS instead.

    Print has always done this — parody's \\keyword indexes as well as
    emphasises — so three of the four books had a full printed index and an
    Index page reading "No index entries".
    """

    def setUp(self):
        art = {
            "schema_version": 2, "slug": "kwbook", "title": "Kw Book",
            "book": {"name": "Kw", "editions": [{"id": "0"}]},
            "chapters": [{"title": "Ch", "slug": "ch", "hash": "h1", "sections": [
                {"title": "One", "slug": "one", "hash": "a1", "online_only": True,
                 "html": '<p>a <span class="keyword">linear graph</span> and a '
                         '<span class="keyword">Normal tree</span></p>'},
                {"title": "Two", "slug": "two", "hash": "a2", "online_only": True,
                 "html": '<p><span class="keyword">normal tree</span> again, '
                         'plus a <span class="keyword">state variable</span></p>'},
            ]}],
        }
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json"); p.write_text(json.dumps(art))
            call_command("import_artifact", str(p), "--slug", "kwbook")
        self.client = Client()

    def test_keywords_become_index_entries(self):
        r = self.client.get("/index/")
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertNotIn("No index entries", body)
        for term in ("linear graph", "state variable"):
            self.assertIn(term, body)

    def test_case_is_folded_so_one_term_is_one_entry(self):
        # "Normal tree" opens a sentence in one section and not in the other.
        body = self.client.get("/index/").content.decode()
        self.assertEqual(body.count('class="index-term">Normal tree<')
                         + body.count('class="index-term">normal tree<'), 1)

    def test_a_folded_entry_still_lists_both_sections(self):
        body = self.client.get("/index/").content.decode()
        block = re.search(r'index-term">[Nn]ormal tree<.*?</p>', body, re.S)
        self.assertIsNotNone(block)
        self.assertEqual(block.group(0).count('class="xref"'), 2)

    def test_a_book_with_real_index_spans_ignores_its_keywords(self):
        # The fallback must not dilute a book that indexes deliberately.
        art = {
            "schema_version": 2, "slug": "bothbook", "title": "Both",
            "book": {"name": "Both", "editions": [{"id": "0"}]},
            "chapters": [{"title": "Ch", "slug": "ch", "hash": "h1", "sections": [
                {"title": "One", "slug": "one", "hash": "a1", "online_only": True,
                 "html": '<p><span class="index">Chosen</span>'
                         '<span class="keyword">incidental</span></p>'},
            ]}],
        }
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "b.json"); p.write_text(json.dumps(art))
            call_command("import_artifact", str(p), "--slug", "bothbook")
        with override_settings(BOOK_SLUG="bothbook"):
            body = self.client.get("/index/").content.decode()
        self.assertIn("Chosen", body)
        self.assertNotIn("incidental", body)


class SearchInsideTests(TestCase):
    def setUp(self):
        art = {
            "schema_version": 2, "slug": "sbook", "title": "S Book",
            "book": {"name": "S", "editions": [{"id": "0"}]},
            "chapters": [{"title": "Ch", "slug": "ch", "hash": "h1", "sections": [
                {"title": "Widgets", "slug": "widgets", "hash": "a1", "online_only": True,
                 "html": "<p>The flux capacitor enables time travel via flux.</p>"},
                {"title": "Gated", "slug": "gated", "hash": "a2", "preview": True,
                 "html": "<p>Secret flux details are copyrighted.</p>"},
            ]}],
        }
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json"); p.write_text(json.dumps(art))
            call_command("import_artifact", str(p), "--slug", "sbook")
        self.client = Client()

    def test_search_returns_highlighted_snippets_for_all_sections(self):
        r = self.client.get("/search/?q=flux")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "<mark>flux</mark>")
        self.assertContains(r, "Widgets")
        self.assertContains(r, "Gated")          # gated section is discoverable
        self.assertContains(r, "get the complete text")  # anon buy CTA

    def test_plain_field_strips_tags(self):
        from parody_web.models import Section
        s = Section.objects.get(slug="widgets")
        self.assertNotIn("<p>", s.plain)
        self.assertIn("flux capacitor", s.plain)

    def test_empty_query_shows_no_results_block(self):
        r = self.client.get("/search/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, '<ol class="search-results">')


class StylesheetTests(TestCase):
    """The site's CSS lives in static stylesheets, not an inline <style> block."""

    def setUp(self):
        _import()

    def test_stylesheets_linked(self):
        html = self.client.get("/").content.decode()
        for name in ("tokens.css", "book.css", "content.css"):
            self.assertIn(f"parody_web/css/{name}", html)

    def test_inline_style_block_is_gone(self):
        # selectors that used to be inlined into every page
        html = self.client.get("/").content.decode()
        self.assertNotIn("nav.crumbs.has-chapter", html)
        self.assertNotIn("figure.subfigures", html)
        self.assertNotIn("code span.kw", html)


class ThemeSettingTests(TestCase):
    """A deployment retints the site through PARODY_WEB_THEME; the setting is a
    whitelist, not a CSS escape hatch."""

    def setUp(self):
        _import()

    def test_tokens_emitted_for_light_and_dark(self):
        css = theme_css({"light": {"accent": "#b3261e"},
                         "dark": {"accent": "#ff8a80"}})
        self.assertIn(":root{--accent:#b3261e;}", css)
        self.assertIn(':root[data-theme="dark"]{--accent:#ff8a80;}', css)

    def test_unknown_token_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_theme({"light": {"background-image": "url(evil.png)"}})

    def test_malformed_value_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_theme({"light": {"accent": "red; } body { display:none"}})

    def test_unknown_mode_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_theme({"sepia": {"accent": "#000000"}})

    def test_font_stack_value_accepted(self):
        validate_theme({"light": {"font-display": '"Courier Prime", monospace'}})

    @override_settings(PARODY_WEB_THEME={"light": {"accent": "#b3261e"}})
    def test_theme_reaches_the_page(self):
        html = self.client.get("/").content.decode()
        self.assertIn("--accent:#b3261e", html)

    def test_absent_setting_emits_nothing(self):
        self.assertEqual(theme_css(None), "")
        self.assertEqual(theme_css({}), "")


class PaletteContrastTests(TestCase):
    """--ink-ghost scores 3.2:1 on the paper and fails WCAG AA for normal text.
    It exists for decoration (leader dots, hairlines) only — this guards against
    it drifting back into a text colour."""

    CSS_DIR = Path(__file__).resolve().parent / "static" / "parody_web" / "css"

    def test_ghost_token_never_used_as_a_text_colour(self):
        offenders = []
        for name in ("book.css", "content.css"):
            for n, line in enumerate((self.CSS_DIR / name).read_text().splitlines(), 1):
                if "color: var(--ink-ghost)" in line:
                    offenders.append(f"{name}:{n}: {line.strip()}")
        self.assertEqual(offenders, [], "--ink-ghost used as a text colour")


class DarkModeTests(TestCase):
    def setUp(self):
        _import()

    def test_no_flash_script_and_toggle_present(self):
        html = self.client.get("/").content.decode()
        self.assertIn("parody-theme", html)
        self.assertIn('class="theme-toggle"', html)
        # the theme must be applied before the stylesheets paint
        self.assertLess(html.index("parody-theme"), html.index("tokens.css"))


class ChromeTests(TestCase):
    def setUp(self):
        _import()

    def test_masthead_and_footer_present(self):
        html = self.client.get("/").content.decode()
        self.assertIn('class="site-head"', html)
        self.assertIn('class="site-foot"', html)
        self.assertIn('class="theme-toggle"', html)

    def test_signing_in_moved_from_the_footer_to_the_masthead(self):
        """It was an owner-only affordance, tucked in the footer. Readers now
        sign in to keep their PDF annotations, so it belongs where they can
        see whose notes they are making."""
        html = self.client.get("/").content.decode()
        self.assertNotIn("text-align:right", html)
        self.assertIn("account-in", html)
        self.assertLess(html.index('class="site-head"'), html.index("account-in"))
        self.assertLess(html.index("account-in"), html.index('class="site-foot"'))

    def test_scroll_anchors_clear_the_sticky_masthead(self):
        css = (Path(__file__).resolve().parent / "static" / "parody_web" / "css"
               / "content.css").read_text()
        # a bare 3rem/5rem offset would land equation and index deep-links
        # underneath the masthead (the #297/#306 behaviour)
        self.assertIn("scroll-margin-top: calc(var(--head-h)", css)
        # not just the equation/index anchors: section headings (the rail links
        # to them), figures, tables and listings are all cross-ref destinations
        self.assertIn(".col [id] { scroll-margin-top: calc(var(--head-h)", css)
        self.assertEqual(css.count("scroll-margin-top: calc(var(--head-h)"), 5)


class ChapterNavTests(TestCase):
    def setUp(self):
        _import()

    def test_sidebar_lists_siblings_with_exactly_one_current(self):
        html = self.client.get("/hardware/specific-t1/").content.decode()
        self.assertIn('class="side"', html)
        self.assertEqual(html.count('class="nav-item on"'), 1)
        self.assertIn('aria-current="page"', html)
        self.assertIn("Licensed Chapter", html)  # a sibling is listed

    def test_leadin_excluded_from_the_sidebar(self):
        html = self.client.get("/hardware/specific-t1/").content.decode()
        nav = html.split('class="side"')[1].split("</nav>")[0]
        self.assertNotIn("lead-in", nav)

    def test_page_anchors_extracted_from_h2_ids(self):
        from parody_web.views import _page_anchors
        got = _page_anchors('<h2 data-h="x" id="alpha">Alpha</h2><h2>No id</h2>'
                            '<h2 id="beta">Beta <em>b</em></h2>')
        self.assertEqual([a["id"] for a in got], ["alpha", "beta"])
        self.assertEqual(got[0]["text"], "Alpha")
        self.assertEqual(got[1]["text"], "Beta b")

    def test_preview_sections_get_no_rail_anchors(self):
        # a gated section shows only a teaser, so its subsection list would
        # advertise structure the reader can't reach
        html = self.client.get("/hardware/licensed/").content.decode()
        self.assertNotIn('class="rail-cap"', html)


class LandingPageTests(TestCase):
    def setUp(self):
        _import()

    def test_chapters_collapse_with_the_first_open(self):
        html = self.client.get("/").content.decode()
        self.assertIn('class="toc-chapter"', html)
        self.assertIn('<details class="toc-chapter" open>', html)

    def test_search_and_printed_code_boxes_survive(self):
        # the QR codes printed in the book point at this page — both forms are
        # load-bearing and must not be lost to the redesign
        html = self.client.get("/").content.decode()
        self.assertIn('name="q"', html)
        self.assertIn('id="code"', html)

    def test_cover_no_longer_floats(self):
        html = self.client.get("/").content.decode()
        self.assertIn('class="book-hero"', html)


class BookFullNameTests(TestCase):
    """The homepage is the title page — it carries the book's full name; the
    short `title` stays the running head everywhere else."""

    def setUp(self):
        _import()

    def test_homepage_prefers_the_full_book_name(self):
        html = self.client.get("/").content.decode()
        # ARTIFACT's book.name is "Demo"; its title is "Demo Book"
        self.assertIn("<h1>Demo</h1>", html)

    def test_running_head_keeps_the_short_title(self):
        html = self.client.get("/").content.decode()
        head = html.split("</header>")[0]
        self.assertIn("Demo Book", head)

    def test_falls_back_to_title_without_book_metadata(self):
        Book.objects.filter(slug="demo-book").update(book_metadata=None)
        html = self.client.get("/").content.decode()
        self.assertIn("<h1>Demo Book</h1>", html)


class ClozeAssetsTests(TestCase):
    """Fill-in-the-blank styling. parody strips the answer at build time; this
    repo only draws what arrives. Both assertions guard things that fail
    silently — a missing MathJax loader entry renders a red error in the page,
    and a dropped CSS rule leaves blanks invisible rather than broken."""

    STATIC = Path(__file__).parent / "static" / "parody_web" / "css"
    BASE = Path(__file__).parent / "templates" / "parody_web" / "base.html"

    def test_mathjax_html_package_declared_in_both_places(self):
        # \class (emitted by a `key` build inside math) needs the loader entry
        # AND the packages entry. With only one, MathJax renders a red
        # undefined-macro error — verified in a browser.
        base = self.BASE.read_text(encoding="utf-8")
        self.assertIn("'[tex]/html'", base)
        loader = base.split("loader:")[1].split("}")[0]
        self.assertIn("'[tex]/html'", loader)
        packages = base.split("packages:")[1].split("}")[0]
        self.assertIn("'html'", packages)

    def test_paired_delimiter_macros_are_declared(self):
        # \abs and \norm are the book vocabulary this config has always been
        # the home for (\bm, \diff, \sgn and friends are already here). They
        # are pinned because their failure is silent: MathJax renders an
        # unknown macro as its own name, mid-sentence, with no error anywhere.
        from parody_web.mathjax import MACROS
        for name in ("abs", "norm"):
            self.assertIn(name, MACROS, f"\\{name} is not declared")

    def test_probability_operators_are_declared(self):
        # The maths notes write expectation and its friends as \E{X}, \Var{X},
        # \Cov{X,Y} — one mandatory argument, rendered bracketed. Same silent
        # failure as \abs above: 25 expressions across Probability and
        # Statistics read "EX" and "VarX" on the live page instead.
        from parody_web.mathjax import MACROS
        for name in ("E", "Var", "Cov", "Cor", "Skew", "Kurt"):
            self.assertIn(name, MACROS, f"\\{name} is not declared")

    def test_cloze_classes_are_styled(self):
        css = (self.STATIC / "content.css").read_text(encoding="utf-8")
        for cls in (".cloze-blank", ".cloze-key", ".cloze-key-block",
                    ".cloze-lines"):
            self.assertIn(cls, css, f"{cls} has no styling")

    def test_blank_width_comes_from_the_custom_property(self):
        css = (self.STATIC / "content.css").read_text(encoding="utf-8")
        blank = css.split(".cloze-blank {")[1].split("}")[0]
        self.assertIn("var(--cloze-w", blank)

    def test_ruled_block_height_scales_with_the_line_count(self):
        # CSS cannot read data-lines into a length, so parody also emits
        # --cloze-lines; losing this makes every block one fixed height.
        css = self.STATIC.joinpath("content.css").read_text(encoding="utf-8")
        lines = css.split(".cloze-lines {")[1].split("}")[0]
        self.assertIn("var(--cloze-lines", lines)


# ---------------------------------------------------------------------------
# Host-integration seams (task #549): imported solutions/problems, a pluggable
# access policy, overlay include points, and a stable per-section join key.
# ---------------------------------------------------------------------------

SOLUTIONS_ARTIFACT = {
    "schema_version": 2,
    "slug": "course-book",
    "title": "Course Book",
    "chapters": [{
        "title": "Agents", "slug": "agents",
        "sections": [
            {"title": "Problems", "slug": "problems",
             "html": '<div id="exe:reflex" class="exercise">Do the thing.</div>',
             "has_solutions": True,
             "solutions": {"exe:reflex": {"title": "Simple Reflex Agent",
                                          "content": "<p>SOLUTIONBODY</p>"}},
             "problems": {"exe:reflex": {"title": "Simple Reflex Agent",
                                         "content": "<p>PROBLEMBODY</p>"}}},
            {"title": "Prose", "slug": "prose", "html": "<p>Words.</p>"},
        ],
    }],
}


def _import_solutions(slug="course-book"):
    with tempfile.TemporaryDirectory() as d:
        p = Path(d, "a.json")
        p.write_text(json.dumps(SOLUTIONS_ARTIFACT))
        call_command("import_artifact", str(p), "--slug", slug)


class SectionSolutionFieldsTests(TestCase):
    """Section carries the artifact's per-exercise solutions/problems and
    offers one stable identity for host-side records to key on."""

    def setUp(self):
        _import()
        self.section = Section.objects.get(slug="specific-t1")

    def test_solutions_default_empty(self):
        self.assertFalse(self.section.has_solutions)
        self.assertEqual(self.section.solutions, {})
        self.assertEqual(self.section.problems, {})

    def test_solution_for_returns_entry_or_none(self):
        self.section.solutions = {"exe:a": {"title": "A", "content": "<p>x</p>"}}
        self.assertEqual(self.section.solution_for("exe:a")["title"], "A")
        self.assertIsNone(self.section.solution_for("exe:missing"))

    def test_problem_for_returns_entry_or_none(self):
        self.section.problems = {"exe:a": {"title": "A", "content": "<p>p</p>"}}
        self.assertEqual(self.section.problem_for("exe:a")["content"], "<p>p</p>")
        self.assertIsNone(self.section.problem_for("exe:missing"))

    def test_key_prefers_authored_hash(self):
        # ARTIFACT authors hash "ef" for this section
        self.assertEqual(self.section.key, "ef")

    def test_key_falls_back_to_slug_pair(self):
        # Course books (e.g. the EAI golden artifact) author no hashes at all,
        # so hash alone would key every section to "".
        self.section.hash = ""
        self.assertEqual(self.section.key, "hardware/specific-t1")


class SolutionImportTests(TestCase):
    def test_solutions_and_problems_land_on_section(self):
        _import_solutions()
        sec = Section.objects.get(book__slug="course-book", slug="problems")
        self.assertTrue(sec.has_solutions)
        self.assertEqual(sec.solution_for("exe:reflex")["content"],
                         "<p>SOLUTIONBODY</p>")
        self.assertEqual(sec.problem_for("exe:reflex")["title"],
                         "Simple Reflex Agent")

    def test_section_without_solutions_imports_empty(self):
        _import_solutions()
        sec = Section.objects.get(book__slug="course-book", slug="prose")
        self.assertFalse(sec.has_solutions)
        self.assertEqual(sec.solutions, {})
        self.assertEqual(sec.problems, {})

    def test_artifact_without_solutions_still_imports(self):
        # every commercial/partial artifact today
        _import()
        self.assertFalse(Section.objects.get(slug="specific-t1").has_solutions)


class OpenPolicy(DefaultPolicy):
    """Test double: everyone may read every solution."""

    def can_view_solution(self, request, section, exercise_id):
        return True


class DueDatePolicy(DefaultPolicy):
    """Test double for the course case: solutions are refused, and the denial
    page is told when they open."""

    def can_view_solution(self, request, section, exercise_id):
        return False

    def solution_denied_context(self, request, section, exercise_id):
        return {"available_after": "2026-09-01",
                "message": "Solutions open after the assignment is due."}


class AccessPolicyTests(TestCase):
    """The default policy reproduces the gating that used to be inlined in
    views.py; a host swaps in its own class by dotted path."""

    def setUp(self):
        _import()
        self.user = get_user_model().objects.create_user("u", "u@e.com", "pw")
        self.factory = RequestFactory()

    def _request(self, authed):
        r = self.factory.get("/")
        r.user = self.user if authed else AnonymousUser()
        return r

    def test_default_owner_is_authenticated(self):
        policy = DefaultPolicy()
        self.assertTrue(policy.is_owner(self._request(True)))
        self.assertFalse(policy.is_owner(self._request(False)))

    def test_default_owner_tolerates_no_request(self):
        self.assertFalse(DefaultPolicy().is_owner(None))

    def test_default_can_view_section_is_open(self):
        section = Section.objects.get(slug="licensed")
        self.assertTrue(DefaultPolicy().can_view_section(
            self._request(False), section))

    def test_default_preview_gates_anonymous_only(self):
        policy = DefaultPolicy()
        licensed = Section.objects.get(slug="licensed")   # preview=True
        public = Section.objects.get(slug="specific-t1")  # preview=False
        self.assertTrue(policy.section_is_preview(self._request(False), licensed))
        self.assertFalse(policy.section_is_preview(self._request(True), licensed))
        self.assertFalse(policy.section_is_preview(self._request(False), public))

    def test_default_solution_is_owner_only(self):
        policy = DefaultPolicy()
        section = Section.objects.get(slug="specific-t1")
        self.assertTrue(policy.can_view_solution(
            self._request(True), section, "exe:a"))
        self.assertFalse(policy.can_view_solution(
            self._request(False), section, "exe:a"))

    def test_default_denied_context_shape(self):
        section = Section.objects.get(slug="specific-t1")
        ctx = DefaultPolicy().solution_denied_context(
            self._request(False), section, "exe:a")
        self.assertIsNone(ctx["available_after"])
        self.assertIn("message", ctx)

    def test_get_policy_returns_default_when_unset(self):
        self.assertIsInstance(get_policy(), DefaultPolicy)

    @override_settings(PARODY_WEB_ACCESS_POLICY="parody_web.tests.OpenPolicy")
    def test_get_policy_loads_configured_class(self):
        self.assertIsInstance(get_policy(), OpenPolicy)

    def test_validate_policy_rejects_bad_path(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_policy("nope.NotAPolicy")

    def test_validate_policy_rejects_non_class(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_policy("parody_web.access.get_policy")

    def test_validate_policy_accepts_default(self):
        validate_policy("parody_web.access.DefaultPolicy")  # no raise


class ClosedSectionPolicy(DefaultPolicy):
    """Test double: the licensed section is teased even from the owner, proving
    the view asks the policy rather than checking section.preview itself."""

    def section_is_preview(self, request, section):
        return section.slug == "licensed"


@override_settings(PARODY_WEB_ACCESS_POLICY="parody_web.tests.ClosedSectionPolicy")
class PolicyDrivenViewTests(TestCase):
    def setUp(self):
        _import()
        self.owner = get_user_model().objects.create_superuser(
            "owner2", "owner2@example.com", "pw")
        self.signed_in = Client()
        self.signed_in.force_login(self.owner)

    def test_section_view_honours_policy_over_preview_flag(self):
        # The owner would get the full rendering under the default policy; this
        # policy says preview, so the view must take the teaser path instead.
        # (The teaser still opens with the prose — it is a truncated excerpt,
        # not a redaction — so the markers, not the text, are the assertion.)
        r = self.signed_in.get("/hardware/licensed/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'class="preview"')
        self.assertContains(r, "This is a preview")
        self.assertContains(r, "signin-gate")

    def test_full_path_has_no_preview_markers(self):
        # The complement: a section the policy calls full renders without the
        # teaser wrapper, so the assertion above really distinguishes the paths.
        r = self.signed_in.get("/hardware/specific-t1/")
        self.assertNotContains(r, 'class="preview"')
        self.assertNotContains(r, "signin-gate")

    def test_chapter_view_honours_policy(self):
        r = self.signed_in.get("/hardware/")
        self.assertEqual(r.status_code, 200)


class SolutionViewTests(TestCase):
    URL = "/agents/problems/solutions/exe:reflex/"

    def setUp(self):
        _import_solutions()
        self.owner = get_user_model().objects.create_superuser(
            "owner3", "owner3@example.com", "pw")
        self.anon = Client()
        self.signed_in = Client()
        self.signed_in.force_login(self.owner)

    def test_owner_reads_solution(self):
        r = self.signed_in.get(self.URL)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "SOLUTIONBODY")
        self.assertContains(r, "Simple Reflex Agent")

    def test_anonymous_is_denied_with_context(self):
        r = self.anon.get(self.URL)
        self.assertEqual(r.status_code, 403)
        self.assertNotContains(r, "SOLUTIONBODY", status_code=403)

    def test_unknown_exercise_404s(self):
        r = self.signed_in.get("/agents/problems/solutions/exe:nope/")
        self.assertEqual(r.status_code, 404)

    def test_section_without_solutions_404s(self):
        r = self.signed_in.get("/agents/prose/solutions/exe:reflex/")
        self.assertEqual(r.status_code, 404)

    def test_solution_urls_stay_out_of_the_sitemap(self):
        body = self.anon.get("/sitemap.xml").content.decode()
        self.assertNotIn("/solutions/", body)

    @override_settings(PARODY_WEB_ACCESS_POLICY="parody_web.tests.OpenPolicy")
    def test_host_policy_can_open_a_solution(self):
        r = self.anon.get(self.URL)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "SOLUTIONBODY")

    @override_settings(PARODY_WEB_ACCESS_POLICY="parody_web.tests.DueDatePolicy")
    def test_denial_page_shows_host_supplied_date(self):
        r = self.signed_in.get(self.URL)
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "2026-09-01", status_code=403)
        self.assertContains(r, "Solutions open after", status_code=403)


class OverlayIncludeTests(TestCase):
    """A host injects per-user features (annotations, data tables, an exam entry
    point) by shadowing small empty partials — never by copying section.html."""

    def setUp(self):
        _import()

    def test_empty_partials_render_nothing_by_default(self):
        r = self.client.get("/hardware/specific-t1/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "HOSTOVERLAY")

    def test_host_override_is_injected(self):
        with tempfile.TemporaryDirectory() as d:
            pw = Path(d, "parody_web")
            pw.mkdir()
            (pw / "_section_overlay.html").write_text(
                '<div id="HOSTOVERLAY" data-key="{{ section.key }}"></div>')
            (pw / "_section_toolbar.html").write_text("<p>HOSTTOOLBAR</p>")
            (pw / "_section_head.html").write_text('<meta name="HOSTHEAD">')
            (pw / "_section_foot.html").write_text("<p>HOSTFOOT</p>")
            templates = [dict(settings.TEMPLATES[0], DIRS=[d])]
            with override_settings(TEMPLATES=templates):
                html = self.client.get(
                    "/hardware/specific-t1/").content.decode()
        self.assertIn('id="HOSTOVERLAY"', html)
        self.assertIn('data-key="ef"', html)   # Section.key, the join key
        self.assertIn("HOSTTOOLBAR", html)
        self.assertIn('name="HOSTHEAD"', html)
        self.assertIn("HOSTFOOT", html)


class HomeIncludeTests(TestCase):
    """A host adds its own block to the home page (a setup link, a notice) by
    shadowing one empty partial, the same way as the section partials."""

    def setUp(self):
        _import()

    def test_empty_partial_renders_nothing_by_default(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "HOSTHOME")
        self.assertNotContains(r, 'class="home-extra"')

    def test_host_override_is_injected_above_the_search(self):
        with tempfile.TemporaryDirectory() as d:
            pw = Path(d, "parody_web")
            pw.mkdir()
            (pw / "_home_extra.html").write_text(
                "<p>HOSTHOME {{ book.slug }}</p>")
            templates = [dict(settings.TEMPLATES[0], DIRS=[d])]
            with override_settings(TEMPLATES=templates):
                html = self.client.get("/").content.decode()
        self.assertIn("HOSTHOME demo-book", html)
        self.assertLess(html.index("HOSTHOME"), html.index('class="search-form"'))


# A dotted path has to name something importable, so the resolvers the tests
# point PARODY_WEB_BOOK_RESOLVER at are module-level functions, not closures.

def resolve_to_book_a(request):
    return "book-a"


def resolve_to_nothing(request):
    return None


def resolve_by_host(request):
    return request.get_host().split(".")[0]


NOT_CALLABLE = "a string, not a callable"


class BookResolverTests(TestCase):
    """Which book a request is for: resolver, then BOOK_SLUG, then the only
    imported book."""

    def test_single_book_fallback_unchanged(self):
        _import("book-a")
        self.assertEqual(resolve_slug(None), "book-a")

    def test_book_slug_setting_wins_over_fallback(self):
        _import("book-a")
        _import("book-b")
        with override_settings(BOOK_SLUG="book-b"):
            self.assertEqual(resolve_slug(None), "book-b")

    def test_resolver_wins_over_book_slug(self):
        _import("book-a")
        _import("book-b")
        with override_settings(
                BOOK_SLUG="book-b",
                PARODY_WEB_BOOK_RESOLVER="parody_web.tests.resolve_to_book_a"):
            self.assertEqual(resolve_slug(None), "book-a")

    def test_resolver_returning_none_falls_through_to_book_slug(self):
        _import("book-a")
        _import("book-b")
        with override_settings(
                BOOK_SLUG="book-b",
                PARODY_WEB_BOOK_RESOLVER="parody_web.tests.resolve_to_nothing"):
            self.assertEqual(resolve_slug(None), "book-b")

    def test_resolver_reads_the_request(self):
        _import("book-a")
        _import("book-b")
        request = RequestFactory().get("/", HTTP_HOST="book-b.example.com")
        with override_settings(
                PARODY_WEB_BOOK_RESOLVER="parody_web.tests.resolve_by_host"):
            self.assertEqual(resolve_slug(request), "book-b")

    def test_several_books_and_nothing_configured_raises(self):
        _import("book-a")
        _import("book-b")
        with self.assertRaises(ImproperlyConfigured) as cm:
            resolve_slug(None)
        message = str(cm.exception)
        self.assertIn("book-a", message)
        self.assertIn("book-b", message)

    def test_no_book_imported_is_404(self):
        with self.assertRaises(Http404):
            resolve_slug(None)

    def test_editions_of_one_book_are_not_ambiguous(self):
        _import("book-a")
        Book.objects.create(slug="book-a", title="Book A", edition_id="2",
                            edition_order=2)
        self.assertEqual(resolve_slug(None), "book-a")

    def test_bad_resolver_path_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_resolver("parody_web.tests.no_such_resolver")

    def test_non_callable_resolver_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_resolver("parody_web.tests.NOT_CALLABLE")

    def test_non_string_resolver_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_resolver(resolve_to_book_a)

    def test_empty_resolver_path_is_fine(self):
        validate_resolver("")

    def test_ready_rejects_a_bad_resolver_path(self):
        from django.apps import apps as django_apps
        config = django_apps.get_app_config("parody_web")
        with override_settings(PARODY_WEB_BOOK_RESOLVER="nowhere.at.all"):
            with self.assertRaises(ImproperlyConfigured):
                config.ready()


@override_settings(PARODY_WEB_BOOK_RESOLVER="parody_web.tests.resolve_by_host")
class MultiBookTests(TestCase):
    """Two books on one deployment, chosen by the request's host. Every page
    that reaches for a book has to follow the request, not the process."""

    def setUp(self):
        _import("book-a")
        _import("book-b")
        Book.objects.filter(slug="book-a").update(title="Book A")
        Book.objects.filter(slug="book-b").update(title="Book B")

    def test_index_serves_the_requested_book(self):
        a = self.client.get("/", HTTP_HOST="book-a.example.com")
        b = self.client.get("/", HTTP_HOST="book-b.example.com")
        self.assertContains(a, "Book A")
        self.assertNotContains(a, "Book B")
        self.assertContains(b, "Book B")
        self.assertNotContains(b, "Book A")

    def test_section_belongs_to_the_requested_book(self):
        r = self.client.get("/hardware/specific-t1/",
                            HTTP_HOST="book-b.example.com")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["book"].slug, "book-b")

    def test_sitemap_covers_only_the_requested_book(self):
        r = self.client.get("/sitemap.xml", HTTP_HOST="book-a.example.com")
        self.assertEqual(r.status_code, 200)
        body = r.content.decode()
        self.assertIn("book-a.example.com/hardware/specific-t1/", body)
        self.assertNotIn("book-b", body)

    def test_short_code_resolves_within_the_requested_book(self):
        # 'ef' is the specific-t1 section hash in both books; the redirect must
        # come from the book the host asked for.
        r = self.client.get("/ef", HTTP_HOST="book-b.example.com")
        self.assertEqual(r.status_code, 302)
        target = r["Location"]
        self.assertIn("/hardware/specific-t1/", target)
        page = self.client.get(target, HTTP_HOST="book-b.example.com")
        self.assertEqual(page.context["book"].slug, "book-b")

    def test_unmapped_host_has_no_book_to_serve(self):
        # resolve_by_host returns "unknown"; no such book is imported, so there
        # is nothing to serve.
        r = self.client.get("/", HTTP_HOST="unknown.example.com")
        self.assertEqual(r.status_code, 404)


class PerBookThemeTests(TestCase):
    """One deployment, several books, one tint each. Today's plain form — a
    dict of light/dark — keeps working untouched."""

    def setUp(self):
        _import("book-a")
        _import("book-b")

    def test_plain_form_still_applies(self):
        css = theme_css({"light": {"accent": "#b3261e"}}, "book-a")
        self.assertIn(":root{--accent:#b3261e;}", css)

    def test_keyed_form_selects_by_slug(self):
        theme = {"book-a": {"light": {"accent": "#b3261e"}},
                 "book-b": {"light": {"accent": "#1e5fb3"}}}
        self.assertIn("--accent:#b3261e", theme_css(theme, "book-a"))
        self.assertIn("--accent:#1e5fb3", theme_css(theme, "book-b"))

    def test_keyed_form_with_no_entry_emits_nothing(self):
        theme = {"book-a": {"light": {"accent": "#b3261e"}}}
        self.assertEqual(theme_css(theme, "book-b"), "")

    def test_keyed_form_with_no_slug_emits_nothing(self):
        theme = {"book-a": {"light": {"accent": "#b3261e"}}}
        self.assertEqual(theme_css(theme, None), "")

    def test_keyed_form_validates_each_book(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_theme({"book-a": {"light": {"accent": "#b3261e"}},
                            "book-b": {"light": {"background-image": "url(x)"}}})

    def test_mixed_form_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            validate_theme({"light": {"accent": "#b3261e"},
                            "book-b": {"light": {"accent": "#1e5fb3"}}})

    @override_settings(
        PARODY_WEB_BOOK_RESOLVER="parody_web.tests.resolve_by_host",
        PARODY_WEB_THEME={"book-a": {"light": {"accent": "#b3261e"}},
                          "book-b": {"light": {"accent": "#1e5fb3"}}})
    def test_each_book_gets_its_own_tint_on_the_page(self):
        a = self.client.get("/", HTTP_HOST="book-a.example.com").content.decode()
        b = self.client.get("/", HTTP_HOST="book-b.example.com").content.decode()
        self.assertIn("--accent:#b3261e", a)
        self.assertNotIn("--accent:#1e5fb3", a)
        self.assertIn("--accent:#1e5fb3", b)
        self.assertNotIn("--accent:#b3261e", b)


class TemplateCommentSyntaxTests(SimpleTestCase):
    """Django's {# … #} is single-line only; a multi-line one renders verbatim.

    This has now shipped to readers three times — the four empty host-injection
    partials (#554), and the section-title note (#576) that put a paragraph of
    internal commentary at the top of every section page. Asserting it on a
    rendered page only covers templates some test happens to render, and the
    #554 partials ship empty by design, so nothing renders them. Scan the
    source instead: every template, no fixtures, no URLconf.
    """

    def test_no_multiline_hash_comments_in_templates(self):
        root = Path(__file__).resolve().parent / "templates"
        offenders = []
        for path in sorted(root.rglob("*.html")):
            text = path.read_text(encoding="utf-8")
            for m in re.finditer(r"\{#(.*?)#\}", text, re.S):
                if "\n" in m.group(1):
                    line = text[:m.start()].count("\n") + 1
                    offenders.append(f"{path.relative_to(root)}:{line}")
        self.assertEqual(offenders, [], (
            "multi-line {# #} comments render as page text; use "
            "{% comment %}…{% endcomment %} or collapse to one line: "
            + ", ".join(offenders)))


class ReadingDetailTests(TestCase):
    """Three things that made the page harder to read than the print book."""

    def render(self, html, anchors=()):
        data = {"chapters": [{"title": "C", "slug": "c", "hash": "c1",
            "sections": [{"title": "S", "slug": "s", "anchors": list(anchors),
                          "html": html}]}]}
        number_artifact(data)
        return data["chapters"][0]["sections"][0]["html"]

    WJ = "⁠"

    def test_punctuation_after_inline_math_is_bound_to_it(self):
        # MathJax renders inline math as an atomic inline box, and a line may
        # break between one and the text after it — stranding the full stop at
        # the start of the next line. A word joiner forbids that break.
        out = self.render('<p>the resistance '
                          '<span class="math inline">\\(R\\)</span>. Next.</p>')
        assert f'</span>{self.WJ}.' in out

    def test_every_closing_punctuation_is_bound(self):
        for ch in ".,;:!?)]}":
            with self.subTest(ch=ch):
                out = self.render(
                    f'<p><span class="math inline">\\(x\\)</span>{ch} t</p>')
                self.assertIn(f'</span>{self.WJ}{ch}', out)

    def test_a_following_word_is_not_bound(self):
        # only punctuation, which cannot start a line; a word after math may
        # wrap normally
        out = self.render('<p><span class="math inline">\\(x\\)</span> volts</p>')
        self.assertNotIn(self.WJ, out)

    def test_binding_does_not_reach_across_a_span(self):
        # the regex must not run from one math span to a later one's punctuation
        out = self.render('<p><span class="math inline">\\(a\\)</span> and '
                          '<span class="math inline">\\(b\\)</span>.</p>')
        self.assertEqual(out.count(self.WJ), 1)
        self.assertIn(f'\\(b\\)</span>{self.WJ}.', out)

    def test_dollar_math_is_bound_too(self):
        # _fix_dollar_math converts $x$ late; binding must run after it
        out = self.render('<p>a value $R_e$. Next.</p>')
        self.assertIn(f'</span>{self.WJ}.', out)

    def test_dollar_math_inside_a_math_span_is_left_alone(self):
        # A raw \begin{align} block reaches the artifact as ONE display-math
        # span, and the maths notes write annotations as $…$ inside \tag{}:
        #   \lambda = (n\pi/L)^2. \tag{$n \in \mathbb{Z_+}$}
        # Rewriting that inner $…$ buries a <span> inside the display maths and
        # MathJax gives up on the whole block ("Missing close brace"), so the
        # equation vanishes from the page.
        tex = ('<p><span class="math display">\\[\\begin{align}\n'
               '  \\lambda &= 1. \\tag{$n \\in \\mathbb{Z_+}$}\n'
               '\\end{align}\\]</span></p>')
        out = self.render(tex)
        self.assertEqual(out.count('class="math'), 1)
        self.assertIn('\\tag{$n \\in \\mathbb{Z_+}$}', out)

    def test_dollar_math_outside_a_math_span_still_converts(self):
        # the rescue itself must keep working either side of a display block
        out = self.render('<p>before $a_1$ '
                          '<span class="math display">\\[x\\]</span> '
                          'after $b_2$</p>')
        self.assertIn('<span class="math inline">\\(a_1\\)</span>', out)
        self.assertIn('<span class="math inline">\\(b_2\\)</span>', out)


class ContentStylesheetTests(SimpleTestCase):
    """Rules whose selectors must actually match the markup filter.lua emits."""

    def css(self):
        return (Path(__file__).resolve().parent / "static" / "parody_web"
                / "css" / "content.css").read_text()

    def test_the_example_solution_separator_is_not_a_child_selector(self):
        # filter.lua wraps an environment's content in its own body div, so
        # .example-solution is a GRANDCHILD of .example. `.example >
        # .example-solution` never matched, and statement and solution ran
        # together with nothing between them.
        css = self.css()
        self.assertNotIn(".example > .example-solution", css)
        self.assertIn(".example .example-solution", css)

    def test_figures_get_one_scale_rather_than_being_stretched(self):
        # `width: 100%` gave every figure a different scale, so label text
        # varied several-fold from one figure to the next
        css = self.css()
        self.assertNotIn("figure > img, figure.subfigure > img { width: 100%",
                         css)
        self.assertIn("--fig-scale", css)
        self.assertIn("zoom: var(--fig-scale)", css)

    def test_the_figure_scale_still_caps_at_the_column(self):
        css = self.css()
        rule = css.split("zoom: var(--fig-scale)")[1][:80]
        self.assertIn("max-width: 100%", rule)

    def test_every_stylesheet_parses(self):
        """Comments must close and braces must balance in all three sheets.

        Asserting that a rule's TEXT is in the file does not mean the browser
        ever applies it: an unclosed comment silently swallows everything after
        it, and a stray `*/` dumps prose into the sheet as garbage, dropping the
        declarations that follow. The second happened while writing the
        figure-scale rule above — the rule was present, and inert, and the test
        that greps for it still passed.
        """
        base = Path(__file__).resolve().parent / "static" / "parody_web" / "css"
        for name in ("tokens.css", "book.css", "content.css"):
            with self.subTest(sheet=name):
                text = (base / name).read_text()
                depth = 0
                for i, tok in enumerate(re.findall(r"/\*|\*/", text), start=1):
                    depth += 1 if tok == "/*" else -1
                    self.assertGreaterEqual(
                        depth, 0, f"{name}: stray */ at delimiter #{i} — the "
                                  "text after it leaks into the stylesheet")
                    self.assertLessEqual(
                        depth, 1, f"{name}: nested /* at delimiter #{i} — CSS "
                                  "comments do not nest")
                self.assertEqual(depth, 0, f"{name}: unclosed comment")
                stripped = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
                self.assertEqual(stripped.count("{"), stripped.count("}"),
                                 f"{name}: unbalanced braces")


class AccountChipTests(TestCase):
    """Signing in moved to the masthead when readers gained a reason to do it."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.test import Client
        _import()
        self.user = get_user_model().objects.create_user(
            "student", password="x", first_name="Ada", last_name="Lovelace")
        self.client = Client()

    def test_an_anonymous_reader_is_offered_a_sign_in(self):
        html = self.client.get("/").content.decode()
        self.assertIn("Sign in", html)
        self.assertIn("account-in", html)

    def test_the_sign_in_returns_the_reader_to_the_page_they_were_on(self):
        html = self.client.get("/hardware/specific-t1/").content.decode()
        self.assertIn("next=%2Fhardware%2Fspecific-t1%2F", html)

    def test_a_signed_in_reader_sees_their_name_and_a_way_out(self):
        self.client.force_login(self.user)
        html = self.client.get("/").content.decode()
        self.assertIn("Ada Lovelace", html)
        self.assertIn("Sign out", html)

    def test_the_footer_no_longer_calls_every_reader_an_owner(self):
        self.client.force_login(self.user)
        html = self.client.get("/").content.decode()
        self.assertNotIn("owner view", html)
        self.assertNotIn("owner sign in", html)

    def test_without_a_host_avatar_a_reader_gets_their_initial(self):
        self.client.force_login(self.user)
        html = self.client.get("/").content.decode()
        self.assertIn("account-initial", html)
        self.assertIn(">A</span>", html)

    def test_a_host_avatar_is_used_when_one_is_configured(self):
        self.client.force_login(self.user)
        with override_settings(PARODY_WEB_AVATAR="parody_web.tests.fake_avatar"):
            html = self.client.get("/").content.decode()
        self.assertIn('src="/media/ada.png"', html)
        self.assertNotIn("account-initial", html)

    def test_a_broken_avatar_resolver_does_not_take_the_page_down(self):
        self.client.force_login(self.user)
        with override_settings(PARODY_WEB_AVATAR="parody_web.tests.exploding_avatar"):
            resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("account-initial", resp.content.decode())

    def test_a_misspelled_avatar_path_is_reported_rather_than_ignored(self):
        from django.core.exceptions import ImproperlyConfigured
        from parody_web import accounts
        with override_settings(PARODY_WEB_AVATAR="nope.does.not.exist"):
            with self.assertRaises(ImproperlyConfigured):
                accounts.get_avatar_resolver()

    def test_a_reader_with_no_full_name_falls_back_to_their_username(self):
        from django.contrib.auth import get_user_model
        plain = get_user_model().objects.create_user("plainuser", password="x")
        self.client.force_login(plain)
        html = self.client.get("/").content.decode()
        self.assertIn("plainuser", html)


def fake_avatar(user):
    return "/media/ada.png"


def exploding_avatar(user):
    raise RuntimeError("the profile service is down")


# The build's markup for `::: {.editable-table}`, verbatim from the
# mechatronics lab manual's artifact — Tailwind classes, Django tags naming
# ricopic.one's own route, and all. It is frozen upstream (golden artifacts pin
# it), so these tests pin OUR side of the contract.
FROZEN_TABLE = """<h2 id="observations">Observations</h2>
<div id="test-observations" class="editable-table-anchor scroll-mt-20" \
data-column-headers='{"1":"Task","2":"Observation","3":"Notes"}' \
data-row-headers='{"1":"LabVIEW Setup","2":"myRIO Connection"}'>

<form method="POST" class="editable-table-wrapper">
  {% csrf_token %}
  <input type="hidden" name="table_id" value="test-observations">
  <input type="hidden" name="anchor" value="test-observations">
  <div class="overflow-x-auto">
    <table class="table table-zebra w-full">
      <thead><tr><th>Task</th><th>Observation</th><th>Notes</th></tr></thead>
      <tbody><tr><td>LabVIEW Setup</td>\
<td><input name="cell-1-2" type="text" class="input input-bordered text-sm" \
style="min-width: 120px; width: 120px;" value="{% get_cell "test-observations" 1 2 %}" /></td>\
<td><input name="cell-1-3" type="text" class="input input-bordered text-sm" \
style="min-width: 120px; width: 120px;" value="{% get_cell "test-observations" 1 3 %}" /></td></tr>\
<tr><td>myRIO Connection</td>\
<td><input name="cell-2-2" type="text" class="input input-bordered text-sm" \
style="min-width: 120px; width: 120px;" value="{% get_cell "test-observations" 2 2 %}" /></td>\
<td><input name="cell-2-3" type="text" class="input input-bordered text-sm" \
style="min-width: 120px; width: 120px;" value="{% get_cell "test-observations" 2 3 %}" /></td></tr></tbody>
    </table>
  </div>
  <div class="flex gap-2 mt-2">
    <button class="btn btn-primary" type="submit">Save</button>
    <a href="{% url 'teaching:export_table_data' notebook.slug chapter.slug section.slug 'test-observations' %}"
       class="btn btn-outline"
       download="test-observations-data.json">Download JSON</a>
  </div>
</form>
</div>
"""


class PageAnchorTextTests(TestCase):
    """The margin rail's subsection list."""

    def test_an_entity_in_a_heading_is_not_double_escaped(self):
        from parody_web.views import _page_anchors

        anchors = _page_anchors(
            '<h2 id="reading-writing">Reading &amp; Writing</h2>')
        self.assertEqual(anchors, [{"id": "reading-writing",
                                    "text": "Reading & Writing"}])


class EditableTableTests(TestCase):
    """A lab manual's data-entry table, on a parody-web site."""

    def setUp(self):
        from parody_web.models import Chapter

        self.book = Book.objects.create(slug="lab", title="Lab Manual")
        chapter = Chapter.objects.create(book=self.book, slug="intro",
                                         title="Introduction", order=0)
        self.section = Section.objects.create(
            book=self.book, chapter=chapter, slug="lab", title="Lab",
            order=0, hash="lb", html=FROZEN_TABLE, online_only=True)
        self.user = get_user_model().objects.create_user("student", password="pw")
        self.other = get_user_model().objects.create_user("other", password="pw")
        self.anon = Client()
        self.client_in = Client()
        self.client_in.force_login(self.user)
        self.url = "/intro/lab/"

    # ---- rendering ------------------------------------------------------

    def test_no_template_tags_or_broken_attributes_survive(self):
        # The stub get_cell tag used to return a <span>, INSIDE value="…" —
        # ending the attribute at its first quote and spilling markup into
        # every cell of every table on the site.
        html = self.client_in.get(self.url).content.decode()
        self.assertNotIn("{%", html)
        self.assertNotIn('value="<span', html)
        self.assertNotIn("get-cell-placeholder", html)
        self.assertIn('name="cell-1-2"', html)

    def test_signed_in_form_can_post(self):
        html = self.client_in.get(self.url).content.decode()
        self.assertIn('name="csrfmiddlewaretoken"', html)
        self.assertIn('<form method="post" class="editable-table-wrapper">', html)
        self.assertNotIn("disabled", html.split("cell-1-2")[0][-200:])

    def test_anonymous_sees_the_table_but_cannot_save(self):
        html = self.anon.get(self.url).content.decode()
        self.assertIn("Observations", html)
        self.assertIn('<input disabled name="cell-1-2"', html)
        self.assertIn("Sign in to fill this table in", html)
        self.assertNotIn("csrfmiddlewaretoken", html.split("editable-table-wrapper")[1])

    def test_export_link_points_at_this_site(self):
        # The frozen href names 'teaching:export_table_data', which exists only
        # in homepage-django; unresolved it degraded to href="#".
        html = self.client_in.get(self.url).content.decode()
        self.assertIn("/intro/lab/table/test-observations.json", html)

    # ---- saving ---------------------------------------------------------

    def _post(self, client=None, **cells):
        data = {"table_id": "test-observations", "anchor": "test-observations"}
        data.update(cells)
        return (client or self.client_in).post(self.url, data)

    def test_post_saves_and_redirects_to_the_table(self):
        from parody_web.models import TableEntry

        r = self._post(**{"cell-1-2": "3.2 V", "cell-1-3": "steady"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].endswith("/intro/lab/#test-observations"))
        self.assertEqual(TableEntry.objects.count(), 2)
        entry = TableEntry.objects.get(row=1, column="2")
        self.assertEqual(entry.value, "3.2 V")
        self.assertEqual(entry.section_key, "lb")

    def test_saved_values_come_back_on_the_next_visit(self):
        self._post(**{"cell-1-2": "3.2 V"})
        html = self.client_in.get(self.url).content.decode()
        self.assertIn('value="3.2 V"', html)

    def test_saving_again_updates_rather_than_duplicates(self):
        from parody_web.models import TableEntry

        self._post(**{"cell-1-2": "3.2 V"})
        self._post(**{"cell-1-2": "3.4 V"})
        self.assertEqual(TableEntry.objects.count(), 1)
        self.assertEqual(TableEntry.objects.get().value, "3.4 V")

    def test_a_value_cannot_break_out_of_its_attribute(self):
        self._post(**{"cell-1-2": '"><script>alert(1)</script>'})
        html = self.client_in.get(self.url).content.decode()
        self.assertNotIn("<script>alert(1)", html)
        self.assertIn("&quot;&gt;&lt;script&gt;", html)

    def test_one_reader_never_sees_another_readers_values(self):
        self._post(**{"cell-1-2": "mine"})
        theirs = Client()
        theirs.force_login(self.other)
        self.assertNotIn('value="mine"', theirs.get(self.url).content.decode())

    def test_anonymous_post_saves_nothing(self):
        from parody_web.models import TableEntry

        self._post(client=self.anon, **{"cell-1-2": "3.2 V"})
        self.assertEqual(TableEntry.objects.count(), 0)

    def test_a_table_id_not_in_this_section_is_ignored(self):
        from parody_web.models import TableEntry

        self.client_in.post(self.url, {"table_id": "someone-elses",
                                       "cell-1-2": "x"})
        self.assertEqual(TableEntry.objects.count(), 0)

    # ---- export ---------------------------------------------------------

    def test_export_is_the_table_as_it_appears_on_the_page(self):
        self._post(**{"cell-1-2": "3.2 V", "cell-2-3": "warm"})
        r = self.client_in.get("/intro/lab/table/test-observations.json")
        self.assertEqual(r.status_code, 200)
        payload = json.loads(r.content)
        self.assertEqual(payload["format"], "parody-table/1")
        self.assertEqual(payload["book"]["slug"], "lab")
        self.assertEqual(payload["section"]["title"], "Lab")
        self.assertTrue(payload["section"]["url"].endswith("/intro/lab/"))
        self.assertTrue(payload["exported_at"])
        # One flat record per row, keyed by the header row — including the
        # column the row LABELS live in, which used to sit beside the data as
        # a separate "name" and so fell out of every dataframe built from it.
        self.assertEqual(payload["columns"], ["Task", "Observation", "Notes"])
        self.assertEqual(payload["rows"][0], {"Task": "LabVIEW Setup",
                                              "Observation": "3.2 V",
                                              "Notes": ""})
        self.assertEqual(payload["rows"][1], {"Task": "myRIO Connection",
                                              "Observation": "",
                                              "Notes": "warm"})
        # Rectangular: an empty row still carries every column.
        self.assertEqual(sorted(payload["rows"][-1]), sorted(payload["columns"]))
        self.assertIn("attachment", r["Content-Disposition"])

    def test_two_columns_with_the_same_heading_stay_distinct(self):
        from parody_web import editable_tables

        html = FROZEN_TABLE.replace(
            "<th>Task</th><th>Observation</th><th>Notes</th>",
            "<th>Task</th><th>Notes</th><th>Notes</th>")
        payload = editable_tables.table_payload(
            html, {"test-observations": {(1, "2"): "a", (1, "3"): "b"}},
            "test-observations")
        self.assertEqual(payload["columns"], ["Task", "Notes", "Notes (2)"])
        self.assertEqual(payload["rows"][0]["Notes"], "a")
        self.assertEqual(payload["rows"][0]["Notes (2)"], "b")

    def test_headings_with_maths_survive_and_lose_their_delimiters(self):
        """The regression that made this read the table instead of the attrs.

        A real lab table heads its columns with maths, and the build writes that
        text into data-column-headers verbatim — where \\(R_1\\) is an invalid
        JSON escape. Reading the attributes meant json.loads threw and EVERY
        name in the table silently became "Column 3"."""
        from parody_web import editable_tables

        html = FROZEN_TABLE.replace(
            "<th>Task</th><th>Observation</th><th>Notes</th>",
            r"<th></th><th>\(R_1\) (M&#937;)</th><th>\(v_{R_1}\)</th>"
        ).replace("<td>LabVIEW Setup</td>", r"<td>Nominal \(R_i\)</td>")
        payload = editable_tables.table_payload(
            html, {"test-observations": {(1, "2"): "1.5"}}, "test-observations")
        self.assertEqual(payload["columns"], ["Column 1", "R_1 (MΩ)", "v_{R_1}"])
        self.assertEqual(payload["rows"][0]["Column 1"], "Nominal R_i")
        self.assertEqual(payload["rows"][0]["R_1 (MΩ)"], "1.5")

    def test_cells_the_author_filled_in_are_part_of_the_data(self):
        """A lab table often ships with values already in it — nominal
        resistances, say. They are not inputs, so reading only the reader's
        saved cells dropped them from the file entirely."""
        from parody_web import editable_tables

        html = FROZEN_TABLE.replace(
            '<td><input name="cell-1-2" type="text" class="input input-bordered text-sm" '
            'style="min-width: 120px; width: 120px;" value="{% get_cell "test-observations" 1 2 %}" /></td>',
            "<td>1.5</td>")
        payload = editable_tables.table_payload(html, {}, "test-observations")
        self.assertEqual(payload["rows"][0]["Observation"], "1.5")

    def test_export_needs_a_reader(self):
        self.assertEqual(
            self.anon.get("/intro/lab/table/test-observations.json").status_code,
            401)

    # ---- the whole book in one file --------------------------------------

    def test_book_export_gathers_every_table_the_reader_filled_in(self):
        self._post(**{"cell-1-2": "3.2 V"})
        r = self.client_in.get("/tables.json")
        self.assertEqual(r.status_code, 200)
        payload = json.loads(r.content)
        self.assertEqual(payload["format"], "parody-tables/1")
        self.assertEqual(payload["book"]["title"], "Lab Manual")
        self.assertEqual(len(payload["tables"]), 1)
        table = payload["tables"][0]
        self.assertEqual(table["table"]["id"], "test-observations")
        self.assertEqual(table["section"]["title"], "Lab")
        self.assertEqual(table["rows"][0]["Observation"], "3.2 V")
        self.assertIn("lab-tables.json", r["Content-Disposition"])

    def test_book_export_leaves_out_tables_with_nothing_in_them(self):
        payload = json.loads(self.client_in.get("/tables.json").content)
        self.assertEqual(payload["tables"], [])

    def test_book_export_is_one_readers_data_only(self):
        self._post(**{"cell-1-2": "mine"})
        theirs = Client()
        theirs.force_login(self.other)
        payload = json.loads(theirs.get("/tables.json").content)
        self.assertEqual(payload["tables"], [])

    def test_book_export_needs_a_reader(self):
        self.assertEqual(self.anon.get("/tables.json").status_code, 401)

    def test_the_page_offers_the_whole_book_download(self):
        html = self.client_in.get(self.url).content.decode()
        self.assertIn('href="/tables.json"', html)
        self.assertIn("All my tables", html)
        self.assertNotIn("All my tables", self.anon.get(self.url).content.decode())

    def test_export_of_an_unknown_table_is_404(self):
        self.assertEqual(
            self.client_in.get("/intro/lab/table/nope.json").status_code, 404)

    def test_a_book_without_tables_is_untouched(self):
        from parody_web import editable_tables

        html = "<p>Ordinary prose.</p>"
        self.assertIs(
            editable_tables.materialise(html, request=None, book=self.book,
                                        section=self.section), html)
