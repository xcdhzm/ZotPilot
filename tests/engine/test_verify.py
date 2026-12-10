from zotpilot.engine import VectorIndex


def test_classification_and_json(tmp_path):
    class Backend:
        def get_indexed_doc_ids(self):
            return {"PRESENT", "MISSING_FILE", "ORPHAN"}

    store = VectorIndex(tmp_path, backend=Backend())
    report = store.verify({"PRESENT", "MISSING_FILE", "NOT_INDEXED"}, {"MISSING_FILE", "UNINDEXED_MISSING"})
    assert report.missing == {"NOT_INDEXED"}
    assert report.orphaned == {"ORPHAN"}
    assert report.protected == {"MISSING_FILE"}
    assert report.to_dict()["ok"] is False
    assert not report.ok
    assert store.verify({"PRESENT"}, {"MISSING_FILE", "ORPHAN"}).ok


def test_absent_index_read_does_not_create_directory(tmp_path):
    target = tmp_path / "absent"
    with VectorIndex(target, read_only=True) as store:
        assert store.count() == 0 and store.doc_ids() == set()
        assert store.verify({"NEW"}).missing == {"NEW"}
    assert not target.exists()
