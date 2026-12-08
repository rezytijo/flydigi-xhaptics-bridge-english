import json
import os
import shutil
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Isolated app dir + data dir with the shipped motor_config.json."""
    from toolkit import paths
    app = tmp_path / "app"
    data = tmp_path / "data"
    app.mkdir()
    data.mkdir()
    shutil.copy(os.path.join(ROOT, "motor_config.json"), app / "motor_config.json")
    monkeypatch.setattr(paths, "app_dir", lambda: str(app))
    monkeypatch.setattr(paths, "data_dir", lambda: str(data))
    monkeypatch.setattr(paths, "cache_dir", lambda: str(data))
    return {"app": app, "data": data}


def read_json(p):
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)
