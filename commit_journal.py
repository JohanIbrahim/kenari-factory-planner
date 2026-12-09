"""Keep an in-flight write guard across planner process restarts."""

import json
import sqlite3
from contextlib import closing


class CommitJournal:
    def __init__(self, path, simulator):
        self.path = path
        self.simulator = simulator
        with closing(self._connect()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS pending_commit (simulator TEXT PRIMARY KEY, record TEXT NOT NULL)")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=2)

    def pending(self):
        with closing(self._connect()) as db:
            row = db.execute("SELECT record FROM pending_commit WHERE simulator = ?", (self.simulator,)).fetchone()
        return json.loads(row[0]) if row else None

    def reserve(self, record):
        with closing(self._connect()) as db, db:
            return db.execute(
                "INSERT OR IGNORE INTO pending_commit (simulator, record) VALUES (?, ?)",
                (self.simulator, json.dumps(record, sort_keys=True)),
            ).rowcount == 1

    def clear(self, record):
        with closing(self._connect()) as db, db:
            db.execute("DELETE FROM pending_commit WHERE simulator = ? AND record = ?",
                       (self.simulator, json.dumps(record, sort_keys=True)))
