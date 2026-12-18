"""Reader-selectable variants: which option of each dimension a reader sees.

A book may declare dimensions the reader chooses (first: `analysis`, MATLAB or
Python). Section html carries every option, in elements classed
`<dimension>-<option>`; the page hides all but the chosen one with CSS keyed on
`<html data-variant-<dimension>="<option>">`. Nothing is removed from the
page, so print, search and the one-artifact-for-everyone rule are untouched.

The choice, first valid of:

1. `?<dimension>=<option>` in the url (and it is remembered),
2. for a signed-in reader, the host's store (`PARODY_WEB_VARIANT_STORE`),
3. the cookie `parody_variant_<dimension>`,
4. the book's declared default.

A signed-in reader's account outranks the device: the cookie on a borrowed or
old browser must not override what they chose on their account. The cookie is
then rewritten to the account's choice. A reader who is not signed in has only
the query and the cookie.

Every value is checked against the options the book declares. A cookie or
query value is never echoed into html: the page gets the *declared* key.

    PARODY_WEB_VARIANT_STORE = "core.variants.store"
    # an object with get(user, dimension) -> str | None
    #             and set(user, dimension, option) -> None

Same seam as PARODY_WEB_AVATAR: a store that raises at call time is treated as
absent rather than taking the page down.
"""

import re
from html import unescape

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse, HttpResponseBadRequest
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.html import escape, strip_tags
from django.utils.module_loading import import_string
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_POST

COOKIE_PREFIX = "parody_variant_"
COOKIE_MAX_AGE = 365 * 24 * 3600


def cookie_name(dimension):
    return COOKIE_PREFIX + dimension


def get_store():
    """The configured store object, or None."""
    path = getattr(settings, "PARODY_WEB_VARIANT_STORE", "")
    if not path:
        return None
    try:
        return import_string(path)
    except ImportError as exc:
        raise ImproperlyConfigured(
            f"PARODY_WEB_VARIANT_STORE = {path!r} could not be imported: {exc}"
        ) from exc


# A name that may appear in an attribute name or a CSS selector. Book data is
# trusted, not vetted: the chrome skips anything else rather than escape it.
_SAFE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")


def _declared(book):
    """The book's dimensions whose names are safe in html, css and a class."""
    return _safe_dimensions(getattr(book, "variants", None))


def _safe_dimensions(value):
    """`_declared` for a declaration itself (an artifact's `variants`)."""
    if not isinstance(value, dict):
        return {}
    out = {}
    for name, spec in value.items():
        options = spec.get("options") if isinstance(spec, dict) else None
        if (isinstance(name, str) and _SAFE_NAME.match(name)
                and isinstance(options, dict)
                and all(isinstance(k, str) and _SAFE_NAME.match(k)
                        for k in options)):
            out[name] = spec
    return out


def _options(book, dimension):
    spec = _declared(book).get(dimension)
    options = spec.get("options") if isinstance(spec, dict) else None
    return options if isinstance(options, dict) else {}


def _valid(book, dimension, value):
    return isinstance(value, str) and value in _options(book, dimension)


def _default(book, dimension):
    return _default_of(_declared(book)[dimension])


def _default_of(spec):
    """A declared dimension's default option: the one print sets."""
    options = spec.get("options") or {}
    default = spec.get("default")
    if default in options:
        return default
    return next(iter(options), "")


def option_classes(book):
    """The class of every option the book declares ("analysis-python", …)."""
    return {f"{d}-{o}" for d in _declared(book) for o in _options(book, d)}


def _signed_in(request):
    return bool(getattr(getattr(request, "user", None), "is_authenticated", False))


def _store_get(request, dimension):
    store = get_store()
    if store is None or not _signed_in(request):
        return None
    try:
        return store.get(request.user, dimension)
    except Exception:  # noqa: BLE001
        return None


def _store_set(request, dimension, option):
    store = get_store()
    if store is None or not _signed_in(request):
        return
    try:
        store.set(request.user, dimension, option)
    except Exception:  # noqa: BLE001
        pass


