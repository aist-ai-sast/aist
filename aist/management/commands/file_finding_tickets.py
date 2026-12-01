"""File a ticket for each eligible finding of a provider's organization through its ticket-creation settings."""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from dojo.models import Finding

from aist.work_items.creation import FilingPolicy, file_tickets, filing_candidates, issue_draft, ticket_filing_providers


class Command(BaseCommand):
    help = (
        "File a ticket for each eligible finding of the provider's organization that has no work item yet, "
        "through the provider's ticket-creation settings. A SAST finding is filed only once it has an AI verdict; "
        "a finding already filed is found by its marker and not filed again. Run it in the celeryworker container, "
        "which can reach a tracker behind a VPN."
    )

    def add_arguments(self, parser):
        parser.add_argument("provider_id", type=int, help="Id of the work-item provider to file through.")
        parser.add_argument("--dry-run", action="store_true", help="List the tickets that would be filed; file none.")

    def handle(self, *args, provider_id: int, dry_run: bool, **options):
        provider = ticket_filing_providers().select_related("organization").filter(pk=provider_id).first()
        if provider is None:
            msg = f"Work-item provider {provider_id} does not exist, is not active, or does not create tickets."
            raise CommandError(msg)

        candidates = filing_candidates(
            Finding.objects.filter(test__engagement__product__prod_type_id=provider.organization.product_type_id),
            FilingPolicy.VERDICT_REQUIRED,
        )
        self.stdout.write(
            f"{len(candidates.to_file)} findings to file; left out without an AI verdict: "
            f"{candidates.awaiting_verdict}.",
        )
        if dry_run:
            for finding, kind in candidates.to_file:
                draft = issue_draft(finding, kind, provider.ticket_creation)
                priority = draft.priority or "tracker default"
                self.stdout.write(f"  finding {finding.id} [{kind}, priority {priority}] {draft.summary}")
            return

        result = file_tickets(provider, candidates)
        self.stdout.write(result.describe())
        if result.failed:
            msg = f"{len(result.failed)} tickets were not filed."
            raise CommandError(msg)
