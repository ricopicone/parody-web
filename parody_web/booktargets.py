"""The book's cross-reference targets, as flat rows.

`numbering.number_artifact` already computes a label and a url for every
figure, table, equation, section and so on; `import_artifact` used to throw the
map away. This module turns what `number_artifact` captured per section
(`section_targets`) into rows a host app can store and search: one row per
target, keyed so a key is stable across editions and unique within one.

Keys: a chapter is its hash; a section is `Section.key` (its hash, else
"<chapter slug>/<section slug>"); anything inside a section is
"<section key>#<anchor id>". Ids repeat across sections ("summary", heading
auto-ids), which is why the section key is part of every inner key.

Never collected: solution items (their pages are gated per reader) and items
inside `.staff-only` blocks. Draft items are collected but flagged; whoever
stores them decides what to do with the flag.
"""
import html as _html
import re
import unicodedata

from django.db.models import Q

from .models import Book, BookTarget, Section
from .staffonly import strip_staff_only

#: Rows whose key is longer than this are skipped; the host's column is bounded.
MAX_KEY = 200
#: A title is cut to this many characters, ellipsis included.
TITLE_MAX = 80

# Not `data-id="..."`: a hyphen is a non-word character, so `\b` would match.
_ID_RE = re.compile(r'(?<![\w-])id="([^"]*)"')
_TAG_RE = re.compile(r"<[^>]+>")
_MARKUP_RE = re.compile(r"`|\\[()\[\]]")
_FIGNUM_RE = re.compile(r'<span class="fignum">.*?</span>\s*', re.S)
_FIGCAP_RE = re.compile(r"<figcaption\b[^>]*>(.*?)</figcaption>", re.S)
_CAPTION_RE = re.compile(r"<caption\b[^>]*>(.*?)</caption>", re.S)
_DATA_CAPTION_RE = re.compile(r'\bdata-caption="([^"]*)"')
_FIGURE_TAG_RE = re.compile(r"<(/?)figure\b[^>]*>")


# Spans whose content is TeX: raw-LaTeX code spans, $$..$$, $..$, \(..\), \[..\].
# A $..$ span follows pandoc's tex_math_dollars rule: the opening $ is followed
# by a non-space, and the first $ after it closes the span only if a non-space
# (or an escaped character) is right before it and no digit right after it;
# otherwise that opening $ starts no math ("The $35 Pi and the $4 Pico").
_TEX_SPAN_RE = re.compile(
    r"`([^`]*)`\{=latex\}|(?<!\\)\$\$(.+?)(?<!\\)\$\$"
    r"|(?<!\\)\$(?!\s)((?:\\.|[^$\\])*(?:\\.|[^$\\\s]))\$(?!\d)"
    r"|\\\((.+?)\\\)|\\\[(.+?)\\\]",
    re.S)
_MATRIX_RE = re.compile(r"\\begin\{[bp]?matrix\}(.*?)\\end\{[bp]?matrix\}", re.S)
_STRUCT_RE = re.compile(r"\\(frac|sqrt|overline)(?![A-Za-z])")
_LEFT_RIGHT_RE = re.compile(
    r"\\(?:left|right)(?![A-Za-z])\s*([\x01\x02]|\\\||\\[A-Za-z]+|[()\[\]|.])\s*")
_BARE_BREAK_RE = re.compile(r"\s*\\\\\s*")
_SKIP_RE = re.compile(r"\\!")
_OPEN_BRACE, _CLOSE_BRACE = "\x01", "\x02"
# Put before what \frac, \sqrt or \overline become, so a command right before
# them ends there ("\omega\frac{a}{b}" is ωa/b, not "omegaa/b"); _detex drops it.
_END_CMD = "\x04"
# An argument with no braces: a control word (\alpha), a control symbol, or
# a lone backslash at the end.
_CONTROL_RE = re.compile(r"\\(?:[A-Za-z]+|.)?", re.S)
_CMD_ARG_RE = re.compile(r"\\[A-Za-z]+\{([^{}]*)\}")
_CMD_RE = re.compile(r"\\([A-Za-z]+)")
_ESCAPED_RE = re.compile(r"\\([%_&#])")
_SPACING_RE = re.compile(r"\\(?:quad|qquad)(?![A-Za-z])|\\[,;: ]")
_SCRIPT_RE = re.compile(r"([\^_])(?:\{([^{}]*)\}|([0-9]))")
_SYMBOLS = {
    "times": "×", "cdot": "·", "circ": "∘", "pm": "±", "le": "≤", "leq": "≤",
    "ge": "≥", "geq": "≥", "neq": "≠", "approx": "≈", "infty": "∞",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "ldots": "…", "dots": "…",
}
_SYMBOLS.update(zip(
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi "
    "pi rho sigma tau upsilon phi chi psi omega".split(),
    "αβγδεζηθικλμνξπρστυφχψω"))