def reader_choices(request, book):
    """{dimension: option} for this reader, every value one the book declares.

    Worked out once per request: the view's html and the page's switch must
    agree, and the host's store is asked at most once a dimension.
    """
    cached = getattr(request, "_parody_variant_choices", None)
    if cached is not None and cached[0] == book.pk:
        return cached[1]
    choices, from_store = {}, set()
    for dimension in _declared(book):
        if not _options(book, dimension):
            continue
        choice = request.GET.get(dimension)
        if not _valid(book, dimension, choice):
            # asked only when the url does not decide, and None when the
            # reader is not signed in
            stored = _store_get(request, dimension)
            if _valid(book, dimension, stored):
                choice = stored
                from_store.add(dimension)
            else:
                choice = request.COOKIES.get(cookie_name(dimension))
                if not _valid(book, dimension, choice):
                    choice = _default(book, dimension)
        choices[dimension] = choice
    request._parody_variant_choices = (book.pk, choices)
    request._parody_variant_from_store = from_store
    return choices


def _set_cookie(response, dimension, option, secure=False):
    response.set_cookie(cookie_name(dimension), option, max_age=COOKIE_MAX_AGE,
                        path="/", samesite="Lax",
                        secure=secure)


def remember_query(request, response, book):
    """Make `?<dimension>=<option>` stick: a cookie, and the host's store."""
    for dimension in _declared(book):
        asked = request.GET.get(dimension)
        if _valid(book, dimension, asked):
            _set_cookie(response, dimension, asked, request.is_secure())
            _store_set(request, dimension, asked)


def carry_query(request, book, url):
    """`url` with this request's valid `?<dimension>=<option>` added.

    A redirect (a printed short code, the "go to a code" box) must not drop
    the reader's choice on the way: an instructor shares `/2q?analysis=python`
    and means the Python page. Only declared, valid values are carried; they
    go into the query, before any #fragment.
    """
    asked = [f"{d}={request.GET[d]}" for d in _declared(book)
             if _valid(book, d, request.GET.get(d))]
    if not asked:
        return url
    base, hash_mark, fragment = url.partition("#")
    joint = "" if base.endswith(("?", "&")) else ("&" if "?" in base else "?")
    return base + joint + "&".join(asked) + hash_mark + fragment


def finish(request, response, book):
    """What a view does last for a book with variants."""
    if _declared(book):
        remember_query(request, response, book)
        # a choice that came from the account, for a browser whose cookie
        # says something else or nothing yet
        choices = reader_choices(request, book)
        for dimension in getattr(request, "_parody_variant_from_store", ()):
            if (dimension not in response.cookies
                    and request.COOKIES.get(cookie_name(dimension))
                    != choices[dimension]):
                _set_cookie(response, dimension, choices[dimension],
                            request.is_secure())
        patch_vary_headers(response, ["Cookie"])
    return response


# --- markup -------------------------------------------------------------

# A tag body, quote-aware: a ">" inside an attribute value does not end it.
# A "<" never occurs inside a tag or a value (serializers write &lt;), so every
# piece stops at the next "<": an unterminated tag costs its own length, not the
# rest of the document, and a scan over many of them stays linear.
_PIECE = r"""(?:[^>"'<]|"[^"<]*"|'[^'<]*')"""
_BODY = _PIECE + "*"
_TAG = re.compile(rf"<(/?)(div|span)\b{_BODY}>", re.I)
_OPENING = re.compile(
    rf"""<(div|span)\b{_PIECE}*?(?<![-\w:])class\s*=\s*"""
    rf"""(?:"([^"<]*)"|'([^'<]*)'){_BODY}>""", re.I)
_ANY_TAG = re.compile(rf"<[A-Za-z]{_BODY}>")
# one attribute: name, then an optional quoted/bare value
_ATTR = re.compile(r"""([^\s"'=<>/]+)(\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]*))?""")


