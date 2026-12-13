"""A preview section's data-entry tables are not exportable.

The section page shows a preview section to a reader without full text as a
teaser. The JSON export of its tables (caption, headings, row labels, the
author's pre-filled cells) must not be a way around that.
"""
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from parody_web import editable_tables
from parody_web.access import DefaultPolicy
from parody_web.models import Book, Chapter, Section
from parody_web.tests import FROZEN_TABLE


class FullTextPolicy(DefaultPolicy):
    """Owner means superuser; the user named "full" may read full text."""

    def is_owner(self, request):
        return bool(request and getattr(request.user, "is_superuser", False))

    def reads_full_text(self, request):
        return bool(request and request.user.is_authenticated
                    and (request.user.username == "full"
                         or request.user.is_superuser))


def _save(user, book, section, value):
    editable_tables.save_post(
        {"table_id": "test-observations", "cell-1-2": value},
        user=user, book=book, section=section)


@override_settings(
    PARODY_WEB_ACCESS_POLICY="parody_web.tests_preview_exports.FullTextPolicy")
class PreviewTableExportTests(TestCase):
    def setUp(self):
        self.book = Book.objects.create(slug="lab", title="Lab Manual")
        chapter = Chapter.objects.create(book=self.book, slug="intro",
                                         title="Introduction", order=0)
        self.preview = Section.objects.create(
            book=self.book, chapter=chapter, slug="licensed", title="Licensed",
            order=0, hash="pv", html=FROZEN_TABLE, preview=True)
        self.open = Section.objects.create(
            book=self.book, chapter=chapter, slug="open", title="Open",
            order=1, hash="op", html=FROZEN_TABLE.replace(
                "test-observations", "open-observations"))
        User = get_user_model()
        self.plain_user = User.objects.create_user("plain", password="pw")
        self.full_user = User.objects.create_user("full", password="pw")
        self.plain, self.full = Client(), Client()
        self.plain.force_login(self.plain_user)
        self.full.force_login(self.full_user)
        for user in (self.plain_user, self.full_user):
            _save(user, self.book, self.preview, "saved-in-preview")
            editable_tables.save_post(
                {"table_id": "open-observations", "cell-1-2": "saved-open"},
                user=user, book=self.book, section=self.open)

    def test_reader_without_full_text_gets_404_on_preview_table(self):
        r = self.plain.get("/intro/licensed/table/test-observations.json")
        self.assertEqual(r.status_code, 404)
        self.assertNotContains(r, "LabVIEW", status_code=404)

    def test_preview_404_matches_unknown_table(self):
        known = self.plain.get("/intro/licensed/table/test-observations.json")
        unknown = self.plain.get("/intro/licensed/table/nope.json")
        self.assertEqual(known.status_code, unknown.status_code)

    def test_tables_export_omits_preview_section(self):
        r = self.plain.get("/tables.json")
        self.assertEqual(r.status_code, 200)
        tables = r.json()["tables"]
        self.assertNotIn("Licensed", [t["section"]["title"] for t in tables])
        self.assertNotIn("saved-in-preview", r.content.decode())
        self.assertIn("Open", [t["section"]["title"] for t in tables])

    def test_reader_with_full_text_still_exports_preview_table(self):
        r = self.full.get("/intro/licensed/table/test-observations.json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("LabVIEW Setup", r.content.decode())
        titles = [t["section"]["title"]
                  for t in self.full.get("/tables.json").json()["tables"]]
        self.assertIn("Licensed", titles)
        self.assertIn("Open", titles)

    def test_non_preview_export_unchanged_for_plain_reader(self):
        r = self.plain.get("/intro/open/table/open-observations.json")
        self.assertEqual(r.status_code, 200)
        self.assertIn("saved-open", r.content.decode())

    def test_anonymous_preview_table_is_404_not_401(self):
        r = Client().get("/intro/licensed/table/test-observations.json")
        self.assertEqual(r.status_code, 404)
