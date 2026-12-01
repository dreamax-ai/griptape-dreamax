"""Bounded, independent generation jobs; no billable automatic retries."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import NAMESPACE_URL, uuid5

from griptape_nodes_library_dreamax.provider import DreamAXSubmissionUnknownError, GenerationResult


@dataclass
class GenerationJob:
    index: int
    idempotency_key: str
    job_id: str = ""
    status: str = "pending"
    result: GenerationResult | None = None
    error: str = ""


def job_key(batch_key: str, index: int, count: int) -> str:
    return batch_key if count == 1 else str(uuid5(NAMESPACE_URL, f"dreamax:{batch_key}:{index}"))


async def run_jobs(
    jobs: list[GenerationJob],
    execute: Callable[[GenerationJob], Awaitable[GenerationResult]],
    on_change: Callable[[], None],
) -> None:
    if not 1 <= len(jobs) <= 5:
        raise ValueError("A batch must contain 1–5 jobs.")

    async def run(job: GenerationJob) -> None:
        try:
            job.result = await execute(job)
            job.job_id = job.result.request_id or job.job_id
            job.status = job.result.status
        except asyncio.CancelledError:
            if job.result is None:
                job.status = "cancelled"
            raise
        except Exception as error:
            job.error = str(error)
            job.status = "submission_unknown" if isinstance(error, DreamAXSubmissionUnknownError) else "failed"
        finally:
            on_change()

    tasks = [asyncio.create_task(run(job)) for job in jobs]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
