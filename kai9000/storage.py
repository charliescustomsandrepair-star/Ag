import json
import sqlite3
from pathlib import Path
from threading import Lock


class Store:
    def __init__(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.lock = Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    key TEXT UNIQUE NOT NULL,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    intent TEXT NOT NULL,
                    repository TEXT,
                    status TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    result TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                """
            )

    def remember(self, key: str, value: object) -> None:
        encoded = json.dumps(value, sort_keys=True)
        with self.lock, self._connect() as connection:
            connection.execute(
                """
                INSERT INTO memories (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=CURRENT_TIMESTAMP
                """,
                (key, encoded),
            )

    def recall(self, key: str, default: object = None) -> object:
        with self.lock, self._connect() as connection:
            row = connection.execute("SELECT value FROM memories WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def add_task(self, task_id: str, intent: str, repository: str | None) -> None:
        with self.lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO tasks (id, intent, repository, status) VALUES (?, ?, ?, 'queued')",
                (task_id, intent, repository),
            )

    def update_task(self, task_id: str, status: str, result: object | None = None, attempts: int | None = None) -> None:
        with self.lock, self._connect() as connection:
            if attempts is not None:
                connection.execute(
                    "UPDATE tasks SET status=?, result=?, attempts=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (status, json.dumps(result) if result is not None else None, attempts, task_id),
                )
            else:
                connection.execute(
                    "UPDATE tasks SET status=?, result=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (status, json.dumps(result) if result is not None else None, task_id),
                )

    def get_task(self, task_id: str) -> dict | None:
        with self.lock, self._connect() as connection:
            row = connection.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return None
        task = dict(row)
        task["result"] = json.loads(task["result"]) if task["result"] else None
        return task

    def list_tasks(self, limit: int = 100) -> list[dict]:
        with self.lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
        result = []
        for row in rows:
            task = dict(row)
            task["result"] = json.loads(task["result"]) if task["result"] else None
            result.append(task)
        return result

    def add_event(self, task_id: str | None, level: str, message: str) -> None:
        with self.lock, self._connect() as connection:
            connection.execute(
                "INSERT INTO events (task_id, level, message) VALUES (?, ?, ?)",
                (task_id, level, message),
            )
