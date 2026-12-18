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


def _declared(book):
    value = getattr(book, "variants", None)
    return value if isinstance(value, dict) else {}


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
    """{dimension: option} for this reader, every value one the book declares."""
    choices = {}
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
            choice = stored if _valid(book, dimension, stored) else _default(book, dimension)
        choices[dimension] = choice
    return choices


def _set_cookie(response, dimension, option):
    response.set_cookie(cookie_name(dimension), option, max_age=COOKIE_MAX_AGE,
                        path="/", samesite="Lax")


def remember_query(request, response, book):
    """Make `?<dimension>=<option>` stick: a cookie, and the host's store."""
    for dimension in _declared(book):
        asked = request.GET.get(dimension)
        if _valid(book, dimension, asked):
            _set_cookie(response, dimension, asked)
            _store_set(request, dimension, asked)


def finish(request, response, book):
    """What a view does last for a book with variants."""
    if _declared(book):
        remember_query(request, response, book)
        patch_vary_headers(response, ["Cookie"])
    return response


# --- markup -------------------------------------------------------------

_TAG = re.compile(r"<(/?)(div|span)\b[^>]*>", re.I)
_OPENING = re.compile(r'<(div|span)\b[^>]*?\bclass\s*=\s*(?:"([^"]*)"|\'([^\']*)\')[^>]*>', re.I)
_ANY_TAG = re.compile(r"<[^>]+>")
_ID = re.compile(r'(?<![-\w:])id(\s*=\s*["\'])', re.I)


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
        return _ANY_TAG.sub(lambda m: _ID.sub(r"data-variant-id\1", m.group(0)), chunk)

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
        "variant_choices": choices,
        "variant_switches": switches,
        "variant_css": css,
        "variant_save_url": (reverse("parody_web:set_variant")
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
    _set_cookie(response, dimension, option)
    _store_set(request, dimension, option)
    return response
