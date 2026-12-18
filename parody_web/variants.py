"""Reader-selectable variants: which option of each dimension a reader sees.

A book may declare dimensions the reader chooses (first: `analysis`, MATLAB or
Python). Section html carries every option, in elements classed
`<dimension>-<option>`; the page hides all but the chosen one with CSS keyed on
`<html data-variant-<dimension>="<option>">`. Nothing is removed from the
page, so print, search and the one-artifact-for-everyone rule are untouched.

The choice, first valid of:

1. `?<dimension>=<option>` in the url (and it is remembered),
2. the cookie `parody_variant_<dimension>`,
3. for a signed-in reader, the host's store (`PARODY_WEB_VARIANT_STORE`),
4. the book's declared default.

Every value is checked against the options the book declares. A cookie or
query value is never echoed into html: the page gets the *declared* key.

    PARODY_WEB_VARIANT_STORE = "core.variants.store"
    # an object with get(user, dimension) -> str | None
    #             and set(user, dimension, option) -> None

Same seam as PARODY_WEB_AVATAR: a store that raises at call time is treated as
absent rather than taking the page down.
"""

import re

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.http import HttpResponse, HttpResponseBadRequest
from django.urls import reverse
from django.utils.cache import patch_vary_headers
from django.utils.module_loading import import_string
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
    value = getattr(book, "variants", None)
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
    options = _options(book, dimension)
    default = _declared(book)[dimension].get("default")
    if default in options:
        return default
    return next(iter(options), "")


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
        candidates = (
            request.GET.get(dimension),
            request.COOKIES.get(cookie_name(dimension)),
        )
        choice = next((c for c in candidates if _valid(book, dimension, c)), None)
        if choice is None:
            stored = _store_get(request, dimension)
            if _valid(book, dimension, stored):
                choice = stored
                from_store.add(dimension)
            else:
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


def finish(request, response, book):
    """What a view does last for a book with variants."""
    if _declared(book):
        remember_query(request, response, book)
        # a choice that came from the account, for a browser with no cookie yet
        choices = reader_choices(request, book)
        for dimension in getattr(request, "_parody_variant_from_store", ()):
            if dimension not in response.cookies:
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


def for_reader(html, book, choices):
    """`html` with every id inside an unselected option moved to data-variant-id.

    Both options carry the same ids (a figure in each), and the hidden copy must
    not take the anchor. Balanced scan over the element's own tag name; markup
    that does not balance comes back unchanged.
    """
    unselected = _unselected_classes(book, choices)
    if not html or not unselected:
        return html

    def rename(chunk):
        return _ANY_TAG.sub(lambda m: _rename_id(m.group(0)), chunk)

    out, pos = [], 0
    while True:
        found = None
        for opening in _OPENING.finditer(html, pos):
            classes = (opening.group(2) or opening.group(3) or "").split()
            if unselected.intersection(classes):
                found = opening
                break
        if found is None:
            out.append(html[pos:])
            break
        name = found.group(1).lower()
        depth, cursor = 1, found.end()
        while depth:
            tag = _TAG.search(html, cursor)
            if tag is None:
                return html
            cursor = tag.end()
            if tag.group(2).lower() == name:
                depth += -1 if tag.group(1) else 1
        out.append(html[pos:found.start()])
        out.append(rename(html[found.start():cursor]))
        pos = cursor
    return "".join(out)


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
