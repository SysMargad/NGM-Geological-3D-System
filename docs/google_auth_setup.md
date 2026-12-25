# Google Drive access

A Drive link by itself grants no access. The dashboard reads a folder only with an identity that
the folder is shared with, and only with the **read-only** Drive scope. Folders are never made
public.

Two modes are supported (`NGM_AUTH_MODE`):

| Mode | Who reads Drive | When to use |
|---|---|---|
| `oauth` (recommended) | Each signed-in user, with **their own** read-only token | Users see exactly the folders their Google account can open. |
| `service_account` | One read-only service account | Central access; only behind platform access control (IAP). |
| `demo` | nobody — synthetic data only | Local development and UI checks. |

## Mode `oauth` — sign in with Google

1. **Google Cloud console → APIs & Services → Library:** enable *Google Drive API*.
2. **OAuth consent screen**
   - User type **Internal** if the company uses Google Workspace: only company accounts can sign
     in and no Google verification is needed.
   - With **External**, `drive.readonly` is a *restricted* scope: the app stays in *Testing*
     (named test users only) unless Google verifies it. Prefer Internal.
   - Scopes: `openid`, `email`, `https://www.googleapis.com/auth/drive.readonly`. Nothing else.
3. **Credentials → Create credentials → OAuth client ID → Web application**
   - Authorized redirect URI: `https://<dashboard URL>/auth/callback` — on Render
     `https://<service-name>.onrender.com/auth/callback` (the URL at the top of the Render service
     page; https, no trailing slash). *Authorized JavaScript origins* are not needed: the sign-in
     runs on the server.
   - Copy the client ID (configuration) and the client secret (secret). Never commit the
     downloaded `client_secret_….json` (`.gitignore` blocks it) and never paste it into chat or
     tickets; delete it once the values are stored in the host.
4. **Configure the service** (Render *Environment* or Cloud Run env + Secret Manager, see
   [hosting.md](hosting.md)):

| Variable | Value |
|---|---|
| `NGM_AUTH_MODE` | `oauth` |
| `NGM_PUBLIC_URL` | `https://<dashboard URL>` (https required). On Render optional: `RENDER_EXTERNAL_URL` is used |
| `GOOGLE_OAUTH_CLIENT_ID` | `….apps.googleusercontent.com` |
| `GOOGLE_OAUTH_CLIENT_SECRET` | host secret (Render environment / Secret Manager) — never in the repository or the browser |
| `NGM_ALLOWED_DOMAINS` | company e-mail domain(s), comma separated |
| `NGM_ALLOWED_EMAILS` | optional individual accounts (e.g. contractors) |
| `NGM_ALLOW_ANY_GOOGLE_ACCOUNT` | leave unset; `true` admits every Google account |

**What the server checks at sign-in:** state and PKCE (S256) and nonce; the ID token's audience,
issuer and nonce; a verified e-mail on the allowlist; the granted scopes include
`drive.readonly` and **no** write scope (a token that could modify Drive is revoked and refused).
The token stays in server memory for that session only, is never sent to the browser, and is
revoked at sign-out. When it expires the user signs in again; the loaded model stays visible.

**For users:** the folder owner shares the folder with the user's Google account (*Viewer* is
enough). If access fails, the dashboard says so and explains this — it never asks to make a
folder public.

## Shared reader (v5.4)

`NGM_AUTH_MODE=oauth` + `NGM_DRIVE_ACCESS=service_account`: Google sign-in and the allowlist
(`NGM_ALLOWED_EMAILS` / `NGM_ALLOWED_DOMAINS`) remain the access control, but the sign-in asks for the
e-mail only (`openid email`, no Drive scope, no refresh token) and Drive is read with one read-only
service account. Every allowed user then sees what is shared with that account — also people without
access to the Drive folders themselves. `NGM_ALLOW_ANY_GOOGLE_ACCOUNT` is refused in this mode.

1. Google Cloud Console (the project of the OAuth client) → **IAM & Admin → Service Accounts →
   Create service account** (a name such as `ngm-dashboard-reader`; no project roles are needed).
2. The account → **Keys → Add key → Create new key → JSON**. The file downloads once; keep it out of
   the repository and of chats. (An organisation policy `iam.disableServiceAccountKeyCreation` can block
   this — an organisation administrator decides.)
3. **APIs & Services → Library → Google Drive API** must be enabled (it is, for the OAuth sign-in).
4. Google Drive: share the project folder and the central DEM repository folder with the service
   account's e-mail (`...@<project>.iam.gserviceaccount.com`) as **Viewer** (shared drive: Manage
   members → Viewer). A Workspace policy that blocks sharing outside the organisation can refuse this.
5. Render → Environment: `GOOGLE_SERVICE_ACCOUNT_JSON` = the whole JSON file content,
   `NGM_DRIVE_ACCESS` = `service_account` → Save. `/healthz` → `drive_access: "service_account"`.

Because no Drive scope is requested, the OAuth consent screen no longer needs Google's restricted-scope
verification: with an **External** app, people outside the company can be admitted (Testing → test users,
or published with the non-sensitive `openid email` scopes only).

## Mode `service_account` — behind Identity-Aware Proxy

1. Create a service account **without any project roles**. Create a JSON key and store it in
   Secret Manager as `ngm-drive-reader-key` (or let the platform team provide it).
2. Share each project folder with the service-account e-mail as **Viewer**.
3. Put the Cloud Run service behind **IAP** and allow only the company group (not available on
   Render — use `oauth` mode there).
4. Configure:

| Variable | Value |
|---|---|
| `NGM_AUTH_MODE` | `service_account` |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | from Secret Manager |
| `NGM_ACCESS_GATE` | `iap` |
| `NGM_IAP_AUDIENCE` | the IAP audience shown in the IAP settings of the service |

Every request must carry a valid IAP assertion (`X-Goog-IAP-JWT-Assertion`, verified against
Google's IAP keys); its e-mail becomes the session user, and a session never crosses users. The
server refuses to start in this mode without an access gate.

The same read-only service account is used by the *Real-data integration test* workflow
(`GOOGLE_SERVICE_ACCOUNT_JSON` repository secret, private repository only).

## Development in a private Codespace

`NGM_AUTH_MODE=service_account NGM_ACCESS_GATE=codespaces` works only inside a GitHub Codespace
(port visibility *Private*). It is for development, not for users.
