# B 线实现报告（独立 library/index 引擎）

分支：`local/engine`（基于 ZotPilot v0.5.3，commit f1210cf + 本工作区新增文件）。
模型主导：`gpt-6.1-sol`（Codex CLI）；收尾修复与验证：Claude Code。

## 交付内容

```
src/zotpilot/engine/
├── __init__.py        # 延迟导出（import 不做 I/O）
├── types.py           # DocumentRef / ChunkRecord / IndexPlan / IndexReport / VerifyReport
├── source.py          # ZoteroSource：WAL 快照、typeName 过滤、附件候选回退、诊断
├── extract.py         # PDF 走上游 extractor；EPUB 用 PyMuPDF 逐页文本
├── chunk.py           # 上游 Chunker 适配
├── embed.py           # 净化、批量/维度校验、本地端点代理隔离
├── store.py           # VectorIndex：临时只读副本 + 写入路径 + verify
├── pipeline.py        # plan/index/verify/reconcile 编排
├── query.py           # Retriever 门面
├── compat.py          # build_engine / index_compat
├── cli.py             # python -m zotpilot.engine ...
└── __main__.py
tests/engine/          # 52 个测试
docs/ENGINE.md         # 接口、安全不变量、接线说明
```

## 关键设计

- **WAL 可见性**：`auto` 模式在 `-wal` 非空时复制 `zotero.sqlite`/`-wal`/`-shm`，
  对副本 `PRAGMA wal_checkpoint(TRUNCATE)` 后只读打开；`storage/` 指向真实目录。
- **类型过滤**：按 `itemTypes.typeName` 排除 `note`/`annotation`，保留 `attachment`/`document`。
- **附件选择**：排除 `deletedItems`；同一父条目按 `linkMode`（0 优先）+ `itemID DESC`
  排序，选第一个文件存在的候选；全部缺失时保留条目并标记 `missing_file`。
- **删除保护**：缺文件条目进入 `protected`；空/异常小快照、指定单篇、存在失败时拒绝 reconcile；
  删除前重新 verify，`dry_run` 不写。
- **格式兼容**：Chroma collection `chunks`、metadata 键、`config_hash.txt` 与上游一致；
  `pdf_hash` 复刻上游「前 64 KiB SHA-256」。

## 验证

- `PYTHONUTF8=1 PYTHONPATH=src python -m pytest tests/engine -q -p no:cacheprovider --no-cov`
  → **57 passed**（2026-12-10）。
- 首轮 gpt-6.1-sol 测试暴露并已修复：
  1. `source.py` checkpoint 连接未关闭，Windows 上 `TemporaryDirectory.cleanup()` 报
     `WinError 32`；已显式 `copy.close()` 并启用 `ignore_cleanup_errors=True`。
  2. `store.py` 只读副本的 `src/dest` 连接同样未关闭；已显式关闭。
  3. `pipeline.file_fingerprint` 原为全文件哈希，与上游 `pdf_hash` 不兼容，会把现有
     848 篇全部判为已变更；已改为前 64 KiB。
  4. `test_plan_and_index_use_same_snapshot` 在 rollback-journal 模式下读事务锁住测试写入；
     测试改为 Zotero 实际的 WAL 模式。

## gpt-6.1-sol 代码审查发现与修复

审查在 52 个测试全绿之外额外构造了并发/失败场景，发现并已修复：

1. **P1 未获取跨进程索引租约**：已改为非 dry-run 写入前获取上游同一个
   `IndexLease`（`<chroma父目录>/index_lease.json`），`finally` 释放；新增
   `test_active_index_lease_blocks_second_writer`。
2. **P1 多批替换中断后可能被误判为 current**：新增 `engine_index_state.json` 完成标记，
   写入前记 `__pending__`、全部 upsert 与 stale 删除成功后才写 fingerprint；
   `get_document_meta` 对 pending 返回不可跳过的占位 hash。
3. **P1 孤儿删除缺少 25% 质量闸门**：按现有索引的 **document 数**（而非 chunk 数）计算，
   超过 `MASS_DELETE_FRACTION_FLOOR` 时拒绝；`allow_mass_delete=True` 才允许绕过。
4. **P2 存储文本未净化代理字符**：`store.replace_document` 在 upsert 前递归净化
   documents/metadatas 中的 `\ud800-\udfff`；新增回归测试。
5. **P2 丢失 BetterBibTeX citation key**：`ZoteroSource` 只读加载
   `better-bibtex.sqlite`，把 `citation_key` 写入 document metadata；新增测试。

## 未完成 / 接线说明

- 未默认修改上游 `Indexer`/MCP 工具；`compat.index_compat` 已就绪，建议通过
  `ZOTPILOT_ENGINE=1` feature flag 接线（见 `docs/ENGINE.md`）。
- 未在生产 Chroma/Zotero 上执行写入；仅完成合成库测试。
- `citation_key` 已从 BetterBibTeX 读取；`journal_quartile` 仍未填充（本机现有索引该字段为空）。
- EPUB 仅保留文本，图片/表格丢弃。
