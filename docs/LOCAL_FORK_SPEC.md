# 本地 Fork 加固规格（A 线）

本仓库是 `xunhe730/ZotPilot` v0.5.3（commit f1210cf，MIT）的本地 fork，分支 `local/ops-fixes`。
目标：把本机长期运行的补丁并入源码，并修复 9 个已定位的稳定性/正确性缺陷。**不要重写架构，做最小、可测试的修改。**

## 环境与约束

- Windows 11，Python 3.14，依赖已装在用户 site-packages。
- 跑测试：`PYTHONPATH=src python -m pytest <files> -q -p no:cacheprovider --no-cov`
- **绝对不要**读写生产数据：`F:\zoteroData`、`F:\zotpilot-data`、`C:\Users\ASUS\AppData\Roaming\zotpilot`。
  所有测试用 `tmp_path` 合成 SQLite/PDF/EPUB。
- 不要初始化 connector 子模块，不要改 `connector/`。
- 保持公开 API/工具名不变；不新增网络依赖。
- 每个修复必须有回归测试；测试要能在无网络、无 Zotero 的情况下跑。

## 已完成的补丁（不要回退）

`server.py` 的 `_redirect_pymupdf_messages()`、`vector_store.py` 的孤立代理字符净化与探测子进程
`stdin=DEVNULL`、`embeddings/openai_compat.py` 的孤立代理字符净化。

---

## P0-1 代理环境自愈

问题：`NO_PROXY` 含 `[::1]` 时 httpx 0.28 抛 `InvalidURL: Invalid port ':1]'`；本地嵌入端点被
HTTP(S)_PROXY 黑洞。

要求：
1. 新增 `src/zotpilot/netenv.py`：
   - `sanitize_proxy_env(env: dict[str,str] | None = None) -> dict[str,str]`：返回净化后的副本并写回 `os.environ`；
     - 从 `NO_PROXY`/`no_proxy` 中删除任何含 `[` 或 `]` 的条目（例如 `[::1]`），保留其余；
     - 确保 `localhost,127.0.0.1,::1` 在 `NO_PROXY` 中（去重、逗号分隔）。
   - `is_local_url(url: str) -> bool`：host 属于 `localhost`、`127.0.0.1`、`::1`。
2. `cli.py::main()` 与 `server.py::main()` 最开头调用 `sanitize_proxy_env()`。
3. `embeddings/openai_compat.py`：创建 `httpx.Client` 时，若 `is_local_url(self.base_url)` 则传
   `trust_env=False`，避免代理变量影响本地端点。
4. 测试 `tests/test_netenv.py`：含 `[::1]` 的 NO_PROXY 被清洗；已有 `localhost` 不重复；
   本地/远程 URL 判定正确。

## P0-2 itemTypeID 过滤按 typeName

问题：`itemTypeID NOT IN (1, 14)` 把本机的 `14=document` 误排除，却放行 `attachment(3)`；
本机实际 `1=annotation`，与注释 `1=note` 不符。

要求：
1. 在 `zotero_client.py` 中把所有「排除 note/annotation」的硬编码 `itemTypeID NOT IN (1, 14)`
   改为子查询：
   `itemTypeID NOT IN (SELECT itemTypeID FROM itemTypes WHERE typeName IN ('note','annotation'))`
   —— **必须保留 attachment(3) 与 document(14)**。
2. `NOTES_SQL` 的 `notes.itemTypeID = 1` 改为按 `typeName='note'` 查 `itemTypes`。
3. 全仓搜索确认没有残留的 `NOT IN (1, 14)`（`zotero_client.py` 约 14 处）。
4. 测试（合成 DB 含 `itemTypes` 表）：journalArticle、document、独立 attachment 均入选；
   note、annotation 不入选。

## P0-3 附件选择：排除回收站、优先真实存在的文件

问题：`pdfs` CTE 按 `itemID DESC` 取最新 PDF 附件，却不排除 `deletedItems`；回收站里更新的
重复附件会遮蔽有效附件，导致整条被判无 PDF。

要求：
1. `pdfs` CTE（`ITEMS_WITH_PDFS_SQL` 与 `SINGLE_ITEM_SQL` 各一处）增加：
   - `AND ia.itemID NOT IN (SELECT itemID FROM deletedItems)`
   - `AND items.itemID NOT IN (SELECT itemID FROM deletedItems)`（附件条目本身）
2. 由于 SQL 无法判断文件是否存在，改为「候选列表 + Python 选择」：
   - 新增 `PDF_CANDIDATES_SQL`（或等价查询）返回每个父条目的全部未删除 PDF/EPUB 候选，
     按 `linkMode`（0 优先，其次 1、2）与 `itemID DESC` 排序；
   - `_resolve_pdf_path` 之后，选择第一个**文件存在**的候选；若都不存在，保留第一个候选供诊断；
   - `get_all_items_with_pdfs()` 按 item_key 去重并挂上选中的附件。
3. 测试：父条目有「回收站里的新附件 + 有效旧附件」→ 选有效旧附件；
   「新附件文件缺失 + 旧附件存在」→ 选旧附件；「全部缺失」→ 返回该条目但路径不可用，
   交给 indexer 跳过并记录，而不是静默丢条目。