_SYMBOLS.update(zip(
    "Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split(),
    "ΓΔΘΛΞΠΣΥΦΨΩ"))
_SYMBOLS.update(langle="\u27e8", rangle="\u27e9", lfloor="\u230a",
                rfloor="\u230b", lceil="\u2308", rceil="\u2309")
# Braces go in as the escaped-brace placeholders: _inner drops bare braces.
_SYMBOLS.update(vert="|", lvert="|", rvert="|", Vert="\u2016", lVert="\u2016",
                rVert="\u2016", lbrace=_OPEN_BRACE, rbrace=_CLOSE_BRACE)
_SYMBOLS.update(varepsilon="ε", vartheta="ϑ", varphi="φ", varrho="ϱ",
                varsigma="ς", varpi="ϖ")
_SUPERSCRIPT = dict(zip("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ"))
_SUBSCRIPT = dict(zip("0123456789+-=()aehijklmnoprstuvx",
                      "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ"))


def _script(mo):
    table = _SUPERSCRIPT if mo.group(1) == "^" else _SUBSCRIPT
    arg = mo.group(2) if mo.group(2) is not None else mo.group(3)
    if arg and all(c in table for c in arg):
        return "".join(table[c] for c in arg)
    return mo.group(0)


def _matrix(mo):
    rows = [r.split("&") for r in mo.group(1).split("\\\\") if r.strip()]
    return "[" + "; ".join(" ".join(c.strip() for c in r) for r in rows) + "]"


def _delimiter(mo):
    """The delimiter after \\left or \\right: a command is cleaned like any other; "." is no delimiter."""
    d = mo.group(1)
    if d[0] == "\\" and d[1:].isalpha():
        return _SYMBOLS.get(d[1:], d[1:])
    return {".": "", "\\|": "\u2016"}.get(d, d)


def _brace_arg(text, i):
    """The argument starting at or after `i`: (contents, index after it), a
    balanced {..} group, a control word (\\alpha) or else one character; None
    when there is none."""
    while i < len(text) and text[i] == " ":
        i += 1
    if i >= len(text):
        return None
    if text[i] == "\\":
        mo = _CONTROL_RE.match(text, i)
        return mo.group(0), mo.end()
    if text[i] != "{":
        return text[i], i + 1
    depth = 0
    for j in range(i, len(text)):
        depth += {"{": 1, "}": -1}.get(text[j], 0)
        if depth == 0:
            return text[i + 1:j], j + 1
    return None


def _grouped(s):
    """`s`, in parentheses when it is more than one term (a fraction is)."""
    return f"({s})" if re.search(r"[ +\-\u2212\u00b7\u00d7/]", s) else s


def _structure(text):
    """\\frac, \\sqrt and \\overline, whose arguments are balanced groups."""
    out, pos = [], 0
    while True:
        mo = _STRUCT_RE.search(text, pos)
        if not mo:
            return "".join(out) + text[pos:]
        name = mo.group(1)
        args, i = [], mo.end()
        for _ in range(2 if name == "frac" else 1):
            got = _brace_arg(text, i)
            if got is None:
                break
            args.append(_inner(got[0]))
            i = got[1]
        if len(args) != (2 if name == "frac" else 1):
            out.append(text[pos:mo.end()])
            pos = mo.end()
            continue
        if name == "frac":
            rep = f"{_grouped(args[0])}/{_grouped(args[1])}"
        elif name == "sqrt":
            rep = "\u221a" + _grouped(args[0])
        else:
            rep = "".join(c if c == _END_CMD else c + "\u0305" for c in args[0])
        out.append(text[pos:mo.start()] + _END_CMD + rep)
        pos = i


def _inner(text):
    text = _MATRIX_RE.sub(_matrix, text)
    text = _structure(text)
    text = re.sub(r"\^(?:\{\\circ\}|\\circ(?![A-Za-z]))", "\u00b0", text)
    prev = None
    while prev != text:  # nested wrappers
        prev, text = text, _CMD_ARG_RE.sub(r"\1", text)
    text = _LEFT_RIGHT_RE.sub(_delimiter, text)
    text = _BARE_BREAK_RE.sub("; ", text).strip()
    text = _SKIP_RE.sub("", text)
    text = _SPACING_RE.sub(" ", text)
    text = _ESCAPED_RE.sub(r"\1", text)
    text = _CMD_RE.sub(lambda m: _SYMBOLS.get(m.group(1), m.group(1)), text)
    text = _SCRIPT_RE.sub(_script, text)
    return text.replace("{", "").replace("}", "")


