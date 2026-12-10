import logging
from dataclasses import dataclass, field
from threading import Event, Lock, Thread
from time import monotonic

MAX_ACTIVE_JOBS = 4
MAX_RETAINED_JOBS = 16
COMPLETED_JOB_TTL = 30 * 60
EVENT_BATCH_SIZE = 25
logger = logging.getLogger(__name__)


@dataclass
class ScanJob:
    events: list = field(default_factory=list)
    cancelled: Event = field(default_factory=Event)
    finished_at: float | None = None


class ScanJobs:
    def __init__(self):
        self.jobs = {}
        self.lock = Lock()

    def prune(self):
        cutoff = monotonic() - COMPLETED_JOB_TTL
        for job_id, job in tuple(self.jobs.items()):
            if job.finished_at is not None and job.finished_at <= cutoff:
                del self.jobs[job_id]

    def start(self, job_id, events, *, cancelled=None):
        with self.lock:
            self.prune()
            if job_id in self.jobs:
                return True
            finished = sum(job.finished_at is not None for job in self.jobs.values())
            if len(self.jobs) - finished >= MAX_ACTIVE_JOBS:
                return False
            if len(self.jobs) >= MAX_RETAINED_JOBS:
                completed = {key: job.finished_at for key, job in self.jobs.items() if job.finished_at is not None}
                del self.jobs[min(completed, key=completed.get)]

            job = ScanJob(cancelled=cancelled if cancelled is not None else Event())
            self.jobs[job_id] = job
            try:
                Thread(target=self.run, args=(job, events), daemon=True).start()
            except RuntimeError:
                del self.jobs[job_id]
                logger.error("Could not start a scan worker")
                return False
            return True

    def run(self, job, events):
        events = iter(events)
        try:
            while not job.cancelled.is_set():
                event = next(events, None)
                if event is None:
                    break
                with self.lock:
                    if job.cancelled.is_set():
                        break
                    job.events.append(event)
        except Exception as error:
            with self.lock:
                if not job.cancelled.is_set():
                    logger.error("Scan job failed (%s)", type(error).__name__)
                    job.events.append({"type": "fatal", "message": "حصل خطأ أثناء الفحص."})
        finally:
            try:
                if hasattr(events, "close"):
                    events.close()
            finally:
                with self.lock:
                    job.finished_at = monotonic()

    def stop(self, job_id):
        with self.lock:
            self.prune()
            job = self.jobs.get(job_id)
            if job is None:
                return False
            terminal = job.events and job.events[-1]["type"] in {"done", "fatal", "stopped"}
            if job.finished_at is None and not terminal:
                job.cancelled.set()
                job.events.append({"type": "stopped"})
            return True

    def snapshot(self, job_id, after):
        with self.lock:
            self.prune()
            job = self.jobs.get(job_id)
            if job is None:
                return None
            end = min(after + EVENT_BATCH_SIZE, len(job.events))
            return {
                "events": job.events[after:end],
                "next": end,
                "done": (job.finished_at is not None or job.cancelled.is_set()) and end == len(job.events),
            }
