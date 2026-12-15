"""Codec boundary checks for the opt-in Postgres finalization worker."""

from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from storage.finalization_worker import _codec, _verified
from storage.models import ContentRecord
from storage.publication_service import PublicationRegistrationError


class FinalizationCodecTests(SimpleTestCase):
    def test_command_rejects_invalid_fence_before_database_access(self):
        with self.assertRaisesRegex(CommandError, "invalid Run fence"):
            call_command("finalize_prepared_run", str(uuid4()), str(uuid4()),
                str(uuid4()), 0, 0)

    def test_exact_canonical_bytes_and_digest_required(self):
        try:
            canonical_bytes, decode_record, *_ = _codec()
        except PublicationRegistrationError as exc:
            if "agent codec unavailable" not in str(exc):
                raise
            self.skipTest("optional agent codec is not installed")
        from querivue_agent.contracts.common import StrictRecord

        class Probe(StrictRecord):
            value: str

        raw = canonical_bytes({"value": "ok"})
        row = SimpleNamespace(lifecycle=ContentRecord.Lifecycle.LIVE,
            canonical_bytes=raw, digest=sha256(raw).digest())
        self.assertEqual(_verified(row, Probe, canonical_bytes, decode_record).value, "ok")
        row.canonical_bytes = b'{"value": "ok" }'
        row.digest = sha256(row.canonical_bytes).digest()
        with self.assertRaisesRegex(PublicationRegistrationError, "canonical record invalid"):
            _verified(row, Probe, canonical_bytes, decode_record)
        row.canonical_bytes = raw
        with self.assertRaisesRegex(PublicationRegistrationError, "digest differs"):
            _verified(row, Probe, canonical_bytes, decode_record)