def _detex(text):
    """TeX commands in a title turned into plain text: Greek letters and
    symbols as Unicode, wrapper commands (\\text{..}) reduced to their
    argument, \\frac, \\sqrt and \\overline spelled out, simple scripts as
    Unicode super/subscripts."""
    text = text.replace("\\{", _OPEN_BRACE).replace("\\}", _CLOSE_BRACE)
    text = _inner(text).replace(_END_CMD, "")
    return text.replace(_OPEN_BRACE, "{").replace(_CLOSE_BRACE, "}")


def _plain(text, cut=True):
    """Tags stripped, entities unescaped, whitespace collapsed, and (by
    default) cut to TITLE_MAX characters at a word boundary with an ellipsis."""
    text = _html.unescape(_TAG_RE.sub("", text or ""))
    text = text.replace("\u2060", "").replace("\\$", "\x03")
    # TeX is cleaned only inside math and raw-LaTeX spans; code and prose
    # keep their text as typed.
    text = _TEX_SPAN_RE.sub(
        lambda m: _detex(next(g for g in m.groups() if g is not None)), text)
    # Remaining Markdown backticks and math delimiters read as noise in a
    # label; keep what they wrap.
    text = _MARKUP_RE.sub("", text).replace("\x03", "$")
    text = " ".join(text.split())
    if cut and len(text) >= TITLE_MAX:
        end = TITLE_MAX - 1
        # A cut must not leave a letter without the marks that followed it.
        while end > 0 and unicodedata.combining(text[end]):
            end -= 1
        head = text[:end]
        text = (head.rsplit(" ", 1)[0] if " " in head else head) + "…"
    return text


def _open_tag(html, anchor_id):
    """The opening tag carrying id="anchor_id": (name, tag text, end offset),
    or None."""
    for mo in re.finditer(r"<([a-zA-Z][\w-]*)\b[^>]*>", html or ""):
        idm = _ID_RE.search(mo.group(0))
        if idm and idm.group(1) == anchor_id:
            return mo.group(1).lower(), mo.group(0), mo.end()
    return None


def _figure_body(html, start):
    """The text from `start` to the </figure> that closes the figure opened
    just before it. A subfigures block nests <figure> panels, so count."""
    depth = 1
    for mo in _FIGURE_TAG_RE.finditer(html, start):
        depth += -1 if mo.group(1) else 1
        if depth == 0:
            return html[start:mo.start()]
    return html[start:]


def caption_for(html, anchor_id):
    """The plain caption of the figure, table or listing with this id, without
    its "Figure 4.2:" number prefix; "" when there is none (an equation, an
    unknown id)."""
    found = _open_tag(html, anchor_id)
    if not found:
        return ""
    name, tag, end = found
    dm = _DATA_CAPTION_RE.search(tag)
    if dm:
        return _plain(dm.group(1))
    if name == "figure":
        caps = _FIGCAP_RE.findall(_figure_body(html, end))
        # An outer subfigures block captions the whole; its figcaption is last.
        return _plain(_FIGNUM_RE.sub("", caps[-1])) if caps else ""
    if name == "table":
        close = html.find("</table>", end)
        cm = _CAPTION_RE.search(html[end:close if close >= 0 else len(html)])
        return _plain(_FIGNUM_RE.sub("", cm.group(1))) if cm else ""
    return ""


def staff_only_ids(html):
    """The ids in `html` that vanish once `.staff-only` blocks are stripped."""
    if not html:
        return set()
    return set(_ID_RE.findall(html)) - set(_ID_RE.findall(strip_staff_only(html)))


def _guess_kind(anchor_id, label):
    if anchor_id.startswith(("al:", "alg:")):
        return "algorithm"
    if anchor_id.startswith("lst:"):
        return "listing"
    if (label or "").startswith("Item "):
        return "item"
    return "other"


