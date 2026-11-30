import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .schemas import PresetInput, RenderConfig


class Storage:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS presets (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, color TEXT NOT NULL,
                config TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, started_at REAL NOT NULL, ended_at REAL,
                profile TEXT NOT NULL, frames INTEGER NOT NULL DEFAULT 0,
                dropped INTEGER NOT NULL DEFAULT 0, error TEXT);
        """)
        # A crash must not leave a historical session looking live forever.
        self.db.execute(
            "UPDATE sessions SET ended_at=?, error='进程中断' WHERE ended_at IS NULL",
            (time.time(),),
        )
        self.db.commit()
        if not self.presets():
            defaults = [
                (
                    "银灰未来",
                    "#c7e8c6",
                    "A photorealistic person wearing a silver futuristic tailored jacket, detailed face, cinematic soft lighting, preserve the person's pose and room",
                ),
                (
                    "电影绅士",
                    "#d9c3a2",
                    "A handsome gentleman in a black tailored suit and white shirt, realistic photography, detailed face, cinematic lighting, preserve the person's pose and room",
                ),
                (
                    "动画角色",
                    "#bbc8f2",
                    "A charming stylized 3D animated character, expressive face, cartoon movie render, detailed outfit, preserve the person's pose and room",
                ),
                (
                    "赛博霓虹",
                    "#d5b6de",
                    "A cyberpunk character wearing a futuristic black jacket with cyan accents, realistic face, neon rim lighting, preserve the person's pose and room",
                ),
            ]
            for name, color, prompt in defaults:
                self.save_preset(
                    PresetInput(name=name, color=color, config=RenderConfig(prompt=prompt))
                )

    def presets(self) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM presets ORDER BY created_at").fetchall()
            return [{**dict(r), "config": json.loads(r["config"])} for r in rows]

    def save_preset(self, value: PresetInput, preset_id: str | None = None) -> dict:
        with self.lock:
            preset_id = preset_id or uuid.uuid4().hex
            if (
                self.db.execute("SELECT count(*) FROM presets").fetchone()[0] >= 100
                and not self.db.execute("SELECT 1 FROM presets WHERE id=?", (preset_id,)).fetchone()
            ):
                raise ValueError("最多保存 100 个人物预设")
            self.db.execute(
                """INSERT INTO presets VALUES(?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET name=excluded.name,color=excluded.color,config=excluded.config""",
                (preset_id, value.name, value.color, value.config.model_dump_json(), time.time()),
            )
            self.db.commit()
            return next(p for p in self.presets() if p["id"] == preset_id)

    def delete_preset(self, preset_id: str) -> bool:
        with self.lock:
            cur = self.db.execute("DELETE FROM presets WHERE id=?", (preset_id,))
            self.db.commit()
            return cur.rowcount > 0

    def begin(self, profile: str) -> str:
        with self.lock:
            session_id = uuid.uuid4().hex
            self.db.execute(
                "INSERT INTO sessions(id,started_at,profile) VALUES(?,?,?)",
                (session_id, time.time(), profile),
            )
            self.db.commit()
            return session_id

    def end(self, session_id: str, frames: int, dropped: int, error: str | None = None):
        with self.lock:
            self.db.execute(
                "UPDATE sessions SET ended_at=?,frames=?,dropped=?,error=? WHERE id=? AND ended_at IS NULL",
                (time.time(), frames, dropped, error, session_id),
            )
            self.db.commit()

    def sessions(self) -> list[dict]:
        with self.lock:
            return [
                dict(r)
                for r in self.db.execute(
                    "SELECT * FROM sessions ORDER BY started_at DESC LIMIT 100"
                )
            ]

    def close(self):
        with self.lock:
            self.db.close()
