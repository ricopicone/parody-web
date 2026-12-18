"""Variants: the book's declaration and each section's dimensions are stored,
and a float in both options is numbered once."""
import json
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from parody_web.models import Book

DECLARATION = {"analysis": {
    "label": "Analysis",
    "options": {"matlab": "MATLAB", "python": "Python"},
    "default": "matlab"}}

LISTING = ('<div id="lst:a" class="listing" data-caption="A">'
           '<pre>x</pre></div>')
BOTH = (f'<div class="analysis-matlab">{LISTING}</div>'
        f'<div class="analysis-python">{LISTING}</div>'
        '<div id="lst:b" class="listing" data-caption="B"><pre>y</pre></div>')


def artifact(with_variants=True):
    data = {
        "schema_version": 2, "slug": "var-book", "title": "Var Book",
        "author": ["A. Author"],
        "chapters": [{
            "title": "One", "slug": "one", "hash": "c1",
            "sections": [
                {"title": "Alpha", "slug": "alpha", "hash": "al",
                 "html": BOTH},
                {"title": "Beta", "slug": "beta", "hash": "be",
                 "html": "<p>Beta.</p>"},
            ],
        }],
    }
    if with_variants:
        data["variants"] = DECLARATION
        data["chapters"][0]["sections"][0]["variants"] = ["analysis"]
    return data


def import_artifact(data):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(data, f)
        path = f.name
    call_command("import_artifact", path)
    Path(path).unlink()
    return Book.objects.get(
        slug=data["slug"], edition_id=str(data.get("edition", {}).get("id", "")))


class VariantsImportTests(TestCase):
    def test_import_stores_variants(self):
        book = import_artifact(artifact())
        self.assertEqual(book.variants, DECLARATION)
        self.assertEqual(book.sections.get(slug="alpha").variants, ["analysis"])
        self.assertEqual(book.sections.get(slug="beta").variants, [])

    def test_import_without_variants(self):
        book = import_artifact(artifact(with_variants=False))
        self.assertEqual(book.variants, {})
        self.assertEqual(book.sections.get(slug="alpha").variants, [])

    def test_listing_in_both_options_numbered_once(self):
        from parody_web.numbering import number_artifact
        data = artifact()
        number_artifact(data)
        html = data["chapters"][0]["sections"][0]["html"]
        self.assertEqual(html.count("Listing 1.1:"), 2, html)
        self.assertIn("Listing 1.2", html)
        self.assertNotIn("Listing 1.3", html)


def _numbered(html, anchors=()):
    from parody_web.numbering import number_artifact
    data = artifact()
    sec = data["chapters"][0]["sections"][0]
    sec["html"] = html
    sec["anchors"] = list(anchors)
    number_artifact(data)
    return sec["html"]


def _both(block):
    return (f'<div class="analysis-matlab">{block}</div>'
            f'<div class="analysis-python">{block}</div>')


class VariantFloatNumberingTests(TestCase):
    def test_table_in_both_options_numbered_in_both(self):
        block = ('<table id="tbl:t"><caption>T</caption>'
                 '<tr><td>1</td></tr></table>')
        html = _numbered(_both(block), [{"type": "table", "id": "tbl:t"}])
        self.assertEqual(html.count("Table 1.1:"), 2, html)
        self.assertNotIn("Table 1.2", html)

    def test_algorithm_in_both_options_numbered_once(self):
        block = '<figure id="al:x"><svg></svg><figcaption>X</figcaption></figure>'
        html = _numbered(_both(block))
        self.assertEqual(html.count("Algorithm 1.1"), 2, html)
        self.assertNotIn("Algorithm 1.2", html)


# --- the reader's choice -----------------------------------------------

from django.contrib.auth import get_user_model  # noqa: E402
from django.core.exceptions import ImproperlyConfigured  # noqa: E402
from django.test import Client, RequestFactory, override_settings  # noqa: E402

from parody_web import variants as V  # noqa: E402


class _Store:
    """A host's per-account store, recording what it is asked."""
    value = None
    sets = []
    gets = 0

    @classmethod
    def get(cls, user, dimension):
        cls.gets += 1
        return cls.value

    @classmethod
    def set(cls, user, dimension, option):
        cls.sets.append((user.username, dimension, option))


class _BrokenStore:
    @staticmethod
    def get(user, dimension):
        raise RuntimeError("down")

    @staticmethod
    def set(user, dimension, option):
        raise RuntimeError("down")


STORE = _Store
BROKEN = _BrokenStore
USE_STORE = {"PARODY_WEB_VARIANT_STORE": "parody_web.tests_variants.STORE"}
URL = "/one/alpha/"


class ChoiceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.book = import_artifact(artifact())

    def setUp(self):
        _Store.value, _Store.sets = None, []

    def choice(self, response):
        return response.context["variant_choices"]["analysis"]

    def test_choice_precedence(self):
        c = Client()
        self.assertEqual(self.choice(c.get(URL)), "matlab")
        c.cookies["parody_variant_analysis"] = "python"
        self.assertEqual(self.choice(c.get(URL)), "python")
        self.assertEqual(self.choice(c.get(URL + "?analysis=matlab")), "matlab")
        user = get_user_model().objects.create_user("ann", password="x")
        _Store.value = "python"
        with override_settings(**USE_STORE):
            fresh = Client()
            fresh.force_login(user)
            self.assertEqual(self.choice(fresh.get(URL)), "python")
            # signed in, the account outranks the device's cookie (R12)
            fresh.cookies["parody_variant_analysis"] = "matlab"
            self.assertEqual(self.choice(fresh.get(URL)), "python")
            self.assertEqual(self.choice(fresh.get(URL + "?analysis=matlab")),
                             "matlab")

    def test_invalid_values_ignored(self):
        c = Client()
        c.cookies["parody_variant_analysis"] = "octave"
        r = c.get(URL + "?analysis=<script>alert(1)</script>")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.choice(r), "matlab")
        body = r.content.decode()
        self.assertNotIn("octave", body)
        self.assertNotIn("<script>alert", body)
        self.assertNotIn("parody_variant_analysis", r.cookies)

    def test_query_sets_cookie_and_store(self):
        user = get_user_model().objects.create_user("bob", password="x")
        with override_settings(**USE_STORE):
            anon = Client().get(URL + "?analysis=python")
            self.assertEqual(_Store.sets, [])
            signed = Client()
            signed.force_login(user)
            r = signed.get(URL + "?analysis=python")
        for resp in (anon, r):
            morsel = resp.cookies["parody_variant_analysis"]
            self.assertEqual(morsel.value, "python")
            self.assertEqual(morsel["max-age"], 31536000)
            self.assertEqual(morsel["samesite"], "Lax")
            self.assertEqual(morsel["path"], "/")
        self.assertEqual(_Store.sets, [("bob", "analysis", "python")])

    def test_store_errors_swallowed(self):
        user = get_user_model().objects.create_user("cy", password="x")
        with override_settings(
                PARODY_WEB_VARIANT_STORE="parody_web.tests_variants.BROKEN"):
            c = Client()
            c.force_login(user)
            r = c.get(URL)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(self.choice(r), "matlab")
            self.assertEqual(c.get(URL + "?analysis=python").status_code, 200)

    def test_unimportable_store_is_misconfiguration(self):
        with override_settings(PARODY_WEB_VARIANT_STORE="no.such.store"):
            with self.assertRaises(ImproperlyConfigured):
                V.get_store()

    def test_finish_patches_vary_cookie(self):
        from django.http import HttpResponse
        from django.test import RequestFactory
        response = V.finish(RequestFactory().get("/"), HttpResponse(), BOOK)
        self.assertEqual(response.headers["Vary"], "Cookie")
        plain = V.finish(RequestFactory().get("/"), HttpResponse(), Book())
        self.assertNotIn("Vary", plain.headers)

    def test_cookie_secure_follows_request(self):
        c = Client()
        self.assertFalse(c.get(URL + "?analysis=python")
                         .cookies["parody_variant_analysis"]["secure"])
        self.assertTrue(c.get(URL + "?analysis=python", secure=True)
                        .cookies["parody_variant_analysis"]["secure"])

    def test_store_read_once_and_cookie_set(self):
        user = get_user_model().objects.create_user("eve", password="x")
        _Store.value, _Store.gets = "python", 0
        with override_settings(**USE_STORE):
            c = Client()
            c.force_login(user)
            r = c.get(URL)
        self.assertEqual(_Store.gets, 1)
        self.assertEqual(self.choice(r), "python")
        self.assertEqual(r.cookies["parody_variant_analysis"].value, "python")

    def test_rail_lists_only_the_readers_option(self):
        data = artifact()
        data["chapters"][0]["sections"][0]["html"] = (
            '<div class="analysis-matlab"><h2 id="h:m">Only MATLAB</h2></div>'
            '<div class="analysis-python"><h2 id="h:p">Only Python</h2></div>')
        import_artifact(data)
        ids = lambda q: [a["id"] for a in
                         Client().get(URL + q).context["page_anchors"]]
        self.assertEqual(ids(""), ["h:m"])
        self.assertEqual(ids("?analysis=python"), ["h:p"])

    def test_page_context(self):
        ctx = Client().get(URL).context
        (switch,) = ctx["variant_switches"]
        self.assertEqual(switch["name"], "analysis")
        self.assertEqual(
            [(o["key"], o["selected"]) for o in switch["options"]],
            [("matlab", True), ("python", False)])
        self.assertIn('html[data-variant-analysis="python"] '
                      '.analysis-matlab{display:none!important}',
                      ctx["variant_css"])
        self.assertEqual(ctx["variant_save_url"], "")
        self.assertEqual(ctx["print_variant_labels"], ["MATLAB"])

    def test_hidden_option_ids_moved_in_page(self):
        data = artifact()
        data["chapters"][0]["sections"][0]["html"] = (
            '<div class="analysis-matlab"><p id="p:x">M</p></div>'
            '<div class="analysis-python"><p id="p:x">P</p></div>')
        import_artifact(data)
        body = Client().get(URL + "?analysis=python").content.decode()
        self.assertEqual(body.count(' id="p:x"'), 1)
        self.assertEqual(body.count('data-variant-id="p:x"'), 1)
        self.assertIn('data-variant-id="p:x"', body)

    def test_book_without_variants_unchanged(self):
        data = artifact(with_variants=False)
        data["slug"] = "plain-book"
        import_artifact(data)
        Book.objects.filter(slug="var-book").delete()
        r = Client().get(URL + "?analysis=python")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("parody_variant_analysis", r.cookies)
        self.assertNotIn("variant_choices", r.context)


class EditionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        plain = artifact(with_variants=False)
        plain["edition"] = {"id": "a", "title": "A", "default": True}
        import_artifact(plain)
        data = artifact()
        data["edition"] = {"id": "b", "title": "B"}
        import_artifact(data)

    def test_save_url_carries_the_edition(self):
        user = get_user_model().objects.create_user("fay", password="x")
        c = Client()
        c.force_login(user)
        r = c.get(URL + "?ed=b")
        self.assertTrue(r.context["variant_save_url"].endswith("/variant/?ed=b"))

    def test_switch_links_keep_the_edition(self):
        body = Client().get(URL + "?ed=b").content.decode()
        self.assertRegex(body, r'href="\?ed=b&amp;analysis=python"|'
                               r'href="\?ed=b&analysis=python"')
        r = Client().get(URL + "?ed=b&analysis=python")
        self.assertEqual(r.context["variant_choices"]["analysis"], "python")
        self.assertIn('data-variant-analysis="python"', r.content.decode())

    def test_set_variant_validates_against_that_edition(self):
        c = Client()
        post = {"dimension": "analysis", "option": "python"}
        self.assertEqual(c.post("/variant/", post).status_code, 400)
        self.assertEqual(c.post("/variant/?ed=b", post).status_code, 204)


class SetVariantTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        import_artifact(artifact())

    def test_set_variant_endpoint(self):
        c = Client()
        r = c.post("/variant/", {"dimension": "analysis", "option": "python"})
        self.assertEqual(r.status_code, 204)
        self.assertEqual(r.cookies["parody_variant_analysis"].value, "python")
        for bad in ({"dimension": "analysis", "option": "octave"},
                    {"dimension": "nope", "option": "python"}, {}):
            self.assertEqual(c.post("/variant/", bad).status_code, 400)
        self.assertEqual(c.get("/variant/").status_code, 405)

    def test_requires_csrf(self):
        c = Client(enforce_csrf_checks=True)
        r = c.post("/variant/", {"dimension": "analysis", "option": "python"})
        self.assertEqual(r.status_code, 403)

    def test_store_set_for_signed_in(self):
        _Store.sets = []
        user = get_user_model().objects.create_user("di", password="x")
        c = Client()
        c.force_login(user)
        with override_settings(**USE_STORE):
            c.post("/variant/", {"dimension": "analysis", "option": "python"})
        self.assertEqual(_Store.sets, [("di", "analysis", "python")])
        self.assertTrue(
            V.page_context(_req(c, user), Book.objects.get(slug="var-book"),
                           ["analysis"])["variant_save_url"].endswith("/variant/"))


def _req(client, user):
    from django.test import RequestFactory
    r = RequestFactory().get("/")
    r.user = user
    return r


BOOK = Book(variants=DECLARATION)
CH = {"analysis": "python"}


class ForReaderTests(TestCase):
    def test_for_reader_moves_ids_in_unselected_option(self):
        html = ('<div class="analysis-matlab"><figure id="fig:x"><div>in</div>'
                '</figure></div><div class="analysis-python">'
                '<figure id="fig:x">b</figure></div>'
                '<p>See <span class="analysis-matlab" id="s:m">m</span>'
                '<span class="analysis-python" id="s:m">p</span></p>')
        out = V.for_reader(html, BOOK, CH)
        self.assertEqual(out.count('data-variant-id="fig:x"'), 1)
        self.assertEqual(out.count(' id="fig:x"'), 1)
        self.assertLess(out.index('data-variant-id="fig:x"'),
                        out.index('class="analysis-python"'))
        self.assertIn('class="analysis-matlab" data-variant-id="s:m"', out)
        self.assertIn('class="analysis-python" id="s:m"', out)
        self.assertNotIn(' id="s:m">m', out)

    def test_nested_div_in_block_and_data_id_untouched(self):
        html = ('<div class="analysis-matlab"><div><p id="a">x</p></div>'
                '<p data-id="k" id="b">y</p></div><p id="c">z</p>')
        out = V.for_reader(html, BOOK, CH)
        self.assertIn('data-variant-id="a"', out)
        self.assertIn('data-variant-id="b"', out)
        self.assertIn('data-id="k"', out)
        self.assertIn('<p id="c">', out)

    def test_selected_option_untouched(self):
        html = '<div class="analysis-python"><p id="a">x</p></div>'
        self.assertEqual(V.for_reader(html, BOOK, CH), html)

    def test_for_reader_unbalanced_returns_unchanged(self):
        html = '<div class="analysis-matlab"><div><p id="a">x</p></div>'
        self.assertEqual(V.for_reader(html, BOOK, CH), html)


