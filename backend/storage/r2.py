from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import UUID


MAX_OBJECT_BYTES = 2 * 1024 * 1024 * 1024
MAX_TRANSFER_SECONDS = 15 * 60
_CHUNK_BYTES = 1024 * 1024
_ACCOUNT_ID = re.compile(r"[0-9a-fA-F]{32}")
_BUCKET_NAME = re.compile(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]")
_MISSING_CODES = frozenset(("404", "NoSuchKey", "NotFound"))
_PRECONDITION_CODES = frozenset(("412", "PreconditionFailed"))
_AMBIGUOUS_CODES = frozenset(
    ("500", "502", "503", "504", "InternalError", "RequestTimeout", "ServiceUnavailable", "SlowDown")
)


class R2Error(Exception):
    """Base class for fail-closed R2 transport errors."""


class R2ConfigurationError(R2Error):
    pass


class R2AuthorizationError(R2Error):
    pass


class R2IntegrityError(R2Error):
    pass


class R2ConflictError(R2Error):
    pass


class R2TransportError(R2Error):
    pass


@dataclass(frozen=True, slots=True)
class R2Config:
    account_id: str
    bucket_name: str
    access_key_id: str = field(repr=False)
    secret_access_key: str = field(repr=False)

    def __post_init__(self) -> None:
        if not _ACCOUNT_ID.fullmatch(self.account_id):
            raise R2ConfigurationError("R2 account ID is invalid")
        if not _BUCKET_NAME.fullmatch(self.bucket_name):
            raise R2ConfigurationError("R2 bucket name is invalid")
        if not self.access_key_id or not self.secret_access_key:
            raise R2ConfigurationError("R2 credentials are required")

    @property
    def endpoint_url(self) -> str:
        return f"https://{self.account_id}.r2.cloudflarestorage.com"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> R2Config:
        values = os.environ if environ is None else environ
        names = (
            "R2_ACCOUNT_ID",
            "R2_BUCKET_NAME",
            "R2_ACCESS_KEY_ID",
            "R2_SECRET_ACCESS_KEY",
        )
        missing = [name for name in names if not values.get(name)]
        if missing:
            raise R2ConfigurationError(f"missing R2 configuration: {', '.join(missing)}")
        return cls(*(values[name] for name in names))


@dataclass(frozen=True, slots=True)
class ObjectRef:
    project_uuid: UUID
    storage_uuid: UUID
    namespace: str

    def __post_init__(self) -> None:
        if not isinstance(self.project_uuid, UUID) or not isinstance(self.storage_uuid, UUID):
            raise TypeError("object identities must be UUID instances")
        if self.namespace not in ("objects", "quarantine"):
            raise ValueError("unsupported object namespace")

    @classmethod
    def object(cls, project_uuid: UUID, storage_uuid: UUID) -> ObjectRef:
        return cls(project_uuid, storage_uuid, "objects")

    @classmethod
    def quarantine(cls, project_uuid: UUID, staging_uuid: UUID) -> ObjectRef:
        return cls(project_uuid, staging_uuid, "quarantine")

    @property
    def key(self) -> str:
        return f"{self.namespace}/{self.project_uuid}/{self.storage_uuid}"


class _S3Client(Protocol):
    def put_object(self, **kwargs: object) -> object: ...
    def get_object(self, **kwargs: object) -> Mapping[str, object]: ...
    def head_object(self, **kwargs: object) -> Mapping[str, object]: ...
    def delete_object(self, **kwargs: object) -> object: ...


class _MissingRemoteObject(Exception):
    pass


