import os
import tempfile

os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
    os.environ.pop(key, None)

import pytest
from fastapi.testclient import TestClient

from app import accounts, api, db, security
from app.main import create_app


@pytest.fixture(scope="session")
def client():
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture(autouse=True)
def _no_throttle():
    api._hits.clear()


@pytest.fixture
def make_user(client):
    def make(**profile):
        uid = accounts.create_user(accounts.Profile(**{"city": "Chennai", "diet": "nonveg", **profile}))
        token = security.issue_token(uid)
        return security.user_for_token(token), {"Authorization": f"Bearer {token}"}
    return make
