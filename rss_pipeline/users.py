"""User identity and revocable sessions. All account mutations are transactional."""

import hashlib
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass

from .store import Database

SESSION_SECONDS = 30 * 86400
RECENT_SECONDS = 600


class AccountError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Identity:
    provider: str
    subject: str
    name: str = "阅读账户"
    email: str | None = None
    email_verified: bool = False
    username: str | None = None
    picture: str | None = None

    def matches(self, entries) -> bool:
        return f"{self.provider}:{self.subject}" in entries or (
            self.provider == "google"
            and self.email_verified
            and bool(self.email)
            and f"google_email:{self.email}" in entries
        )


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


_SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    role TEXT NOT NULL DEFAULT 'reader' CHECK(role IN ('reader','admin')),
    status TEXT NOT NULL DEFAULT 'active' CHECK(status IN ('active','disabled')),
    display_name TEXT NOT NULL,
    picture_url TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    last_login_at INTEGER,
    version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS user_identities (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL CHECK(provider IN ('google','github','linuxdo')),
    provider_user_id TEXT NOT NULL,
    provider_username TEXT,
    provider_email TEXT,
    display_name TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_login_at INTEGER,
    UNIQUE(provider, provider_user_id),
    UNIQUE(user_id, provider)
);
CREATE INDEX IF NOT EXISTS user_identities_user ON user_identities(user_id);
CREATE TABLE IF NOT EXISTS user_sessions (
    token_hash TEXT PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    auth_provider TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    authenticated_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL,
    user_agent TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS user_sessions_user ON user_sessions(user_id, expires_at);
CREATE INDEX IF NOT EXISTS user_sessions_expires ON user_sessions(expires_at);
COMMIT;
"""


class UserStore:
    def __init__(self, database: Database):
        self.database = database
        with closing(database.connect()) as db:
            users_exist = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
            ).fetchone()
            if not users_exist:
                Database._backup(db, database.path, ".pre-users.bak")
                db.executescript(_SCHEMA)
            else:
                columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
                if "picture_url" not in columns:
                    Database._backup(db, database.path, ".pre-user-pictures.bak")
                    db.execute("ALTER TABLE users ADD COLUMN picture_url TEXT")

    @staticmethod
    def _session(db, digest, now):
        row = db.execute(
            """SELECT s.*, u.role, u.status, u.display_name, u.picture_url,
            (SELECT provider_email FROM user_identities i WHERE i.user_id=u.id
             AND provider_email IS NOT NULL
             ORDER BY (provider='google') DESC, id LIMIT 1) AS email
            FROM user_sessions s
            JOIN users u ON u.id=s.user_id WHERE s.token_hash=?""",
            (digest,),
        ).fetchone()
        if row is None or row["expires_at"] <= now:
            raise AccountError("session_expired")
        if row["status"] != "active":
            raise AccountError("account_disabled")
        return dict(row)

    def session(self, value: str) -> dict:
        now = int(time.time())
        with closing(self.database.connect()) as db, db:
            session = self._session(db, token_hash(value), now)
            if session["last_seen_at"] < now - 300:
                db.execute(
                    "UPDATE user_sessions SET last_seen_at=? WHERE token_hash=?",
                    (now, session["token_hash"]),
                )
            return session

    @staticmethod
    def _identity_user(db, identity):
        return db.execute(
            """SELECT u.* FROM users u JOIN user_identities i ON i.user_id=u.id
            WHERE i.provider=? AND i.provider_user_id=?""",
            (identity.provider, identity.subject),
        ).fetchone()

    @staticmethod
    def _add_identity(db, user_id, identity, now):
        try:
            db.execute(
                """INSERT INTO user_identities
                (user_id,provider,provider_user_id,provider_username,provider_email,display_name,
                 created_at,last_login_at) VALUES(?,?,?,?,?,?,?,?)""",
                (
                    user_id,
                    identity.provider,
                    identity.subject,
                    identity.username,
                    identity.email,
                    identity.name,
                    now,
                    now,
                ),
            )
        except sqlite3.IntegrityError:
            raise AccountError("identity_in_use") from None

    def login(
        self,
        identity: Identity,
        allowlist,
        bootstrap_admins,
        user_agent: str,
        *,
        bootstrap=False,
        previous_token="",
    ) -> tuple[str, dict]:
        now = int(time.time())
        value = "s2." + secrets.token_urlsafe(32)
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = self._identity_user(db, identity)
            if user is not None and user["status"] != "active":
                raise AccountError("account_disabled")
            admin = bootstrap or identity.matches(bootstrap_admins)
            if user is None:
                if not admin and not identity.matches(allowlist):
                    raise AccountError("not_allowlisted")
                user_id = "usr_" + secrets.token_hex(16)
                db.execute(
                    """INSERT INTO users
                    (id,role,display_name,picture_url,created_at,updated_at,last_login_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    (
                        user_id,
                        "admin" if admin else "reader",
                        identity.name,
                        identity.picture,
                        now,
                        now,
                        now,
                    ),
                )
                self._add_identity(db, user_id, identity, now)
            else:
                user_id = user["id"]
                db.execute(
                    """UPDATE users SET last_login_at=?, updated_at=?,
                    role=CASE WHEN ? THEN 'admin' ELSE role END,
                    picture_url=COALESCE(?,picture_url) WHERE id=?""",
                    (now, now, admin, identity.picture, user_id),
                )
                db.execute(
                    """UPDATE user_identities SET last_login_at=?,provider_username=?,
                    provider_email=?,display_name=? WHERE provider=? AND provider_user_id=?""",
                    (
                        now,
                        identity.username,
                        identity.email,
                        identity.name,
                        identity.provider,
                        identity.subject,
                    ),
                )
            db.execute("DELETE FROM user_sessions WHERE expires_at<=?", (now,))
            if previous_token:
                db.execute(
                    "DELETE FROM user_sessions WHERE token_hash=?", (token_hash(previous_token),)
                )
            db.execute(
                """INSERT INTO user_sessions VALUES(?,?,?,?,?,?,?,?,?)""",
                (
                    token_hash(value),
                    secrets.token_urlsafe(18),
                    user_id,
                    identity.provider,
                    now,
                    now + SESSION_SECONDS,
                    now,
                    now,
                    user_agent[:200],
                ),
            )
            return value, self._session(db, token_hash(value), now)

    def link(self, identity: Identity, digest: str, user_id: str) -> None:
        now = int(time.time())
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            session = self._session(db, digest, now)
            if session["user_id"] != user_id:
                raise AccountError("identity_context_changed")
            if session["authenticated_at"] < now - RECENT_SECONDS:
                raise AccountError("reauth_required")
            self._add_identity(db, user_id, identity, now)
            if identity.picture:
                db.execute(
                    "UPDATE users SET picture_url=?, updated_at=? WHERE id=?",
                    (identity.picture, now, user_id),
                )

    def reauthenticate(self, identity: Identity, digest: str, user_id: str) -> None:
        now = int(time.time())
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            session = self._session(db, digest, now)
            user = self._identity_user(db, identity)
            if session["user_id"] != user_id or user is None or user["id"] != user_id:
                raise AccountError("identity_context_changed")
            if identity.picture:
                db.execute(
                    "UPDATE users SET picture_url=?, updated_at=? WHERE id=?",
                    (identity.picture, now, user_id),
                )
            db.execute(
                "UPDATE user_sessions SET authenticated_at=? WHERE token_hash=?", (now, digest)
            )

    def identities(self, user_id):
        with closing(self.database.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT provider,provider_username,
                provider_email,display_name,created_at FROM user_identities WHERE user_id=?
                ORDER BY created_at,id""",
                    (user_id,),
                )
            ]

    def unlink(self, user_id, provider, digest):
        now = int(time.time())
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            session = self._session(db, digest, now)
            if session["user_id"] != user_id:
                raise AccountError("identity_context_changed")
            if session["authenticated_at"] < now - RECENT_SECONDS:
                raise AccountError("reauth_required")
            if not db.execute(
                "SELECT 1 FROM user_identities WHERE user_id=? AND provider=?", (user_id, provider)
            ).fetchone():
                raise AccountError("not_found")
            if (
                db.execute(
                    "SELECT count(*) FROM user_identities WHERE user_id=?", (user_id,)
                ).fetchone()[0]
                <= 1
            ):
                raise AccountError("last_identity")
            db.execute(
                "DELETE FROM user_identities WHERE user_id=? AND provider=?", (user_id, provider)
            )
            db.execute(
                "DELETE FROM user_sessions WHERE user_id=? AND auth_provider=?", (user_id, provider)
            )

    def sessions(self, user_id):
        with closing(self.database.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,auth_provider,created_at,expires_at,
                last_seen_at,user_agent FROM user_sessions WHERE user_id=? AND expires_at>?
                ORDER BY last_seen_at DESC,id""",
                    (user_id, int(time.time())),
                )
            ]

    def revoke(self, user_id, session_id=None):
        with closing(self.database.connect()) as db, db:
            if session_id is None:
                db.execute("DELETE FROM user_sessions WHERE user_id=?", (user_id,))
            elif not db.execute(
                "DELETE FROM user_sessions WHERE user_id=? AND id=?", (user_id, session_id)
            ).rowcount:
                raise AccountError("not_found")

    def users(self):
        with closing(self.database.connect()) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT u.*,
                (SELECT count(*) FROM user_sessions s WHERE s.user_id=u.id AND s.expires_at>?)
                AS session_count FROM users u ORDER BY u.created_at,u.id""",
                    (int(time.time()),),
                )
            ]

    def disable(self, user_id, actor_id, version):
        with closing(self.database.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
            if user is None:
                raise AccountError("not_found")
            if user_id == actor_id:
                raise AccountError("cannot_disable_self")
            if user["version"] != version:
                raise AccountError("version_conflict")
            if (
                user["role"] == "admin"
                and user["status"] == "active"
                and db.execute(
                    "SELECT count(*) FROM users WHERE role='admin' AND status='active'"
                ).fetchone()[0]
                <= 1
            ):
                raise AccountError("last_admin")
            db.execute(
                "UPDATE users SET status='disabled',version=version+1,updated_at=? WHERE id=?",
                (int(time.time()), user_id),
            )
            db.execute("DELETE FROM user_sessions WHERE user_id=?", (user_id,))
