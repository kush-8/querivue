import hashlib
import io
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from storage.r2 import (
    ObjectRef,
    R2AuthorizationError,
    R2Config,
    R2ConfigurationError,
    R2ConflictError,
    R2IntegrityError,
    R2TransportError,
    R2Transport,
)


class FakeClientError(Exception):
    def __init__(self, code):
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": 412}}


class FakeBody(io.BytesIO):
    closed_by_transport = False

    def close(self):
        self.closed_by_transport = True
        super().close()


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.put_calls = []
        self.delete_calls = []
        self.put_error = None

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs.copy())
        content = kwargs["Body"].read()
        if self.put_error:
            error = self.put_error
            self.put_error = None
            raise error
        key = kwargs["Key"]
        if key in self.objects:
            raise FakeClientError("PreconditionFailed")
        self.objects[key] = content
        return {}

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise FakeClientError("NoSuchKey")
        content = self.objects[Key]
        return {"ContentLength": len(content), "Body": FakeBody(content)}

    def delete_object(self, *, Bucket, Key):
        self.delete_calls.append((Bucket, Key))
        self.objects.pop(Key, None)

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise FakeClientError("NoSuchKey")
        return {"ContentLength": len(self.objects[Key])}


class R2TransportTests(unittest.TestCase):
    def setUp(self):
        self.project_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
        self.storage_id = uuid.UUID("22222222-2222-2222-2222-222222222222")
        self.ref = ObjectRef.object(self.project_id, self.storage_id)
        self.client = FakeS3()
        self.scratch = tempfile.TemporaryDirectory()
        self.transport = R2Transport.for_client(
            self.client,
            bucket_name="private-bucket",
            scratch_dir=Path(self.scratch.name),
        )

    def tearDown(self):
        self.scratch.cleanup()

    def test_keys_are_deterministic_and_typed(self):
        self.assertEqual(
            self.ref.key,
            "objects/11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222",
        )
        quarantine = ObjectRef.quarantine(self.project_id, self.storage_id)
        self.assertEqual(
            quarantine.key,
            "quarantine/11111111-1111-1111-1111-111111111111/22222222-2222-2222-2222-222222222222",
        )

    def test_config_uses_only_explicit_r2_settings_and_hides_secrets(self):
        config = R2Config.from_env(
            {
                "R2_ACCOUNT_ID": "a" * 32,
                "R2_BUCKET_NAME": "private-bucket",
                "R2_ACCESS_KEY_ID": "access-secret",
                "R2_SECRET_ACCESS_KEY": "key-secret",
                "AWS_ACCESS_KEY_ID": "ambient-must-not-win",
            }
        )
        self.assertEqual(config.endpoint_url, f"https://{'a' * 32}.r2.cloudflarestorage.com")
        self.assertNotIn("access-secret", repr(config))
        self.assertNotIn("key-secret", repr(config))

    def test_config_rejects_missing_values_and_unsafe_scratch(self):
        with self.assertRaises(R2ConfigurationError):
            R2Config.from_env({})
        scratch_file = Path(self.scratch.name) / "not-a-directory"
        scratch_file.write_bytes(b"")
        with self.assertRaises(R2ConfigurationError):
            R2Transport.for_client(
                self.client,
                bucket_name="private-bucket",
                scratch_dir=scratch_file,
            )

    def test_put_is_conditional_and_same_content_retry_is_safe(self):
        content = b"immutable"
        digest = hashlib.sha256(content).digest()

        self.transport.put(
            self.ref,
            io.BytesIO(content),
            expected_length=len(content),
            expected_sha256=digest,
            authorize=lambda: True,
        )
        self.transport.put(
            self.ref,
            io.BytesIO(content),
            expected_length=len(content),
            expected_sha256=digest,
            authorize=lambda: True,
        )

        self.assertEqual(self.client.objects[self.ref.key], content)
        self.assertEqual(self.client.put_calls[0]["IfNoneMatch"], "*")
        self.assertEqual(self.client.put_calls[0]["ContentLength"], len(content))
        self.assertEqual(self.client.put_calls[0]["Metadata"]["sha256"], digest.hex())

    def test_put_rejects_mismatch_before_remote_write_and_cleans_scratch(self):
        with self.assertRaises(R2IntegrityError):
            self.transport.put(
                self.ref,
                io.BytesIO(b"wrong"),
                expected_length=5,
                expected_sha256=bytes(32),
                authorize=lambda: True,
            )

        self.assertEqual(self.client.put_calls, [])
        self.assertEqual(os.listdir(self.scratch.name), [])

    def test_ambiguous_write_accepts_only_verified_same_content(self):
        content = b"accepted-after-timeout"
        digest = hashlib.sha256(content).digest()
        original_put = self.client.put_object

        def stored_then_timed_out(**kwargs):
            original_put(**kwargs)
            raise TimeoutError

        self.client.put_object = stored_then_timed_out
        self.transport.put(
            self.ref,
            io.BytesIO(content),
            expected_length=len(content),
            expected_sha256=digest,
            authorize=lambda: True,
        )
        self.assertEqual(self.client.objects[self.ref.key], content)

    def test_strict_writer_does_not_retire_ambiguous_or_existing_put(self):
        content = b"unproven-writer"
        digest = hashlib.sha256(content).digest()
        original_put = self.client.put_object

        def stored_then_timed_out(**kwargs):
            original_put(**kwargs)
            raise TimeoutError

        self.client.put_object = stored_then_timed_out
        with self.assertRaises(R2TransportError):
            self.transport.put(self.ref, io.BytesIO(content), expected_length=len(content),
                               expected_sha256=digest, authorize=lambda: True,
                               require_single_ack=True)
        self.client.put_object = original_put
        with self.assertRaises(R2ConflictError):
            self.transport.put(self.ref, io.BytesIO(content), expected_length=len(content),
                               expected_sha256=digest, authorize=lambda: True,
                               require_single_ack=True)

    def test_existing_different_content_never_overwrites(self):
        self.client.objects[self.ref.key] = b"first"
        with self.assertRaises(R2ConflictError):
            self.transport.put(
                self.ref,
                io.BytesIO(b"second"),
                expected_length=6,
                expected_sha256=hashlib.sha256(b"second").digest(),
                authorize=lambda: True,
            )
        self.assertEqual(self.client.objects[self.ref.key], b"first")

    def test_verified_read_rechecks_eligibility_and_removes_file_on_exit(self):
        content = b"governed"
        self.client.objects[self.ref.key] = content
        checks = 0

        def eligible():
            nonlocal checks
            checks += 1
            return True

        with self.transport.open_verified(
            self.ref,
            expected_length=len(content),
            expected_sha256=hashlib.sha256(content).hexdigest(),
            eligible=eligible,
        ) as path:
            self.assertEqual(path.read_bytes(), content)
            self.assertTrue(path.exists())
        self.assertFalse(path.exists())
        self.assertGreaterEqual(checks, 3)

    def test_read_denial_and_revocation_do_not_expose_scratch(self):
        content = b"private"
        self.client.objects[self.ref.key] = content
        eligibility = iter((True, False))

        with self.assertRaises(R2AuthorizationError):
            with self.transport.open_verified(
                self.ref,
                expected_length=len(content),
                expected_sha256=hashlib.sha256(content).digest(),
                eligible=lambda: next(eligibility),
            ):
                self.fail("revoked object was exposed")
        self.assertEqual(os.listdir(self.scratch.name), [])

    def test_missing_read_raises_only_public_transport_error(self):
        with self.assertRaises(R2TransportError):
            with self.transport.open_verified(
                self.ref,
                expected_length=0,
                expected_sha256=hashlib.sha256(b"").digest(),
                eligible=lambda: True,
            ):
                self.fail("missing object was exposed")

    def test_delete_requires_authorization_and_scopes_missing_tolerance(self):
        with self.assertRaises(R2AuthorizationError):
            self.transport.delete(self.ref, authorize=lambda: False)
        self.assertEqual(self.client.delete_calls, [])

        self.transport.delete(
            self.ref,
            authorize=lambda: True,
            missing_ok_for_revoked_cleanup=True,
        )
        self.transport.assert_absent(self.ref, authorize=lambda: True)


if __name__ == "__main__":
    unittest.main()