class VariantEveryCopyTests(TestCase):
    def test_subtable_float_in_both_options(self):
        block = ('<figure id="tbl:m" class="subtables">'
                 '<div class="subtable"><table id="tbl:p1"><caption>P1'
                 '</caption><tr><td>1</td></tr></table></div>'
                 '<div class="subtable"><table id="tbl:p2"><caption>P2'
                 '</caption><tr><td>1</td></tr></table></div>'
                 '<figcaption class="subtables-caption">Main</figcaption>'
                 '</figure>')
        html = _numbered(_both(block), [{"type": "table", "id": "tbl:m"}])
        self.assertEqual(html.count("Table 1.1:"), 2, html)
        self.assertEqual(html.count('(a)</span>'), 2, html)
        self.assertEqual(html.count('(b)</span>'), 2, html)

    def test_subfigure_float_in_both_options(self):
        block = ('<figure id="fig:m" class="figure subfigures">'
                 '<figure id="fig:p1" class="subfigure"><img src="a.png">'
                 '<figcaption>A</figcaption></figure>'
                 '<figure id="fig:p2" class="subfigure"><img src="b.png">'
                 '<figcaption>B</figcaption></figure>'
                 '<figcaption class="subfigures-caption">Main</figcaption>'
                 '</figure>')
        html = _numbered(_both(block), [{"type": "figure", "id": "fig:m"}])
        self.assertEqual(html.count("Figure 1.1:"), 2, html)
        self.assertEqual(html.count('(a)</span>'), 2, html)
        self.assertEqual(html.count('(b)</span>'), 2, html)

    def test_captionless_figure_in_both_options(self):
        block = '<img id="fig:i" src="a.png">'
        html = _numbered(_both(block), [{"type": "figure", "id": "fig:i"}])
        self.assertEqual(html.count('<figure id="fig:i"'), 2, html)
        self.assertEqual(html.count("Figure 1.1:"), 2, html)

    def test_exercise_in_both_options(self):
        block = ('<div class="x" data-env-type="exercise" id="ex:a">'
                 '<section><h3>Exercise</h3></section>'
                 '<div class="px-4 py-3 text-sm text-gray-700">Do it.</div>'
                 '</div>')
        html = _numbered(_both(block), [{"type": "exercise", "id": "ex:a"}])
        self.assertEqual(html.count("Problem 1.1"), 2, html)
        self.assertEqual(html.count('class="problem-label"'), 2, html)


class ScannerHardeningTests(TestCase):
    def test_gt_inside_attribute_value(self):
        html = ('<div class="analysis-matlab"><figure data-caption="a > b" '
                'id="fig:x">f</figure></div>')
        out = V.for_reader(html, BOOK, CH)
        self.assertIn('data-variant-id="fig:x"', out)
        self.assertNotIn(' id="fig:x"', out)

    def test_gt_inside_opening_tag_of_the_block(self):
        html = ('<div title="a > b" class="analysis-matlab"><p id="a">x</p>'
                '</div>')
        self.assertIn('data-variant-id="a"', V.for_reader(html, BOOK, CH))

    def test_data_class_is_not_class(self):
        html = '<div data-class="analysis-matlab"><p id="a">x</p></div>'
        self.assertEqual(V.for_reader(html, BOOK, CH), html)

    def test_id_text_inside_another_attribute_value(self):
        html = ('<div class="analysis-matlab"><a title=\'see id="q" here\' '
                'id="z">a</a><a title="x id=\'q\' y" id="w">b</a></div>')
        out = V.for_reader(html, BOOK, CH)
        self.assertIn('title=\'see id="q" here\'', out)
        self.assertIn('title="x id=\'q\' y"', out)
        self.assertIn('data-variant-id="z"', out)
        self.assertIn('data-variant-id="w"', out)


class ScannerSpeedTests(TestCase):
    def test_unterminated_tags_are_linear(self):
        import time
        for junk in ('<div x="1" ', '<div a="b ', "<div a='b ", '<span '):
            html = ('<div class="analysis-matlab"><p id="a">x</p></div>'
                    + junk * 8000)
            start = time.perf_counter()
            out = V.for_reader(html, BOOK, CH)
            self.assertLess(time.perf_counter() - start, 1, junk)
            self.assertIn('data-variant-id="a"', out)


# --- the switch (page chrome) -------------------------------------------

class SwitchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        data = artifact()
        data["chapters"][0]["sections"].insert(0, {
            "title": "Lead-in", "slug": "lead-in", "hash": "li",
            "html": BOTH, "variants": ["analysis"]})
        import_artifact(data)

    def test_switch_on_section_with_variants(self):
        body = Client().get(URL + "?analysis=python").content.decode()
        self.assertIn('<html lang="en" data-variant-analysis="python">', body)
        self.assertIn('class="variant-switch"', body)
        self.assertIn('aria-label="Analysis"', body)
        self.assertIn('data-dimension="analysis"', body)
        self.assertRegex(body, r'<a [^>]*href="\?analysis=python"[^>]*'
                               r'aria-current="true"')
        self.assertNotRegex(body, r'<a [^>]*href="\?analysis=matlab"[^>]*'
                                  r'aria-current')
        self.assertIn('html[data-variant-analysis="python"] '
                      '.analysis-matlab{display:none!important}', body)
        self.assertIn("parody_web/js/variants.js", body)

    def test_default_choice_is_matlab(self):
        body = Client().get(URL).content.decode()
        self.assertIn('data-variant-analysis="matlab"', body)

    def test_no_switch_on_section_that_does_not_use_it(self):
        body = Client().get("/one/beta/").content.decode()
        self.assertNotIn("variant-switch", body)
        self.assertNotIn("variants.js", body)

    def test_save_url_only_for_signed_in(self):
        anon = Client().get(URL).content.decode()
        self.assertNotIn('data-save-url="/', anon)
        user = get_user_model().objects.create_user("sam", password="x")
        c = Client()
        c.force_login(user)
        body = c.get(URL).content.decode()
        self.assertIn('data-save-url="/variant/"', body)

    def test_rail_caption_names_print_option(self):
        from django.template.loader import render_to_string
        ctx = {"section_pdf_url": "/p.pdf", "section_pdf_view_url": "/p/",
               "print_variant_labels": ["MATLAB"], "translations": []}
        html = render_to_string("parody_web/_section_rail.html", ctx)
        self.assertIn("Print version (MATLAB)", html)
        ctx["print_variant_labels"] = []
        html = render_to_string("parody_web/_section_rail.html", ctx)
        self.assertIn("Print version<", html)
        self.assertNotIn("(", html.split("util-rail-cap")[1].split("</p>")[0])

    def test_lead_in_with_variants_gets_switch(self):
        body = Client().get("/one/").content.decode()
        self.assertIn('class="variant-switch"', body)
        self.assertIn('data-variant-analysis="matlab"', body)

    def test_unsafe_names_never_reach_the_css(self):
        book = Book(variants={"an alysis\"><script>": {
            "label": "<b>x</b>", "options": {"a</style>": "A", "b": "B"}}})
        ctx = V.page_context(RequestFactory().get("/"), book, [])
        self.assertNotIn("<", ctx["variant_css"])
        self.assertNotIn('"><', ctx["variant_css"])


class NoVariantsPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        import_artifact(artifact(with_variants=False))

    def test_no_switch_without_variants(self):
        for url in (URL, "/one/"):
            body = Client().get(url).content.decode()
            self.assertNotIn("data-variant-", body)
            self.assertNotIn("variant-switch", body)
            self.assertNotIn("variants.js", body)
            self.assertNotIn("display:none!important", body)


class UnsafeDimensionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        data = artifact()
        data["variants"] = {"bad name": {
            "label": "Bad", "options": {"a": "A", "b": "B"}, "default": "a"}}
        data["chapters"][0]["sections"][0]["variants"] = ["bad name"]
        data["chapters"][0]["sections"][0]["html"] = (
            '<div class="bad name-b"><p id="x">x</p></div>')
        import_artifact(data)

    def test_no_switch_no_css_no_renaming(self):
        r = Client().get(URL)
        body = r.content.decode()
        self.assertNotIn("variant-switch", body)
        self.assertNotIn("data-variant-", body)
        self.assertNotIn("display:none!important", body)
        self.assertEqual(r.context["variant_choices"], {})
        self.assertEqual(V._declared(r.context["book"]), {})

    def test_leading_digit_is_unsafe(self):
        book = Book(variants={"1d": {"options": {"a": "A"}}})
        self.assertEqual(V._declared(book), {})


# --- fix wave: rail, shared links, numbering, precedence, solutions, text ---

def _with_alpha(html, **extra):
    """The variants artifact with section alpha's html (and fields) replaced."""
    data = artifact()
    data["chapters"][0]["sections"][0]["html"] = html
    data["chapters"][0]["sections"][0].update(extra)
    return data


def _rail(body):
    import re
    return re.search(r'<aside class="rail".*?</aside>', body, re.S).group(0)


TOOL_H2 = ('<h2 data-h="dw" id="h:tool">Using <span class="analysis-matlab">'
           'MATLAB</span><span class="analysis-python">Python</span> to tune'
           '</h2>')


class RailTests(TestCase):
    def test_rail_keeps_each_options_span(self):
        import re
        import_artifact(_with_alpha(TOOL_H2))
        for query in ("", "?analysis=python"):
            rail = _rail(Client().get(URL + query).content.decode())
            self.assertIn(
                '<a href="#h:tool">Using <span class="analysis-matlab">MATLAB'
                '</span><span class="analysis-python">Python</span> to tune</a>',
                rail)
            self.assertNotIn("MATLABPython", rail)
            inside = re.search(r'<a href="#h:tool">(.*?)</a>', rail).group(1)
            self.assertEqual(set(re.findall(r"</?(\w+)", inside)), {"span"})

    def test_rail_heading_markup_is_stripped_and_text_escaped(self):
        import_artifact(_with_alpha(
            '<h2 id="h:x">A &lt;script&gt;alert(1)&lt;/script&gt; '
            '<span class="analysis-matlab" onclick="alert(2)">M<img src=x '
            'onerror="alert(3)"></span><span class="analysis-python"><b>P</b>'
            '</span><span class="evil">E</span>'
            '<span class="analysis-matlab&quot; onmouseover=&quot;alert(4)">Q'
            '</span> &amp; <span class="analysis-python">open</h2>'))
        rail = _rail(Client().get(URL).content.decode())
        self.assertIn(
            '<a href="#h:x">A &lt;script&gt;alert(1)&lt;/script&gt; '
            '<span class="analysis-matlab">M</span>'
            '<span class="analysis-python">P</span>EQ &amp; '
            '<span class="analysis-python">open</span></a>', rail)
        for bad in ("<script", "<img", "<b>", "onclick", "onerror",
                    "onmouseover", 'class="evil"'):
            self.assertNotIn(bad, rail)

    def test_heading_without_option_spans_stays_plain_text(self):
        from parody_web.views import _page_anchors
        keep = {"analysis-matlab", "analysis-python"}
        got = _page_anchors('<h2 id="r">Reading &amp; <em>Writing</em></h2>'
                            '<h2 id="s"><span class="other">S</span></h2>',
                            keep)
        self.assertEqual(got, [{"id": "r", "text": "Reading & Writing"},
                               {"id": "s", "text": "S"}])
        self.assertNotIsInstance(got[0]["text"], type(V.mark_safe("")))

    def test_heading_html_only_keeps_declared_classes(self):
        out = V.heading_html('<span class="analysis-matlab x">a</span>'
                             '<span class="x analysis-octave">b</span>',
                             {"analysis-matlab"})
        self.assertEqual(out, '<span class="analysis-matlab">a</span>b')
        self.assertIsNone(V.heading_html("<span>a</span>", {"analysis-matlab"}))


