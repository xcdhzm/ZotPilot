import sqlite3
from types import SimpleNamespace

import pytest


class Library:
    def __init__(self, root):
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(root / "zotero.sqlite")
        self.conn.executescript("""
            CREATE TABLE itemTypes(itemTypeID INTEGER PRIMARY KEY, typeName TEXT);
            INSERT INTO itemTypes VALUES (1,'note'),(2,'annotation'),(3,'attachment'),
                                         (4,'document'),(5,'journalArticle');
            CREATE TABLE items(itemID INTEGER PRIMARY KEY, key TEXT, itemTypeID INTEGER, libraryID INTEGER);
            CREATE TABLE itemAttachments(itemID INTEGER PRIMARY KEY, parentItemID INTEGER,
                                         contentType TEXT, linkMode INTEGER, path TEXT);
            CREATE TABLE deletedItems(itemID INTEGER PRIMARY KEY);
            CREATE TABLE fields(fieldID INTEGER PRIMARY KEY, fieldName TEXT);
            INSERT INTO fields VALUES (1,'title'),(2,'date'),(3,'publicationTitle'),(4,'DOI');
            CREATE TABLE itemData(itemID INTEGER, fieldID INTEGER, valueID INTEGER);
            CREATE TABLE itemDataValues(valueID INTEGER PRIMARY KEY, value TEXT);
            CREATE TABLE creators(creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT);
            CREATE TABLE itemCreators(itemID INTEGER, creatorID INTEGER, orderIndex INTEGER);
            CREATE TABLE tags(tagID INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE itemTags(itemID INTEGER, tagID INTEGER);
            CREATE TABLE collections(collectionID INTEGER PRIMARY KEY, collectionName TEXT);
            CREATE TABLE collectionItems(collectionID INTEGER, itemID INTEGER);
        """)
        self.conn.commit()

    def item(self, key, kind=5, *, library=1, deleted=False):
        cursor = self.conn.execute("INSERT INTO items(key,itemTypeID,libraryID) VALUES (?,?,?)",
                                   (key, kind, library))
        item_id = cursor.lastrowid
        self.field(item_id, 1, f"Title {key}")
        if deleted:
            self.conn.execute("INSERT INTO deletedItems VALUES (?)", (item_id,))
        self.conn.commit()
        return item_id

    def field(self, item_id, field_id, value):
        cursor = self.conn.execute("INSERT INTO itemDataValues(value) VALUES (?)", (value,))
        self.conn.execute("INSERT INTO itemData VALUES (?,?,?)", (item_id, field_id, cursor.lastrowid))
        self.conn.commit()

    def attachment(self, key, parent=None, *, exists=True, deleted=False, mode=0,
                   content_type="application/pdf", path="storage:paper.pdf", library=1):
        item_id = self.item(key, 3, library=library, deleted=deleted)
        self.conn.execute("INSERT INTO itemAttachments VALUES (?,?,?,?,?)",
                          (item_id, parent, content_type, mode, path))
        self.conn.commit()
        if exists and path and path.startswith("storage:"):
            target = self.root / "storage" / key / path[len("storage:"):]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"synthetic attachment")
        return item_id


@pytest.fixture
def library(tmp_path):
    lib = Library(tmp_path / "library")
    yield lib
    lib.conn.close()


class FakeEmbedder:
    dimensions = 4

    def __init__(self):
        self.calls = []
        self.error = None

    def embed(self, texts, task_type="RETRIEVAL_DOCUMENT"):
        self.calls.append((texts, task_type))
        if self.error:
            raise self.error
        return [[1.0, 0.5, 0.25, float(len(text) % 7) / 7] for text in texts]

    def embed_query(self, query):
        return self.embed([query], "RETRIEVAL_QUERY")[0]


@pytest.fixture
def embedder(tmp_path):
    from zotpilot.engine.embed import EngineEmbedder

    return EngineEmbedder(FakeEmbedder())


@pytest.fixture
def config(tmp_path):
    return SimpleNamespace(
        zotero_data_dir=tmp_path / "library", chroma_db_path=tmp_path / "chroma",
        embedding_provider="openai-compatible", embedding_model="test", embedding_dimensions=4,
        embedding_base_url="http://127.0.0.1:11434/v1", embedding_api_key=None,
        embedding_timeout=1.0, embedding_max_retries=1, chunk_size=100, chunk_overlap=10,
        ocr_language="eng", vision_enabled=False, vision_provider="anthropic", vision_model="",
        dashscope_embedding_endpoint="compatible",
    )
