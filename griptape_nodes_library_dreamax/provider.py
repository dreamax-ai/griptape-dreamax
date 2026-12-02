"""DreamAX v1 API adapter, based on the official API reference."""

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any
from urllib.parse import quote, urljoin, urlsplit
from uuid import uuid4

import httpx

from griptape_nodes_library_dreamax.models import MediaType, Model, NamedResource

TRANSIENT_HTTP_STATUSES = {429, 502, 503, 504}
RUNNING_JOB_STATUSES = {"pending", "processing"}
SUCCESS_JOB_STATUSES = {"completed", "partial"}
FAILURE_JOB_STATUSES = {"failed", "cancelled"}
MODEL_CATEGORY = "generation"
DREAMAX_BASE_URL = "https://dreamax.ai"
COMPLETED_MEDIA_WAIT_SECONDS = 1200


class DreamAXConfigurationError(ValueError):
    """Invalid local configuration or input."""


class DreamAXAPIError(RuntimeError):
    """A provider error with safe, actionable details."""


class DreamAXSubmissionUnknownError(DreamAXAPIError):
    """A submission may have reached the server, but no job ID was received."""


def redact(value: Any, api_key: str = "") -> Any:
    """Remove credentials from API details before they reach outputs or logs."""
    if isinstance(value, dict):
        return {
            key: "[REDACTED]"
            if key.lower().replace("_", "")
            in {"token", "apikey", "authorization", "dreamaxapikey", "dreaaxkey", "secret", "recordaccess"}
            else redact(item, api_key)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact(item, api_key) for item in value]
    if isinstance(value, str) and api_key:
        return value.replace(api_key, "[REDACTED]")
    return value


def validate_media_url(value: Any) -> str:
    if not isinstance(value, str):
        raise DreamAXAPIError("생성 결과에 미디어 URL이 없습니다.")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise DreamAXAPIError("생성 결과에 올바른 미디어 HTTP(S) URL이 없습니다.")
    return value


@dataclass(frozen=True)
class GenerationRequest:
    media_type: MediaType
    model: str
    prompt: str
    parameters: dict[str, Any] = field(default_factory=dict)
    references: list[dict[str, Any]] = field(default_factory=list)
    project_id: str = ""
    project_board_id: str = ""
    project_task_id: str = ""
    idempotency_key: str = ""
    resume_job_id: str = ""

    def payload(self) -> dict[str, Any]:
        payload = {
            "model_id": self.model,
            "prompt": self.prompt,
            "params": self.parameters,
            "references": self.references,
            "idempotency_key": self.idempotency_key or str(uuid4()),
        }
        for key in ("project_id", "project_board_id", "project_task_id"):
            if value := getattr(self, key):
                payload[key] = value
        return payload


@dataclass(frozen=True)
class GenerationResult:
    media_url: str
    request_id: str = ""
    provider_response: dict[str, Any] = field(default_factory=dict)
    media_urls: tuple[str, ...] = ()
    status: str = "completed"
    media_ids: tuple[str, ...] = ()


