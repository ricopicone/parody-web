"""Import a parody artifact JSON into the book-host DB.

Feed it the partial (``parody build --online-only``) artifact for a public
copyright-restricted book: the full text never enters this database. Upsert by
slug so re-imports are idempotent and stable.
"""
import json
import re
from html import unescape

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils.html import strip_tags

from parody_web import answerkey, printing, twins
from parody_web.booktargets import collect_targets, store_targets
from parody_web.models import Book, Chapter, Section, TwinPdf
from parody_web.numbering import number_artifact, resolve_section_drafts
from parody_web.signals import book_imported
from parody_web.staffonly import strip_staff_only


def _plain_text(html):
    """A readable plain-text rendering of section html for 'search inside':
    drop the .index marker spans (their clipped term text isn't prose), strip
    tags, unescape entities, collapse whitespace."""
    html = re.sub(r'<span [^>]*\bclass="[^"]*\bindex\b[^"]*"[^>]*>.*?</span>', " ", html)
    return re.sub(r"\s+", " ", unescape(strip_tags(html))).strip()


class Command(BaseCommand):
    help = "Import a parody artifact JSON into the book-host database."

    def add_arguments(self, parser):
        parser.add_argument("artifact", help="path to the parody artifact JSON")
        parser.add_argument(
            "--slug", help="book slug (defaults to the artifact's slug or filename)"
        )
        parser.add_argument(
            "--preview-hashes",
            help="path to a file of section hashes (whitespace/comma separated) "
            "that should be PREVIEW-only to the public (in-print but not fully "
            "online). Sections not listed are full public.",
        )
        parser.add_argument(
            "--references",
            help="path to a JSON map {bibkey: {label, full}} for resolving "
            "bibliography citations and per-section reference lists.",
        )
        parser.add_argument(
            "--cover", help="media filename for the cover image (e.g. cover.jpg)")
        parser.add_argument(
            "--errata", help="path to a rendered errata HTML fragment to serve at /errata")
        parser.add_argument(
            "--key",
            help="path to the book's instructor build (<slug>-key.json, from "
            "`parody build --clozes key` at the SAME commit). Its sections, "
            "blanks answered, are stored for staff to show on demand. Refused, "
            "with nothing imported, unless it is the key to this artifact.")
        parser.add_argument(
            "--twin", action="append", default=[],
            help="path to a translated twin's sidecar (<slug>-<lang>.twin.json, "
            "from `parody twin`); repeat for each language. A twin that is not "
            "the twin of this artifact's print PDF is skipped with a warning, "
            "and twins not given are removed.")

    def handle(self, *args, **opts):
        path = opts["artifact"]
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise CommandError(f"could not read artifact {path}: {e}")

        self.preview_hashes = set()
        ph = opts.get("preview_hashes")
        if ph:
            try:
                with open(ph, encoding="utf-8") as f:
                    self.preview_hashes = set(f.read().replace(",", " ").split())
            except OSError as e:
                raise CommandError(f"could not read preview-hashes {ph}: {e}")

        version = data.get("schema_version", 0)
        if not isinstance(version, int) or version < 2:
            self.stderr.write(self.style.WARNING(
                f"artifact schema_version {version!r}: this host targets v2 "
                "(textbooks); importing what it can."))

        slug = opts.get("slug") or data.get("slug") or path.rsplit("/", 1)[-1][:-5]

        # references / errata / cover: prefer the artifact (parody build emits
        # them); fall back to CLI-provided files for older artifacts.
        references = {}
        rp = opts.get("references")
        if rp:
            try:
                with open(rp, encoding="utf-8") as f:
                    references = json.load(f)
            except (OSError, ValueError) as e:
                raise CommandError(f"could not read references {rp}: {e}")
        if not references:
            references = data.get("references") or {}

        self.cover = opts.get("cover") or data.get("cover_image") or ""

        self.errata = ""
        ep = opts.get("errata")
        if ep:
            try:
                with open(ep, encoding="utf-8") as f:
                    self.errata = f.read()
            except OSError as e:
                raise CommandError(f"could not read errata {ep}: {e}")
        if not self.errata:
            self.errata = data.get("errata") or ""

        # number chapters/sections/figures + resolve cross-references in-place.
        # Non-default editions bake ?ed=<id> into their cross-ref links so
        # in-edition navigation stays on that edition; the default (and any
        # single-edition book) uses the bare URLs.
        edition = data.get("edition") or {}
        edition_id = str(edition.get("id", ""))
        is_default = bool(edition.get("default", False)) or not edition_id
        edition_query = "" if is_default else f"?ed={edition_id}"
        # The key is checked before anything is written, and against the
        # artifact as built: numbering rewrites both, and a key that fails is a
        # release that is broken, which must stop here rather than put another
        # page's answers in front of a class.
        key = self._read_key(opts.get("key"), data)

        # Only this run captures targets: the instructor-key run below numbers
        # a copy that is never stored.
        section_targets = {}
        targets = number_artifact(data, references=references,
                                  edition_query=edition_query,
                                  section_targets=section_targets)
        self.key_html = {}
        if key is not None:
            number_artifact(key, references=references,
                            edition_query=edition_query)
            self.key_html = {
                (ch.get("slug"), sec.get("slug")): sec.get("html", "")
                for ch in key.get("chapters", [])
                for sec in ch.get("sections", [])
                if answerkey.has_answers(sec.get("html", ""))}

        self.twins = self._read_twins(opts.get("twin") or [], data)

        with transaction.atomic():
            book = self._import(slug, data)
            store_targets(book, collect_targets(data, targets, section_targets))
        # After the commit, so a receiver reads what was just stored.
        book_imported.send(sender=Book, book=book)

    def _read_twins(self, paths, data):
        """The twin sidecars that describe a twin of THIS artifact's print PDF,
        by language. A bad one is skipped, never fatal: the English is the
        release, and a twin can follow in the next one."""
        english = (data.get("print") or {}).get("sha256", "")
        good = {}
        for path in paths:
            try:
                twin, warnings = twins.load_sidecar(path)
                if not english:
                    raise ValueError("the artifact has no print PDF for it to twin")
                if twin.get("english_sha256") != english:
                    raise ValueError("it twins another build of the English PDF")
            except ValueError as e:
                self.stderr.write(self.style.WARNING(f"twin skipped: {path}: {e}"))
                continue
            for w in warnings:
                self.stderr.write(self.style.WARNING(f"twin {twin['language']}: {w}"))
            good[twin["language"]] = twin
        return good

    def _read_key(self, path, data):
        """The instructor build at `path`, verified to be this artifact's key;
        None when no key was given."""
        if not path:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                key = json.load(f)
        except (OSError, ValueError) as e:
            raise CommandError(f"could not read key artifact {path}: {e}")
        problems = answerkey.mismatches(data, key)
        if problems:
            shown = "\n  ".join(problems[:20])
            more = (f"\n  … and {len(problems) - 20} more"
                    if len(problems) > 20 else "")
            raise CommandError(
                f"{path} is not the answer key to this artifact "
                f"({len(problems)} problem(s)); nothing imported:\n  "
                f"{shown}{more}")
        return key

    def _import(self, slug, data):
        # Edition metadata (parody build emits `edition` per-edition artifacts +
        # an `editions` roster). Key the row by (slug, edition_id) so each
        # edition is its own Book row; a non-edition artifact keys by (slug, "")
        # and upserts a single row exactly as before.
        edition = data.get("edition") or {}
        edition_id = str(edition.get("id", ""))
        roster = data.get("editions") or []
        edition_order = next(
            (i for i, e in enumerate(roster) if str(e.get("id")) == edition_id),
            0)

        book, _ = Book.objects.update_or_create(
            slug=slug, edition_id=edition_id, defaults={
                "edition_title": edition.get("title", ""),
                "edition_default": bool(edition.get("default", False)),
                "edition_order": edition_order,
                "draft": bool(edition.get("draft", False)),
                "title": data.get("title", slug),
                "description": data.get("description", ""),
                "authors": data.get("author", []),
                "book_metadata": data.get("book"),
                "videos": data.get("videos"),
                "apocrypha": data.get("apocrypha"),
                "source_commit": data.get("source_commit") or "",
                "built_at": data.get("built_at") or "",
                "cover_image": self.cover,
                "errata": self.errata,
                "parts": data.get("parts"),
                "variants": data.get("variants") or {},
                # Print PDF metadata (parody `publish` emits it). Absent for a
                # web-only build, which leaves the PDF feature switched off.
                "print_pdf": (data.get("print") or {}).get("pdf", ""),
                "print_pages": (data.get("print") or {}).get("pages"),
                "print_sha256": (data.get("print") or {}).get("sha256", ""),
            })

        # Keep this release's PDF before the next deploy overwrites it in
        # place. Best effort: a book that imports is worth more than a version
        # that is retained, so a broken archive path must not fail the import.
        try:
            printing.archive_book_pdf(book)
        except Exception as exc:  # noqa: BLE001
            self.stderr.write(f"print archive skipped: {exc}")

        # Called here as well as inside number_artifact: the importer must not
        # depend on numbering having run first for a gate this load-bearing.
        # Idempotent.
        resolve_section_drafts(data)

        seen_ch, seen_sec = set(), set()
        for ci, ch in enumerate(data.get("chapters", [])):
            chapter, _ = Chapter.objects.update_or_create(
                book=book, slug=ch["slug"], defaults={
                    "title": ch.get("title", ""),
                    "order": ci + 1,
                    "hash": ch.get("hash", ""),
                    "appendix": bool(ch.get("appendix", False)),
                    "draft": bool(ch.get("draft", False)),
                    "number": ch.get("number", ""),
                })
            seen_ch.add(chapter.slug)
            for si, sec in enumerate(ch.get("sections", [])):
                Section.objects.update_or_create(
                    book=book, chapter=chapter, slug=sec["slug"], defaults={
                        "title": sec.get("title", ""),
                        "order": si + 1,
                        "hash": sec.get("hash", ""),
                        "html": sec.get("html", ""),
                        "key_html": self.key_html.get(
                            (ch["slug"], sec["slug"]), ""),
                        # Search snippets come from this column and there is no
                        # per-reader variant of it, so staff notes are
                        # kept OUT rather than gated later. The cost is
                        # real: staff cannot full-text-search their own
                        # marking notes. The alternative leaks them in a
                        # highlighted snippet to anyone who searches.
                        "plain": _plain_text(
                            strip_staff_only(sec.get("html", ""))),
                        "online_resources": sec.get("online_resources", ""),
                        "online_only": bool(sec.get("online_only", False)),
                        "preview": bool(sec.get("preview"))
                        or (sec.get("hash") in self.preview_hashes),
                        # Resolved by parody, and by resolve_section_drafts
                        # above for an artifact built before 0.55.0 that
                        # carries none.
                        "draft": bool(sec.get("draft", False)),
                        "number": sec.get("number", ""),
                        "anchors": sec.get("anchors", []),
                        # Per-exercise solutions/problems ride through
                        # untouched; who may read them is the access policy's
                        # call, not the importer's.
                        "has_solutions": bool(sec.get("has_solutions", False)),
                        "solutions": sec.get("solutions") or {},
                        "problems": sec.get("problems") or {},
                        "print_pages": (sec.get("print") or {}).get("pages"),
                        "variants": sec.get("variants") or [],
                    })
                seen_sec.add((chapter.slug, sec["slug"]))

        # prune rows no longer in the artifact
        for sec in book.sections.all():
            if (sec.chapter.slug, sec.slug) not in seen_sec:
                sec.delete()
        for ch in book.chapters.all():
            if ch.slug not in seen_ch:
                ch.delete()

        # A twin lives exactly as long as the release it came with: one not
        # given this time is gone, rather than left pairing pages of a PDF it
        # was never built against.
        for language, twin in self.twins.items():
            TwinPdf.objects.update_or_create(
                book=book, language=language, defaults={
                    "pdf": twin["pdf"],
                    "sha256": twin["sha256"],
                    "english_sha256": twin["english_sha256"],
                    "side_by_side_pdf": twin.get("side_by_side") or "",
                    "sections": twin.get("sections") or {},
                    "approximate": twin.get("approximate") or [],
                    "abspages": twin.get("abspages") or [],
                    "key_pdf": (twin.get("key") or {}).get("pdf") or "",
                    "key_sha256": (twin.get("key") or {}).get("sha256") or "",
                    "key_side_by_side_pdf": (twin.get("key") or {}).get("side_by_side") or "",
                })
        book.twins.exclude(language__in=list(self.twins)).delete()

        n_sec = book.sections.count()
        label = f"{slug} / {book.edition_id}" if book.edition_id else slug
        keyed = (f", answer key for {len(self.key_html)}"
                 if self.key_html else "")
        if self.twins:
            keyed += ", twins " + ", ".join(
                f"{lang}{' (with its key)' if self.twins[lang].get('key') else ''}"
                for lang in sorted(self.twins))
        self.stdout.write(self.style.SUCCESS(
            f"imported '{book.title}' ({label}): {book.chapters.count()} chapters, "
            f"{n_sec} sections{keyed}"))
        return book