class SharedLinkTests(TestCase):
    """?analysis=python on the links an instructor hands out."""

    @classmethod
    def setUpTestData(cls):
        import_artifact(_with_alpha(
            '<figure id="fig:q"><img src="q.png"><figcaption>Q</figcaption>'
            '</figure>', anchors=[{"type": "figure", "id": "fig:q"}]))

    def setUp(self):
        _Store.value, _Store.sets = None, []

    def cookie(self, response):
        morsel = response.cookies.get("parody_variant_analysis")
        return morsel.value if morsel else None

    def test_home_page_remembers_the_choice(self):
        r = Client().get("/?analysis=python")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.cookie(r), "python")
        self.assertIsNone(self.cookie(Client().get("/?analysis=octave")))

    def test_home_page_stores_it_for_a_signed_in_reader(self):
        user = get_user_model().objects.create_user("hal", password="x")
        c = Client()
        c.force_login(user)
        with override_settings(**USE_STORE):
            c.get("/?analysis=python")
        self.assertEqual(_Store.sets, [("hal", "analysis", "python")])

    def test_short_code_keeps_the_choice(self):
        for path in ("/al?analysis=python", "/al/?analysis=python",
                     "/go/?code=al&analysis=python"):
            r = Client().get(path)
            self.assertEqual(r.status_code, 302, path)
            self.assertEqual(r["Location"], "/one/alpha/?analysis=python", path)
            self.assertEqual(self.cookie(r), "python", path)

    def test_short_code_with_a_fragment(self):
        r = Client().get("/fig:q?analysis=python")
        self.assertEqual(r["Location"], "/one/alpha/?analysis=python#fig:q")

    def test_chapter_slug_and_unknown_code(self):
        r = Client().get("/one?analysis=python")
        self.assertEqual(r["Location"], "/one/?analysis=python")
        r = Client().get("/go/?code=nothing&analysis=python")
        self.assertEqual(r["Location"], "/?analysis=python")
        self.assertEqual(self.cookie(r), "python")

    def test_invalid_value_neither_set_nor_carried(self):
        for path in ("/al?analysis=octave", "/al?analysis=<script>",
                     "/go/?code=al&analysis=octave"):
            r = Client().get(path)
            self.assertEqual(r["Location"], "/one/alpha/", path)
            self.assertIsNone(self.cookie(r), path)

    def test_carry_query(self):
        req = RequestFactory().get("/", {"analysis": "python", "ed": "b",
                                         "other": "x"})
        self.assertEqual(V.carry_query(req, BOOK, "/a/"), "/a/?analysis=python")
        self.assertEqual(V.carry_query(req, BOOK, "/a/?ed=b#f:x"),
                         "/a/?ed=b&analysis=python#f:x")
        self.assertEqual(V.carry_query(req, BOOK, "/a/?"), "/a/?analysis=python")
        bad = RequestFactory().get("/", {"analysis": "octave"})
        self.assertEqual(V.carry_query(bad, BOOK, "/a/#x"), "/a/#x")
        self.assertEqual(V.carry_query(req, Book(), "/a/"), "/a/")


class SharedLinkEditionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        roster = [{"id": "a"}, {"id": "b"}]
        plain = artifact(with_variants=False)
        plain["edition"] = {"id": "a", "title": "A", "default": True}
        plain["editions"] = roster
        import_artifact(plain)
        data = artifact()
        data["edition"] = {"id": "b", "title": "B"}
        data["editions"] = roster
        import_artifact(data)

    def test_code_in_another_edition_keeps_the_edition_and_the_choice(self):
        r = Client().get("/al?analysis=python")
        # the newest edition that has the code, checked against that edition
        self.assertEqual(r["Location"], "/one/alpha/?ed=b&analysis=python")
        self.assertEqual(r.cookies["parody_variant_analysis"].value, "python")


def _ex(eid=""):
    idattr = f' id="{eid}"' if eid else ""
    return (f'<div class="example" data-env-type="example"{idattr}><section>'
            '<h3>Example</h3></section><div>body</div></div>')


def _def(eid=""):
    idattr = f' id="{eid}"' if eid else ""
    return (f'<div class="definition" data-env-type="definition"{idattr}>'
            '<section><h3>Definition</h3></section><div>x</div></div>')


IDLESS_FIG = ('<figure><img src="a.png" alt="cap"><figcaption>cap'
              '</figcaption></figure>')
FIG_Z = '<figure id="fig:z"><img src="z.png"><figcaption>Z</figcaption></figure>'


