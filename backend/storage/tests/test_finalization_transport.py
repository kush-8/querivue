"""Identity-only transport checks; no broker or external provider is contacted."""

import os
from unittest import TestCase, mock
from uuid import uuid4

os.environ.setdefault("QUERIVUE_FINALIZATION_BROKER_URL", "redis://localhost:6379/5")

from storage.finalization_tasks import finalize_chart, validate_envelope


class FinalizationTransportTests(TestCase):
    def test_envelope_rejects_extra_authority_and_malformed_identity(self):
        envelope = {"version": 1, "kind": "finalize_chart",
                    "work_id": str(uuid4()), "delivery_id": str(uuid4())}
        self.assertEqual(validate_envelope(envelope)[0],
                         __import__("uuid").UUID(envelope["work_id"]))
        for bad in ({**envelope, "owner": str(uuid4())},
                    {**envelope, "version": True},
                    {**envelope, "work_id": "invalid"},
                    {**envelope, "kind": "other"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_envelope(bad)

    @mock.patch("storage.finalization_tasks.process_finalization_delivery")
    def test_task_passes_only_durable_identity(self, process):
        envelope = {"version": 1, "kind": "finalize_chart",
                    "work_id": str(uuid4()), "delivery_id": str(uuid4())}
        process.return_value = "completed"
        self.assertEqual(finalize_chart(envelope), "completed")
        kwargs = process.call_args.kwargs
        self.assertEqual(kwargs["work_id"].hex, envelope["work_id"].replace("-", ""))
        self.assertEqual(kwargs["delivery_id"].hex, envelope["delivery_id"].replace("-", ""))
        self.assertEqual(set(kwargs), {"work_id", "delivery_id", "consumer"})
