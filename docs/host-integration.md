# Host integration

Serving a parody book from your own Django project.

parody-web renders the book: chapters, sections, cross-references, numbering,
search, the subject index. Your project owns everything about *readers* —
accounts, courses, enrollment, assignments, due dates, annotations. A handful of
seams connect the two, and parody-web never learns what a course is.

The running example is a course site that serves a textbook to a class and
opens each exercise's worked solution once its assignment is due.

## 1. Solutions and problems

A parody artifact can carry per-exercise worked solutions and problem
statements alongside a section's prose. `import_artifact` stores them:

| field | type | contents |
|---|---|---|
| `Section.has_solutions` | `bool` | the artifact's own flag |
| `Section.solutions` | `dict` | `{exercise_id: {"title": str, "content": html}}` |
| `Section.problems` | `dict` | same shape |

```python
section.solution_for("exe:z3-agent")   # -> {"title": ..., "content": ...} | None
section.problem_for("exe:z3-agent")    # -> same, or None
```

Exercise ids come from the source (`exe:z3-agent`) and contain a colon.
Artifacts without these keys — every commercial or `--online-only` artifact —
import as `{}` / `False`, exactly as before.

**Storing is not exposing.** Solution text lands in the database of whatever
deployment imports the artifact; who may *read* it is the access policy's
decision, and parody-web's own answer is "the owner, nobody else".

> **Partial limitation.** Cross-references (`.hashref` spans) inside solution
> and problem content *are* resolved, as of 0.35.0. Bibliography citations
> (`[@key]`) still are not: resolving them also builds the per-section
> References list, and doing that from extracted content would credit a section
> with citations that are not in its prose.

## 2. Access control

One setting names a policy class:

```python
# settings.py
PARODY_WEB_ACCESS_POLICY = "courses.policy.CoursePolicy"
```

Subclass `parody_web.access.DefaultPolicy` and override only the hooks you care
about; anything you leave alone keeps parody-web's behaviour. The dotted path is
validated at startup (`ParodyWebConfig.ready`), so a typo fails on boot rather
than at first render.

| hook | question | default |
|---|---|---|
| `is_owner(request)` | is this the book's owner? | `request.user.is_authenticated` |
| `can_view_drafts(request)` | may they see chapters/sections marked draft? | `is_owner(...)` |
| `reads_full_text(request)` | may they read the full text of in-print (`preview`) sections, with no teaser? Separate from `is_owner` so a host can admit instructors without making them owners (who also see draft editions via `can_view_drafts`) | `is_owner(...)` |
| `can_view_staff_notes(request)` | may they see `.staff-only` blocks inside content they are otherwise allowed? | `is_owner(...)` |
| `can_view_answer_key(request, section)` | has this student earned the answers to this section's blanks (see *The answer key*)? | `False` |
| `can_view_section(request, section)` | may they have this page at all? | `True` |
| `section_is_preview(request, section)` | show a teaser instead of the full text? | `section.preview and not reads_full_text(...)` |
| `can_view_solution(request, section, exercise_id)` | may they read this solution? | `is_owner(...)` |
| `solution_denied_context(request, section, exercise_id)` | what does the refusal page say? | `{"available_after": None, "message": …}` |

### Why two section hooks

Section gating has two distinct modes, and collapsing them would silently turn
previews into denials:

- **`can_view_section`** is the *hard* gate. `False` means the reader may not
  have the page — it 404s. parody-web itself never refuses one (the table of
  contents and the prose are public), hence the `True` default. Override it for
  genuinely restricted material, such as a notebook only enrolled students may
  open.
- **`section_is_preview`** is the *soft* gate: a truncated excerpt plus a
  sign-in call to action. This is `Section.preview` — in print, not fully
  online. The page still renders, and the excerpt still opens with the prose.

### Staff-only blocks

Some of a book is written for whoever *teaches* from it: the marking guidance at
the end of a worked solution — what to insist on, which slip to watch for, what
partial credit is worth. It belongs beside the answer it is about, and it must
not reach the reader that answer is for.

Author it as a div carrying `staff-only`, beside any presentational class you
like:

```
::: {.staff-only .grading-notes}
Insist on the sign. Half credit for the magnitude alone.
:::
```

parody carries the div into the artifact with its class intact — deliberately
unlike `.solutions-only`, which parody *deletes* at build time. One artifact
serves both audiences, so the decision has to be made per reader, here.

`can_view_staff_notes` is not a page gate, and that is the whole reason it
exists. A solution opens to a student when the assignment falls due, which is
the point of posting it; `can_view_solution` has already said yes by then. This
hook is what keeps the marking notes at the end of that same solution closed.

**A host with real users must override it.** The default is `is_owner`, which
returns True for any authenticated user — on a course site, every student.

It is applied on four surfaces, three of which are easy to forget:

| surface | when |
|---|---|
| the solution body | per reader |
| the section body, and a chapter's lead-in (from 0.99.0; before that a lead-in's block reached everyone) | per reader |
| a preview section's teaser | per reader |
| the section's `<meta name="description">` | **always stripped** — it is served to crawlers |
| `Section.plain`, which backs search snippets | **stripped at import** |

The last is a deliberate trade. Snippets are matched against a stored column
with no per-reader variant, so the safe answer is that staff content never
enters it. The cost: staff cannot full-text-search their own marking notes.
They can still read them on the page.

### The answer key

A book with fill-in-the-blanks ships two builds from one commit: `<slug>.json`
(`parody build --clozes blank`, answers removed at build time) and
`<slug>-key.json` (`--clozes key`, every answer in place — inline, block and
inside maths). Give the importer both and staff can show a page with its blanks
filled, for teaching from it live:

```
python manage.py import_artifact book.json --key book-key.json
```

