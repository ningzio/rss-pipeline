"""Local HTTPS staging for T-96. All accounts and IdP responses are synthetic.

The mock authorization server exists only in this fixture; production uses fixed
provider endpoints and RS256 verification. Never use an existing state directory.
"""

import argparse
import os
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from urllib.parse import urlencode

import uvicorn
from fastapi import Depends, Request
from fastapi.responses import HTMLResponse
from settings_fixture import build_fixture

from rss_pipeline.auth import require_admin, require_same_origin
from rss_pipeline.config_file import ConfigDocument, dump_yaml, read_yaml
from rss_pipeline.users import Identity


def build_account_fixture(state, port, providers=("google",)):
    app = build_fixture(state, port)
    os.environ["FIXTURE_OAUTH_ID"] = "synthetic-client"
    os.environ["FIXTURE_OAUTH_SECRET"] = "synthetic-client-secret"
    os.environ["AUTH_BOOTSTRAP_ADMINS"] = "google_email:admin@example.test"
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application):
        async with original(application):
            repository = application.state.config_store
            document = repository.read()
            data = read_yaml(document.text)
            data["auth"] = {
                "allowlist": ["google:fixture-reader", "google:fixture-other"],
                "providers": {
                    key: {
                        "client_id_env": "FIXTURE_OAUTH_ID",
                        "client_secret_env": "FIXTURE_OAUTH_SECRET",
                    }
                    for key in providers
                },
            }
            repository.save(ConfigDocument(dump_yaml(data)), document.etag)
            await application.state.apply_config()
            service = application.state.oauth
            begin = service.begin

            def fixture_begin(provider, *args, **kwargs):
                state_id, flow, _ = begin(provider, *args, **kwargs)
                return (
                    state_id,
                    flow,
                    f"https://127.0.0.1:{port}/fixtures/oauth/{provider}?state={state_id}",
                )

            async def exchange(flow, code, *args):
                if code == "reader":
                    return Identity(
                        flow.provider,
                        "fixture-reader" if flow.provider == "google" else "101",
                        "林间",
                        "reader@example.test",
                        True,
                        picture=f"https://127.0.0.1:{port}/fixtures/mountain.jpg",
                    )
                if code == "admin":
                    return Identity(
                        flow.provider, "fixture-admin", "站点管理员", "admin@example.test", True,
                        picture=f"https://127.0.0.1:{port}/fixtures/mountain.jpg",
                    )
                if code == "other":
                    return Identity(flow.provider, "fixture-other", "另一位读者")
                if code == "error":
                    raise ValueError("mock provider failure")
                return Identity(flow.provider, "stranger", "未受邀的合成账号")

            service.begin = fixture_begin
            service.exchange = exchange
            yield

    app.router.lifespan_context = lifespan

    @app.get("/fixtures/oauth/{provider}")
    async def mock_provider(provider: str, request: Request):
        state_id = request.query_params.get("state", "")
        links = []
        for title, code in (
            ("受邀读者", "reader"),
            ("管理员", "admin"),
            ("另一位读者", "other"),
            ("未受邀账号", "denied"),
            ("上游失败", "error"),
            ("取消", "cancel"),
        ):
            params = {
                "state": state_id,
                **({"error": "access_denied"} if code == "cancel" else {"code": code}),
            }
            href = f"/reader/api/auth/oauth/{provider}/callback?" + urlencode(params)
            links.append(f'<p><a href="{escape(href)}">{title}</a></p>')
        return HTMLResponse(
            '<!doctype html><html lang="zh-CN"><title>合成 IdP</title><h1>本地登录夹具</h1>'
            + "".join(links)
            + "</html>"
        )

    @app.post("/fixtures/reset-limits", dependencies=[Depends(require_admin)])
    async def reset_limits(request: Request):
        from rss_pipeline.auth import LoginLimits

        request.app.state.settings_login_limits = LoginLimits()
        return {"reset": True}

    @app.post("/fixtures/expire", dependencies=[Depends(require_admin)])
    async def expire_fixture(request: Request):
        from contextlib import closing

        with closing(request.app.state.user_store.database.connect()) as db, db:
            db.execute("UPDATE user_sessions SET expires_at=0")
        return {"expired": True}

    @app.post("/fixtures/recent", dependencies=[Depends(require_admin)])
    async def stale_authentication(request: Request):
        from contextlib import closing

        with closing(request.app.state.user_store.database.connect()) as db, db:
            db.execute("UPDATE user_sessions SET authenticated_at=0")
        return {"stale": True}

    @app.post("/fixtures/another-session")
    async def another_session(request: Request):
        from rss_pipeline.auth import require_user

        require_same_origin(request)
        user = require_user(request)
        store = request.app.state.user_store
        identity = store.identities(user["user_id"])[0]
        store.login(
            Identity(identity["provider"], "fixture-reader", "林间"), [], [], "Chrome fixture"
        )
        return {"created": True}

    return app


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--port", type=int, default=18096)
    parser.add_argument("--providers", nargs="+", default=["google"], choices=("google", "github", "linuxdo"))
    parser.add_argument("--cert", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    args = parser.parse_args()
    uvicorn.run(
        build_account_fixture(args.state, args.port, tuple(args.providers)),
        host="127.0.0.1",
        port=args.port,
        ssl_certfile=str(args.cert),
        ssl_keyfile=str(args.key),
        proxy_headers=True,
        log_level="warning",
    )
