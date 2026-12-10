# 独立 library/index 引擎规格（B 线）

本仓库是 ZotPilot v0.5.3 的 worktree（分支 `local/engine`）。目标：新增一个**独立、可测试**的
库与索引引擎 `src/zotpilot/engine/`，把「Zotero 读取 → 附件选择 → 抽取 → 分块 → 嵌入 → 存储 →
校验」做成清晰接口；**保留上游 MCP 工具层不动**，后续通过适配器接入。

## 环境与约束

- Windows 11，Python 3.14，依赖已装。
- 测试：`PYTHONPATH=src python -m pytest <files> -q -p no:cacheprovider --no-cov`
- **不要**读写 `F:\zoteroData`、`F:\zotpilot-data`；所有测试用 `tmp_path`。
- 不要改 `src/zotpilot/tools/`、`connector/`、`cli.py` 的现有行为。
- 新包不得引入新第三方依赖；复用现有 `chromadb`、`pymupdf`、`httpx`、`fastmcp` 等。
- 索引格式必须与上游兼容：Chroma collection 名 `chunks`，metadata 键沿用 `vector_store.py`，
  嵌入维度/配置哈希沿用 `config.py`。不要另起一套 schema。

## 目标架构

```
src/zotpilot/engine/
├── __init__.py          # 公开 API
├── types.py             # DocumentRef, IndexPlan, IndexReport, VerifyReport
├── source.py            # ZoteroSource：快照、类型过滤、附件选择、诊断
├── extract.py           # DocumentExtractor：PDF / EPUB → 上游 ExtractedDocument
├── chunk.py             # 包装上游 Chunker，统一 chunk 元数据
├── embed.py             # 包装现有 embedder，输入净化 + 本地端点代理隔离
├── store.py             # VectorIndex：包装上游 VectorStore，doc_ids/verify/delete
├── pipeline.py          # IndexPipeline：plan → index → verify → 受保护的 reconcile
├── query.py             # 检索门面（供未来工具层调用）
├── compat.py            # 给现有 indexer/tools 的适配函数（不接线）
└── cli.py               # python -m zotpilot.engine diagnose|plan|index|verify|search
```

## P0 接口与不变量

### 1. `source.py` — ZoteroSource

```python
class ZoteroSource:
    def __init__(self, data_dir: Path, library_id: int = 1, *,
                 storage_dir: Path | None = None,
                 read_mode: str = "auto") -> None: ...
    def __enter__(self) -> "ZoteroSource": ...
    def __exit__(self, *exc) -> None: ...
    def iter_documents(self) -> list[DocumentRef]: ...
    def indexable_doc_ids(self) -> set[str]: ...
    def diagnose(self) -> dict: ...
```

不变量：
- **绝不**用 `immutable=1` 读取带 `-wal` 的库。`read_mode="auto"` 时：
  - 若 `zotero.sqlite-wal` 存在且非空 → 复制 `zotero.sqlite`/`-wal`/`-shm` 到临时目录，
    对副本 `PRAGMA wal_checkpoint(TRUNCATE)`，再用 `mode=ro` 打开副本；
  - 否则用 `mode=ro` 直接打开（仍不加 `immutable`）。
- `storage_dir` 指向真实 `storage/`；快照只复制数据库，不复制附件。
- 类型过滤按 `itemTypes.typeName`：排除 `note`、`annotation`；**保留** `attachment`、`document`
  及所有普通条目类型。
- 附件选择：
  - 只考虑 `contentType IN ('application/pdf','application/epub+zip')`；
  - 排除 `deletedItems` 中的附件和父条目；
  - 同一父条目的多个候选按 `linkMode`（0 优先，其次 1、2）和 `itemID DESC` 排序；
  - 选择**第一个文件存在**的候选；都不存在时仍返回该条目，`pdf_path=None`、
    `reason="missing_file"`，供上层保护/诊断，不得静默丢弃。
- `iter_documents()` 返回 `DocumentRef`（doc_id=item_key、title、year、content_type、
  attachment_key、path、exists、reason、item_type）。
- `diagnose()` 返回：`total_items`、`with_file`、`missing_file`、`non_pdf_only`、
  `deleted_attachments_skipped`、`wal_visible_rows` 等计数。

### 2. `extract.py` — DocumentExtractor

```python
class DocumentExtractor:
    def extract(self, doc: DocumentRef) -> ExtractedDocument: ...
```
- PDF：调用上游 `zotpilot.pdf.extractor.extract_document`（原参数透传）。
- EPUB：用 PyMuPDF 打开 EPUB，逐页 `get_text()`；或先用 PyMuPDF Story 转临时 PDF 再走 PDF 路径。
  输出必须能映射为上游 `ExtractedDocument`（pages/text/tables/figures 可为空列表）。
- 临时文件用 `tempfile.TemporaryDirectory()`，退出即清理。

### 3. `chunk.py` — chunking

- 包装上游 `zotpilot.pdf.chunker.Chunker`；统一产出 `ChunkRecord`：
  `doc_id, chunk_index, text, section, page_num, chunk_type, metadata`。