The key's html is stored per section in `Section.key_html` (only for sections
that have blanks) and served by the section and chapter views in place of
`Section.html` when **both** hold:

- the reader passes `can_view_staff_notes` — asked on every request, so the
  session flag below is a preference, never a permission; and
- they switched it on with `?answers=on` (off with `?answers=off`). The choice
  is kept in the session, so it follows them from page to page through a
  lecture. The views redirect to drop the parameter; for anyone who is not
  staff the parameter does nothing at all.

Staff see a "Show answers" offer on every page that has a key, and an amber
"Answers shown" banner while it is on. A page with the answers shown is sent
`Cache-Control: private, no-store`. Students never receive key html by any
route: it is not CSS-hidden on their page, and `Section.plain` (search) is
always built from the student html.

**Students who have done the work.** A host can open a section's key to a
student too, by overriding `can_view_answer_key(request, section)` — a course
site answers True once the student has completed that section's notes, which
only it can know. Such a student gets the key html on that section (and on a
chapter's lead-in, when the lead-in is the section they did) with a quiet "your
notes for this section are done" note and nothing to toggle, under the same
`Cache-Control: private, no-store`. Staff are asked first, so their key stays a
choice; the hook is asked only for a section that has a key; `?answers=` still
does nothing for a student. The default is `False`.

The import **refuses** a key — raising `CommandError` before writing anything —
unless it is the key to *this* artifact: same slug, `source_commit` and
edition, the same sections, and each section's text identical once every blank
and every answer is reduced to a placeholder. A key from another release would
put answers to blanks that have moved in front of a class. An import without
`--key` clears any stored key, for the same reason.

### Why `request` and not `user`

Every hook takes the request. `request.user` is always reachable from a request
and the reverse is not, and a policy may want the session or query string. A
policy that only cares about the user starts with `request.user`. `request` may
be `None` on helper paths that have none, so every hook must tolerate it —
`DefaultPolicy.is_owner` does.

### A worked policy

```python
# courses/policy.py
from django.utils import timezone

from parody_web.access import DefaultPolicy

from .models import ChecklistItem, is_enrolled


class CoursePolicy(DefaultPolicy):
    """Solutions open to enrolled students once the assignment is due."""

    def _due(self, section, exercise_id):
        items = ChecklistItem.objects.filter(
            exercise_id=exercise_id, section_key=section.key,
            assignment__is_published=True).select_related("assignment")
        dues = [i.assignment.due_date for i in items if i.assignment.due_date]
        return min(dues) if dues else None

    def can_view_solution(self, request, section, exercise_id):
        if self.is_owner(request):          # instructors
            return True
        user = getattr(request, "user", None)
        if not (user and user.is_authenticated and is_enrolled(user, section)):
            return False
        due = self._due(section, exercise_id)
        return bool(due and due < timezone.now())

    def solution_denied_context(self, request, section, exercise_id):
        return {"available_after": self._due(section, exercise_id),
                "message": "Solutions open once the assignment is due."}
```

## 3. The solution URL

```
/<chapter_slug>/<section_slug>/solutions/<exercise_id>/     name="parody_web:solution"
```

```python
reverse("parody_web:solution", args=[chapter.slug, section.slug, "exe:z3-agent"])
```

| outcome | response |
|---|---|
| policy permits | `200`, `parody_web/solution.html` |
| policy refuses | `403`, `parody_web/solution_denied.html` with the denial context merged in |
| section has no such solution | `404` |

The refusal still renders a full page, so `available_after` and `message` can
tell the reader when the solution opens. Both templates carry
`<meta name="robots" content="noindex">`, and solution URLs are excluded from
`sitemap.xml`.

`problems` gets no view — hosts read it off the model to build their own
assignment and print pages, which is where problem statements are wanted.

## 4. Per-user overlays

Features that are per-request and per-user — annotations, drawing layers,
editable data tables, an exam entry point — cannot live in the artifact and are
not parody-web's business. Four partials ship empty and are included from
`section.html`; shadow the ones you need through ordinary template resolution:

| partial | position | intended for |
|---|---|---|
| `parody_web/_section_head.html` | inside `head_extra` | overlay CSS and scripts |
| `parody_web/_section_toolbar.html` | under the heading | exam/print entry point |
| `parody_web/_section_foot.html` | after the body, before the pager | editable data tables |
| `parody_web/_section_overlay.html` | end of the page | annotation/drawing layer |

Each receives the full section context: `book`, `chapter`, `section`,
`preview`, `editions`.

```html
{# yourapp/templates/parody_web/_section_overlay.html #}
<div id="annotations" data-section="{{ section.key }}"></div>
<script src="{% static 'courses/annotate.js' %}"></script>
```

### The home page

The home page has one partial of the same kind, between the book's hero and
the search box:

| partial | position | intended for |
|---|---|---|
| `parody_web/_home_extra.html` | under the hero | a setup link, a notice for the term |

It receives `book`, `chapters`, `systems_list` and `public`.

```html
{# yourapp/templates/parody_web/_home_extra.html #}
<p class="home-extra"><a href="/d1a-setup">Set up the development system</a></p>
```

### The full-window PDF view

The PDF reader at `…/pdf/view/` has three more, and they work the same way:

| partial | position | intended for |
|---|---|---|
| `parody_web/_pdf_view_head.html` | inside `<head>` | stylesheets and scripts |
| `parody_web/_pdf_view_toolbar.html` | in the top bar | pens, colours, version switcher |
| `parody_web/_pdf_view_stage.html` | the document itself | a replacement viewer |

The stage is a **replacement**, not an overlay. It ships as an `<iframe>` around
the browser's own PDF viewer; shadow it and yours is used instead. It receives
`pdf_url` so it need not know parody-web's URL names.

An earlier design offered a transparent "annotation layer" div on top of that
iframe. It was removed because it cannot work: a page can neither draw onto the
browser's PDF plugin nor discover where its pages are. Anything that draws on a
PDF has to render the PDF itself.

### Annotation is the one per-user feature that ships

Ink on a section PDF is available as `parody_web_annotate`, a second app in
this distribution — add it to `INSTALLED_APPS` and it works.

That is a deliberate exception to the rule above, and a narrow one. The rule
exists because per-user features usually depend on enrollment, assignments and
due dates that parody-web must not know about. Ink depends on none of that:
only a user id, and a PDF parody-web itself produced and can version. Shipping
it here is what makes it available to every book site instead of being
rewritten in each one.

Template `{% block %}`s were deliberately *not* used for this. Django cannot
`{% extends %}` a template it is itself overriding, so a block-based seam would
force you to copy `section.html` wholesale and re-merge it on every parody-web
upgrade. Shadowing a small empty partial costs nothing when the page changes.

## 4b. Annotation (`parody_web_annotate`)

Freehand ink on section PDFs — pressure pen, highlighter, shapes, eraser,
undo — kept per reader and per PDF version. Install it:

```python
# settings.py
INSTALLED_APPS = [
    "parody_web_annotate",   # BEFORE parody_web: it shadows the PDF-view templates
    "parody_web",
    ...
]

# Where released book PDFs are kept so old annotated versions stay producible.
# MUST be outside the deployment checkout — a `git clean` in the checkout would
# take every annotation's source PDF with it.
PARODY_WEB_PRINT_ARCHIVE = "/srv/parody/print-archive"
```

```python
# urls.py — alongside parody_web's, under the same book prefix
path("", include("parody_web_annotate.urls")),
path("", include("parody_web.urls")),
```

Then `manage.py migrate`. The app order is enforced by a system check rather
than left to fail silently.

**What a version is.** A section's version is a hash of its own pages' content
streams, so a rebuild that does not touch the section keeps the same key and
the reader's notes stay attached. When a section really does change, the new
PDF appears and the annotated older one remains openable; the reader is offered
a one-tap carry-forward, never an automatic one.

Retention starts at the first import after installing: nothing can archive a
PDF that was already overwritten. `manage.py prune_print_archive` (dry-run by
default) removes versions that are neither current nor annotated.

**The cache only grows unless pruned.** Every file under the print cache is cut
again on demand, but each is looked up by the hash of what it was cut from, so
every release leaves the last release's cuts behind for good, and an annotated
download is named by its ink, so every new stroke leaves the last copy behind.
`manage.py prune_print_cache` removes what nothing can reach: cuts of older
builds and twins, annotated copies superseded or older than `--max-age-days`
(default 30), cuts of archived versions past that age, interrupted writes. It
never touches a file written in the last ten minutes, refuses a cache that
holds the archive, and leaves anything it does not recognise. Run it after
each import and weekly (`--dry-run` reports instead).

**Only sections.** The full-book PDF is deliberately not annotatable — a
118-page canvas viewer is a memory problem on tablets, and a section is the
unit a reader studies.

## 5. The join key

Key your own per-section records to:

```
(book.slug, book.edition_id, section.key)
```

`Section.key` is one value that survives re-import:

```python
@property
def key(self):
    return self.hash or f"{self.chapter.slug}/{self.slug}"
```

The authored short hash when the book has one — it is stable across renames and
reorganization, and parody build-checks it for uniqueness within a book. But
parody emits a section hash *only* when the source authors one in front matter,
and course books generally do not: in the `engineering-artificial-intelligence`
golden artifact, 0 of 43 sections and 0 chapters carry a hash. Keying on
`Section.hash` alone would key every section in such a book to `""`, so `key`
falls back to the always-present chapter/section slug pair.

Use `section.key`, not `section.hash`. `hash` is indexed for lookups.

## 6. Wearing your own chrome

A deployment can replace the book masthead and nav with its own. This is
ordinary Django app-directories resolution — nothing in parody-web special-cases
it. Either list your app before `parody_web`:

```python
INSTALLED_APPS = ["courses", "parody_web", ...]
```

or add a project-level template directory:

```python
TEMPLATES = [{..., "DIRS": [BASE_DIR / "templates"], "APP_DIRS": True}]
```

then shadow `parody_web/base.html` or `parody_web/_masthead.html`. Keep the
blocks `base.html` defines (`title`, `head_extra`, `page_class`, `side`,
`body`, `rail`) so the book pages still render into your layout.

## 7. Serving several books

parody-web began as one deployment per book: `BOOK_SLUG` named it. A course site
serves a shelf, and it has to be *one* process — enrollment, assignments and
annotations live in the one database, and a second process could see none of
them. So point parody-web at a callable that answers "which book is this request
for":

```python
# settings.py
PARODY_WEB_BOOK_RESOLVER = "config.books.resolve_book"
```

```python
# config/books.py
BOOK_SUBDOMAINS = {"electronics": "electronics",
                   "mechatronics": "mechatronics"}

def resolve_book(request):
    """electronics.example.edu -> the "electronics" book."""
    subdomain = request.get_host().split(".")[0].lower()
    return BOOK_SUBDOMAINS.get(subdomain)
```

Returning `None` declines: selection falls through to `BOOK_SLUG`, so a host maps
the hosts it knows about and lets everything else land on a default book. Routing
by subdomain, path prefix, or the signed-in reader's enrollment is your business —
parody-web only asks the question, and the callable receives the whole request.

Selection runs in three steps, most specific first:

1. `PARODY_WEB_BOOK_RESOLVER`, when set and it returns a slug;
2. `BOOK_SLUG`;
3. the only imported book.

Step 3 tolerates any number of *editions* of one book, but several distinct books
with neither setting configured raises `ImproperlyConfigured` rather than serving
an arbitrary one. The path is validated at startup, so a typo fails on boot.

Import each book the usual way — `import_artifact` already imports by slug:

```
python manage.py import_artifact electronics.json
python manage.py import_artifact mechatronics.json
```

Books on one deployment can look different. `PARODY_WEB_THEME` accepts the same
override dict keyed by book slug:

```python
PARODY_WEB_THEME = {
    "electronics":  {"light": {"accent": "#b3261e"}},
    "mechatronics": {"light": {"accent": "#1e5fb3"}},
}
```

`light` and `dark` are the only legal mode names, so a top-level key that is
neither means the dict is keyed by slug. A single-book deployment keeps writing
the plain form; the two cannot be mixed.

Nothing else needs to change. The join key already carries the book
(`(book.slug, book.edition_id, section.key)`), and every access-policy hook
already takes the request — `section.book.slug` tells the books apart.

## 8. Print PDFs

Each section page can offer the PDF of that section — not a separately typeset
copy, but the exact pages cut out of the full-book print PDF, so a student who
prints section by section ends up holding the whole book.

`parody publish` emits the PDF plus a page-map sidecar, and the artifact carries
each section's absolute page range. parody-web slices the range out on demand
and caches it.

```python
# settings.py
PARODY_WEB_PRINT_ROOT = "/var/lib/mysite/print"   # holds <book>.pdf
PARODY_WEB_PRINT_XACCEL = "/print-internal/"      # optional; nginx streams
PARODY_WEB_PUBLIC_BOOK_PDF = True                 # see the warning below
```

Install the extra, or the affordance never renders (by design, not by error):

```
pip install "parody-web[print]"
```

**`PARODY_WEB_PRINT_ROOT` must not live under `MEDIA_ROOT`.** nginx serves the
media tree with no authentication, and the print PDF contains the full text of
every section — including ones an `--online-only` artifact deliberately
withholds. Routing downloads through the view is what preserves that gating.

Two policy hooks decide who gets what:

```python
class CoursePolicy(DefaultPolicy):
    def can_download_section_pdf(self, request, section): ...
    def can_download_book_pdf(self, request, book): ...
```

`can_download_section_pdf` defaults to whatever the page itself shows — a
preview section's PDF is owner-only because the page is.
`can_download_book_pdf` defaults to **public**, gated by
`PARODY_WEB_PUBLIC_BOOK_PDF`. Note the direction: a gated book that forgets to
set it to `False` serves its whole text. parody-web warns about exactly that
combination at startup, but the setting is yours to get right.

### Routes

| route | purpose |
|---|---|
| `<ch>/<sec>/pdf/` | download that section |
| `<ch>/<sec>/pdf/view/` | full-window PDF reader |
| `pdf/` | the whole book |
| `<ch>/<sec>/pdf/<lang>/` | that section of a translated twin |
| `<ch>/<sec>/pdf/<lang>/side-by-side/` | its English and twin pages on landscape sheets |
| `<ch>/<sec>/pdf/<lang>/paired/` | the twin page beside each English page of the section, one for one (what the reader shows) |
| `pdf/<lang>/`, `pdf/<lang>/side-by-side/` | the same, whole book |

### Translated twins

`parody twin --lang de` builds a twin of the print PDF: twin page N holds what
English page N holds, in German, with the same page number. It writes
`<book>-de.pdf`, optionally `<book>-de-sbs.pdf` (English and twin side by side),
and a sidecar `<book>-de.twin.json`. Put all three in `PARODY_WEB_PRINT_ROOT`
and import with the sidecar:

```
manage.py import_artifact book.json --twin book-de.twin.json --twin book-zh.twin.json
```

The twin's sections are cut by the sidecar's own page ranges and gated exactly
as the English PDF is: same draft rule, same two policy hooks, the same 404 for
a refusal as for an absence. The section rail, the PDF view and the home page
list the languages a reader may have. A twin is served only while it twins the
English PDF the book serves now (the sidecar names it by sha256), and an import
that is not given a language's sidecar removes that language.

The reader shows a translation beside the English: `pdf/view/?twin=de` puts the
German page beside each English page, a `parody_twin` cookie remembers the
choice for the next section, and `?twin=en` goes back to the English alone. The
pages beside the English come from `paired/`, which pairs by the English page
each twin page holds (the sidecar's `abspages`), not by the twin's own range: a
twin can end a section a page early, when it kept a sentence that the English
split across pages whole. An English page with no twin is a blank page of its
size. The default stage frames the side-by-side sheets; parody_web_annotate's
stage draws each English page and its twin page in one row, both annotatable,
with read-along on the English. Its annotated download with `?twin=de` is that
row on paper: English | translation | margin, each with its ink.

A twin may cover some chapters only (a book translated chapter by chapter, as
its chapters are reviewed): only the sections its sidecar lists offer it, the
home page says which chapters it holds so far ("45 pages: chapter 1 so far"),
and a reader whose remembered language a section lacks is told so in the bar.
Everywhere, "read side by side" opens the reader with the translation beside
the English, and "PDF" and "side-by-side PDF" are downloads.

Ink on a translation is saved per language: a save replaces the languages it
sends (the reader sends the one on screen) and keeps the rest, so a tab on
another language, or with none, cannot erase notes written elsewhere.

**The key twin.** `parody twin --key` also writes `<book>-de-key.pdf` (and
`<book>-de-sbs-key.pdf`): the same pages with the blanks filled in, which the
sidecar names under `key` with its own sha256. Import keeps it on the twin (a
key that is missing or not the PDF described is dropped with a warning; the
twin still imports). A reader who sees a section's answers on its page — staff
with `?answers=on`, or a student `can_view_answer_key` admits (see *The answer
key*) — gets that section's translation from the key: its PDF, sheets, and the
pages the reader pairs with the English. The whole-book twin is the key only
for staff with the answers on. parody's key takes exactly the room a blank
does, so the key's pages are the twin's, filled: ink written beside the blank
twin lies on the key unchanged, and stays filed under the blank twin's
identity. A twin with a key is sent `Cache-Control: private` — `no-store` when
it is the key, `no-cache` otherwise — so no cache hands one reader's file to
another, or keeps a reader on blanks they have since earned answers to.

### The annotation seam

`pdf_view.html` renders the PDF in a positioned container with an empty
sibling:

```html
<div class="pdf-annotation-layer" data-section-key="{{ section.key }}"></div>
```

It ships inert. A host adding drawing or annotation keys its records to that
`data-section-key` — the same join key described in §5 — and shadows the
template to add its own layer and scripts.

## 9. Read-along

`parody_web_readaloud` reads a section aloud over its PDF, highlighting each
word as it is spoken and pausing at each typeset blank so the student writes
the answer in by hand with the annotator's pen. It is additive: without it, or
without generated audio, the PDF view is exactly what it was.

```python
# settings.py — read-along and the annotator BOTH precede parody_web
INSTALLED_APPS = [
    "parody_web_readaloud",
    "parody_web_annotate",
    "parody_web",
]

# Where generated audio lives — a local directory...
PARODY_WEB_READALOUD_CACHE = "/var/lib/mysite/readalong"

# ...or an S3 bucket, which is what a real deployment should use. See below.
PARODY_WEB_READALOUD_BUCKET = "my-bucket"
```

```python
# urls.py — alongside the others, under the same book prefix
path("", include("parody_web_readaloud.urls")),
path("", include("parody_web_annotate.urls")),
path("", include("parody_web.urls")),
```

Install with the extra: `pip install "parody-web[print,readalong]"`. It pulls
`PyMuPDF` (to measure the typeset page) and `boto3` (AWS Polly and S3).
Speaking maths additionally needs **Node on the generating machine**; the IAM
user needs `polly:SynthesizeSpeech`.

`PyMuPDF` and Node are **generation-time** concerns — a host that never
generates still serves whatever tracks it already has. `boto3` used to be one
too, and no longer is: serving audio from a bucket mints a presigned URL per
request. A deployment that sets `PARODY_WEB_READALOUD_BUCKET` without boto3
installed is refused at boot rather than at the first reader's request.

### Where the audio lives

```
PARODY_WEB_READALOUD_BUCKET unset -> files under PARODY_WEB_READALOUD_CACHE
PARODY_WEB_READALOUD_BUCKET set   -> objects under PARODY_WEB_READALOUD_PREFIX
```

**Prefer the bucket.** The audio endpoint asks the access policy exactly the
question `section_pdf` asks, and only then redirects to a short-lived presigned
URL — so gating is unchanged, and **S3 answers HTTP Range**. That last point is
the reason this option exists. Serving audio from Django means hand-rolling
Range: `FileResponse` answers a Range request with 200 and the whole file, so
the browser cannot seek at all, and every seek snaps back to the start. The
local path still does that hand-rolled 206 correctly, and it stays because
`runserver` must need no AWS — but a developer is the only one who should be
touching it.

The bucket is **not** inherited from `AWS_STORAGE_BUCKET_NAME`, on purpose:
writing into a host's media bucket because it happens to have one is a
surprise. Name it. Server-side encryption *is* inherited from `AWS_S3_SSE`,
because a bucket policy that requires it would otherwise reject every upload
with no obvious cause.

Credentials come from `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` when the host
sets them and from boto3's default chain when it does not — which on EC2 means
the instance role. The role needs `s3:GetObject`, `s3:PutObject` and
`s3:ListBucket` on the prefix. Keys are sha256 text keys under the prefix, and
the bucket path must stay private: the presigned URL is the only way in, it is
minted only after the access check, and the redirect carries
`Cache-Control: private, no-store` so a dead one is never re-served from a
cache.

A signed URL dies with the credentials that signed it, which on EC2 is sooner
than its nominal expiry. The player handles that itself: on a media error it
re-fetches the endpoint once (rate-limited), which re-runs the access check,
mints a fresh URL, and restores the reader's position.

### Moving audio you already have

Audio already generated onto local disk is **moved, not re-bought** —
regenerating spends Polly money on recordings that are byte-identical:

```
python manage.py sync_readalong_audio [--dry-run] [--from DIR]
```

It uploads every `ReadAlongTrack`'s file that the bucket does not already hold,
reading from `PARODY_WEB_READALOUD_CACHE` unless `--from` says otherwise, and
leaves the local files alone so the change is reversible. Read the
**`missing from disk`** count: each one is a track that would 404 for a reader
today.

Set the bucket, run the sync, restart. `PARODY_WEB_READALOUD_CACHE` can stay
set — with a bucket configured it is unused for serving, and it is what the
sync reads from.

### Clearing out audio nothing refers to

Editing a section changes its text key, so the next run writes a new
`<text_key>-<voice>.mp3` and points the row at it. The file the row used to
name is then referred to by nothing. Nothing removed it — on disk or in the
bucket — until:

```
python manage.py prune_readalong_audio [--delete] [--older-than DAYS] [--force]
```

**It reports and deletes nothing unless you pass `--delete`.** Re-synthesising
costs real money, so a report you have to run twice is a far cheaper mistake
than a bucket you have to re-buy. Three things it will not do:

- **Prune per book.** "In use" is every `audio_name` in the whole table. Audio
  is named from the text, so two editions of a section whose words are
  identical share one file — and a per-book prune would delete a file another
  book is still serving.
- **Touch anything it did not write.** Only `<64 hex>-<voice>.mp3` directly
  under the root is ever a candidate; anything else is reported as `not ours`
  and left. A bucket prefix is not necessarily this app's private property.
- **Touch anything recent.** Nothing newer than `--older-than` (default 7 days)
  goes, because `generate_readalong` writes the file before it writes the row —
  a file with no row may just be a run that is still going.

`--older-than 0` turns that hold-back **off**, rather than meaning "written
before this instant". The timestamp being compared belongs to the store, and
S3's runs ahead of ours — it rounds up to the second and the clocks differ, so
an object written moments ago reads as about 0.6 s in the future (measured, not
supposed). Treated as a cutoff, zero would hold back everything and prune
nothing.

And if the table names no audio at all it refuses outright: a fresh database
and *the wrong database* look identical from inside this command, and both
would delete everything. `--force` says you meant it.

Both backends support it: on disk it removes files from the cache directory,
in S3 it removes objects under the prefix.

### Two builds of every section

The published artifact stays `--clozes blank`, unchanged. Read-along
additionally needs a `--clozes key` render of the same source, which is
**never served**: it is the only artifact that carries the answers, marks them
as `<span class="cloze-key">`, and stages the complete figure artwork.

#### A blank inside an equation

A blank marked in prose becomes a cloze of its own. A blank marked inside
**maths** does not: key mode writes it as `\class{cloze-key}{…}` *within* the
equation, so the equation remains one token and there is no separate blank to
reveal. Read-along reads those marks and treats the equation as the blank.

What is revealed is the **whole equation, filled in** — one picture however
many blanks it holds — anchored to the equation's own box rather than to the
blank's rule. Deliberately: the rules inside an equation are a mixture of
blanks and fraction bars (one section has an equation with one blank and two
rules, another with four blanks and six), and this does not attempt to tell
them apart. Its marker is an outline rather than the usual wash, because that
box is the whole derivation.

The reveal appears as the equation is read and the hold falls at the end of it.
There is no earlier moment to pause at: the answer is spoken *inside* the
narration. An equation with no box, or no rendered picture, produces no blank
at all rather than pausing to reveal nothing.

The `\class` wrapper is stripped for rendering only. It is transparent to
MathJax and SRE — both forms speak identically — so the spoken text, and
therefore the audio already paid for, does not depend on it.

Point `generate_readalong --key-artifact` at that file. Nothing needs importing
and nothing is served from it; it is read at generation time on the machine
doing the generating.

(A host may instead put the HTML on `Section.key_html`, but that field does not
exist and nothing requires it. Without either, `generate_readalong` skips the
section rather than falling back to blank-mode HTML: that has no answers in it,
so it would produce a track whose blanks reveal nothing, and the failure would
surface in front of a student.)

### Generating

```
python manage.py generate_readalong <book_slug> [--section KEY] [--voice Matthew]
                                    [--engine neural|standard|kokoro] [--skip-math]
                                    [--force] [--realign] [--respeak]
                                    [--dry-run]
```

`--dry-run` reports, per section, whether it would be synthesised and at what
character count or merely re-aligned, without calling Polly. Run it before
committing to a voice: cost scales with characters × voices × re-synthesis, and
not at all with listeners.

### Voicing with Kokoro on a laptop (`--engine kokoro`)

Polly bills the word timings as well as the audio, so read-along pays twice per
character. Kokoro-82M (open weights) is free and its word timings are exact by
construction, but it needs torch and a GPU-class CPU, which a small web host
does not have. So with `--engine kokoro` the host never voices anything:

1. `generate_readalong` (the deploy's heal, typically) finds a section with no
   audio for its words and writes the exact script to a queue —
   `todo-<text_key>.json` under `readalong-queue/` in the same bucket (or
   `<PARODY_WEB_READALOUD_CACHE>/queue/` on disk) — reporting `queued`. No row
   is written, so readers keep what this cut already serves.
2. On a machine with cheap compute, `parody-voice-queue` voices the queue and
   leaves `done-<text_key>.mp3` and `done-<text_key>.marks.json` beside it:

   ```
   uv run --python 3.12 --with 'parody-web[kokoro]' parody-voice-queue --bucket <bucket> [--book SLUG] [--chapter SLUG ...] [--limit N] [--dry-run]
   ```

   Kokoro needs Python <= 3.12. On macOS it also needs `brew install
   espeak-ng`: the espeak-ng bundled in `espeakng-loader` ignores its data path
   and kills the process. The model (`hexgrad/Kokoro-82M`) downloads on first
   use. The last line printed is a JSON summary, including the books voiced.
3. The next `generate_readalong` for that book finds the pair, makes the track
   (`made`), stores the audio as usual, and clears the hand-off.

Permissions: the host's role needs `s3:GetObject`, `s3:PutObject`,
`s3:DeleteObject` and `s3:ListBucket` on `readalong-queue/*` as well as
`readalong/*` (without ListBucket, a HeadObject on a missing queue key is a
403, and the run stops). The worker's credentials need the same on
`readalong-queue/*`. The worker sends no server-side-encryption header, so a
bucket policy that demands one will refuse its writes.

Word times come from the model's own frame durations (`pred_dur`, 25 ms
frames; the audio is exactly frames × 600 samples), not from KPipeline's
`start_ts`, which starts each chunk 75 ms early and puts each word mid-space.
Each Kokoro word also carries `spoken_end_ms` (when its own sound stops), and
a blank holds there rather than at the next word's start, which with exact
onsets would clip the answer or let the next word begin. The MP3 is constant
bitrate (~64 kbps), so a seek lands where the highlight believes it does.

Kokoro also pauses after every blank (since 0.110.2), so the hold falls in
silence and "Continue" starts cleanly. The queue entry's `pauses` lists the
words of `text` to pause after (each blank's last spoken word, or the word
before a figure cloze). The worker adds just enough silence there for 300 ms
to follow, faded at the cut, and moves the later word marks by it. The pauses
are part of the text key, so only sections with blanks are re-voiced when they
change; Polly's keys never include them.

The worker says exactly what the host queued and times exactly the host's
words, so a laptop on a different parody-web or SRE cannot produce audio for
the wrong text.

Settings: `PARODY_WEB_READALOUD_VOICE` (e.g. `"am_puck"`) and
`PARODY_WEB_READALOUD_ENGINE` (`"kokoro"`) are the command's defaults and the
voice readers hear. While a voice change is in progress, a section whose new
voice has no track yet at its current cut serves its newest track in any voice.

**The correction table.** `parody_web_readaloud/pronunciations.json` maps a word
to misaki phonemes (Laplace, Kirchhoff, e.g., units such as mA or Hz); a host
adds or overrides entries with `PARODY_WEB_READALOUD_PRONUNCIATIONS`. Kokoro
only. The row records a fingerprint of the table and the narration version
(`engine` = `kokoro@<12 hex>`), so after a table edit the next run re-voices the
sections containing the changed words and merely re-stamps the rest.

### Re-running it after an edit

Just run it again, over the whole book, with no flags. Three things can happen
to a section and only the last costs anything:

| Output  | Meaning                                                    | Cost |
| ------- | ---------------------------------------------------------- | ---- |
| `have`  | same pages, same words — nothing done                       | none |
| `moved` | the section moved on the page; boxes re-derived, mp3 kept   | ~1 s |
| `made`  | the words changed — synthesised                             | Polly |

(`--realign` produces `moved` too: the pages are the same, the boxes are not.)

`moved` is why editing chapter 1 does not re-buy chapter 12. A track has two
identities and they invalidate independently: `slice_key` is the identity of
its **boxes**, and must move whenever the page does, because a reader's ink is
pinned to the same geometry. `text_key` — sha256 of the spoken text, the voice
and the engine — is the identity of its **audio and timings**, and pagination
cannot enter it. Reflow cascades, so a one-word fix early in a book changes the
slice key of nearly every section after it; the text key of none of them.

Reused timings assume a stable parse: same text in, same token indices out.
That holds by construction, since the text key *is* the hash of that text, but
it is checked anyway against the stored token count — a figure cloze is never
spoken, so a token stream can shift underneath identical narration. A
disagreement synthesises rather than places words by an index that has moved.

**`--force` is not the tool for a content edit.** It re-buys every section,
including the ones whose text is untouched, and exists for when the *generator*
changed. To redo one section, name it: `--section <key>`.

**`--respeak` is the tool for when the *narration* changed** — how maths is
spoken, say. Nothing moves on the page, and the cheap exit tests only that a
text key **exists**, never that it still describes the script, so every section
reports `have` and the new narration is never bought. `--respeak` re-reads the
script and lets the ordinary logic decide: a section whose spoken text really
changed finds no prior and is synthesised (**this costs money**); one whose
text is untouched is re-boxed for nothing and reports `moved`. Unlike
`--force` it does not re-buy the sections your change did not reach. Run it
with `--dry-run` first — that prints the character count you are about to pay
for.

**`--realign` is the tool for when the *aligner* changed.** Nothing about the
book has moved, so every section reports `have` and the run does nothing; the
only other way past that exit is `--force`, which re-buys a book's worth of
recordings to correct geometry that costs nothing to recompute. `--realign`
re-boxes each existing track against the pages it already sits on, keeps its
audio and its timings, and reports `moved`. It never calls the engine: a
section it cannot re-align onto is skipped and named, rather than quietly
synthesised.

Audio files are named from the text key, so two paginations of one section
share one recording rather than storing it twice.

`--no-audio` estimates word timings at reading pace and stores no file, so the
pacing and the reveals can be judged before a voice is chosen or paid for; the
viewer drives itself from a clock. `--key-artifact <path>` takes section text
straight from a `--clozes key` artifact on disk, so **no importer change and no
`Section.key_html` are needed** at all.

Whole-book cost is small: the electronics primer is 144k characters, about
$2.31 on the neural engine and $0.58 on standard.

Readers can skip the rest of a spoken equation with ArrowRight or the button
that appears while one is being read. Clozes are never skippable — their
narration is the answer.

`--skip-math` leaves equations silent. Otherwise maths is spoken through
MathJax's Speech Rule Engine, which needs **Node on the generating machine**
plus two npm packages. speech-rule-engine resolves its own package data
relative to where it is installed, so it cannot be bundled into the wheel —
install it once and point a setting at it:

```
mkdir -p /srv/parody/sre && cd /srv/parody/sre
npm install mathjax-full speech-rule-engine
cp <site-packages>/parody_web_readaloud/static/parody_web_readaloud/js/speak.mjs .
```

```python
PARODY_WEB_READALOUD_SRE = "/srv/parody/sre/speak.mjs"
```

`generate_readalong` checks this before synthesising anything and refuses to
start if maths cannot be spoken. That check earns its keep: the engine treats
every failure as silence, so without it a misconfigured host pays for a whole
book of tracks with every equation missing and is told nothing. Pass
`--skip-math` to accept silent equations deliberately.

### Audio is serve-only

Neither endpoint ever synthesises; a miss is a 404. This is deliberate. Lazy
synthesis is the one path by which an anonymous visitor to a public book could
mint new audio, and the only way cost starts tracking requests instead of
content. Because one synthesis serves every listener, read-along needs no
access tier of its own — it inherits the book's, asking the policy the same
question the section PDF asks.

### Where the blanks are, without read-along

A track records where each of its section's blanks sits on the page, which is
what a host needs to measure a student's notes against the blanks. But only a
book with read-along has tracks. `map_clozes` records the same boxes with no
audio (`ClozeMap`, one row per section per pagination), for any blanked book:

```
python manage.py map_clozes <book_slug> [--section KEY] [--key-artifact PATH] [--force]
```

It costs a PDF parse per section: no speech, no maths engine, no Polly. Like
`generate_readalong` it is idempotent (a pagination already mapped reports
`have`), so it can run on every deploy. A reflow maps the new pages beside the
old ones, whose map still describes ink written on them. Read a `ClozeMap`
where a slice has no track. A track's boxes are the same, except that a
clozed equation whose picture could not be drawn has no reveal and so is left
off the track, while the map keeps it.

### Template shadowing

Read-along shadows `parody_web/_pdf_view_head.html` to load its assets, and
that partial is also the annotator's. Django resolves app templates by
`INSTALLED_APPS` order and only the first wins, so read-along's copy re-emits
the annotator's stylesheet link too. A test pins the annotator's version, so
if it ever changes the suite fails rather than the stylesheet silently
vanishing.

## Variants (reader-selectable options)

A book can declare dimensions the reader chooses between, such as `analysis`: MATLAB or Python. Each section carries every option in elements classed `<dimension>-<option>`, and the page hides the ones the reader did not choose. A book with no declaration is served exactly as before.

A reader's choice is the first valid of: `?<dimension>=<option>` in the url (which also saves it), the account's saved choice (below, signed-in readers only), the cookie `parody_variant_<dimension>`, the book's declared default. The account outranks the cookie, and a cookie that disagrees with the account is rewritten to match. A value that is not one of the book's declared options is ignored.

`?<dimension>=<option>` also works on the home page and on a printed short code (`/2q?analysis=python`, `/go/?code=2q&analysis=python`): the choice is saved there and carried onto the page the code redirects to. The switch's script takes the parameter back out of the address when the reader changes their choice, so a reload keeps the new one.

Numbering follows print, which sets each dimension's default option only: a numbered item that has an id is counted once whichever options it appears in, and an id-less one in another option takes the number of the item in the same place of the default option's block beside it (none if there is none). The margin rail keeps each option's span in a heading such as "Using MATLAB/Python to …", so it shows the reader's option. The meta description is print's text; a search snippet is the reader's option's text.

The cookie is `parody_variant_<dimension>`, path `/`, one year, `SameSite=Lax`. The page also saves a choice by POSTing `dimension` and `option` to `variant/` (CSRF-protected; 204 on success, 400 for an unknown dimension or option).

To keep the choice with the account, point `PARODY_WEB_VARIANT_STORE` at an object with two methods:

```python
PARODY_WEB_VARIANT_STORE = "core.variants.store"

class Store:
    def get(self, user, dimension):  # -> option key or None
        ...
    def set(self, user, dimension, option):  # -> None
        ...
```

Only signed-in readers reach the store. An exception from either method is swallowed and the reader gets the cookie or the default. A setting that cannot be imported raises `ImproperlyConfigured`.

## Settings reference

| setting | default | meaning |
|---|---|---|
| `PARODY_WEB_ACCESS_POLICY` | `""` (uses `DefaultPolicy`) | dotted path to the access policy class |
| `PARODY_WEB_BOOK_RESOLVER` | `""` (uses `BOOK_SLUG`) | dotted path to a `callable(request) -> slug` choosing the book per request |
| `PARODY_WEB_VARIANT_STORE` | `""` (cookie only) | dotted path to an object with `get(user, dimension)` and `set(user, dimension, option)`, keeping a signed-in reader's variant choice with the account |
| `PARODY_WEB_THEME` | `{}` | colour and font token overrides; keyed by book slug on a multi-book deployment |
| `BOOK_SLUG` | the only imported book | the book to serve when the resolver declines or is unset |
| `PARODY_WEB_PRINT_ROOT` | `""` (feature off) | directory holding the full-book print PDFs; must NOT be inside `MEDIA_ROOT` |
| `PARODY_WEB_PRINT_CACHE` | `<print root>/.cache` | where sliced section PDFs are cached; must be under the print root when X-Accel is used |
| `PARODY_WEB_PRINT_XACCEL` | `""` (Django streams) | nginx `internal` location mapped to the print root |
| `PARODY_WEB_PUBLIC_BOOK_PDF` | `True` | may the public download the whole book as one PDF; set `False` for any book that gates a section (or override the policy's `can_download_book_pdf` per book) |
| `PARODY_WEB_VERIFY_PRINT_BYTES` | `True` | serve, slice and archive a print PDF (and a translated twin) only while its sha256 is the one its artifact (or sidecar) records — so the minutes between a deploy replacing the files and importing their artifacts serve no PDFs rather than wrong pages; hashed once per file version |
| `PARODY_WEB_READALOUD_CACHE` | `""` (feature off) | directory holding generated read-along audio; required to generate or serve it unless a bucket is set |
| `PARODY_WEB_READALOUD_BUCKET` | `""` (uses the cache directory) | S3 bucket holding generated audio; the endpoint redirects to a presigned URL and S3 answers Range natively |
| `PARODY_WEB_READALOUD_PREFIX` | `"readalong/"` | key prefix inside that bucket |
| `PARODY_WEB_READALOUD_REGION` | `AWS_S3_REGION_NAME`, else `us-west-2` | region of that bucket |
| `PARODY_WEB_READALOUD_URL_EXPIRE` | `3600` | seconds a minted audio URL stays valid |
| `PARODY_WEB_READALOUD_SSE` | `AWS_S3_SSE` if set | `ServerSideEncryption` applied on upload |
| `PARODY_WEB_READALOUD_SRE` | `""` (uses the packaged copy) | path to a `speak.mjs` whose npm dependencies resolve; required for spoken maths |
