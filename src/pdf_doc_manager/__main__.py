"""Module entrypoint allowing `python -m pdf_doc_manager`."""

from __future__ import annotations

import sys

from pdf_doc_manager.app import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
