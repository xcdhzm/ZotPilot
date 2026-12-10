import pytest

from zotpilot.engine import ZoteroSource


@pytest.mark.parametrize("deleted,exists", [(True, True), (False, False)])
def test_new_bad_attachment_does_not_hide_existing(library, deleted, exists):
    owner = library.item("PAPER")
    library.attachment("OLD", owner)
    library.attachment("NEW", owner, deleted=deleted, exists=exists)
    with ZoteroSource(library.root) as source:
        doc, = source.iter_documents()
        assert doc.attachment_key == "OLD"
        assert doc.exists
        assert source.diagnose()["deleted_attachments_skipped"] == int(deleted)


def test_missing_file_keeps_owner(library):
    owner = library.item("PAPER")
    library.attachment("OLD", owner, exists=False)
    library.attachment("NEW", owner, exists=False)
    with ZoteroSource(library.root) as source:
        doc, = source.iter_documents()
        assert not doc.exists and doc.pdf_path is None
        assert doc.reason == "missing_file" and doc.attachment_key == "NEW"
        assert source.indexable_doc_ids() == {"PAPER"}
        assert source.diagnose()["missing_file"] == 1


def test_link_mode_priority_then_newest(library):
    owner = library.item("PAPER")
    library.attachment("IMPORTED_OLD", owner, mode=0)
    library.attachment("URL", owner, mode=1)
    library.attachment("IMPORTED_NEW", owner, mode=0)
    with ZoteroSource(library.root) as source:
        assert source.iter_documents()[0].attachment_key == "IMPORTED_NEW"


def test_deleted_parent_and_deleted_only_attachment(library):
    owner = library.item("DELETED", deleted=True)
    library.attachment("PDF", owner)
    other = library.item("KEPT")
    library.attachment("TRASH", other, deleted=True)
    with ZoteroSource(library.root) as source:
        doc, = source.iter_documents()
        assert doc.doc_id == "KEPT" and doc.reason == "no_attachment"
        assert source.diagnose()["deleted_attachments_skipped"] == 2


def test_absolute_linked_file_and_epub(library, tmp_path):
    linked = tmp_path / "linked.pdf"
    linked.write_bytes(b"pdf")
    owner = library.item("PAPER")
    library.attachment("LINK", owner, mode=2, path=str(linked))
    epub = library.item("BOOK", 4)
    library.attachment("EPUB", epub, content_type="application/epub+zip", path="storage:book.epub")
    with ZoteroSource(library.root) as source:
        docs = source.iter_documents()
        assert all(d.exists for d in docs)
        assert docs[0].path == linked
        assert docs[1].content_type == "application/epub+zip"


def test_relative_linked_path_not_guessed(library):
    owner = library.item("PAPER")
    library.attachment("LINK", owner, mode=2, path="attachments:paper.pdf")
    with ZoteroSource(library.root) as source:
        assert source.iter_documents()[0].reason == "missing_file"