def collect_targets(data, targets, section_targets):
    """Rows for every collectable target, in book order: a chapter, then each of
    its sections (the section row first, then its inner targets by where their
    id appears in the section html; ids not in the html go last).

    `targets` is `number_artifact`'s return value and `section_targets` what it
    filled in. Each row has: key, code, kind, label, title, url, chapter_slug,
    section_slug, position, draft."""
    rows = []
    seen = set()

    def add(**row):
        if row["key"] in seen or len(row["key"]) > MAX_KEY:
            return
        seen.add(row["key"])
        row["position"] = len(rows)
        rows.append(row)

    for ch in data.get("chapters", []):
        chash = ch.get("hash")
        entry = targets.get(chash) if chash else None
        if entry and entry.get("url") is not None:
            add(key=chash, code=chash, kind="chapter", label=entry["label"],
                title=_plain(ch.get("title", "")), url=entry["url"],
                chapter_slug=ch["slug"], section_slug="",
                draft=bool(ch.get("draft")))
        for sec in ch.get("sections", []):
            skey = sec.get("hash") or f"{ch['slug']}/{sec['slug']}"
            html = sec.get("html") or ""
            hidden = staff_only_ids(html)
            anchors = sec.get("anchors", [])
            done = set()
            section_row = None
            inner = []   # (html offset, registration index, row)
            for entry in section_targets.get((ch["slug"], sec["slug"]), {}).values():
                # One entry is registered under its id and its hash.
                if id(entry) in done:
                    continue
                done.add(id(entry))
                url = entry.get("url")
                if url is None or "/solutions/" in url:
                    continue
                draft = bool(entry.get("draft") or sec.get("draft"))
                base, _, frag = url.partition("#")
                if not frag:
                    section_row = dict(
                        key=skey, code=sec.get("hash") or "", kind="section",
                        label=entry["label"], title=_plain(sec.get("title", "")),
                        url=url, chapter_slug=ch["slug"],
                        section_slug=sec["slug"], draft=draft)
                    continue
                if frag in hidden:
                    continue
                anchor = next((a for a in anchors
                               if a.get("id") == frag and not a.get("solution")),
                              None)
                if anchor:
                    kind = anchor.get("type") or _guess_kind(frag, entry["label"])
                    code = anchor.get("hash") or ""
                    title = (_plain(anchor["title"]) if anchor.get("title")
                             else caption_for(html, frag))
                else:
                    kind = _guess_kind(frag, entry["label"])
                    code = ""
                    title = caption_for(html, frag)
                offset = html.find(f'id="{frag}"')
                inner.append((offset if offset >= 0 else len(html) + 1,
                              len(inner),
                              dict(key=f"{skey}#{frag}", code=code, kind=kind,
                                   label=entry["label"], title=title, url=url,
                                   chapter_slug=ch["slug"],
                                   section_slug=sec["slug"], draft=draft)))
            # Registration order is not document order (headings, floats and
            # equations register in separate passes; a replaced key keeps its
            # old dict slot), so order the inner rows by the page itself.
            if section_row:
                add(**section_row)
            for _, _, row in sorted(inner, key=lambda t: t[:2]):
                add(**row)
    return rows


def store_targets(book, rows):
    """Replace `book`'s stored targets with `rows` (from `collect_targets`);
    returns how many were stored. Each row is linked to its Section by
    (chapter_slug, section_slug) within the book; a chapter row has none."""
    sections = {(s.chapter.slug, s.slug): s for s in
                Section.objects.filter(book=book).select_related("chapter")}
    BookTarget.objects.filter(book=book).delete()
    BookTarget.objects.bulk_create([
        BookTarget(
            book=book, key=r["key"], code=r["code"], kind=r["kind"],
            label=r["label"][:200], title=r["title"][:200], url=r["url"][:500],
            position=r["position"], draft=r["draft"],
            section=sections.get((r["chapter_slug"], r["section_slug"])))
        for r in rows])
    return len(rows)


# ---- Lookups: what a host app calls to render, search and match references.

_TOKEN_RE = re.compile(r"[^\W\d_]+|\d[\d.]*")
_NUMBER_RE = re.compile(r"\d[\d.]*[a-z]?")
_WORD_RE = re.compile(r"[^\W\d_]+")


#: The Book columns a lookup needs. A Book row carries about 127 KB of JSON
#: (metadata, videos, apocrypha, parts, errata); loading it once per matching
#: target made a picker search take most of a second.
BOOK_FIELDS = ("slug", "edition_id", "edition_title", "edition_default",
               "edition_order", "draft", "title")
_TARGET_FIELDS = ("book", "section", "key", "code", "kind", "label", "title",
                  "url", "position", "draft")


def _target_qs():
    """BookTargets with their Book joined, both loaded lean. No Section join:
    nothing reads `target.section`, and a Section row carries the page html."""
    return BookTarget.objects.select_related("book").only(
        *_TARGET_FIELDS, *(f"book__{f}" for f in BOOK_FIELDS))


def _slug(book_slug):
    from . import books
    return book_slug or books.resolve_slug(None)