class R2Transport:
    """Private immutable object transport; ledger state remains caller-owned."""

    def __init__(
        self,
        config: R2Config,
        *,
        client: _S3Client | None = None,
        scratch_dir: Path | None = None,
    ) -> None:
        self._bucket_name = config.bucket_name
        self._client = client if client is not None else self._create_client(config)
        self._scratch_dir = _validated_scratch_base(scratch_dir)

    @classmethod
    def for_client(
        cls,
        client: _S3Client,
        *,
        bucket_name: str,
        scratch_dir: Path | None = None,
    ) -> R2Transport:
        """Construct an offline transport around an SDK-compatible test client."""
        if not _BUCKET_NAME.fullmatch(bucket_name):
            raise R2ConfigurationError("R2 bucket name is invalid")
        instance = cls.__new__(cls)
        instance._bucket_name = bucket_name
        instance._client = client
        instance._scratch_dir = _validated_scratch_base(scratch_dir)
        return instance

    @staticmethod
    def _create_client(config: R2Config) -> _S3Client:
        import boto3
        from botocore.config import Config

        sdk_config = Config(
            connect_timeout=5,
            read_timeout=30,
            retries={"mode": "standard", "total_max_attempts": 1},
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            proxies={},
        )
        session = boto3.session.Session(
            aws_access_key_id=config.access_key_id,
            aws_secret_access_key=config.secret_access_key,
            region_name="auto",
        )
        return session.client(
            "s3",
            endpoint_url=config.endpoint_url,
            config=sdk_config,
        )

    def put(
        self,
        ref: ObjectRef,
        source: BinaryIO,
        *,
        expected_length: int,
        expected_sha256: bytes | str,
        authorize: Callable[[], bool],
        require_single_ack: bool = False,
    ) -> None:
        """Conditionally create an object after caller-owned authorization."""
        length = _validate_length(expected_length)
        digest = _validate_digest(expected_sha256)
        deadline = time.monotonic() + MAX_TRANSFER_SECONDS
        _require_allowed(authorize)
        with self._scratch_file() as path:
            _copy_source(source, path, length, digest, deadline)
            _require_allowed(authorize)
            try:
                with path.open("rb") as raw_body:
                    self._client.put_object(
                        Bucket=self._bucket_name,
                        Key=ref.key,
                        Body=_DeadlineReader(raw_body, deadline),
                        ContentLength=length,
                        IfNoneMatch="*",
                        Metadata={"sha256": digest.hex()},
                    )
            except Exception as error:
                code = _error_code(error)
                if code in _PRECONDITION_CODES:
                    if require_single_ack:
                        raise R2ConflictError("R2 object already exists; writer retirement is unproven") from None
                    self._accept_existing_match(ref, length, digest, authorize, deadline)
                    return
                if _is_ambiguous_transport_error(error):
                    if require_single_ack:
                        raise R2TransportError("R2 write outcome is ambiguous") from None
                    if self._remote_matches(ref, length, digest, authorize, deadline):
                        return
                    raise R2TransportError("R2 write outcome could not be verified") from None
                raise R2TransportError("R2 conditional write failed") from None
            self._verify_remote(ref, length, digest, eligible=authorize, deadline=deadline)

    @contextmanager
    def open_verified(
        self,
        ref: ObjectRef,
        *,
        expected_length: int,
        expected_sha256: bytes | str,
        eligible: Callable[[], bool],
    ) -> Iterator[Path]:
        """Yield a private verified scratch file while live eligibility holds."""
        length = _validate_length(expected_length)
        digest = _validate_digest(expected_sha256)
        deadline = time.monotonic() + MAX_TRANSFER_SECONDS
        _require_allowed(eligible)
        with self._scratch_file() as path:
            try:
                self._download(ref, path, length, digest, eligible=eligible, deadline=deadline)
            except _MissingRemoteObject:
                raise R2TransportError("R2 object is missing") from None
            _require_allowed(eligible)
            yield path

    def delete(
        self,
        ref: ObjectRef,
        *,
        authorize: Callable[[], bool],
        missing_ok_for_revoked_cleanup: bool = False,
    ) -> None:
        """Delete one typed key after the caller has claimed its ledger cleanup."""
        _require_allowed(authorize)
        try:
            self._client.delete_object(Bucket=self._bucket_name, Key=ref.key)
        except Exception as error:
            if missing_ok_for_revoked_cleanup and _error_code(error) in _MISSING_CODES:
                return
            raise R2TransportError("R2 scoped delete failed") from None

    def assert_absent(self, ref: ObjectRef, *, authorize: Callable[[], bool]) -> None:
        """Verify cleanup of one typed key without reading its object body."""
        _require_allowed(authorize)
        try:
            self._client.head_object(Bucket=self._bucket_name, Key=ref.key)
        except Exception as error:
            if _error_code(error) in _MISSING_CODES:
                _require_allowed(authorize)
                return
            raise R2TransportError("R2 absence verification failed") from None
        raise R2ConflictError("R2 object still exists")

    def _accept_existing_match(
        self,
        ref: ObjectRef,
        length: int,
        digest: bytes,
        authorize: Callable[[], bool],
        deadline: float,
    ) -> None:
        try:
            self._verify_remote(ref, length, digest, eligible=authorize, deadline=deadline)
        except (R2IntegrityError, _MissingRemoteObject):
            raise R2ConflictError("immutable R2 key already has different content") from None

    def _remote_matches(
        self,
        ref: ObjectRef,
        length: int,
        digest: bytes,
        authorize: Callable[[], bool],
        deadline: float,
    ) -> bool:
        try:
            self._verify_remote(ref, length, digest, eligible=authorize, deadline=deadline)
        except (R2IntegrityError, _MissingRemoteObject, R2TransportError):
            return False
        return True

    def _verify_remote(
        self,
        ref: ObjectRef,
        length: int,
        digest: bytes,
        *,
        eligible: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> None:
        with self._scratch_file() as path:
            self._download(ref, path, length, digest, eligible=eligible, deadline=deadline)

    def _download(
        self,
        ref: ObjectRef,
        path: Path,
        length: int,
        digest: bytes,
        *,
        eligible: Callable[[], bool] | None = None,
        deadline: float | None = None,
    ) -> None:
        deadline = time.monotonic() + MAX_TRANSFER_SECONDS if deadline is None else deadline
        _check_deadline(deadline)
        try:
            response = self._client.get_object(Bucket=self._bucket_name, Key=ref.key)
        except Exception as error:
            if _error_code(error) in _MISSING_CODES:
                raise _MissingRemoteObject from None
            raise R2TransportError("R2 bounded read failed") from None
        body = response.get("Body")
        try:
            if response.get("ContentLength") != length or body is None:
                raise R2IntegrityError("R2 object length does not match the ledger")
            actual_hash = hashlib.sha256()
            actual_length = 0
            with path.open("wb") as destination:
                while True:
                    _check_deadline(deadline)
                    if eligible is not None:
                        _require_allowed(eligible)
                    remaining = length - actual_length
                    chunk = body.read(min(_CHUNK_BYTES, remaining + 1))
                    if not chunk:
                        break
                    if not isinstance(chunk, bytes):
                        raise R2IntegrityError("R2 returned a non-binary object body")
                    actual_length += len(chunk)
                    if actual_length > length:
                        raise R2IntegrityError("R2 object exceeds its ledger length")
                    actual_hash.update(chunk)
                    destination.write(chunk)
            if actual_length != length or actual_hash.digest() != digest:
                raise R2IntegrityError("R2 object does not match its ledger integrity")
            if eligible is not None:
                _require_allowed(eligible)
        finally:
            close = getattr(body, "close", None)
            if close is not None:
                close()

    @contextmanager
    def _scratch_file(self) -> Iterator[Path]:
        base = _validated_scratch_base(self._scratch_dir)
        with tempfile.TemporaryDirectory(prefix="querivue-r2-", dir=base) as private_name:
            private_dir = Path(private_name)
            os.chmod(private_dir, 0o700)
            descriptor, name = tempfile.mkstemp(prefix="object-", dir=private_dir)
            os.close(descriptor)
            path = Path(name)
            try:
                os.chmod(path, 0o600)
                yield path
            finally:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass


def _validate_length(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_OBJECT_BYTES:
        raise R2IntegrityError(f"object length must be between 0 and {MAX_OBJECT_BYTES} bytes")
    return value


class _DeadlineReader:
    def __init__(self, source: BinaryIO, deadline: float) -> None:
        self._source = source
        self._deadline = deadline

    def read(self, size: int = -1) -> bytes:
        _check_deadline(self._deadline)
        chunk = self._source.read(size)
        _check_deadline(self._deadline)
        return chunk

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        _check_deadline(self._deadline)
        return self._source.seek(offset, whence)

    def tell(self) -> int:
        return self._source.tell()

    def __getattr__(self, name: str) -> object:
        return getattr(self._source, name)


def _validated_scratch_base(configured: Path | None) -> Path:
    base = Path(tempfile.gettempdir()) if configured is None else configured
    base = Path(os.path.abspath(base))
    raw = str(base)
    if raw.startswith(("\\\\.\\", "\\\\?\\GLOBALROOT", "\\Device\\")) or raw.startswith("\\\\"):
        raise R2ConfigurationError("R2 scratch storage must be on a local filesystem")
    try:
        candidates = (base, *base.parents)
        for candidate in candidates:
            details = candidate.lstat()
            attributes = getattr(details, "st_file_attributes", 0)
            if candidate.is_symlink() or attributes & 0x400:
                raise R2ConfigurationError("R2 scratch storage cannot traverse links or reparse points")
        if not stat.S_ISDIR(base.stat().st_mode):
            raise R2ConfigurationError("R2 scratch storage must be an existing directory")
    except (FileNotFoundError, OSError) as error:
        raise R2ConfigurationError("R2 scratch storage is unavailable") from None
    return base


def _validate_digest(value: bytes | str) -> bytes:
    if isinstance(value, str):
        try:
            value = bytes.fromhex(value)
        except ValueError:
            raise R2IntegrityError("SHA-256 must be 32 bytes or 64 hexadecimal characters") from None
    if not isinstance(value, bytes) or len(value) != 32:
        raise R2IntegrityError("SHA-256 must be 32 bytes or 64 hexadecimal characters")
    return value


def _copy_source(source: BinaryIO, path: Path, length: int, digest: bytes, deadline: float) -> None:
    actual_hash = hashlib.sha256()
    actual_length = 0
    with path.open("wb") as destination:
        while True:
            _check_deadline(deadline)
            remaining = length - actual_length
            chunk = source.read(min(_CHUNK_BYTES, remaining + 1))
            if not chunk:
                break
            if not isinstance(chunk, bytes):
                raise R2IntegrityError("source returned non-binary content")
            actual_length += len(chunk)
            if actual_length > length:
                raise R2IntegrityError("source exceeds its expected length")
            actual_hash.update(chunk)
            destination.write(chunk)
    if actual_length != length or actual_hash.digest() != digest:
        raise R2IntegrityError("source does not match its expected integrity")


def _check_deadline(deadline: float) -> None:
    if time.monotonic() > deadline:
        raise R2TransportError("R2 transfer exceeded its total time limit")


def _require_allowed(check: Callable[[], bool]) -> None:
    try:
        allowed = callable(check) and check() is True
    except Exception:
        allowed = False
    if not allowed:
        raise R2AuthorizationError("R2 operation is not currently authorized")


def _error_code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, Mapping):
        return None
    details = response.get("Error")
    if isinstance(details, Mapping) and details.get("Code") is not None:
        return str(details["Code"])
    metadata = response.get("ResponseMetadata")
    if isinstance(metadata, Mapping) and metadata.get("HTTPStatusCode") is not None:
        return str(metadata["HTTPStatusCode"])
    return None


def _is_ambiguous_transport_error(error: Exception) -> bool:
    try:
        from botocore.exceptions import BotoCoreError
    except ImportError:
        BotoCoreError = ()  # type: ignore[assignment]
    code = _error_code(error)
    return code in _AMBIGUOUS_CODES or isinstance(error, (BotoCoreError, ConnectionError, TimeoutError, OSError))
