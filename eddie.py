"""Eddie AI HTTP flows: email-code signup, referral attribution, first import."""

from __future__ import annotations

import asyncio
import random
import string
import time
import uuid
import wave
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, quote, urlparse

import httpx

from config import Config
from errors import StoppedError
from tempmail import TempMailError

Progress = Callable[[str], Awaitable[None]]


class EddieError(Exception):
    pass


def callback_url_for(link: str, config: Config) -> str:
    """Turn any invite link the user pasted into the post-signin app URL."""
    parsed = urlparse(link if "://" in link else "https://" + link)
    query = parse_qs(parsed.query)

    if "invite" in query:
        slug = query["invite"][0]
        return f"{config.app_base}/new?invite={quote(slug)}&utm_source=referral_invite"

    marker = "/invite/"
    if marker in parsed.path:
        slug = parsed.path.split(marker, 1)[1].strip("/")
        if slug:
            return f"{config.app_base}/new?invite={quote(slug)}&utm_source=referral_invite"

    if parsed.netloc.lower().endswith("heyeddie.ai") and parsed.path in ("", "/", "/new"):
        return f"{config.app_base}/new?{parsed.query or 'ref=1'}"

    return f"{config.app_base}/new?ref=1"


class EddieSession:
    """One authenticated Eddie account, with its own cookie jar."""

    def __init__(self, client: httpx.AsyncClient, email: str, callback_url: str, config: Config):
        self.client = client
        self.email = email
        self.callback_url = callback_url
        self.config = config

    @classmethod
    async def signup(
        cls,
        http: httpx.AsyncClient,
        email: str,
        invite_url: str,
        code_provider: Callable[[], Awaitable[str]],
        config: Config,
        progress: Progress | None = None,
        cancel: asyncio.Event | None = None,
    ) -> "EddieSession":
        if cancel is not None and cancel.is_set():
            raise StoppedError("stopped before signup")
        base = config.app_base

        # Eddie's browser JS stamps an eddie_visitor_id cookie on every visit.
        # Referral attribution may key off it together with eddie_ref.
        visitor = (
            f"eddie_{int(time.time() * 1000)}_"
            + "".join(random.choices(string.ascii_lowercase + string.digits, k=12))
        )
        http.cookies.set("eddie_visitor_id", visitor, domain=".heyeddie.ai")

        # "Open the link in a web browser" — the invite must be visited before signup.
        try:
            invite_response = await http.get(invite_url, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise EddieError(f"could not open invite link: {exc}") from exc

        effective_link = str(invite_response.url) or invite_url
        callback_url = callback_url_for(effective_link, config)
        if progress:
            await progress(f"invite opened · callback {callback_url.split('?', 1)[-1][:60]}")

        # Mimic the browser JS on /new?ref=1 while still signed out, so the
        # eddie_ref cookie from /ref/<code> is actually consumed.
        try:
            await http.get(callback_url)
            await http.post(
                f"{base}/api/attribution/landing",
                json={"href": effective_link, "referrer": None},
            )
            await http.get(f"{base}/api/user-referrals/inviter")
        except httpx.HTTPError:
            pass

        csrf_response = await http.get(f"{base}/api/auth/csrf")
        if csrf_response.status_code != 200:
            raise EddieError(f"csrf fetch failed ({csrf_response.status_code})")
        csrf_token = csrf_response.json().get("csrfToken", "")

        async def request_code() -> None:
            for attempt in range(4):
                if cancel is not None and cancel.is_set():
                    raise StoppedError("stopped while requesting code")
                start = await http.post(
                    f"{base}/api/auth/native/start", json={"email": email.lower()}
                )
                if start.status_code == 200 and start.json().get("ok") is True:
                    return
                if start.status_code == 429 and attempt < 3:
                    await asyncio.sleep(8 * (attempt + 1))
                    continue
                raise EddieError(
                    f"code request failed ({start.status_code}): {start.text[:200]}"
                )

        code = ""
        for attempt in range(3):
            await request_code()
            if progress:
                await progress("email code requested" if not attempt else "code re-requested")
            try:
                code = await code_provider()
                break
            except TempMailError:
                if attempt == 2:
                    raise
                await asyncio.sleep(5)
        if progress:
            await progress(f"code received · {code[:2]}****")

        verify = await http.post(
            f"{base}/api/auth/callback/workos-magic",
            data={
                "csrfToken": csrf_token,
                "email": email.lower(),
                "code": code,
                "callbackUrl": callback_url,
                "json": "true",
                "redirect": "false",
            },
        )
        payload: dict[str, Any] = {}
        if verify.headers.get("content-type", "").startswith("application/json"):
            try:
                payload = verify.json() if verify.content else {}
            except ValueError:
                payload = {}
        if verify.status_code != 200 or (isinstance(payload, dict) and payload.get("error")):
            raise EddieError(f"code exchange failed ({verify.status_code}): {payload or verify.text[:200]}")

        session = await http.get(f"{base}/api/auth/session")
        session_payload: dict[str, Any] = {}
        try:
            session_payload = session.json() if session.content else {}
        except ValueError:
            session_payload = {}
        if session.status_code != 200 or not (isinstance(session_payload, dict) and session_payload.get("user")):
            raise EddieError("session was not created after code exchange")

        # Load the post-signin page and fire the inviter call again after login.
        await http.get(callback_url)
        try:
            await http.get(f"{base}/api/user-referrals/inviter")
        except httpx.HTTPError:
            pass
        if progress:
            await progress("account created and signed in")

        return cls(http, email, callback_url, config)

    async def _json(self, method: str, path: str, *, body: dict[str, Any] | None = None) -> Any:
        url = path if path.startswith("http") else self.config.app_base + path
        try:
            response = await self.client.request(method, url, json=body)
        except httpx.HTTPError as exc:
            raise EddieError(f"network error on {method} {path}: {exc}") from exc
        if response.status_code >= 400:
            raise EddieError(f"{method} {path} returned {response.status_code}: {response.text[:300]}")
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {}

    async def credit_state(self) -> dict[str, Any]:
        """Return the workspaces envelope and grant notice from /api/credits/workspaces.

        Shape matches Eddie's response: {"workspaces": [..], "grantNotice": {...}}.
        Empty dict on transient parse failure so the caller can fall back without
        crashing the worker on a half-rendered JSON document.
        """
        data = await self._json("GET", "/api/credits/workspaces")
        if not isinstance(data, dict):
            return {}
        results = data.get("results", data)
        if not isinstance(results, dict):
            return {}
        return results

    async def personal_workspace_id(self) -> str:
        data = await self._json("GET", "/api/credits/workspaces")
        results = data.get("results", data) if isinstance(data, dict) else {}
        workspaces = results.get("workspaces", []) if isinstance(results, dict) else []
        for workspace in workspaces:
            if workspace.get("type") == "personal":
                return str(workspace["id"])
        if workspaces:
            return str(workspaces[0]["id"])
        raise EddieError("account has no workspace")

    async def credit_balance(self) -> int | None:
        data = await self._json("GET", "/api/credits/workspaces")
        results = data.get("results", data) if isinstance(data, dict) else {}
        for workspace in results.get("workspaces", []) or []:
            if workspace.get("type") == "personal":
                return workspace.get("balance")
        return None

    async def first_import(
        self,
        sample_path: Path,
        progress: Progress | None = None,
        cancel: asyncio.Event | None = None,
    ) -> dict[str, str]:
        """Upload a short spoken clip and wait until Eddie finishes the first import."""
        if not sample_path.exists():
            raise EddieError(f"sample audio is missing: {sample_path}")

        try:
            with wave.open(str(sample_path), "rb") as wav:
                rate = wav.getframerate()
                frames = wav.getnframes()
                duration = frames / rate if rate else 1.0
        except (wave.Error, EOFError, ValueError) as exc:
            raise EddieError(f"sample audio is unreadable: {exc}") from exc
        size = sample_path.stat().st_size
        filename = sample_path.name

        workspace_id = await self.personal_workspace_id()
        project_id = str(uuid.uuid4())
        file_id = str(uuid.uuid4())
        file_key = f"referral-bot/{uuid.uuid4()}/{filename}"

        before = await self._project_ids()

        # Pending-import row: makes the import visible in /api/imports and credits.
        registration = {
            "projectId": project_id,
            "name": "First import",
            "surface": "web",
            "provider": "local",
            "shape": {
                "path": "web_upload",
                "sourceMinutes": duration / 60,
                "totalBytes": size,
                "fileCount": 1,
            },
            "workspaceId": workspace_id,
        }
        await self._json("POST", "/api/imports", body=registration)

        start_payload = {
            "project_id": project_id,
            "project_name": "First import",
            "version": 5,
            "user": self.email,
            "type": "eddie_rough_cut",
            "transcription_language": "auto",
            "transcribe_with": "elevenlabs",
            "overnight": True,
            "overnight_edit_type": "stories",
            "auto_classify": True,
            "agentic_pipeline": True,
            "is_eddie_mcp": True,
            "eddie_mcp_credits": 0,
            "workspace_id": workspace_id,
            "files": [
                {
                    "file_id": file_id,
                    "media_type": "audio",
                    "file_name": filename,
                    "import_type": "web",
                    "size_bytes": size,
                }
            ],
        }
        await self._json("POST", "/api/ingest/projects/start", body=start_payload)
        if progress:
            await progress("import registered")

        upload = await self._json(
            "POST",
            "/api/ingest/uploads/initiate-multipart-upload",
            body={
                "bucket": "ingest",
                "file_key": file_key,
                "num_parts": 1,
                "content_type": "audio/wav",
            },
        )
        upload_result = upload.get("results", upload) if isinstance(upload, dict) else {}
        signed_url = upload_result["parts"][0]["signed_url"]
        upload_id = upload_result["upload_id"]

        try:
            put = await self.client.put(
                signed_url,
                content=sample_path.read_bytes(),
                headers={"Content-Type": "audio/wav"},
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            raise EddieError(f"audio upload failed: {exc}") from exc
        if put.status_code >= 400:
            raise EddieError(f"audio upload returned {put.status_code}: {put.text[:200]}")
        etag = put.headers.get("ETag", "").strip('"')
        if not etag:
            raise EddieError(
                f"audio upload succeeded but S3 returned no ETag "
                f"(headers: {dict(put.headers)!r})"
            )

        finished = await self._json(
            "POST",
            "/api/ingest/uploads/finish-multipart-upload",
            body={
                "upload_id": upload_id,
                "bucket": "ingest",
                "file_key": file_key,
                "parts": [{"PartNumber": 1, "ETag": etag}],
            },
        )
        finish_result = finished.get("results", finished) if isinstance(finished, dict) else {}
        file_uri = finish_result.get("s3_uri")
        if not file_uri:
            raise EddieError(f"upload finished without an s3 uri: {str(finished)[:200]}")
        if progress:
            await progress("audio uploaded")

        await self._json(
            "POST",
            "/api/ingest/projects/file-ingest",
            body={
                "project_id": project_id,
                "file_id": file_id,
                "file_uri": file_uri,
                "filename": filename,
                "media_type": "audio",
                "import_type": "web",
                "source_duration_sec": duration,
            },
        )
        await self._json(
            "PATCH",
            "/api/imports",
            body={"projectId": project_id, "stage": "web:uploads_done"},
        )
        if progress:
            await progress("Eddie is transcribing")

        deadline = asyncio.get_running_loop().time() + self.config.import_timeout
        last_stage = ""
        while asyncio.get_running_loop().time() < deadline:
            if cancel is not None and cancel.is_set():
                raise StoppedError("stopped while importing")
            try:
                imports = await self._json("GET", "/api/imports")
                rows = imports.get("results", {}).get("imports", [])
                for row in rows:
                    if row.get("projectId") != project_id:
                        continue
                    if row.get("status") == "failed":
                        raise EddieError(f"import failed: {row.get('error') or 'unknown error'}")
                    stage = str(row.get("stage") or "queued")
                    if stage != last_stage:
                        last_stage = stage
                        if progress:
                            await progress(f"import stage · {stage}")

                fresh = await self._project_ids()
                created = fresh - before
                if created:
                    share_id = sorted(created)[0]
                    if progress:
                        await progress("first import finished")
                    return {"share_id": share_id, "import_project_id": project_id}
            except EddieError as exc:
                if "import failed" in str(exc):
                    raise
            await asyncio.sleep(self.config.import_poll)

        raise EddieError("first import did not finish before the timeout")

    async def _project_ids(self) -> set[str]:
        data = await self._json("GET", "/api/projects")
        results = data.get("results", data) if isinstance(data, dict) else {}
        projects = results.get("projects", []) if isinstance(results, dict) else []
        return {str(p.get("shareId")) for p in projects if p.get("shareId")}
