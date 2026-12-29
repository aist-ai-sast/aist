from __future__ import annotations

from celery.signals import worker_process_init
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone
from dojo.models import Finding, Test

from aist.models import (
    AISTProject,
    AISTProjectVersion,
    AISTStatus,
    AISTTestMeta,
    DastTargetOnboardingCommand,
    ProcessedFinding,
    TestDeduplicationProgress,
    VersionType,
)
from aist.services.pipeline_actions import claim_status_actions
from aist.services.pipeline_lifecycle import TERMINAL_PIPELINE_STATUSES
from aist.services.retest_sources import retest_launch
from aist.signals import finding_deduplicated, pipeline_status_changed
from aist.tasks.actions import run_pipeline_action
from aist.tasks.finding_retests import answer_retest

# Entered once a pipeline's results are deduplicated, or when it ends without that.
_RETEST_ANSWERED_AT = {AISTStatus.FINDING_POSTPROCESSING, *TERMINAL_PIPELINE_STATUSES}


@receiver(post_delete, sender=DastTargetOnboardingCommand)
def delete_onboarding_attachment(sender, instance, **kwargs):
    if instance.attachment:
        storage, name = instance.attachment.storage, instance.attachment.name
        transaction.on_commit(lambda: storage.delete(name))


@receiver(post_save, sender=AISTProject, dispatch_uid="aistproject_autoversion_master")
def create_default_master_version(sender, instance: AISTProject, created: bool, **kwargs):  # noqa: FBT001
    if not created:
        return

    def _create_if_absent():
        if AISTProjectVersion.objects.filter(project=instance).exists():
            return

        repo = getattr(instance, "repository", None)
        default_branch = "master"

        if repo:
            binding = repo.get_binding()
            if binding is not None:
                project_info = binding.get_project_info(repo)
                if isinstance(project_info, dict):
                    default_branch = project_info.get("default_branch", "master") or "master"

        AISTProjectVersion.objects.get_or_create(
            project=instance,
            version=default_branch,
            defaults={"version_type": VersionType.GIT_BRANCH},
        )

    transaction.on_commit(_create_if_absent)


@worker_process_init.connect
def setup_logging_on_worker(**kwargs):
    pass
    # install handler once per worker process
    # install_global_redis_log_handler()


@receiver(finding_deduplicated)
def on_finding_deduplicated(sender, finding_id=None, test=None, **kwargs):
    # Nothing to do if finding_id is missing
    if not finding_id:
        return

    # Prefer to extract test_id from the provided test object
    test_id = getattr(test, "id", None)

    if not test_id:
        return

    def do_create_processed_finding():
        if not Test.objects.filter(id=test_id).exists():
            return
        ProcessedFinding.objects.get_or_create(
            test_id=test_id,
            finding_id=finding_id,
        )

    # Creating of ProcessedFinding and group update after commit current transaction
    transaction.on_commit(do_create_processed_finding)

    def do_refresh():
        try:
            group = TestDeduplicationProgress.objects.get(test_id=test_id)
        except TestDeduplicationProgress.DoesNotExist:
            return
        group.refresh_pending_tasks()

    transaction.on_commit(do_refresh)

# Additional signals to manage dynamic refresh of pending tasks


@receiver(post_save, sender=Test)
def create_dedup_group_on_test_save(sender, instance, created, **kwargs):
    """
    Ensure that a DeduplicationTaskGroup exists for every Test.

    When a new Test is created the group is initialised and its pending
    tasks are computed. For existing tests this signal can also be
    triggered via bulk operations (e.g. updating fields) so we refresh
    the counters to stay in sync.
    """

    def do_refresh():
        AISTTestMeta.objects.get_or_create(test=instance)
        group, group_created = TestDeduplicationProgress.objects.get_or_create(test=instance)
        if group_created:
            now = timezone.now()
            group.started_at = now
            group.last_progress_at = now
            group.save(update_fields=["started_at", "last_progress_at"])
        # Always recompute pending tasks to pick up any missing or newly added findings.
        group.refresh_pending_tasks()

    transaction.on_commit(do_refresh)


@receiver(post_save, sender=Finding)
def refresh_on_finding_save(sender, instance, created, **kwargs):
    """
    Recalculate pending tasks when a Finding is created or updated.

    We refresh the DeduplicationTaskGroup for the finding's test to account
    for new findings or changes to the test association.
    """
    test_id = instance.test_id
    if not test_id:
        return

    if not Test.objects.filter(id=test_id).exists():
        return

    def do_refresh():
        group, _ = TestDeduplicationProgress.objects.get_or_create(test_id=test_id)
        group.refresh_pending_tasks()

    transaction.on_commit(do_refresh)


@receiver(post_delete, sender=Finding)
def refresh_on_finding_delete(sender, instance, **kwargs):
    """
    Update pending tasks when a Finding is deleted.

    Deleted findings should no longer contribute to the total number of tasks.
    """
    test_id = instance.test_id
    if not test_id or not Test.objects.filter(id=test_id).exists():
        return

    def do_refresh():
        try:
            group = TestDeduplicationProgress.objects.get(test_id=test_id)
        except TestDeduplicationProgress.DoesNotExist:
            return
        group.refresh_pending_tasks()

    transaction.on_commit(do_refresh)


@receiver(pipeline_status_changed)
def on_pipeline_status_changed(sender, pipeline_id=None, old_status=None, new_status=None, **kwargs):
    """Claim the actions the pipeline runs on ``new_status`` and run each in a worker."""
    if not pipeline_id or not new_status:
        return
    for key in claim_status_actions(pipeline_id, new_status):
        run_pipeline_action.delay(pipeline_id, key)


@receiver(pipeline_status_changed)
def answer_retest_on_status_change(sender, pipeline_id=None, new_status=None, **kwargs):
    """Have a re-test answer for its findings as soon as it can: when its results are compared, or when it ends."""
    if pipeline_id and new_status in _RETEST_ANSWERED_AT and retest_launch(pipeline_id):
        answer_retest.delay(pipeline_id)