def _rename_id(tag):
    """`tag` with its own id attribute renamed, and nothing else touched."""
    head = re.match(r"<[A-Za-z][^\s/>]*", tag)
    rest = tag[head.end():]
    rest = _ATTR.sub(
        lambda m: ("data-variant-id" + (m.group(2) or ""))
        if m.group(1).lower() == "id" else m.group(0), rest)
    return head.group(0) + rest


def _unselected_classes(book, choices):
    return {f"{d}-{o}" for d in _declared(book) if d in choices
            for o in _options(book, d) if o != choices[d]}


def _element_end(html, opening):
    """Where the element `opening` (an _OPENING match) ends, just past its
    closing tag; None when it never closes. Balanced over its own tag name."""
    name = opening.group(1).lower()
    depth, cursor = 1, opening.end()
    while depth:
        tag = _TAG.search(html, cursor)
        if tag is None:
            return None
        cursor = tag.end()
        if tag.group(2).lower() == name:
            depth += -1 if tag.group(1) else 1
    return cursor


def _blocks(html, classes, nested=False):
    """[(start, end, matched classes)] of each div or span classed with one of
    `classes`, in document order; None when one of them does not balance.

    Without `nested`, an element inside one already found is not listed: the
    caller handles the outer one whole.
    """
    out, pos = [], 0
    for opening in _OPENING.finditer(html):
        if opening.start() < pos:
            continue
        found = classes.intersection(
            (opening.group(2) or opening.group(3) or "").split())
        if not found:
            continue
        end = _element_end(html, opening)
        if end is None:
            return None
        out.append((opening.start(), end, found))
        if not nested:
            pos = end
    return out


def for_reader(html, book, choices):
    """`html` with every id inside an unselected option moved to data-variant-id.

    Both options carry the same ids (a figure in each), and the hidden copy must
    not take the anchor. Balanced scan over the element's own tag name; markup
    that does not balance comes back unchanged.
    """
    unselected = _unselected_classes(book, choices)
    if not html or not unselected:
        return html
    blocks = _blocks(html, unselected)
    if blocks is None:
        return html
    out, pos = [], 0
    for start, end, _ in blocks:
        out.append(html[pos:start])
        out.append(_ANY_TAG.sub(lambda m: _rename_id(m.group(0)),
                                html[start:end]))
        pos = end
    out.append(html[pos:])
    return "".join(out)


def shown_only(html, book, choices=None):
    """`html` without the options a reader does not see: those not in
    `choices` or, with no choices given, those print does not set (every
    option but each dimension's default).

    For the text taken out of a page rather than shown in it, where CSS cannot
    hide anything: a meta description, a search snippet. Markup that does not
    balance comes back unchanged.
    """
    if choices is None:
        choices = {d: _default(book, d) for d in _declared(book)
                   if _options(book, d)}
    hidden = _unselected_classes(book, choices)
    if not html or not hidden:
        return html
    blocks = _blocks(html, hidden)
    if blocks is None:
        return html
    out, pos = [], 0
    for start, end, _ in blocks:
        out.append(html[pos:start])
        pos = end
    out.append(html[pos:])
    return "".join(out)


def heading_html(inner, keep):
    """A heading's inner html as safe html for a list of headings (the rail),
    keeping each option's own `<span class="<dimension>-<option>">`.

    A heading that names the tool in each option ("Using MATLAB" in one span,
    "Python" in the next, "to tune …") read "Using MATLABPython to tune …"
    once its tags were stripped. With the spans kept, the page's CSS shows the
    reader's option in the rail as it does in the heading, and the switch
    needs no script of its own for it. Every other tag is stripped and all
    text escaped; a kept span is rewritten bare, with its one class, which
    must be in `keep` (the book's option classes, names already checked).
    None when the heading has no such span: its plain text serves.
    """
    pieces, stack, pos = [], [], 0      # pieces: ("text"|"open"|"close", …)
    for tag in _TAG.finditer(inner or ""):
        if tag.group(2).lower() != "span":
            continue
        pieces.append(("text", inner[pos:tag.start()]))
        pos = tag.end()
        if tag.group(1):
            if stack and stack.pop():
                pieces.append(("close", ""))
            continue
        opening = _OPENING.match(tag.group(0))
        classes = (opening.group(2) or opening.group(3) or "").split() \
            if opening else []
        kept = sorted(keep.intersection(classes))
        stack.append(bool(kept))
        if kept:
            pieces.append(("open", kept[0]))
    if not any(kind == "open" for kind, _ in pieces):
        return None
    pieces.append(("text", inner[pos:]))
    pieces.extend(("close", "") for still_open in stack if still_open)
    pieces = [(kind, re.sub(r"\s+", " ", unescape(strip_tags(value)))
               if kind == "text" else value) for kind, value in pieces]
    # trim the heading's ends, which may sit inside a span
    words = [i for i, (kind, value) in enumerate(pieces)
             if kind == "text" and value.strip()]
    out = []
    for i, (kind, value) in enumerate(pieces):
        if kind == "open":
            out.append(f'<span class="{value}">')
        elif kind == "close":
            out.append("</span>")
        else:
            if not words or i <= words[0]:
                value = value.lstrip()
            if not words or i >= words[-1]:
                value = value.rstrip()
            out.append(escape(value))
    return mark_safe("".join(out))


