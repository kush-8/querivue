"""Finalize one already prepared Postgres Run under its existing owner fence."""

from uuid import UUID

from django.core.management.base import BaseCommand, CommandError

from storage.finalization_worker import finalize_prepared_run
from storage.publication_service import PublicationRegistrationError


class Command(BaseCommand):
    help = "Publish a pre-reconciled artifact-bearing Run from durable Postgres records"

    def add_arguments(self, parser):
        parser.add_argument("run_id", type=UUID)
        parser.add_argument("result_record_id", type=UUID)
        parser.add_argument("owner", type=UUID)
        parser.add_argument("lease_generation", type=int)
        parser.add_argument("run_revision", type=int)
        parser.add_argument("--consumer", default="web")

    def handle(self, *args, **options):
        if options["lease_generation"] < 1 or options["run_revision"] < 0:
            raise CommandError("invalid Run fence")
        try:
            result = finalize_prepared_run(run_id=options["run_id"],
                result_record_id=options["result_record_id"], owner=options["owner"],
                lease_generation=options["lease_generation"],
                run_revision=options["run_revision"], delivery_consumer=options["consumer"])
        except PublicationRegistrationError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(str(result.publication.id))
