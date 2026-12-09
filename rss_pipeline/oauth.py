"""Fixed-provider authorization code adapters; no provider credentials are persisted."""

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

import httpx
import jwt

from .users import Identity

PROVIDERS = {
    "google": {
        "name": "Google",
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "jwks": "https://www.googleapis.com/oauth2/v3/certs",
        "userinfo": "https://openidconnect.googleapis.com/v1/userinfo",
        "issuers": ["https://accounts.google.com", "accounts.google.com"],
        "scope": "openid email profile",
    },
    "github": {
        "name": "GitHub",
        "authorize": "https://github.com/login/oauth/authorize",
        "token": "https://github.com/login/oauth/access_token",
        "userinfo": "https://api.github.com/user",
        "scope": "read:user",
    },
    "linuxdo": {
        "name": "Linux.do",
        "authorize": "https://connect.linux.do/oauth2/authorize",
        "token": "https://connect.linux.do/oauth2/token",
        "jwks": "https://connect.linux.do/.well-known/jwks.json",
        "userinfo": "https://connect.linux.do/api/user",
        "issuers": ["https://connect.linux.do/"],
        "scope": "openid email profile",
    },
}
FLOW_SECONDS = 600
MAX_FLOWS = 1024


@dataclass
class Flow:
    provider: str
    binding: str
    verifier: str
    nonce: str
    intent: str
    return_to: str
    redirect_uri: str
    expires_at: float
    expected_user: str | None = None
    expected_session: str | None = None
    emergency: str | None = None
    identity: Identity | None = None


