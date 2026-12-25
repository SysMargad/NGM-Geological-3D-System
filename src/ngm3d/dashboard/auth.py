"""Dashboard access control and Google sign-in.

Auth modes (NGM_AUTH_MODE):
  oauth            Each user signs in with Google (OAuth 2.0 authorization-code flow with
                   PKCE, state and nonce). The dashboard reads Drive with the user's own
                   read-only token, so a user only sees folders their Google account can open.
                   Only e-mails/domains on the allowlist may use the dashboard.
                   v5.4 NGM_DRIVE_ACCESS=service_account: the sign-in (allowlist) is the access
                   control and asks for the e-mail only; Drive is read with the approved read-only
                   service account (GOOGLE_SERVICE_ACCOUNT_JSON), so every allowed user sees the
                   folders shared with that account - without Drive access of their own.
  service_account  Drive is read with an approved read-only service account. Allowed only
                   behind platform access control (NGM_ACCESS_GATE = iap | codespaces).
  demo             Synthetic test fixtures only (no Google access, no real data).

Credentials come from environment secrets only and never reach the browser or the logs.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .. import config

AUTH_MODES = ("oauth", "service_account", "demo")
DRIVE_READONLY = "https://www.googleapis.com/auth/drive.readonly"
# Any of these would allow changes to Drive: a token carrying one is refused.
WRITE_SCOPES = {"https://www.googleapis.com/auth/drive", "https://www.googleapis.com/auth/drive.file",
                "https://www.googleapis.com/auth/drive.appdata", "https://www.googleapis.com/auth/drive.metadata",
                "https://www.googleapis.com/auth/drive.scripts", "https://www.googleapis.com/auth/spreadsheets"}
IAP_CERTS_URL = "https://www.gstatic.com/iap/verify/public_key-jwk"
PENDING_TTL = 600  # seconds a sign-in may take


class ConfigError(RuntimeError):
    """The server configuration is unsafe or incomplete: refuse to start."""


class AuthError(RuntimeError):
    def __init__(self, code: str, message: str, http_status: int = 401):
        super().__init__(message)
        self.code, self.message, self.http_status = code, message, http_status


def _csv(value: str | None) -> set[str]:
    return {v.strip().lower() for v in (value or "").split(",") if v.strip()}


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes"}


@dataclass
class AuthSettings:
    mode: str = "oauth"
    public_url: str | None = None
    client_id: str | None = None
    client_secret: str | None = field(default=None, repr=False)
    allowed_domains: set[str] = field(default_factory=set)
    allowed_emails: set[str] = field(default_factory=set)
    allow_any_account: bool = False
    access_gate: str | None = None  # iap | codespaces (service_account mode)
    iap_audience: str | None = None
    codespace_user: str | None = None
    drive_access: str = "user"  # v5.4 oauth mode: user (own token) | service_account (shared reader)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "AuthSettings":
        return cls(
            mode=(env.get("NGM_AUTH_MODE") or "oauth").strip().lower(),
            # Render provides the service's https URL as RENDER_EXTERNAL_URL
            public_url=(env.get("NGM_PUBLIC_URL") or env.get("RENDER_EXTERNAL_URL") or "").strip().rstrip("/") or None,
            client_id=(env.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip() or None,
            client_secret=(env.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip() or None,
            allowed_domains=_csv(env.get("NGM_ALLOWED_DOMAINS")),
            allowed_emails=_csv(env.get("NGM_ALLOWED_EMAILS")),
            allow_any_account=_truthy(env.get("NGM_ALLOW_ANY_GOOGLE_ACCOUNT")),
            access_gate=(env.get("NGM_ACCESS_GATE") or "").strip().lower() or None,
            iap_audience=(env.get("NGM_IAP_AUDIENCE") or "").strip() or None,
            codespace_user=(env.get("GITHUB_USER") or "").strip() or None,
            drive_access=(env.get("NGM_DRIVE_ACCESS") or "user").strip().lower() or "user",
        )

    @property
    def shared_reader(self) -> bool:
        """v5.4: signed-in users read Drive through the service account (not their own token)."""
        return self.mode == "oauth" and self.drive_access == "service_account"

    @property
    def https(self) -> bool:
        return bool(self.public_url and self.public_url.startswith("https://"))

    def validate(self, env: Mapping[str, str]) -> None:
        if self.mode not in AUTH_MODES:
            raise ConfigError(f"NGM_AUTH_MODE must be one of {', '.join(AUTH_MODES)}")
        if self.mode == "oauth":
            missing = [n for n, v in (("GOOGLE_OAUTH_CLIENT_ID", self.client_id),
                                      ("GOOGLE_OAUTH_CLIENT_SECRET", self.client_secret),
                                      ("NGM_PUBLIC_URL", self.public_url)) if not v]
            if missing:
                raise ConfigError(f"OAuth mode needs {', '.join(missing)} (set them as secrets / env variables)")
            host = urllib.parse.urlparse(self.public_url).hostname or ""
            if not self.https and host not in ("localhost", "127.0.0.1"):
                raise ConfigError("NGM_PUBLIC_URL must use https:// outside localhost")
            if not (self.allowed_domains or self.allowed_emails or self.allow_any_account):
                raise ConfigError("Set NGM_ALLOWED_DOMAINS and/or NGM_ALLOWED_EMAILS (who may use the dashboard). "
                                  "NGM_ALLOW_ANY_GOOGLE_ACCOUNT=true opens it to every Google account.")
            if self.drive_access not in ("user", "service_account"):
                raise ConfigError("NGM_DRIVE_ACCESS must be 'user' (each user's own Drive access) or "
                                  "'service_account' (signed-in users read Drive through the service account)")
            if self.shared_reader:
                if self.allow_any_account:
                    raise ConfigError("NGM_DRIVE_ACCESS=service_account shows the service account's folders to every "
                                      "signed-in user: name them with NGM_ALLOWED_EMAILS / NGM_ALLOWED_DOMAINS, not "
                                      "NGM_ALLOW_ANY_GOOGLE_ACCOUNT")
                cred = config.system()["google_drive"]["credentials_env"]
                if not (env.get(cred) or "").strip():
                    raise ConfigError(f"NGM_DRIVE_ACCESS=service_account needs the read-only service account key in "
                                      f"{cred} (a secret; content never shown)")
        if self.mode == "service_account":
            if self.access_gate == "iap":
                if not self.iap_audience:
                    raise ConfigError("NGM_ACCESS_GATE=iap needs NGM_IAP_AUDIENCE to verify IAP identities")
            elif self.access_gate == "codespaces":
                if not _truthy(env.get("CODESPACES")):
                    raise ConfigError("NGM_ACCESS_GATE=codespaces is valid only inside a GitHub Codespace")
            else:
                raise ConfigError("Service-account mode serves every folder shared with the service account, so it "
                                  "must run behind platform access control: set NGM_ACCESS_GATE=iap (Cloud Run + "
                                  "Identity-Aware Proxy) or NGM_ACCESS_GATE=codespaces (private Codespace port).")

    def email_allowed(self, email: str | None) -> bool:
        if not email:
            return False
        email = email.strip().lower()
        if self.allow_any_account:
            return True
        domain = email.rsplit("@", 1)[-1]
        return email in self.allowed_emails or domain in self.allowed_domains


# --------------------------------------------------------------------------- HTTP helper
HttpFn = Callable[[str, str, "dict[str, str] | None", "dict[str, str] | None"], "tuple[int, dict[str, Any]]"]


def default_http(method: str, url: str, data: dict[str, str] | None = None,
                 headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=body, method=method, headers=dict(headers or {}))
    if body is not None:
        req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0, {}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _jwt_claims(token: str) -> dict[str, Any]:
    """Claims of an ID token received directly from Google's token endpoint over TLS
    (OpenID Connect Core 3.1.3.7: signature check may be skipped for this channel)."""
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except (IndexError, ValueError):
        return {}


class GoogleOAuth:
    AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
    TOKEN_URL = "https://oauth2.googleapis.com/token"
    USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
    REVOKE_URL = "https://oauth2.googleapis.com/revoke"

    def __init__(self, settings: AuthSettings, http: HttpFn | None = None, clock: Callable[[], float] = time.time,
                 offline: bool | None = None):
        self.s = settings
        self.http = http or default_http
        self.clock = clock
        # v4.7: ask Google for a refresh token (server memory only, revoked when the session ends) so a
        # long import or a later terrain step does not stop when the 1-hour access token expires.
        # Google issues one only with access_type=offline and the consent prompt.
        self.offline = (bool(config.system().get("server", {}).get("oauth_refresh_tokens", True))
                        if offline is None else offline)
        if settings.shared_reader:  # v5.4: the sign-in only identifies the user - no Drive scope, no refresh token
            self.offline = False

    @property
    def redirect_uri(self) -> str:
        return f"{self.s.public_url}/auth/callback"

    @staticmethod
    def scopes() -> list[str]:
        gd = config.system()["google_drive"]
        return list(gd.get("oauth_identity_scopes", ["openid", "email"])) + list(gd["scopes"])

    @staticmethod
    def identity_scopes() -> list[str]:
        return list(config.system()["google_drive"].get("oauth_identity_scopes", ["openid", "email"]))

    def begin(self) -> tuple[str, dict[str, Any]]:
        verifier = _b64url(secrets.token_bytes(48))
        pending = {"state": secrets.token_urlsafe(24), "nonce": secrets.token_urlsafe(24), "verifier": verifier,
                   "created": self.clock()}
        scopes = self.identity_scopes() if self.s.shared_reader else self.scopes()
        params = {
            "client_id": self.s.client_id, "redirect_uri": self.redirect_uri, "response_type": "code",
            "scope": " ".join(scopes), "state": pending["state"], "nonce": pending["nonce"],
            "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()),
            "code_challenge_method": "S256", "access_type": "offline" if self.offline else "online",
            "include_granted_scopes": "false", "prompt": "consent select_account" if self.offline else "select_account",
        }
        if len(self.s.allowed_domains) == 1 and not self.s.allow_any_account and not self.s.allowed_emails:
            params["hd"] = next(iter(self.s.allowed_domains))  # account chooser hint only; checked again below
        return f"{self.AUTH_URL}?{urllib.parse.urlencode(params)}", pending

    def complete(self, pending: dict[str, Any] | None, params: Mapping[str, str]) -> dict[str, Any]:
        if params.get("error"):
            raise AuthError("OAUTH_DENIED", "Google sign-in was cancelled or refused.", 400)
        if not pending or self.clock() - pending.get("created", 0) > PENDING_TTL:
            raise AuthError("OAUTH_STATE", "Sign-in expired or was started in another browser. Try again.", 400)
        if not hmac.compare_digest(str(params.get("state") or ""), pending["state"]):
            raise AuthError("OAUTH_STATE", "Sign-in state mismatch. Try again.", 400)
        code = params.get("code")
        if not code:
            raise AuthError("OAUTH_STATE", "Sign-in response without authorization code.", 400)
        status, tok = self.http("POST", self.TOKEN_URL, {
            "code": code, "client_id": self.s.client_id, "client_secret": self.s.client_secret,
            "redirect_uri": self.redirect_uri, "grant_type": "authorization_code",
            "code_verifier": pending["verifier"]}, None)
        if status != 200 or not tok.get("access_token"):
            raise AuthError("OAUTH_TOKEN", f"Google did not issue a token (HTTP {status}). Try again.", 502)
        granted = set(str(tok.get("scope") or "").split())
        if DRIVE_READONLY not in granted and not self.s.shared_reader:
            self.revoke(tok["access_token"])
            raise AuthError("DRIVE_SCOPE_NOT_GRANTED", "Read-only Google Drive access was not granted. Sign in again "
                            "and allow 'See and download your Google Drive files'.", 403)
        if granted & WRITE_SCOPES:
            self.revoke(tok["access_token"])
            raise AuthError("SCOPE_TOO_BROAD", "The token allows changes to Google Drive; only read-only access "
                            "is accepted. Sign in again.", 403)
        claims = _jwt_claims(tok.get("id_token") or "")  # 'openid' is requested, so an ID token is mandatory
        if (not claims or claims.get("aud") != self.s.client_id or
                claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com") or
                not hmac.compare_digest(str(claims.get("nonce") or ""), pending["nonce"])):
            self.revoke(tok["access_token"])
            raise AuthError("OAUTH_ID_TOKEN", "Sign-in response could not be verified. Try again.", 400)
        st, info = self.http("GET", self.USERINFO_URL, None, {"Authorization": f"Bearer {tok['access_token']}"})
        email = str(info.get("email") or "").lower()
        if st != 200 or not email or info.get("email_verified") is False:
            self.revoke(tok["access_token"])
            raise AuthError("OAUTH_USERINFO", "Google did not confirm a verified e-mail address.", 403)
        if not self.s.email_allowed(email):
            self.revoke(tok["access_token"])
            raise AuthError("NOT_ALLOWED", f"{email} is not authorised to use this dashboard. Ask the NGM "
                            "administrator to add your account.", 403)
        out = {"email": email, "access_token": tok["access_token"],
               "expires_at": self.clock() + float(tok.get("expires_in") or 3600), "scope": sorted(granted)}
        if self.offline and tok.get("refresh_token"):
            out["refresh_token"] = tok["refresh_token"]
        return out

    def refresh(self, refresh_token: str) -> dict[str, Any]:
        """A new access token from the refresh token (same account, read-only scope re-checked)."""
        status, tok = self.http("POST", self.TOKEN_URL, {
            "client_id": self.s.client_id, "client_secret": self.s.client_secret,
            "refresh_token": refresh_token, "grant_type": "refresh_token"}, None)
        if status != 200 or not tok.get("access_token"):
            raise AuthError("AUTH_EXPIRED", "Google sign-in has expired and could not be renewed. Sign in again with "
                                            "the same account - the loaded model is kept.", 401)
        granted = set(str(tok.get("scope") or "").split())
        if granted and (DRIVE_READONLY not in granted or granted & WRITE_SCOPES):
            self.revoke(tok["access_token"])
            raise AuthError("SCOPE_TOO_BROAD", "The renewed token does not have read-only Drive access only. "
                                               "Sign in again.", 403)
        return {"access_token": tok["access_token"], "expires_at": self.clock() + float(tok.get("expires_in") or 3600),
                "scope": sorted(granted) if granted else None}

    def revoke(self, token: str | None) -> None:
        if token:
            self.http("POST", self.REVOKE_URL, {"token": token}, None)


# --------------------------------------------------------------------------- IAP
VerifierFn = Callable[[str, str], "dict[str, Any]"]


def verify_iap_jwt(token: str, audience: str) -> dict[str, Any]:
    """Verify an Identity-Aware Proxy assertion (ES256, Google's IAP keys)."""
    from google.auth.transport import requests as ga_requests
    from google.oauth2 import id_token

    return id_token.verify_token(token, ga_requests.Request(), audience=audience, certs_url=IAP_CERTS_URL)


def iap_identity(headers: Mapping[str, str], audience: str, verifier: VerifierFn | None = None) -> str | None:
    token = headers.get("X-Goog-IAP-JWT-Assertion") or headers.get("x-goog-iap-jwt-assertion")
    if not token:
        return None
    try:
        claims = (verifier or verify_iap_jwt)(token, audience)
    except Exception:  # invalid / expired / wrong audience
        return None
    email = str(claims.get("email") or "").lower()
    return email or None
