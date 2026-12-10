# 本地 Fork 使用与部署

分支：`local/integration`（A 线加固 + B 线独立引擎已合并）。
生产 MCP 仍指向已安装的 site-packages 0.5.3；**不要直接 `pip install` 覆盖**，除非确认要切换。

## 方式一：只让进程使用 fork 源码（推荐先验证）

```bat
set "PYTHONPATH=F:\cherryagent\ZotPilot-fork\src"
set "PYTHONIOENCODING=utf-8"
set "NO_PROXY=localhost,127.0.0.1,::1"
python -m zotpilot --version
python -m zotpilot doctor
```

MCP 启动器可临时加 `set "PYTHONPATH=F:\cherryagent\ZotPilot-fork\src"`（编辑 `.cmd` 时保持
纯 ASCII + CRLF）。确认无误后再考虑长期切换。

## 方式二：独立 venv 安装

```bat
python -m venv F:\cherryagent\zotpilot-venv
F:\cherryagent\zotpilot-venv\Scripts\pip install -e F:\cherryagent\ZotPilot-fork
F:\cherryagent\zotpilot-venv\Scripts\zotpilot doctor
```

不要用系统 Python 的 `pip install -e`，否则会覆盖正在运行的 0.5.3。

## 首次核对（只读）

```bat
python F:\cherryagent\verify_production_readonly.py
```

结果应为：Zotero 可索引 852 篇、Chroma 848 个 doc_id、`in_chroma_not_zotero=0`。
差的 4 篇是 fork 新增支持：2 本 EPUB（`6AJZK7S5`、`BT4QS3ZT`）与 2 篇 document
（`GT8AX4AK`、`MPAQ58ES`）。

## 增量索引（确认后再跑）

```bat
set "PYTHONPATH=F:\cherryagent\ZotPilot-fork\src"
set "PYTHONIOENCODING=utf-8"
set "NO_PROXY=localhost,127.0.0.1,::1"
python -m zotpilot index --max-pages 0 --no-vision --batch-size 0 --progress-jsonl F:\cherryagent\inc30_1210.jsonl
```

fork 的 `Indexer` 会强制使用快照读取；EPUB 会先转临时 PDF；orphan 清理带 25% 安全闸门
与 protected 集合。跑完用 `verify_production_readonly.py` 或
`zotpilot doctor reconcile --dry-run` 复核。

## 独立引擎 CLI（B 线）

```bat
set "PYTHONPATH=F:\cherryagent\ZotPilot-fork\src"
python -m zotpilot.engine diagnose --data-dir F:\zoteroData
python -m zotpilot.engine verify --data-dir F:\zoteroData --chroma-dir F:\zotpilot-data\chroma
```

`index`/`plan` 需要显式 `--chroma-dir`，不会自动发现全局配置；默认不修改上游 MCP 工具层。
