"""Frozen Windows entrypoint for PDF Document Manager (GUI & CLI)."""

from __future__ import annotations

import multiprocessing
import sys

from pdf_doc_manager.app import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    raise SystemExit(main(sys.argv[1:]))