def _labels(html):
    import re
    return re.findall(r"(?:Example|Definition|Figure) \d+\.\d+", html)


class VariantBoxNumberingTests(TestCase):
    """Print sets the default option only; the web numbers as print does."""

    def test_example_with_id_in_both_options(self):
        html = _numbered(_both(_ex("exa:a")) + _ex("exa:b"),
                         [{"type": "example", "id": "exa:a"},
                          {"type": "example", "id": "exa:b"}])
        self.assertEqual(_labels(html),
                         ["Example 1.1", "Example 1.1", "Example 1.2"])

    def test_definition_with_id_in_both_options(self):
        html = _numbered(_both(_def("def:a")) + _def("def:b"),
                         [{"type": "definition", "id": "def:a"},
                          {"type": "definition", "id": "def:b"}])
        self.assertEqual(_labels(html), ["Definition 1.1", "Definition 1.1",
                                         "Definition 1.2"])

    def test_idless_example_in_both_options(self):
        self.assertEqual(_labels(_numbered(_both(_ex()) + _ex())),
                         ["Example 1.1", "Example 1.1", "Example 1.2"])

    def test_idless_definition_in_both_options(self):
        self.assertEqual(_labels(_numbered(_both(_def()) + _def())),
                         ["Definition 1.1", "Definition 1.1", "Definition 1.2"])

    def test_idless_example_python_block_first(self):
        html = _numbered(f'<div class="analysis-python">{_ex()}</div>\n'
                         f'<!-- c --><div class="analysis-matlab">{_ex()}</div>'
                         + _ex())
        self.assertEqual(_labels(html),
                         ["Example 1.1", "Example 1.1", "Example 1.2"])

    def test_idless_example_only_in_python_takes_no_number(self):
        html = _numbered(f'<div class="analysis-python">{_ex()}</div>' + _ex())
        self.assertEqual(_labels(html), ["Example 1.1"])
        self.assertIn('<div class="example-label">Example</div>', html)


class VariantIdlessFloatNumberingTests(TestCase):
    def test_idless_figure_in_both_options(self):
        html = _numbered(_both(IDLESS_FIG) + FIG_Z,
                         [{"type": "figure", "id": "fig:z"}])
        self.assertEqual(_labels(html),
                         ["Figure 1.1", "Figure 1.1", "Figure 1.2"])

    def test_two_idless_figures_pair_by_place(self):
        html = _numbered(_both(IDLESS_FIG + IDLESS_FIG) + FIG_Z,
                         [{"type": "figure", "id": "fig:z"}])
        self.assertEqual(_labels(html), ["Figure 1.1", "Figure 1.2",
                                         "Figure 1.1", "Figure 1.2",
                                         "Figure 1.3"])

    def test_python_only_figure_apart_from_matlab_takes_no_number(self):
        html = _numbered(f'<div class="analysis-matlab">{IDLESS_FIG}</div>'
                         '<p>between</p>'
                         f'<div class="analysis-python">{IDLESS_FIG}</div>'
                         + FIG_Z, [{"type": "figure", "id": "fig:z"}])
        self.assertEqual(_labels(html), ["Figure 1.1", "Figure 1.2"])

    def test_without_a_declaration_every_copy_counts(self):
        from parody_web.numbering import number_artifact
        data = artifact(with_variants=False)
        sec = data["chapters"][0]["sections"][0]
        sec["html"] = _both(IDLESS_FIG) + FIG_Z
        sec["anchors"] = [{"type": "figure", "id": "fig:z"}]
        number_artifact(data)
        self.assertEqual(_labels(sec["html"]),
                         ["Figure 1.1", "Figure 1.2", "Figure 1.3"])


class AccountPrecedenceTests(TestCase):
    """Signed in: query > account > cookie > default (R12)."""

    @classmethod
    def setUpTestData(cls):
        import_artifact(artifact())

    def setUp(self):
        _Store.value, _Store.sets = None, []
        self.user = get_user_model().objects.create_user("ivy", password="x")

    def test_account_beats_the_device_cookie(self):
        _Store.value = "python"
        with override_settings(**USE_STORE):
            c = Client()
            c.force_login(self.user)
            c.cookies["parody_variant_analysis"] = "matlab"
            r = c.get(URL)
        self.assertEqual(r.context["variant_choices"]["analysis"], "python")
        self.assertIn('data-variant-analysis="python"', r.content.decode())
        # the device is brought in line with the account
        self.assertEqual(r.cookies["parody_variant_analysis"].value, "python")

    def test_query_beats_the_account(self):
        _Store.value = "python"
        with override_settings(**USE_STORE):
            c = Client()
            c.force_login(self.user)
            r = c.get(URL + "?analysis=matlab")
        self.assertEqual(r.context["variant_choices"]["analysis"], "matlab")
        self.assertEqual(r.cookies["parody_variant_analysis"].value, "matlab")

    def test_cookie_when_the_account_has_nothing(self):
        with override_settings(**USE_STORE):
            c = Client()
            c.force_login(self.user)
            c.cookies["parody_variant_analysis"] = "python"
            r = c.get(URL)
        self.assertEqual(r.context["variant_choices"]["analysis"], "python")
        self.assertNotIn("parody_variant_analysis", r.cookies)

    def test_matching_cookie_is_not_rewritten(self):
        _Store.value = "python"
        with override_settings(**USE_STORE):
            c = Client()
            c.force_login(self.user)
            c.cookies["parody_variant_analysis"] = "python"
            r = c.get(URL)
        self.assertNotIn("parody_variant_analysis", r.cookies)

    def test_signed_out_reader_keeps_the_cookie(self):
        _Store.value = "matlab"
        with override_settings(**USE_STORE):
            c = Client()
            c.cookies["parody_variant_analysis"] = "python"
            r = c.get(URL)
        self.assertEqual(r.context["variant_choices"]["analysis"], "python")


