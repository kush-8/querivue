"""Canonical input boundary for the deferred model admission transaction."""

from importlib.util import find_spec
from unittest import skipUnless
from uuid import uuid4

from django.test import SimpleTestCase

from storage.model_admission import _decode_canonical
from storage.publication_service import PublicationRegistrationError


@skipUnless(find_spec("querivue_agent") is not None, "agent codec unavailable")
class ModelAdmissionValidationTests(SimpleTestCase):
    def test_accepts_exact_typed_reservation_and_rejects_noncanonical_bytes(self):
        from querivue_agent.codec import canonical_bytes, decode_record
        from querivue_agent.contracts.records import ModelReservation

        data = dict(reservation_id=str(uuid4()), scope=dict(project_id=str(uuid4()),
                    chat_id=str(uuid4()), run_id=str(uuid4()), eligible_dataset_ids=[]),
                    request_id=str(uuid4()), invocation_id=str(uuid4()), role="answer",
                    max_input_tokens=10, max_output_tokens=8, cost_usd="1",
                    admitted_at="2026-11-27T10:00:00+00:00",
                    expires_at="2026-11-27T10:01:00+00:00")
        raw = canonical_bytes(data)
        value = _decode_canonical(raw, ModelReservation, canonical_bytes, decode_record)
        self.assertEqual(value.max_input_tokens, 10)
        with self.assertRaises(PublicationRegistrationError):
            _decode_canonical(b" " + raw, ModelReservation, canonical_bytes, decode_record)
        with self.assertRaises(PublicationRegistrationError):
            _decode_canonical(raw.replace(b'"max_input_tokens":10', b'"max_input_tokens":0'),
                              ModelReservation, canonical_bytes, decode_record)
