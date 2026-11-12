"""Run the external workspace operation worker with the fake LLM installed.

An external worker (``WORKSPACE_OPERATION_WORKER_MODE=external``) executes the
generation calls itself, so the fake clients must be installed in that process
and not only in the API.  Usage (from servers/fastapi, same environment as the
backend launcher plus the worker settings)::

    python scripts/fake_llm_e2e/fake_llm_worker.py
"""

from __future__ import annotations

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fake_llm_backend import install_fakes  # noqa: E402


if __name__ == "__main__":
    install_fakes()
    from services.workspace_operation_worker import main

    main()
