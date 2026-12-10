import json
import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

from zotpilot.engine.cli import main
from zotpilot.engine.compat import build_engine, index_compat


def test_build_engine_is_lazy_and_compat_translates_options(tmp_path, config, embedder, monkeypatch):
    monkeypatch.setattr("zotpilot.engine.compat.build_embedder", lambda _: embedder)
    engine = build_engine(config)
    assert not config.chroma_db_path.exists() and not config.zotero_data_dir.exists()
    engine.close()
    fake = Mock()
    fake.__enter__ = Mock(return_value=fake)
    fake.__exit__ = Mock(return_value=False)
    monkeypatch.setattr("zotpilot.engine.compat.build_engine", lambda _: fake)
    sink = Mock()
    result = index_compat(config, item_key="PAPER", force_reindex=True, progress_sink=sink)
    assert result is fake.index.return_value
    fake.index.assert_called_once_with(item_keys=["PAPER"], force=True, progress=sink.emit)


def test_unsupported_adapter_options_explicit(tmp_path, config):
    with pytest.raises(TypeError, match="Unsupported"):
        index_compat(config, limit=10)
    with pytest.raises(ValueError):
        index_compat(config, item_key="A", item_keys=["B"])


def test_diagnose_verify_and_failed_command_json(library, tmp_path, capsys):
    parent = library.item("PAPER")
    library.attachment("A", parent)
    assert main(["diagnose", "--data-dir", str(library.root)]) == 0
    assert json.loads(capsys.readouterr().out)["with_file"] == 1
    index = tmp_path / "absent-index"
    assert main(["verify", "--data-dir", str(library.root), "--chroma-dir", str(index)]) == 1
    assert json.loads(capsys.readouterr().out)["missing"] == ["PAPER"]
    assert not index.exists()
    assert main(["diagnose", "--data-dir", str(tmp_path / "absent")]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "FileNotFoundError"


def test_plan_and_index_dry_run_have_no_writes(library, tmp_path, capsys):
    parent = library.item("PAPER")
    library.attachment("A", parent)
    for command in ("plan", "index"):
        assert main([command, "--data-dir", str(library.root), "--dry-run"]) in (0, 1)
        report = json.loads(capsys.readouterr().out)
        assert report["dry_run"] is True
    assert not (library.root / "chroma").exists()


def test_module_entrypoint_utf8_json(library, tmp_path):
    library.item("PAPER")
    result = subprocess.run([sys.executable, "-m", "zotpilot.engine", "diagnose", "--data-dir", str(library.root)],
                            env={**os.environ, "PYTHONIOENCODING": "utf-8"}, capture_output=True, text=True,
                            encoding="utf-8", timeout=30)
    assert result.returncode == 0 and json.loads(result.stdout)["total_items"] == 1
