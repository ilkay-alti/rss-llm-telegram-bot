from pathlib import Path
from typing import Any

import aiosqlite

from src.freshrss_client import Article


class Database:
    def __init__(self, path: str) -> None:
        self._path = Path(path)
        self._conn: aiosqlite.Connection | None = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Veritabanı bağlantısı henüz açılmadı.")
        return self._conn

    async def connect(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self._path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS seen_articles (
                article_id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS drafts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                article_id TEXT NOT NULL,
                category TEXT NOT NULL,
                original_title TEXT NOT NULL,
                original_summary TEXT NOT NULL,
                article_url TEXT NOT NULL,
                draft_text TEXT NOT NULL,
                feedback INTEGER DEFAULT 0,
                image_url TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        async with self._conn.execute("PRAGMA table_info(drafts)") as cursor:
            cols = {str(row["name"]) for row in await cursor.fetchall()}
        if "feedback" not in cols:
            await self._conn.execute("ALTER TABLE drafts ADD COLUMN feedback INTEGER DEFAULT 0")
        if "image_url" not in cols:
            await self._conn.execute("ALTER TABLE drafts ADD COLUMN image_url TEXT DEFAULT ''")
        await self._conn.commit()

    async def filter_unseen(self, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        placeholders = ",".join("?" for _ in ids)
        async with self.conn.execute(
            f"SELECT article_id FROM seen_articles WHERE article_id IN ({placeholders})",
            ids,
        ) as cursor:
            rows = await cursor.fetchall()
        seen = {str(row["article_id"]) for row in rows}
        return set(ids) - seen

    async def mark_seen(self, article: Article) -> None:
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO seen_articles (article_id, url, category, title)
            VALUES (?, ?, ?, ?)
            """,
            (article.id, article.url, article.category, article.title),
        )
        await self.conn.commit()

    async def save_draft(self, article: Article, draft_text: str) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO drafts (
                article_id, category, original_title, original_summary, article_url, draft_text, image_url
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                article.id,
                article.category,
                article.title,
                article.summary,
                article.url,
                draft_text,
                article.image_url,
            ),
        )
        await self.conn.commit()
        return int(cursor.lastrowid or 0)

    async def get_recent_seen_titles(self, hours: int = 24) -> list[str]:
        if hours <= 0:
            return []
        async with self.conn.execute(
            "SELECT title FROM seen_articles WHERE created_at >= datetime('now', ?)",
            (f"-{hours} hours",),
        ) as cursor:
            rows = await cursor.fetchall()
        return [str(row["title"]) for row in rows if row["title"]]

    async def get_draft(self, draft_id: int) -> dict[str, Any] | None:
        async with self.conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)) as cursor:
            row = await cursor.fetchone()
        return dict(row) if row is not None else None

    async def update_draft_text(self, draft_id: int, draft_text: str) -> None:
        await self.conn.execute(
            "UPDATE drafts SET draft_text = ? WHERE id = ?",
            (draft_text, draft_id),
        )
        await self.conn.commit()

    async def set_draft_feedback(self, draft_id: int, score: int) -> None:
        normalized = 1 if score > 0 else (-1 if score < 0 else 0)
        await self.conn.execute(
            "UPDATE drafts SET feedback = ? WHERE id = ?",
            (normalized, draft_id),
        )
        await self.conn.commit()

    async def get_feedback_examples(
        self,
        limit_pos: int = 3,
        limit_neg: int = 3,
    ) -> dict[str, list[dict[str, Any]]]:
        async with self.conn.execute(
            """
            SELECT id, category, original_title, draft_text
            FROM drafts
            WHERE feedback = 1
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit_pos,),
        ) as cur_pos:
            liked = [dict(row) for row in await cur_pos.fetchall()]

        async with self.conn.execute(
            """
            SELECT id, category, original_title, draft_text
            FROM drafts
            WHERE feedback = -1
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit_neg,),
        ) as cur_neg:
            disliked = [dict(row) for row in await cur_neg.fetchall()]

        return {"liked": liked, "disliked": disliked}

    async def count_feedback(self) -> tuple[int, int]:
        async with self.conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN feedback = 1 THEN 1 ELSE 0 END), 0) AS liked,
                COALESCE(SUM(CASE WHEN feedback = -1 THEN 1 ELSE 0 END), 0) AS disliked
            FROM drafts
            """
        ) as cursor:
            row = await cursor.fetchone()
        if not row:
            return 0, 0
        return int(row["liked"]), int(row["disliked"])

    async def count_seen(self) -> int:
        async with self.conn.execute("SELECT COUNT(*) AS cnt FROM seen_articles") as cursor:
            row = await cursor.fetchone()
        return int(row["cnt"]) if row else 0

    async def set_meta(self, key: str, value: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO meta (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        await self._conn_commit()

    async def _conn_commit(self) -> None:
        await self.conn.commit()

    async def get_meta(self, key: str) -> str | None:
        async with self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)) as cursor:
            row = await cursor.fetchone()
        return str(row["value"]) if row else None

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None
