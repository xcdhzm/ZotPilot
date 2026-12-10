# ZotPilot Engine (独立库/索引层)

`src/zotpilot/engine/` 是 v0.5.3 fork 上新增的独立引擎：把「Zotero 读取 → 附件选择 → 抽取 →
分块 → 嵌入 → Chroma 存储 → 校验/清理」做成可测试的接口。**上游 MCP 工具层未改动**，
引擎通过 `compat.py` 选择性接入。

## 模块

| 模块 | 职责 |
|---|---|
| `source.py` | `ZoteroSource`：WAL 感知的稳定快照；按 `itemTypes.typeName` 过滤；附件候选回退；诊断 |
| `extract.py` | PDF 走上游 `extract_document`；EPUB 用 PyMuPDF 逐页取文本 |
| `chunk.py` | 包装上游 `Chunker`，统一 `ChunkRecord` |
| `embed.py` | 包装现有 embedder：代理字符净化、批量/维度校验、本地端点隔离 |
| `store.py` | `VectorIndex`：只读临时副本 + 写入路径；`verify` 分类 missing/orphaned/protected |
| `pipeline.py` | `IndexPipeline`：快照 → plan → index → verify → 受保护的 reconcile |
| `query.py` | 检索门面（`Retriever` + 上下文扩展） |
| `compat.py` | `build_engine` / `index_compat`，供未来 `Indexer` 接线 |
| `cli.py` | `python -m zotpilot.engine diagnose\|plan\|index\|verify\|search` |

## 安全不变量

1. **不使用 `immutable=1` 读取带 WAL 的库**。`auto` 模式总是复制
   `zotero.sqlite`/`-wal`/`-shm` 到临时目录（即使 WAL 为空，避免 Zotero 独占锁/
   写入窗口），对副本 checkpoint 后再只读打开；
   `storage/` 始终指向真实目录，不复制附件。
2. **类型过滤按 `typeName`**：排除 `note`/`annotation`，保留 `attachment`/`document`。
3. **附件选择**：排除 `deletedItems`；同一父条目按 `linkMode`（0 优先）与 `itemID DESC`
   排序，选第一个**文件存在**的候选；全部缺失时保留条目并标记 `missing_file`，不静默丢弃。
4. **删除保护**：索引中存在、快照中仍存在的「缺文件」条目进入 `protected`，永不删除；
   空/异常小快照、指定单篇、存在失败时一律拒绝 reconcile。
5. **写入前先完成抽取与嵌入**：`replace_document` 先在内存准备全部 chunk，再 upsert；
   嵌入失败不会破坏旧数据。
6. **索引格式兼容**：collection 名 `chunks`、metadata 键、`config_hash.txt` 与上游一致；
   `pdf_hash` 复刻上游的 **前 64 KiB SHA-256**，避免把现有 848 篇全部判为已变更。

## CLI

```bash
# 只读诊断
python -m zotpilot.engine diagnose --data-dir F:/zoteroData

# 计划（不写索引）
python -m zotpilot.engine plan --data-dir F:/zoteroData --chroma-dir F:/zotpilot-data/chroma --dry-run

# 索引（显式指定索引目录；默认不要指向生产目录除非确认）
python -m zotpilot.engine index --data-dir F:/zoteroData --chroma-dir <dir> --config <config.json>

# 校验：快照可索引集合 vs Chroma doc_ids
python -m zotpilot.engine verify --data-dir F:/zoteroData --chroma-dir <dir>

# 检索
python -m zotpilot.engine search --chroma-dir <dir> --config <config.json> "query" --top-k 5
```

所有命令输出单个 JSON（UTF-8）；失败返回非 0。CLI **不会**自动发现用户的全局 config，
必须显式 `--config`/`--data-dir`/`--chroma-dir`。

## 与上游接线（后续步骤）

`compat.index_compat(config, **kwargs)` 已提供参数兼容层：
- `force_reindex` → `force`
- `item_key` → `item_keys`
- `progress_sink` → `progress`

建议在 `Indexer.index_all` 增加 feature flag（默认关闭）：

```python
if os.environ.get("ZOTPILOT_ENGINE") == "1":
    from .engine.compat import index_compat
    return index_compat(self.config, force_reindex=force_reindex, item_key=item_key,
                        item_keys=item_keys, dry_run=False, progress_sink=progress_sink).to_dict()
```

在完成生产索引的只读 `verify` 对照前，不建议默认启用。

## 已知限制

- EPUB 只保留文本，图片/表格丢弃（与 `epub_to_pdf.py` 的取舍一致）。
- `journal_quartile` 未从 SCImago 填充；本机索引中该字段当前为空（`citation_key` 已从 BBT 读取）。
- 索引只读校验会复制整个 Chroma 目录到临时目录，磁盘占用与索引大小相同。
- `ZoteroSource` 的直接只读路径会持有 SQLite 读事务；Zotero 使用 WAL，读写可并发。
