import sqlite3

from blendstead_coordinator.db import add_missing_columns, make_engine
from blendstead_core import discovery


def test_adds_missing_columns_to_old_table(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    # A Phase 2 era tasks table, without the 'engine' column.
    con.execute(
        "CREATE TABLE tasks (id VARCHAR PRIMARY KEY, kind VARCHAR NOT NULL, job_id VARCHAR, "
        "project_id VARCHAR NOT NULL, \"index\" INTEGER NOT NULL, frames_json VARCHAR NOT NULL, "
        "blender_version VARCHAR NOT NULL, settings_json VARCHAR NOT NULL, status VARCHAR NOT NULL, "
        "worker_id VARCHAR, lease_expires_at FLOAT, attempts INTEGER NOT NULL, "
        "max_attempts INTEGER NOT NULL, progress FLOAT, error VARCHAR, log_tail VARCHAR, "
        "created_at FLOAT NOT NULL, started_at FLOAT, finished_at FLOAT)"
    )
    con.execute("INSERT INTO tasks VALUES ('t1','render',NULL,'p','0','[]','4.5.9','{}','queued',"
                "NULL,NULL,0,3,NULL,NULL,NULL,0,NULL,NULL)")
    con.commit()
    con.close()
    engine = make_engine(db)  # runs the migration
    cols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(tasks)")}
    assert "engine" in cols
    assert sqlite3.connect(db).execute("SELECT engine FROM tasks").fetchone() == (None,)
    assert add_missing_columns(engine) == []  # idempotent


def test_same_subnet_first(monkeypatch):
    monkeypatch.setattr(discovery, "local_ipv4_addresses", lambda include_virtual=False: ["10.0.0.5"])
    urls = ["http://192.168.56.1:8420", "http://10.0.0.9:8420"]
    assert discovery._same_subnet_first(urls) == ["http://10.0.0.9:8420", "http://192.168.56.1:8420"]
