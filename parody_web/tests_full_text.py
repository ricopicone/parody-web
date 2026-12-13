"""`reads_full_text` — reading the in-print text, separate from owning the book.

A host that admits approved instructors to the full text of in-print sections
must not thereby show them draft editions: those follow `can_view_drafts`.
"""
import json
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from parody_web.access import DefaultPolicy
from parody_web.tests import _draft_artifact


class ReaderPolicy(DefaultPolicy):
    """Owner means superuser; the user named "reader" may read full text."""

    def is_owner(self, request):
        return bool(request and getattr(request.user, "is_superuser", False))

    def reads_full_text(self, request):
        return bool(request and request.user.is_authenticated
                    and request.user.username == "reader")


BODY = " ".join(f"word{i}" for i in range(300)) + " DEEPTAILMARKER"


def _import_all():
    for edition_id, title, default, draft in (
            ("ed1", "First", True, False), ("ed2", "Second", False, True)):
        art = _draft_artifact(edition_id, title, default, draft, "ed body")
        art["chapters"][0]["sections"].append({
            "title": "Licensed", "slug": "licensed", "hash": "li" + edition_id,
            "preview": True, "html": f"<p>{BODY}</p>"})
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "a.json")
            p.write_text(json.dumps(art))
            call_command("import_artifact", str(p), "--slug", "dbook")


@override_settings(BOOK_SLUG="dbook",
                   PARODY_WEB_ACCESS_POLICY="parody_web.tests_full_text.ReaderPolicy")
class ReadsFullTextTests(TestCase):
    def setUp(self):
        _import_all()
        User = get_user_model()
        self.reader = Client()
        self.reader.force_login(User.objects.create_user("reader", password="pw"))
        self.owner = Client()
        self.owner.force_login(
            User.objects.create_superuser("owner", "o@example.com", "pw"))
        self.anon = Client()

    def test_reader_sees_full_preview_section(self):
        r = self.reader.get("/ch/licensed/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "DEEPTAILMARKER")
        self.assertNotContains(r, "signin-gate")

    def test_anonymous_still_gated(self):
        r = self.anon.get("/ch/licensed/")
        self.assertNotContains(r, "DEEPTAILMARKER")
        self.assertContains(r, "signin-gate")

    def test_reader_index_has_no_preview_marks(self):
        self.assertContains(self.anon.get("/"), "— preview")
        self.assertNotContains(self.reader.get("/"), "— preview")

    def test_reader_cannot_see_draft_edition(self):
        self.assertEqual(self.reader.get("/?ed=ed2").status_code, 404)
        self.assertEqual(self.owner.get("/?ed=ed2").status_code, 200)

    def test_preview_note_partial_used(self):
        r = self.anon.get("/ch/licensed/")
        self.assertTemplateUsed(r, "parody_web/_preview_note.html")
        self.assertContains(r, "Instructor with access?")


@override_settings(BOOK_SLUG="dbook")
class DefaultPolicyUnchangedTests(TestCase):
    def test_default_policy_unchanged(self):
        _import_all()
        c = Client()
        c.force_login(get_user_model().objects.create_user("anyone", password="pw"))
        self.assertEqual(c.get("/?ed=ed2").status_code, 200)
        r = c.get("/ch/licensed/")
        self.assertContains(r, "DEEPTAILMARKER")
        self.assertNotContains(r, "signin-gate")
