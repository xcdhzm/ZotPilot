"""ZotPilot MCP server entry point.

This is a thin orchestrator that imports the mcp instance from state
and all tool modules to trigger decorator registration.
"""
from . import tools  # noqa: F401 — triggers tool registration
from .state import mcp


def _check_skill_drift():
    """Check if the deployment environment is drifted from the codebase."""
    try:
        from ._platforms import _deployment_status
        from .runtime_settings import resolve_runtime_config

        config = resolve_runtime_config()
        status = _deployment_status(config)
        if status.get("restart_required"):
            from .state import mcp
            mcp.instructions += (
                "\n\n⚠️ ZotPilot skills or configuration paths are outdated "
                "or not in sync with the current system.\n"
                "Please run `zotpilot setup` or `zotpilot upgrade --re-register` "
                "to fix this issue."
            )
    except Exception:
        pass  # Do not crash the server on drift detection failure


def _redirect_pymupdf_messages():
    """Keep PyMuPDF's parse log off stdout.

    MCP speaks JSON-RPC over stdout. pymupdf4llm's document parser collects its
    log in a StringIO and then flushes it with ``pymupdf.message()``
    (helpers/document_layout.py, "=== Document parser messages ===" followed by
    the per-page "OCR on page.number=N/M." lines). PyMuPDF writes that to stdout
    at the C level, so an indexing call emits non-JSON lines into the protocol
    stream. The client errors on the first one, stops draining the pipe, and the
    server blocks forever on the next write -- indexing hangs with the CPU busy
    and no progress. Point PyMuPDF at stderr instead.
    """
    try:
        import sys

        import pymupdf

        pymupdf.set_messages(stream=sys.stderr)
    except Exception:
        pass  # never let a cosmetic fix stop the server from starting


def main():
    """Run the MCP server."""
    from .netenv import sanitize_proxy_env

    sanitize_proxy_env()
    _redirect_pymupdf_messages()
    _check_skill_drift()
    mcp.run()


if __name__ == "__main__":
    main()