class OAuthService:
    def __init__(self, http: httpx.AsyncClient):
        self.http = http
        self.flows: dict[str, Flow] = {}
        self.jwks: dict[str, tuple[float, dict]] = {}

    def prune(self):
        now = time.time()
        for key in [key for key, flow in self.flows.items() if flow.expires_at <= now]:
            del self.flows[key]

    def begin(self, provider, client_id, redirect_uri, intent, return_to, **context):
        self.prune()
        if len(self.flows) >= MAX_FLOWS:
            raise ValueError("flow_capacity")
        state, binding = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        verifier, nonce = secrets.token_urlsafe(48), secrets.token_urlsafe(32)
        flow = Flow(
            provider,
            binding,
            verifier,
            nonce,
            intent,
            return_to,
            redirect_uri,
            time.time() + FLOW_SECONDS,
            **context,
        )
        self.flows[state] = flow
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(
            b"="
        )
        params = dict(
            client_id=client_id,
            redirect_uri=redirect_uri,
            response_type="code",
            scope=PROVIDERS[provider]["scope"],
            state=state,
            code_challenge=challenge.decode(),
            code_challenge_method="S256",
        )
        if provider != "github":
            params["nonce"] = nonce
            params["prompt"] = "login" if intent == "reauth" else "select_account"
            if intent == "reauth":
                params["max_age"] = "0"
        return state, flow, PROVIDERS[provider]["authorize"] + "?" + urlencode(params)

    def consume(self, state, binding, provider):
        self.prune()
        flow = self.flows.get(state)
        if (
            flow is None
            or flow.provider != provider
            or not secrets.compare_digest(flow.binding, binding)
        ):
            raise ValueError("state_invalid")
        # No await between validation and pop: one worker, exactly one consumption.
        return self.flows.pop(state)

    async def _json(self, method, url, **kwargs):
        # Bound even a compromised/upstream error response; never put its body in errors/logs.
        async with self.http.stream(method, url, **kwargs) as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 256 * 1024:
                    raise ValueError("provider_response_too_large")
        import json

        result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError("provider_response_invalid")
        return result

    async def _claims(self, provider, encoded, client_id, nonce):
        spec = PROVIDERS[provider]
        header = jwt.get_unverified_header(encoded)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError("invalid_signing_key")
        cached = self.jwks.get(provider)
        if cached is None or cached[0] < time.time():
            keys = await self._json("GET", spec["jwks"])
            self.jwks[provider] = (time.time() + 300, keys)
        keys = self.jwks[provider][1].get("keys", [])
        candidates = [
            key
            for key in keys
            if key.get("kid") == header["kid"]
            and key.get("kty") == "RSA"
            and key.get("use", "sig") == "sig"
            and key.get("alg", "RS256") == "RS256"
        ]
        if len(candidates) != 1:
            # An unknown kid fails closed; cache expiration permits normal rotation.
            raise ValueError("invalid_signing_key")
        key = jwt.PyJWK.from_dict(candidates[0], algorithm="RS256").key
        claims = jwt.decode(
            encoded,
            key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=spec["issuers"],
            options={"require": ["exp", "iat", "sub", "iss", "aud", "nonce"]},
        )
        if not isinstance(claims.get("sub"), str) or not 1 <= len(claims["sub"]) <= 255:
            raise ValueError("invalid_subject")
        if not secrets.compare_digest(str(claims["nonce"]), nonce):
            raise ValueError("nonce_invalid")
        if claims.get("azp", client_id) != client_id or (
            isinstance(claims["aud"], list) and len(claims["aud"]) > 1 and "azp" not in claims
        ):
            raise ValueError("audience_invalid")
        return claims

    async def exchange(self, flow, code, client_id, client_secret) -> Identity:
        spec = PROVIDERS[flow.provider]
        token = await self._json(
            "POST",
            spec["token"],
            headers={"Accept": "application/json"},
            data=dict(
                client_id=client_id,
                client_secret=client_secret,
                code=code,
                grant_type="authorization_code",
                redirect_uri=flow.redirect_uri,
                code_verifier=flow.verifier,
            ),
        )
        if "error" in token:
            raise ValueError("token_exchange_failed")
        if flow.provider == "github":
            access = token.get("access_token")
            if not isinstance(access, str) or not access:
                raise ValueError("token_exchange_failed")
            data = await self._json(
                "GET",
                spec["userinfo"],
                headers={
                    "Authorization": "Bearer " + access,
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
            )
            if type(data.get("id")) is not int or data["id"] <= 0:
                raise ValueError("invalid_subject")
            subject = str(data["id"])
        else:
            data = await self._claims(
                flow.provider, token.get("id_token", ""), client_id, flow.nonce
            )
            subject = data["sub"]
            if flow.provider == "google":
                access = token.get("access_token")
                if not isinstance(access, str) or not access:
                    raise ValueError("token_exchange_failed")
                profile = await self._json(
                    "GET",
                    spec["userinfo"],
                    headers={"Authorization": "Bearer " + access},
                )
                if profile.get("sub") != subject:
                    raise ValueError("subject_mismatch")
                data["picture"] = profile.get("picture")
            elif flow.provider == "linuxdo":
                access = token.get("access_token")
                if not isinstance(access, str) or not access:
                    raise ValueError("token_exchange_failed")
                profile = await self._json(
                    "GET", spec["userinfo"], headers={"Authorization": "Bearer " + access}
                )
                if str(profile.get("sub", profile.get("id", ""))) != subject:
                    raise ValueError("subject_mismatch")
                if profile.get("active") is not True or profile.get("silenced") is True:
                    raise ValueError("provider_account_disabled")
                data = {**profile, **data}

        def text_field(name, limit):
            value = data.get(name)
            return value[:limit] if isinstance(value, str) and value.strip() else None

        def picture_field():
            value = text_field("picture", 2048)
            if value is None:
                return None
            try:
                url = urlsplit(value)
                if url.scheme == "https" and url.hostname and not url.username and not url.password:
                    return value
            except ValueError:
                pass
            return None

        return Identity(
            flow.provider,
            subject,
            text_field("name", 200) or "阅读账户",
            text_field("email", 320),
            data.get("email_verified") is True,
            text_field("login", 200) or text_field("username", 200),
            picture_field(),
        )
