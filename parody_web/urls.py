from django.urls import path

from . import variants, views

app_name = "parody_web"

urlpatterns = [
    path("", views.index, name="index"),
    path("sitemap.xml", views.sitemap_xml, name="sitemap"),
    path("robots.txt", views.robots_txt, name="robots"),
    path("errata/", views.errata, name="errata"),
    # The reader's variant choice (analysis language ...), saved by POST.
    path("variant/", variants.set_variant, name="set_variant"),
    # Editions are selected by a ?ed=<id> query string (not a path prefix), so a
    # section keeps ONE stable URL across editions — the query just picks the
    # variant. No ?ed= serves the default (latest) edition. This keeps the short
    # codes printed in the book (and the QR codes that point at them) resolving
    # to steady URLs regardless of which edition is current.
    path("go/", views.go_code, name="go"),
    # /systems/<version>/ — the per-edition specific-parts catalog. "systems" is
    # a reserved first segment (like "errata"/"go"); listed before the bare
    # <chapter>/ patterns so it wins.
    path("systems/<str:version>/", views.systems, name="systems"),
    # /index/ — the subject index built from the .index spans (reserved segment).
    path("index/", views.book_index, name="book_index"),
    # /search/ — "search inside" (snippet results + buy CTA).
    path("search/", views.search, name="search"),
    # /pdf/ — the whole book as one PDF (reserved segment). Gated by the access
    # policy: print PDFs are never served off disk by nginx, because that tree
    # has no auth and the PDF holds the full text of gated sections.
    path("pdf/", views.book_pdf, name="book_pdf"),
    # /pdf/<lang>/ — the book's translated twin (parody twin), and the English
    # and twin side by side. Gated like /pdf/; before the bare section pattern,
    # which would otherwise read them as chapter "pdf", section "<lang>".
    path("pdf/<str:language>/", views.book_twin_pdf, name="book_twin_pdf"),
    path("pdf/<str:language>/side-by-side/", views.book_twin_sbs, name="book_twin_sbs"),
    # /tables.json — every data-entry table this reader has filled in, book-wide
    # (reserved segment, like "pdf" and "index").
    path("tables.json", views.tables_export, name="tables_export"),
    # One exercise's worked solution, gated by the access policy. <str:> not
    # <slug:> because exercise ids carry a colon ("exe:z3-agent"). Listed before
    # the bare section pattern so the reserved "solutions" segment reads first.
    path("<slug:chapter_slug>/<slug:section_slug>/solutions/<str:exercise_id>/",
         views.solution_detail, name="solution"),
    # Full-window PDF reader. Longer path first so it wins over the download.
    path("<slug:chapter_slug>/<slug:section_slug>/pdf/view/",
         views.section_pdf_view, name="section_pdf_view"),
    # This section's pages from the print PDF. Before the bare section pattern
    # so the reserved "pdf" segment reads first.
    path("<slug:chapter_slug>/<slug:section_slug>/pdf/", views.section_pdf,
         name="section_pdf"),
    # This section's pages of a translated twin, and side by side with the
    # English. After pdf/view/, so "view" is never read as a language.
    path("<slug:chapter_slug>/<slug:section_slug>/pdf/<str:language>/",
         views.section_twin_pdf, name="section_twin_pdf"),
    path("<slug:chapter_slug>/<slug:section_slug>/pdf/<str:language>/side-by-side/",
         views.section_twin_sbs, name="section_twin_sbs"),
    # The twin page beside each English page, one for one: what the reader
    # shows next to the English it is annotating.
    path("<slug:chapter_slug>/<slug:section_slug>/pdf/<str:language>/paired/",
         views.section_twin_paired, name="section_twin_paired"),
    # One data-entry table's saved values, as JSON. Before the bare section
    # pattern so the reserved "table" segment reads first.
    path("<slug:chapter_slug>/<slug:section_slug>/table/<str:table_id>.json",
         views.table_export, name="table_export"),
    path("<slug:chapter_slug>/<slug:section_slug>/", views.section_detail,
         name="section"),
    # Chapter landing page (lead-in + contents). A code with a trailing slash
    # (e.g. /q9/) also lands here; chapter_detail falls back to code resolution.
    path("<slug:chapter_slug>/", views.chapter_detail, name="chapter"),
    # Short codes printed in the book: /q9 (no trailing slash, so the QR stays
    # tiny) → 302 to the canonical page. Last so the reserved/known patterns win.
    path("<str:code>", views.code_redirect, name="code"),
]