def dimensions_in(html, book):
    """The declared dimensions `html` has an option of, in declared order."""
    found = set()
    for m in _OPENING.finditer(html or ""):
        found.update((m.group(2) or m.group(3) or "").split())
    return [d for d in _declared(book)
            if any(f"{d}-{o}" in found for o in _options(book, d))]


def option_blocks(html, declaration):
    """Every element of `html` classed as an option of a dimension the
    declaration (an artifact's `variants`) names, nested ones included:
    [(start, end, dimension, option, is default)] in document order.

    For numbering, which follows print: print sets each dimension's default
    option only. Empty when nothing is declared or the markup does not
    balance, and the html is then numbered as if it had no variants.
    """
    owner = {}
    for d, spec in _safe_dimensions(declaration).items():
        default = _default_of(spec)
        for o in spec["options"]:
            owner[f"{d}-{o}"] = (d, o, o == default)
    if not html or not owner:
        return []
    out = []
    for start, end, found in _blocks(html, set(owner), nested=True) or []:
        d, o, _ = owner[min(found)]
        # an element in two options of one dimension is in print if either is
        out.append((start, end, d, o, any(owner[c][2] for c in found)))
    return out


# --- page context -------------------------------------------------------

def page_context(request, book, sections_variants):
    """What the chrome needs: the choice, the switch, the hiding CSS."""
    from .views import _ed_query

    declared = _declared(book)
    choices = reader_choices(request, book)
    used = [d for d in dict.fromkeys(sections_variants or []) if d in choices]
    switches = [{
        "name": d,
        "label": declared[d].get("label", d),
        "options": [{"key": key, "label": label, "selected": key == choices[d]}
                    for key, label in _options(book, d).items()],
    } for d in used]
    css = "".join(
        f'html[data-variant-{d}="{o}"] .{d}-{p}{{display:none!important}}'
        for d in choices for o in _options(book, d) for p in _options(book, d)
        if p != o)
    return {
        # "ed=b&" on a non-default edition, so a switch link keeps the edition
        "variant_ed_param": (_ed_query(book)[1:] + "&") if _ed_query(book) else "",
        "variant_choices": choices,
        "variant_switches": switches,
        "variant_css": css,
        "variant_save_url": (reverse("parody_web:set_variant") + _ed_query(book)
                             if switches and _signed_in(request) else ""),
        "print_variant_labels": [
            _options(book, d)[_default(book, d)] for d in used],
    }


@require_POST
def set_variant(request):
    """Save the reader's choice: POST dimension and option."""
    from .views import _resolve_book

    book, _ = _resolve_book(request)
    dimension = request.POST.get("dimension", "")
    option = request.POST.get("option", "")
    if dimension not in _declared(book) or not _valid(book, dimension, option):
        return HttpResponseBadRequest("unknown dimension or option")
    response = HttpResponse(status=204)
    _set_cookie(response, dimension, option, request.is_secure())
    _store_set(request, dimension, option)
    return response
