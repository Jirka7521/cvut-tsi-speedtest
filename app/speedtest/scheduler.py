"""APScheduler setup: one cron job that fires BASELINE_S seconds before every slot."""

from __future__ import annotations

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from .config import Config
from .runner import Runner
from .slots import job_hours_minute

log = logging.getLogger(__name__)

JOB_ID = "nettest-slot"


def make_trigger(cfg: Config) -> CronTrigger:
    hours, minute, second = job_hours_minute(cfg.schedule_hours, cfg.schedule_minute, cfg.baseline_s)
    return CronTrigger(hour=hours, minute=minute, second=second, timezone=cfg.tz)


def make_scheduler(cfg: Config, runner: Runner) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=cfg.tz)
    scheduler.add_job(
        runner.run_scheduled,
        make_trigger(cfg),
        id=JOB_ID,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=120,
        replace_existing=True,
    )
    return scheduler