SOLUTION = ('<p>Solve it.</p><div class="analysis-matlab"><figure id="fig:s">'
            'M</figure></div><div class="analysis-python"><figure id="fig:s">'
            'P</figure></div>')


class SolutionSwitchTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        import_artifact(_with_alpha(BOTH, has_solutions=True, solutions={
            "ex:a": {"title": "A", "content": SOLUTION},
            "ex:b": {"title": "B", "content": "<p>Plain.</p>"}}))

    def setUp(self):
        self.c = Client()
        self.c.force_login(
            get_user_model().objects.create_user("sol", password="x"))

    def test_solution_with_variants_gets_the_switch(self):
        r = self.c.get(URL + "solutions/ex:a/?analysis=python")
        body = r.content.decode()
        self.assertEqual(r.status_code, 200)
        self.assertIn('class="variant-switch"', body)
        self.assertIn("parody_web/js/variants.js", body)
        self.assertIn('data-variant-analysis="python"', body)
        self.assertEqual(body.count(' id="fig:s"'), 1)
        self.assertEqual(body.count('data-variant-id="fig:s"'), 1)
        self.assertEqual(r.cookies["parody_variant_analysis"].value, "python")

    def test_solution_without_variants_has_none(self):
        body = self.c.get(URL + "solutions/ex:b/").content.decode()
        self.assertNotIn("variant-switch", body)
        self.assertNotIn("variants.js", body)


TEXT = ('<p>In <span class="analysis-matlab">MATLAB</span><span '
        'class="analysis-python">Python</span>, call the tuner.</p>'
        '<div class="analysis-python"><p>Only pythonic words here.</p></div>')


class ExtractedTextTests(TestCase):
    """Text taken out of the page, where CSS hides nothing."""

    @classmethod
    def setUpTestData(cls):
        import_artifact(_with_alpha(TEXT))

    def test_meta_description_is_print_text(self):
        for query in ("", "?analysis=python"):
            body = Client().get(URL + query).content.decode()
            self.assertIn('<meta name="description" content="In MATLAB, call '
                          'the tuner.">', body)

    def test_search_snippet_is_the_readers_option(self):
        def snippets(path):
            r = Client().get(path)
            return [str(s) for res in r.context["results"]
                    for s in res["snippets"]], r
        got, r = snippets("/search/?q=tuner")
        self.assertEqual(len(got), 1)
        self.assertIn("In MATLAB, call the", got[0])
        self.assertNotIn("MATLABPython", got[0])
        self.assertIn("Cookie", r["Vary"])
        got, _ = snippets("/search/?q=tuner&analysis=python")
        self.assertIn("In Python, call the", got[0])
        # text only the other option has is not a result for this reader
        self.assertEqual(snippets("/search/?q=pythonic")[0], [])
        self.assertEqual(
            len(snippets("/search/?q=pythonic&analysis=python")[0]), 1)

    def test_shown_only(self):
        self.assertEqual(V.shown_only(TEXT, BOOK),
                         '<p>In <span class="analysis-matlab">MATLAB</span>, '
                         'call the tuner.</p>')
        self.assertEqual(V.shown_only(TEXT, Book()), TEXT)
        unbalanced = '<div class="analysis-python"><p>x</p>'
        self.assertEqual(V.shown_only(unbalanced, BOOK), unbalanced)


class NoVariantsSharedPathTests(TestCase):
    """The paths the fix wave touched, for a book without variants."""

    @classmethod
    def setUpTestData(cls):
        import_artifact(_plain_with(TOOL_H2 + TEXT))

    def test_links_and_pages_unchanged(self):
        r = Client().get("/al?analysis=python")
        self.assertEqual(r["Location"], "/one/alpha/")
        self.assertNotIn("parody_variant_analysis", r.cookies)
        r = Client().get("/go/?code=al&analysis=python")
        self.assertEqual(r["Location"], "/one/alpha/")
        r = Client().get("/?analysis=python")
        self.assertNotIn("parody_variant_analysis", r.cookies)

    def test_rail_meta_and_search_unchanged(self):
        body = Client().get(URL).content.decode()
        # no declaration: the heading's spans are markup like any other
        self.assertIn('<a href="#h:tool">Using MATLABPython to tune</a>',
                      _rail(body))
        self.assertIn('content="Using MATLABPython to tuneIn MATLABPython, '
                      'call the tuner.Only pythonic words here.">', body)
        r = Client().get("/search/?q=tuner&analysis=python")
        self.assertNotIn("parody_variant_analysis", r.cookies)
        (result,) = r.context["results"]
        self.assertIn("MATLABPython", str(result["snippets"][0]))


def _plain_with(html):
    data = artifact(with_variants=False)
    data["chapters"][0]["sections"][0]["html"] = html
    return data
