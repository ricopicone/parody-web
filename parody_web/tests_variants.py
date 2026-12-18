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
    return Book.objects.get(slug=data["slug"])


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
