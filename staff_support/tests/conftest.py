import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

os.environ.update(
    {
        "LLM_PROVIDER": "mock",
        "EMBEDDING_PROVIDER": "local",
        "QDRANT_URL": ":memory:",
        "GYOMU_DATA_DIR": str(ROOT / "data" / "gyomu"),
        "AUTO_INGEST": "true",
        "AI_SETTINGS_FILE": "/nonexistent/ai_settings.json",
    }
)


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient

    from app import main

    main.init_state()
    with TestClient(main.app) as c:
        yield c
