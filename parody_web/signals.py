"""Signals parody-web sends so a host app can react to what it stored.

`book_imported` is sent when an edition's rows have changed: after
`import_artifact` has committed, and after `publish_edition` or
`unpublish_edition` has flipped the draft flag. Sent as
`book_imported.send(sender=Book, book=<Book>)`. A host that mirrors the book's
cross-reference targets (or anything derived from them) refreshes here; a
receiver can rely on the rows being committed.
"""
from django.dispatch import Signal

book_imported = Signal()