## P0-4 WAL 可见性

问题：`_sqlite_uri()` 固定 `?mode=ro&immutable=1`，SQLite 忽略 `-wal`，刚同步的条目不可见。

要求：
1. 新增 `src/zotpilot/zotero_snapshot.py`：
   - `class ZoteroSnapshot`（上下文管理器）：
     - 复制 `zotero.sqlite`、`zotero.sqlite-wal`、`zotero.sqlite-shm`（存在才复制）到
       `tempfile.mkdtemp(prefix="zotpilot-snap-")`；
     - 对副本用可写连接执行 `PRAGMA wal_checkpoint(TRUNCATE)` 后关闭；
     - 产出 `db_path`（副本）与 `storage_dir`（指向**真实** `storage/`，不复制大文件）；
     - `close()` 删除临时目录（Windows 下先关闭连接）。
2. `ZoteroClient.__init__(data_dir, library_id=1, storage_dir=None, read_mode="auto")`：
   - `storage_dir` 默认 `data_dir/"storage"`；附件解析用它而不是 `data_dir`；
   - `read_mode`：
     - `"immutable"`：旧行为（`mode=ro&immutable=1`）；
     - `"wal"`：`mode=ro`（不加 immutable），连接后 `PRAGMA query_only=ON`；
     - `"snapshot"`：使用 `ZoteroSnapshot`；
     - `"auto"`（默认）：若 `-wal` 存在且非空 → snapshot；否则 immutable。
   - `close()` 与 `__enter__/__exit__`；`ZoteroClient` 被多处直接实例化，保持向后兼容。
3. 测试：创建带 WAL 的合成 DB，在 WAL 中插入新条目且不 checkpoint；
   `read_mode="immutable"` 看不到，`"auto"`/`"snapshot"` 能看到；附件仍能从真实 storage 解析。

## P0-5 orphan 清理的硬保护

问题：同步窗口内附件 `parentItemID` 暂为 NULL，或回收站重复附件遮蔽，导致条目被当成孤儿删除
（历史上误删 3、9+7 篇）。

要求：
1. `index_authority.py::reconcile_orphaned_index_docs` 增加参数：
   - `protected_doc_ids: set[str] | None = None`：这些 doc 永不删除（Zotero 条目仍存在但文件缺失/
     不可解析的，应保护而不是删除）；
   - `snapshot_verified: bool = True`：若为 False，直接拒绝删除。
2. `indexer.py`：
   - `current_doc_ids` 与 `protected_doc_ids` 必须来自**同一个** `ZoteroClient` 快照读取；
   - `protected_doc_ids` = 在 DB 中仍存在（含已删除但仍在 items 表）但 PDF 无法解析的 item_key；
   - 收尾 reconcile 只在 `snapshot_verified=True` 时执行；
   - 删除前做第二次确认：逐个 orphan 查 `items` 表，若 item 仍存在则移入 protected，不删。
3. 新增 `tests/test_orphan_guard.py`：
   - 索引里有 doc X，DB 里 X 仍在但文件缺失 → 不删；
   - DB 里 X 真正不存在 → 只有 `force`/二次确认后才删；
   - 空读取 → 拒绝删除（沿用现有 mass-delete floor，但要有测试）。
4. 保持现有返回值字段兼容，只做加法（如 `protected_doc_ids`、`snapshot_verified`）。

## P1-6 EPUB 支持

问题：ZotPilot 只认 `application/pdf`。

要求：
1. 附件候选的 contentType 增加 `application/epub+zip`；`ZoteroItem` 增加 `content_type`
   字段（默认 `application/pdf`），SQL 返回 contentType。
2. 新增 `src/zotpilot/epub.py::epub_to_pdf(epub_path, out_path=None) -> Path`：
   用 PyMuPDF Story 按 spine 顺序重排文本（可参考本机 `F:\cherryagent\epub_to_pdf.py` 的思路，
   但不要直接依赖该文件）；输出临时 PDF。
3. `indexer.py` 在抽取前，若 content_type 是 EPUB，先转 PDF（临时文件），索引后清理。
4. 测试 `tests/test_epub.py`：用 `zipfile` 合成最小 EPUB（mimetype、container.xml、OPF、一章 XHTML），
   断言转换后的 PDF 可被 PyMuPDF 打开且包含正文。

## P1-7 Chroma 探针与恢复

1. 保持 `_probe_chroma_db_access` 的 `stdin=DEVNULL`、`CREATE_NO_WINDOW`。
2. 检查 `index_recovery.recover_index`：缺 `chroma-hnswlib` 时给出清晰错误；不要静默删库。
3. 增加测试：探针子进程崩溃/超时时返回 False 且不移动目录（可用 monkeypatch `subprocess.run`）。

## 完成标准

- 上述 P0 全部完成并测试通过；P1 至少完成 EPUB 与探针测试。
- `PYTHONPATH=src python -m pytest -q -p no:cacheprovider --no-cov` 全绿；
  允许 `tests/test_state.py` 的 2 个环境相关失败（fastmcp 版本差异），但必须在最终报告中说明。
- `python -m ruff check src/ tests/` 无新增告警。
- 输出一份简短实现说明：每个 bug 改了哪些文件、测试名、遗留风险。
