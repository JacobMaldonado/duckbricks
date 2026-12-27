"""Saves default jobs as ordinary DuckBricks jobs with one built-in task."""

from __future__ import annotations

from app.services.database.models.app import Job
from app.services.default_jobs.definitions import (
    DEFAULT_JOBS,
    DefaultJobConfig,
    DefaultJobTemplate,
    parse_config,
)
from app.services.jobs.job_service import JobService
from app.services.jobs.models import JobDefinitionInput, JobTaskInput


def template_for(job: Job) -> DefaultJobTemplate | None:
    """Return the template a job was created from, or None for workspace jobs."""
    if len(job.tasks) != 1 or job.tasks[0].configuration is None:
        return None
    return DEFAULT_JOBS.get(job.tasks[0].executor_type)


def config_for(job: Job) -> DefaultJobConfig:
    """Return a default job's validated configuration."""
    task = job.tasks[0]
    return parse_config(task.executor_type, task.configuration)


class DefaultJobService:
    """Creates and updates jobs from default-job templates."""

    def __init__(self, job_service: JobService) -> None:
        self._job_service = job_service

    def save(
        self,
        template: DefaultJobTemplate,
        config: DefaultJobConfig,
        *,
        name: str,
        schedule_cron: str | None,
        schedule_timezone: str,
        is_enabled: bool,
        job: Job | None = None,
    ) -> Job:
        validated = parse_config(template.key, config.model_dump())
        return self._job_service.save_job_definition(
            JobDefinitionInput(
                name=name,
                description=template.description,
                schedule_cron=schedule_cron,
                schedule_timezone=schedule_timezone,
                is_enabled=is_enabled,
                tasks=(
                    JobTaskInput(
                        key=template.key,
                        name=template.title,
                        file_path=None,
                        executor_type=template.key,
                        task_id=job.tasks[0].id if job else None,
                        configuration=validated.model_dump(mode="json"),
                    ),
                ),
            ),
            job_id=job.id if job else None,
        )
