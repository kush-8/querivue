"""Local-only HTTP delivery of explicit published artifacts."""

import ipaddress
from contextlib import ExitStack
from urllib.parse import urlsplit
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.handlers.asgi import ASGIRequest
from django.http import HttpResponse, StreamingHttpResponse

from .artifact_download import ArtifactGone, ArtifactNotFound, open_published_artifact
from .r2 import R2Config, R2Error, R2Transport


class _ClosingStreamResponse(StreamingHttpResponse):
    def __init__(self, *args, resource_stack, **kwargs):
        self._resource_stack = resource_stack
        super().__init__(*args, **kwargs)

    def close(self):
        try:
            self._resource_stack.close()
        finally:
            super().close()


def _local_guard(request):
    configured = urlsplit(settings.QUERIVUE_DOWNLOAD_ORIGIN)
    if (configured.scheme != "http" or configured.hostname not in ("localhost", "127.0.0.1", "::1")
            or configured.username or configured.password or configured.path or configured.query or configured.fragment):
        return False
    try:
        remote = ipaddress.ip_address(request.META.get("REMOTE_ADDR", ""))
    except ValueError:
        return False
    if not remote.is_loopback or request.META.get("HTTP_HOST") != configured.netloc:
        return False
    if any(key == "HTTP_FORWARDED" or key == "HTTP_X_REAL_IP" or key.startswith("HTTP_X_FORWARDED_")
           for key in request.META):
        return False
    if request.META.get("HTTP_ORIGIN", settings.QUERIVUE_DOWNLOAD_ORIGIN) != settings.QUERIVUE_DOWNLOAD_ORIGIN:
        return False
    return request.META.get("HTTP_X_QUERIVUE_CLIENT") == "web"


def _error(status):
    response = HttpResponse(status=status)
    response["Cache-Control"] = "no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def artifact_content(request, project_id, artifact_id):
    if request.method != "GET":
        result = _error(405)
        result["Allow"] = "GET"
        return result
    if not _local_guard(request):
        return _error(403)
    try:
        raw_chat = request.META.get("HTTP_X_QUERIVUE_CHAT", "")
        chat_id = UUID(raw_chat)
        if str(chat_id) != raw_chat:
            raise ValueError("noncanonical Chat identity")
    except ValueError:
        return _error(404)
    try:
        from .artifact_download import resolve_artifact
        resolve_artifact(project_id, artifact_id, chat_id)
    except ArtifactNotFound:
        return _error(404)
    except ArtifactGone:
        return _error(410)
    stack = ExitStack()
    try:
        transport = R2Transport(R2Config.from_env())
        file, length, media_type, eligible = stack.enter_context(open_published_artifact(
            project_id, artifact_id, chat_id, transport=transport))
        if not eligible():
            raise ArtifactGone()

        def read_chunk():
            if not eligible():
                return None
            chunk = file.read(1024 * 1024)
            if not chunk or not eligible():
                return None
            return chunk

        def chunks():
            try:
                while True:
                    chunk = read_chunk()
                    if chunk is None:
                        return
                    yield chunk
            finally:
                stack.close()

        async def async_chunks():
            try:
                while True:
                    chunk = await sync_to_async(read_chunk, thread_sensitive=True)()
                    if chunk is None:
                        return
                    yield chunk
            finally:
                await sync_to_async(stack.close, thread_sensitive=True)()

        stream = async_chunks() if isinstance(request, ASGIRequest) else chunks()
        response = _ClosingStreamResponse(stream, resource_stack=stack,
            content_type="application/octet-stream")
        response["Content-Length"] = str(length)
        response["Content-Disposition"] = f'attachment; filename="artifact-{artifact_id}.bin"'
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
    except ArtifactNotFound:
        return _error(404)
    except ArtifactGone:
        return _error(410)
    except (R2Error, OSError):
        return _error(503)
    finally:
        if "response" not in locals():
            stack.close()
