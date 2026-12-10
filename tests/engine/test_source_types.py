from zotpilot.engine import ZoteroSource


def test_type_names_and_logical_owners(library):
    library.item("NOTE", 1)
    library.item("ANNOTATION", 2)
    document = library.item("DOCUMENT", 4)
    paper = library.item("PAPER", 5)
    library.attachment("CHILD", paper)
    library.attachment("STANDALONE")
    library.attachment("BOOK", document)
    library.item("TRASH", deleted=True)
    library.item("GROUP", library=2)
    with ZoteroSource(library.root) as source:
        docs = {d.doc_id: d for d in source.iter_documents()}
        assert set(docs) == {"DOCUMENT", "PAPER", "STANDALONE"}
        assert {d.item_type for d in docs.values()} == {"document", "journalArticle", "attachment"}
        assert source.indexable_doc_ids() == set(docs)


def test_metadata_and_diagnostics(library):
    paper = library.item("PAPER")
    library.field(paper, 2, "2024-06-01")
    library.field(paper, 3, "Journal")
    library.field(paper, 4, "10.1/example")
    library.conn.executescript(f"""
        INSERT INTO creators VALUES (1,'Jane','Smith');
        INSERT INTO itemCreators VALUES ({paper},1,0);
        INSERT INTO tags VALUES (1,'physics'); INSERT INTO itemTags VALUES ({paper},1);
        INSERT INTO collections VALUES (1,'Reading'); INSERT INTO collectionItems VALUES (1,{paper});
    """)
    library.conn.commit()
    library.attachment("PDF", paper)
    web = library.item("WEB")
    library.attachment("HTML", web, content_type="text/html")
    library.item("NOATTACHMENT")
    with ZoteroSource(library.root) as source:
        doc = source.iter_documents()[0]
        assert doc.year == 2024
        assert doc.metadata == {"authors": "Smith, J.", "publication": "Journal", "doi": "10.1/example",
                                "tags": "physics", "collections": "Reading", "citation_key": ""}
        stats = source.diagnose()
        assert stats["total_items"] == 3
        assert stats["with_file"] == stats["non_pdf_only"] == stats["no_attachment"] == 1


def test_better_bibtex_citation_key_is_carried(library):
    import sqlite3

    item = library.item("PAPER")
    library.attachment("PDF", item)
    conn = sqlite3.connect(library.root / "better-bibtex.sqlite")
    conn.executescript("""
        CREATE TABLE citationkey(itemKey TEXT, citationKey TEXT);
        INSERT INTO citationkey VALUES ('PAPER', 'Smith2024');
    """)
    conn.commit()
    conn.close()
    with ZoteroSource(library.root) as source:
        assert source.iter_documents()[0].metadata["citation_key"] == "Smith2024"


def test_storage_override_and_same_snapshot(library, tmp_path):
    import shutil

    item = library.item("PAPER")
    library.attachment("PDF", item)
    storage = tmp_path / "external-storage"
    shutil.copytree(library.root / "storage", storage)
    with ZoteroSource(library.root, storage_dir=storage) as source:
        before = source.iter_documents()
        library.item("LATER")
        assert source.iter_documents() == before
        assert before[0].path.is_relative_to(storage)