def released_editions(book_slug=None):
    """The book's released (non-draft) editions, in `edition_order`."""
    return list(Book.objects.only(*BOOK_FIELDS)
                .filter(slug=_slug(book_slug), draft=False)
                .order_by("edition_order"))


def edition_name(book):
    """The short name of an edition: the text in the last parentheses of its
    title ("First edition (myRIO)" -> "myRIO"), else the title, else the id."""
    title = book.edition_title or ""
    found = re.findall(r"\(([^()]*)\)", title)
    if found and found[-1].strip():
        return found[-1].strip()
    return title or book.edition_id


def resolve(key, edition=None, book_slug=None):
    """The BookTarget for `key` in `edition` (default edition when None), with
    `book` loaded (only the columns `BOOK_FIELDS` names). When that edition is unreleased or lacks the
    key, the newest released edition that has it. Drafts never resolve."""
    slug = _slug(book_slug)
    base = (_target_qs()
            .filter(key=key, draft=False, book__slug=slug, book__draft=False))
    if edition is None:
        hit = base.filter(book__edition_default=True).first()
    else:
        hit = base.filter(book__edition_id=edition).first()
    if hit:
        return hit
    return base.order_by("-book__edition_order").first()


def search(query, limit=8, book_slug=None):
    """Targets matching `query`, best first, at most `limit`.

    A query is an optional leading word ("fig", "sec", "bode") and an optional
    number ("4.2"); "fig4.2" gives both. The word must start a word of the
    label or title, the number must start the label's number. Ranked: default
    edition, exact number, word in the label, newer edition last, book order.
    """
    tokens = _TOKEN_RE.findall((query or "").lower())
    word = tokens[0] if tokens and _WORD_RE.fullmatch(tokens[0]) else ""
    num = next((t.rstrip(".") for t in tokens if t[0].isdigit()), "")
    if not word and not num:
        return []
    qs = (_target_qs()
          .filter(draft=False, book__slug=_slug(book_slug), book__draft=False))
    if word:
        qs = qs.filter(Q(label__icontains=word) | Q(title__icontains=word))
    if num:
        qs = qs.filter(label__icontains=num)
    ranked = []
    for t in qs:
        label = t.label.lower()
        number = (_NUMBER_RE.search(label) or [""])[0]
        if num and not number.startswith(num):
            continue
        in_label = in_title = False
        if word:
            in_label = any(w.startswith(word) for w in _WORD_RE.findall(label))
            in_title = any(w.startswith(word)
                           for w in _WORD_RE.findall(t.title.lower()))
            if not (in_label or in_title):
                continue
        exact = bool(num) and number.rstrip(".") == num
        ranked.append(((not t.book.edition_default, not exact,
                        bool(word) and not in_label, t.book.edition_order,
                        t.position), t))
    ranked.sort(key=lambda r: r[0])
    return [t for _, t in ranked[:max(limit, 0)]]


def targets_in(section):
    """The keys of `section`'s stored rows (drafts left out), in book order."""
    return list(BookTarget.objects.filter(section=section, draft=False)
                .values_list("key", flat=True))


def key_for_url(path, query="", fragment="", book_slug=None):
    """(key, edition_id) for a pasted book URL, or None.

    "/<chapter>/<section>/" is that section (in the `ed` edition, else the
    default one); a fragment naming one of its stored targets narrows the key to
    it. "/<code>" is the row with that printed code in the newest released
    edition that has it. Solution pages and anything else give None."""
    from urllib.parse import parse_qs
    slug = _slug(book_slug)
    segs = [s for s in (path or "").split("/") if s]
    if len(segs) == 1:
        code = segs[0].lower()
        hit = (_target_qs()
               .filter(code__iexact=code, draft=False, book__slug=slug,
                       book__draft=False)
               .order_by("-book__edition_order").first())
        return (hit.key, hit.book.edition_id) if hit else None
    if len(segs) != 2:
        return None
    ed = (parse_qs(query or "").get("ed") or [""])[0]
    editions = Book.objects.only(*BOOK_FIELDS).filter(slug=slug, draft=False)
    book = (editions.filter(edition_id=ed).first() if ed
            else editions.filter(edition_default=True).first())
    if not book:
        return None
    sec = (Section.objects.filter(book=book, chapter__slug=segs[0],
                                  slug=segs[1], draft=False)
           .select_related("chapter")
           .only("book", "slug", "hash", "chapter__slug").first())
    if not sec:
        return None
    if fragment:
        inner = f"{sec.key}#{fragment}"
        if BookTarget.objects.filter(book=book, key=inner, draft=False).exists():
            return inner, book.edition_id
    return sec.key, book.edition_id