class DreamAXProvider:
    def __init__(
        self,
        base_url: str = DREAMAX_BASE_URL,
        *,
        poll_interval: float = 3,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.strip().rstrip("/")
        self.poll_interval = poll_interval
        self._transport = transport

    def validate_configuration(self) -> None:
        parsed = urlsplit(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise DreamAXConfigurationError("올바른 DreamAX HTTPS 서버 URL이 필요합니다.")

    def _url(self, path: str) -> str:
        return self.base_url + path

    @staticmethod
    def _headers(api_key: str) -> dict[str, str]:
        if not api_key.strip():
            raise DreamAXConfigurationError("DREAMAX_API_KEY를 설정하세요.")
        return {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}

    @staticmethod
    def _data(response: httpx.Response, api_key: str) -> Any:
        try:
            body = response.json()
        except ValueError:
            raise DreamAXAPIError(f"DreamAX HTTP {response.status_code}: JSON 응답이 아닙니다.") from None
        if not response.is_success or not isinstance(body, dict) or body.get("success") is not True:
            detail = body.get("detail", body.get("message", "잘못된 응답")) if isinstance(body, dict) else "잘못된 응답"
            raise DreamAXAPIError(f"DreamAX HTTP {response.status_code}: {redact(detail, api_key)}")
        if "data" not in body:
            raise DreamAXAPIError("DreamAX 응답에 data가 없습니다.")
        return body["data"]

    @staticmethod
    def _model_text(item: dict[str, Any], keys: tuple[str, ...], fallback: str = "") -> str:
        """Read model display text, preserving container and field precedence."""
        containers = [item]
        containers.extend(
            value for key in ("model", "metadata", "config") if isinstance((value := item.get(key)), dict)
        )
        for container in containers:
            for key in keys:
                value = container.get(key)
                if isinstance(value, str) and value.strip() and value.strip() != fallback:
                    return value.strip()
        return fallback

    @staticmethod
    def _models(data: Any, media_type: MediaType) -> tuple[Model, ...]:
        if not isinstance(data, list):
            raise DreamAXAPIError("DreamAX 모델 목록 응답이 배열이 아닙니다.")
        models = []
        seen = set()
        for item in data:
            if not isinstance(item, dict):
                raise DreamAXAPIError("DreamAX 모델 항목이 객체가 아닙니다.")
            if item.get("media_type") != media_type or item.get("is_active") is not True:
                continue
            if item.get("category") != MODEL_CATEGORY:
                continue
            model_id = item.get("model_id")
            if not isinstance(model_id, str) or not model_id or model_id in seen:
                raise DreamAXAPIError("DreamAX 모델 ID가 없거나 중복되었습니다.")
            seen.add(model_id)
            models.append(
                Model(
                    model_id,
                    DreamAXProvider._model_text(
                        item, ("name", "display_name", "model_name", "label", "title"), model_id
                    ),
                    item.get("input_schema") or {},
                    item.get("reference_schema") or {},
                    DreamAXProvider._model_text(item, ("brand", "brand_name", "provider")),
                )
            )
        return tuple(models)

    def list_models(self, media_type: MediaType, *, api_key: str, project_id: str = "") -> tuple[Model, ...]:
        """Bounded read for the synchronous Griptape refresh-button callback."""
        self.validate_configuration()
        params = {"media_type": media_type, "category": MODEL_CATEGORY}
        if project_id:
            params["project_id"] = project_id
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                response = client.get(self._url("/api/generate/models"), headers=self._headers(api_key), params=params)
            return self._models(self._data(response, api_key), media_type)
        except httpx.RequestError:
            raise DreamAXAPIError("DreamAX 모델 목록을 조회하지 못했습니다. 서버 주소와 연결을 확인하세요.") from None

    @staticmethod
    def _named_resources(data: Any, id_key: str, *, exclude_archived: bool = False) -> tuple[NamedResource, ...]:
        if not isinstance(data, list):
            raise DreamAXAPIError("DreamAX 프로젝트 항목 목록 응답이 배열이 아닙니다.")
        resources = []
        seen = set()
        for item in data:
            if not isinstance(item, dict):
                raise DreamAXAPIError("DreamAX 프로젝트 항목이 객체가 아닙니다.")
            if exclude_archived and item.get("phase") == "archived":
                continue
            if item.get("accessible") is False:
                continue
            resource_id, name = item.get(id_key), item.get("name")
            if not isinstance(resource_id, str) or not resource_id or resource_id in seen:
                raise DreamAXAPIError(f"DreamAX 응답의 {id_key}가 없거나 중복되었습니다.")
            if not isinstance(name, str) or not name.strip():
                raise DreamAXAPIError(f"DreamAX 응답의 {id_key} 이름이 없습니다.")
            seen.add(resource_id)
            resources.append(NamedResource(resource_id, name.strip()))
        return tuple(resources)

    def _list_named_resources(
        self,
        path: str,
        id_key: str,
        *,
        api_key: str,
        params: dict[str, str] | None = None,
        exclude_archived: bool = False,
    ) -> tuple[NamedResource, ...]:
        self.validate_configuration()
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                response = client.get(self._url(path), headers=self._headers(api_key), params=params)
            return self._named_resources(self._data(response, api_key), id_key, exclude_archived=exclude_archived)
        except httpx.RequestError:
            raise DreamAXAPIError("DreamAX 프로젝트 정보를 조회하지 못했습니다. 연결을 확인하세요.") from None

    def list_projects(self, *, api_key: str) -> tuple[NamedResource, ...]:
        return self._list_named_resources("/api/account/projects", "project_id", api_key=api_key, exclude_archived=True)

    def list_project_boards(self, project_id: str, *, api_key: str) -> tuple[NamedResource, ...]:
        return self._list_named_resources(
            f"/api/tenant/projects/{quote(project_id, safe='')}/boards", "project_board_id", api_key=api_key
        )

    def list_project_tasks(
        self, project_id: str, *, api_key: str, project_board_id: str = ""
    ) -> tuple[NamedResource, ...]:
        params = {"project_board_id": project_board_id, "sort": "name"} if project_board_id else {"sort": "name"}
        self.validate_configuration()
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                headers = self._headers(api_key)
                membership = self._data(client.get(self._url("/api/account/membership"), headers=headers), api_key)
                membership_id = membership.get("membership_id") if isinstance(membership, dict) else None
                if not isinstance(membership_id, str) or not membership_id.strip():
                    raise DreamAXAPIError("현재 사용자의 membership_id를 확인할 수 없습니다.")
                data = self._data(
                    client.get(
                        self._url(f"/api/tenant/projects/{quote(project_id, safe='')}/tasks"),
                        headers=headers,
                        params=params,
                    ),
                    api_key,
                )
            if not isinstance(data, list):
                raise DreamAXAPIError("DreamAX 태스크 목록 응답이 배열이 아닙니다.")
            assigned = [
                item for item in data if isinstance(item, dict) and item.get("assignee_membership_id") == membership_id
            ]
            return self._named_resources(assigned, "project_task_id")
        except httpx.RequestError:
            raise DreamAXAPIError("내 담당 태스크를 조회하지 못했습니다. 연결을 확인하세요.") from None

    async def _request(self, client: httpx.AsyncClient, method: str, path: str, *, api_key: str, **kwargs: Any) -> Any:
        # GETs may be retried; billable POSTs are never automatically repeated.
        for attempt in range(3):
            try:
                response = await client.request(method, self._url(path), headers=self._headers(api_key), **kwargs)
            except httpx.RequestError:
                if method == "GET" and attempt < 2:
                    await asyncio.sleep(self.poll_interval)
                    continue
                error_type = (
                    DreamAXSubmissionUnknownError
                    if method == "POST" and path == "/api/generate/jobs"
                    else DreamAXAPIError
                )
                raise error_type(
                    "DreamAX 연결 오류입니다. 제출 중이었다면 idempotency_key_used로 재시도해 중복 생성을 방지하세요."
                ) from None
            if method == "GET" and response.status_code in TRANSIENT_HTTP_STATUSES and attempt < 2:
                try:
                    delay = min(60, max(self.poll_interval, float(response.headers.get("Retry-After", "3"))))
                except ValueError:
                    delay = self.poll_interval
                await asyncio.sleep(delay)
                continue
            try:
                return self._data(response, api_key)
            except DreamAXAPIError:
                if method == "POST" and path == "/api/generate/jobs":
                    try:
                        body = response.json()
                    except ValueError:
                        body = None
                    rejected = isinstance(body, dict) and body.get("success") is False
                    if response.status_code >= 500 or (response.is_success and not rejected):
                        raise DreamAXSubmissionUnknownError(
                            "DreamAX submission response could not be verified. Do not automatically resubmit."
                        ) from None
                raise
        raise AssertionError("Unreachable retry state")

    async def _get_model(self, client: httpx.AsyncClient, request: GenerationRequest, api_key: str) -> Model:
        data = await self._request(
            client,
            "GET",
            f"/api/generate/models/{quote(request.model, safe='')}",
            api_key=api_key,
        )
        models = self._models([data], request.media_type)
        if not models or models[0].id != request.model:
            raise DreamAXConfigurationError("선택한 모델은 이 미디어 유형의 활성 생성 모델이 아닙니다.")
        return models[0]

    async def reference_from_media(
        self,
        media_id: str,
        *,
        target_media_type: MediaType,
        project_id: str,
        api_key: str,
    ) -> str:
        payload = {"media_id": media_id, "target_media_type": target_media_type}
        if project_id:
            payload["project_id"] = project_id
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, transport=self._transport) as client:
            data = await self._request(
                client, "POST", "/api/generate/references/from-media", api_key=api_key, json=payload
            )
        return self._reference_id(data)

    async def upload_reference(
        self,
        content: bytes,
        file_name: str,
        media_type: str,
        *,
        target_media_type: MediaType,
        project_id: str,
        api_key: str,
    ) -> str:
        payload: dict[str, Any] = {
            "media_type": media_type,
            "file_name": file_name[:300],
            "size_bytes": len(content),
            "target_media_type": target_media_type,
        }
        if project_id:
            payload["project_id"] = project_id
        async with httpx.AsyncClient(timeout=60, follow_redirects=False, transport=self._transport) as client:
            presign = await self._request(
                client, "POST", "/api/generate/references/presign", api_key=api_key, json=payload
            )
            if not isinstance(presign, dict):
                raise DreamAXAPIError("DreamAX presign 응답이 올바르지 않습니다.")
            upload_url, token, headers = presign.get("upload_url"), presign.get("token"), presign.get("headers")
            parsed = urlsplit(upload_url) if isinstance(upload_url, str) else None
            if not parsed or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
                raise DreamAXAPIError("DreamAX가 올바른 HTTPS 업로드 URL을 반환하지 않았습니다.")
            if not isinstance(token, str) or not token or not isinstance(headers, dict):
                raise DreamAXAPIError("DreamAX presign 응답에 token 또는 headers가 없습니다.")
            try:
                uploaded = await client.put(
                    upload_url, headers={str(k): str(v) for k, v in headers.items()}, content=content
                )
            except httpx.RequestError:
                raise DreamAXAPIError("DreamAX 레퍼런스 저장소에 파일을 업로드하지 못했습니다.") from None
            if not uploaded.is_success:
                raise DreamAXAPIError(f"DreamAX 레퍼런스 업로드 실패: HTTP {uploaded.status_code}")
            confirmed = await self._request(
                client,
                "POST",
                "/api/generate/references/confirm",
                api_key=api_key,
                json={"token": token, "sha256": hashlib.sha256(content).hexdigest()},
            )
        return self._reference_id(confirmed)

    @staticmethod
    def _reference_id(data: Any) -> str:
        reference_id = data.get("reference_id") if isinstance(data, dict) else None
        if not isinstance(reference_id, str) or not reference_id:
            raise DreamAXAPIError("DreamAX 레퍼런스 응답에 reference_id가 없습니다.")
        return reference_id

    @staticmethod
    def _validate_prompt(request: GenerationRequest, model: Model) -> None:
        model_limit = model.input_schema.get("prompt_max_chars") or 10000
        limit = min(40000, model_limit)
        if len(request.prompt) > limit:
            raise DreamAXConfigurationError(f"이 모델의 프롬프트 제한은 {limit}자입니다.")

    async def _start_job(
        self,
        client: httpx.AsyncClient,
        request: GenerationRequest,
        api_key: str,
        validated_model: Model | None = None,
    ) -> dict[str, Any]:
        if request.resume_job_id:
            return await self._get_job(client, request.resume_job_id, api_key)

        model = validated_model or await self._get_model(client, request, api_key)
        self._validate_prompt(request, model)
        job = await self._request(
            client,
            "POST",
            "/api/generate/jobs",
            api_key=api_key,
            json=request.payload(),
        )
        if not isinstance(job, dict) or not isinstance(job.get("job_id"), str) or not job["job_id"].strip():
            raise DreamAXSubmissionUnknownError("DreamAX submission returned no job_id. Do not automatically resubmit.")
        return job

    async def validate_request(self, request: GenerationRequest, *, api_key: str) -> Model | None:
        self.validate_configuration()
        if request.resume_job_id:
            return None
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, transport=self._transport) as client:
            model = await self._get_model(client, request, api_key)
            self._validate_prompt(request, model)
            return model

    async def _get_job(self, client: httpx.AsyncClient, job_id: str, api_key: str) -> dict[str, Any]:
        return await self._request(
            client,
            "GET",
            f"/api/generate/jobs/{quote(job_id, safe='')}",
            api_key=api_key,
        )

    @staticmethod
    def _validate_job(job: Any, request: GenerationRequest, expected_id: str) -> tuple[dict[str, Any], str]:
        if not isinstance(job, dict) or not isinstance(job.get("job_id"), str) or not job["job_id"]:
            raise DreamAXAPIError("DreamAX 작업 응답에 job_id가 없습니다.")
        job_id = job["job_id"]
        if expected_id and job_id != expected_id:
            raise DreamAXAPIError("DreamAX 응답의 작업 ID가 요청과 일치하지 않습니다.")
        if job.get("media_type") != request.media_type:
            raise DreamAXAPIError("생성 작업의 미디어 유형이 노드와 일치하지 않습니다.")
        return job, job_id

    def _media_url(self, media: dict[str, Any]) -> str | None:
        value = media.get("file_path")
        if not isinstance(value, str) or not value.strip():
            return None
        value = value.strip()
        parsed = urlsplit(value)
        if not parsed.scheme:
            value = urljoin(f"{self.base_url}/", value.lstrip("/"))
        try:
            return validate_media_url(value)
        except DreamAXAPIError:
            return None

    def _extract_media(self, job: dict[str, Any], media_type: MediaType) -> tuple[tuple[str, ...], tuple[str, ...]]:
        media_items = []
        for media in job.get("media", []):
            url = self._media_url(media) if isinstance(media, dict) else None
            if (
                isinstance(media, dict)
                and media.get("media_type") == media_type
                and media.get("status") == "valid"
                and not media.get("deleted_at")
                and not media.get("watermarked")
                and (url or media.get("media_id"))
            ):
                media_items.append((url or "", str(media.get("media_id") or "")))
        if not media_items:
            raise DreamAXAPIError("생성은 완료됐지만 원본 미디어 URL이 아직 준비되지 않았습니다.")
        return tuple(item[0] for item in media_items), tuple(item[1] for item in media_items)

    def _completed_result(
        self,
        job: dict[str, Any],
        media_type: MediaType,
        api_key: str,
    ) -> GenerationResult:
        urls, media_ids = self._extract_media(job, media_type)
        safe_job = redact(job, api_key)
        return GenerationResult(urls[0], job["job_id"], safe_job, urls, job["status"], media_ids)

    async def _poll_job(
        self,
        client: httpx.AsyncClient,
        request: GenerationRequest,
        api_key: str,
        initial_job: Any,
        on_update: Callable[[dict[str, Any]], None] | None,
    ) -> GenerationResult:
        expected_id = request.resume_job_id
        job = initial_job
        media_deadline: float | None = None
        while True:
            job, expected_id = self._validate_job(job, request, expected_id)
            safe_job = redact(job, api_key)
            if on_update:
                on_update(safe_job)

            status = job.get("status")
            if status in SUCCESS_JOB_STATUSES:
                try:
                    return self._completed_result(job, request.media_type, api_key)
                except DreamAXAPIError:
                    now = monotonic()
                    if media_deadline is None:
                        media_deadline = now + COMPLETED_MEDIA_WAIT_SECONDS
                    if now >= media_deadline:
                        raise DreamAXAPIError(
                            "생성은 완료됐지만 원본 미디어 URL을 가져오지 못했습니다. "
                            "generation_id를 resume_job_id에 넣어 다시 조회하거나 DreamAX 보관함을 확인하세요."
                        ) from None
                    await asyncio.sleep(self.poll_interval)
                    job = await self._get_job(client, expected_id, api_key)
                    continue
            if status in FAILURE_JOB_STATUSES:
                raise DreamAXAPIError(f"DreamAX 작업 {status}: {safe_job.get('failure_reasons', [])}")
            if status not in RUNNING_JOB_STATUSES:
                raise DreamAXAPIError(f"알 수 없는 DreamAX 작업 상태: {redact(status, api_key)}")

            await asyncio.sleep(self.poll_interval)
            job = await self._get_job(client, expected_id, api_key)

    async def download_image(self, media_id: str, *, api_key: str) -> bytes:
        """Download a PNG image using authenticated DreamAX file access."""
        content = await self._download_media(media_id, api_key=api_key, image=True)
        if not content.startswith(b"\x89PNG\r\n\x1a\n"):
            raise DreamAXAPIError("다운로드 응답이 PNG 이미지가 아닙니다.")
        return content

    async def download_video(self, media_id: str, *, api_key: str) -> tuple[bytes, str]:
        """Download the original video, retaining its container extension."""
        content = await self._download_media(media_id, api_key=api_key, image=False)
        if len(content) >= 12 and content[4:8] == b"ftyp":
            return content, "mov" if content[8:12] == b"qt  " else "mp4"
        if content.startswith(b"\x1a\x45\xdf\xa3"):
            return content, "webm"
        raise DreamAXAPIError("다운로드 응답이 지원되는 비디오(MP4/MOV/WebM)가 아닙니다.")

    def _file_headers(self, url: str, api_key: str) -> dict[str, str]:
        """Authenticate DreamAX storage without forwarding the key to external URLs."""
        target, origin = httpx.URL(url), httpx.URL(self.base_url)
        if (
            target.scheme == "https"
            and (target.scheme, target.host, target.port) == (origin.scheme, origin.host, origin.port)
            and target.path.startswith("/files/")
        ):
            return self._headers(api_key)
        return {}

    def _video_download_url(self, response: httpx.Response, media_id: str, api_key: str) -> str:
        media = self._data(response, api_key)
        if (
            not isinstance(media, dict)
            or media.get("media_id") != media_id
            or media.get("media_type") != "video"
            or media.get("status") != "valid"
            or media.get("watermarked")
            or media.get("deleted_at")
        ):
            raise DreamAXAPIError("비디오 원본이 유효하지 않거나 접근이 제한되었습니다.")
        url = self._media_url(media)
        if not url or urlsplit(url).scheme != "https":
            raise DreamAXAPIError("비디오 file_path에 유효한 HTTPS URL이 없습니다.")
        return url

    async def _download_media(self, media_id: str, *, api_key: str, image: bool) -> bytes:
        if not media_id:
            raise DreamAXAPIError("생성 결과에 media_id가 없습니다.")
        async with httpx.AsyncClient(
            timeout=60 if image else 180, follow_redirects=False, transport=self._transport
        ) as client:
            try:
                path = f"/api/manage/media/{quote(media_id, safe='')}"
                if image:
                    path += "/download"
                response = await client.get(
                    self._url(path),
                    params={"format": "png"} if image else None,
                    headers=self._headers(api_key),
                )
                original_resolved = False
                if not image and response.status_code == 200:
                    # The conversion /download endpoint is image-only. Video uses its original URL.
                    url = self._video_download_url(response, media_id, api_key)
                    original_resolved = True
                    response = await client.get(url, headers=self._file_headers(url, api_key))
                if response.status_code == 307 and (image or original_resolved):
                    location = response.headers.get("Location")
                    url = validate_media_url(urljoin(str(response.url), location) if location else None)
                    if urlsplit(url).scheme != "https":
                        raise DreamAXAPIError("다운로드 주소가 HTTPS가 아닙니다.")
                    # DreamAX file signatures are bound to the API key; external storage gets no key.
                    response = await client.get(url, headers=self._file_headers(url, api_key))
                if response.status_code != 200:
                    raise DreamAXAPIError(f"미디어 다운로드 실패: HTTP {response.status_code}")
                return response.content
            except httpx.RequestError:
                raise DreamAXAPIError("미디어 다운로드 연결 오류입니다. 기존 작업 ID로 다시 조회하세요.") from None

    async def generate(
        self,
        request: GenerationRequest,
        *,
        api_key: str,
        on_update: Callable[[dict[str, Any]], None] | None = None,
        validated_model: Model | None = None,
    ) -> GenerationResult:
        self.validate_configuration()
        async with httpx.AsyncClient(timeout=30, follow_redirects=False, transport=self._transport) as client:
            job = await self._start_job(client, request, api_key, validated_model)
            return await self._poll_job(client, request, api_key, job, on_update)
