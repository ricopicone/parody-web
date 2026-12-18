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
            fresh.cookies["parody_variant_analysis"] = "matlab"
            self.assertEqual(self.choice(fresh.get(URL)), "matlab")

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
