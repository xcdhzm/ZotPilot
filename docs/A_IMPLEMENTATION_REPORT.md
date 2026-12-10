# A 线实现报告（本地 Fork 加固）

分支：`local/ops-fixes`（基于 ZotPilot v0.5.3，commit f1210cf）。
模型主导：`gpt-6.1-sol`（Codex CLI）；收尾修复、测试与审查：Claude Code。

## 已并入的本机补丁

| 文件 | 改动 |
|---|---|
| `server.py` | `_redirect_pymupdf_messages()`，把 PyMuPDF C 层日志改到 stderr |
| `vector_store.py` | 孤立代理字符净化；探针子进程 `stdin=DEVNULL` + `CREATE_NO_WINDOW` |
| `embeddings/openai_compat.py` | 请求前净化 `\ud800-\udfff` |
| `vector_store.py` | 探针捕获 `OSError`（启动失败按不可用处理） |

## 九个缺陷的修复

1. **代理变量（P0-1）**：新增 `netenv.py`，清洗 `NO_PROXY` 中的 `[::1]`/方括号条目并补齐
   localhost/127.0.0.1/::1；`cli.main()`、`server.main()` 启动时调用；
   `openai_compat` 对本地端点使用 `trust_env=False`。
2. **stdout 污染**：见补丁表。
3. **孤立代理字符**：见补丁表。
4. **orphan 误删（P0-5）**：`index_authority` 新增 `protected_doc_ids`/`snapshot_verified`；
   `Indexer._reconcile_library` 与 `doctor reconcile` 共用 `zotero_orphan_protection`：
   同一快照内取「仍存在的 item key」作为保护集，缺文件/回收站条目永不删；未验证快照、
   空读、异常小读一律拒绝。
5. **itemTypeID 过滤（P0-2）**：所有硬编码 `NOT IN (1, 14)` 改为
   `NOT IN (SELECT itemTypeID FROM itemTypes WHERE typeName IN ('note','annotation'))`；
   保留 attachment(3) 与 document(14)；`NOTES_SQL` 同样按 typeName。
6. **WAL 可见性（P0-4）**：新增 `zotero_snapshot.py`（复制 DB+WAL+SHM → 副本 checkpoint →
   `quick_check`）；`ZoteroClient` 支持 `immutable/wal/snapshot/auto` 与自定义 `storage_dir`；
   `Indexer`/`doctor reconcile` 使用 snapshot；MCP 读工具改用 `wal`，避免长驻进程读到冻结视图。
7. **Chroma 恢复（P1-7）**：保留/加强 `doctor --recover-index`；探针崩溃/超时/启动失败测试；
   恢复依赖缺失时原目录不变。
8. **回收站附件遮蔽（P0-3）**：附件查询排除 `deletedItems`；新增 `PDF_CANDIDATES_SQL`，
   Python 端按 `linkMode`（0 优先）+ `itemID DESC` 选第一个**文件存在**的候选；
   全部缺失时保留条目并返回 `pdf_path=None` 供上层保护/诊断。
9. **EPUB（P1-6）**：新增 `epub.py`（PyMuPDF Story，按 OPF spine 重排文本）；附件候选支持
   `application/epub+zip`；`ZoteroItem.content_type`；索引前转临时 PDF，单篇/批量/公式路径
   都在用完后清理。

## 测试

- 新增/更新测试：`test_netenv.py`、`test_zotero_snapshot.py`、`test_orphan_guard.py`、
  `test_epub.py`；扩充 `test_zotero_client.py`（typeName、附件回退、EPUB）、
  `test_vector_store.py`（探针崩溃/超时/启动失败）。
- 新增测试专项：**76 passed**（2026-12-10，UTF-8，外部 basetemp）。
- 定向回归（含 indexer/vector_store/recovery）：74 passed，3 failed；
  3 个失败均为基线已有的 Windows 文件句柄/恢复测试（见下）。
- 全量测试：**19 failed, 1204 passed, 3 skipped, 1 xfailed**（253.6s）；19 个失败全部是
  基线已有的 Windows/平台性用例（基线为 27 failed / 1151 passed），无新增失败；
  详见 `docs/A_FULL_TEST.txt`。
- 生产数据只读对照：索引前 fork 扫描 852 篇（850 PDF + 2 EPUB），Chroma 848 个 doc_id；
  差集恰好是 4 篇应新增条目（2 篇 document + 2 本 EPUB），Chroma 侧无孤儿。
- fork 增量实测：`indexed=4, failed=0, empty=0`；索引后 Chroma **852 doc_ids / 59,449 chunks**，
  与扫描集合完全一致；旧 848 篇无缺失/误删。

## gpt-6.1-sol 代码审查发现与修复

审查在 80 个相关测试通过之外，额外构造了锁定/非法实体场景，发现：

1. **[P1] MCP 读工具在 Zotero 独占锁下失败**：`read_mode="wal"` 的直连
   `mode=ro` 在 `locking_mode=EXCLUSIVE` 时抛 `database is locked`。
   已新增 `read_mode="live"`：每次连接前比较源 DB/WAL/SHM 的 size/mtime，
   变化时重建私有快照；`state._get_zotero()` 改用 `live`。
   新增 `test_live_refreshes_private_snapshot_on_source_change` 与
   `test_live_reads_snapshot_under_exclusive_lock`（11 passed）。
2. **[P2] EPUB XHTML 命名实体**：`&nbsp;` 等实体导致 `ET.fromstring` 抛
   `ParseError`，整本书无法入库。已按 HTML4/HTML5 实体表离线替换为字符，
   未知实体替换为 U+FFFD；测试 EPUB 首章加入 `&nbsp;`，6 passed。
3. 诊断查询补上回收站附件过滤；修正一处 ruff 行宽。

## 其他审查后的收尾修正

- 撤销了测试 `conftest.py` 对 `HOME/APPDATA/TMP` 的全局重定向（会干扰平台/子进程测试）；
  保留原有会话/密钥隔离。
- `ZoteroSnapshot.close()` 使用 `ignore_errors=True`，避免临时目录清理把索引变成失败。

## 已知限制 / 遗留

- 回收站中的条目（`items` 仍有行）会被保护，不会因进回收站立即从索引删除；清空回收站后
  才会被当作真正孤儿。
- `get_library_diagnostics` 的附件统计未完全排除回收站附件（仅影响诊断数字，不影响索引）。
- 索引格式与现有 Chroma 兼容，但未在生产索引上执行写入；只做了只读对照（见根目录
  `verify_production_readonly.py` 输出）。