- 章节分类复用上游 `section_classifier`。

### 4. `embed.py` — embeddings

- 通过 `zotpilot.config` / `zotpilot.embeddings` 现有 provider 创建 embedder。
- 包装 `embed_texts`：先做孤立代理字符净化（`\ud800-\udfff` → U+FFFD），再分批。
- 本地 base_url（localhost/127.0.0.1/::1）必须绕过代理（`trust_env=False` 或等价）。

### 5. `store.py` — VectorIndex

- 包装上游 `VectorStore`，collection 名与 metadata 不变。
- 提供 `doc_ids() -> set[str]`、`delete_documents(ids)`、`count()`、`verify(expected_ids, protected_ids)`。
- `verify()` 返回：
  - `missing`：应索引但未索引；
  - `orphaned`：索引中但快照中不存在；
  - `protected`：索引中、快照中仍存在但文件缺失（**不得删除**）；
  - `ok`：三者关系满足 `missing == ∅` 且 `orphaned == ∅`。

### 6. `pipeline.py` — IndexPipeline

```python
class IndexPipeline:
    def __init__(self, source: ZoteroSource, extractor, chunker, embedder, store): ...
    def plan(self, *, item_keys=None, force=False, dry_run=True) -> IndexPlan: ...
    def index(self, *, item_keys=None, force=False, dry_run=False,
              progress=None) -> IndexReport: ...
    def verify(self) -> VerifyReport: ...
```

硬性安全规则：
- `plan()` 与 `index()` 使用**同一个** `ZoteroSource` 快照；快照失败直接抛错，不进入删除路径。
- reconcile 只删除「索引中存在、快照中不存在、且不在 protected」的 doc_id。
- 若 `indexable_doc_ids()` 为空或明显异常（< 快照总数的 10%），拒绝任何删除。
- 任何删除前必须调用 `verify()` 并记录 `before/after` 计数；`dry_run=True` 只报告不写。
- 支持 `force` 重索引单篇；默认增量跳过已索引且文件未变化的条目。
- 进度回调 `progress(event: str, **payload)`，与上游 progress jsonl 字段兼容（至少
  `item_key/title/status/phase`）。

### 7. `cli.py`

```
python -m zotpilot.engine diagnose --data-dir <dir>
python -m zotpilot.engine plan --data-dir <dir> [--dry-run]
python -m zotpilot.engine index --data-dir <dir> [--item-key K] [--force] [--dry-run]
python -m zotpilot.engine verify --data-dir <dir> --chroma-dir <dir>
python -m zotpilot.engine search --chroma-dir <dir> "query" --top-k 5
```
- 所有命令默认只读；`index` 才写 Chroma。
- 输出 JSON（UTF-8），失败 exit code ≠ 0。

## P0 测试（必须）

`tests/engine/` 下新增，全部用 `tmp_path`：

1. `test_source_types.py`：合成 Zotero schema（`itemTypes`、`items`、`itemAttachments`、
   `deletedItems`、`fields`、`itemData`、`itemDataValues`、`creators`、`itemCreators`、
   `tags`、`itemTags`、`collections`、`collectionItems`）。
   - note/annotation 排除；attachment/document/journalArticle 保留。
2. `test_source_attachments.py`：
   - 回收站里的新附件不遮蔽有效旧附件；
   - 新附件文件缺失时选存在的旧附件；
   - 全部缺失 → `exists=False`、`reason="missing_file"`，条目仍返回。
3. `test_source_wal.py`：WAL 中未 checkpoint 的新条目在 `read_mode="auto"` 下可见；
   在 `read_mode="immutable"` 下不可见（若平台差异导致不可测，明确 skip 并说明）。
4. `test_pipeline_safety.py`：
   - 索引中有 doc X、快照中 X 仍存在但文件缺失 → 不删，归入 protected；
   - X 真正不存在 → 删除；
   - 空快照 → 拒绝删除；
   - `dry_run=True` 不产生写入。
5. `test_epub_extract.py`：合成最小 EPUB，抽取正文非空。
6. `test_verify.py`：missing/orphaned/protected 三类分类正确。

## P1 适配与文档

- `compat.py` 提供：
  - `build_engine(config) -> IndexPipeline`；
  - `index_compat(config, **kwargs) -> IndexReport`（内部使用 engine，不改现有 `Indexer`）。
- `docs/ENGINE.md`：接口说明、与上游 `indexer.py` 的映射、后续接线步骤。
- 不修改现有 `tools/`；如果必须改，只允许加 import 和 feature flag，默认关闭。

## 完成标准

- P0 全部实现，`tests/engine/` 全绿。
- `PYTHONPATH=src python -m pytest -q -p no:cacheprovider --no-cov` 除上游环境性失败外全绿。
- `python -m ruff check src/zotpilot/engine tests/engine` 无告警。
- 交付 `docs/ENGINE.md`，说明哪些能力已覆盖、哪些仍是上游实现、如何接线。
