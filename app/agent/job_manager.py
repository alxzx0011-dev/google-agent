"""Background research jobs and thread-safe live progress tracking for the dashboard."""

import logging
import threading
import time
import uuid
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

STEPS = [
    ("planning", "AI research planning"),
    ("google_maps", "Google Business & Maps lookup"),
    ("web_search", "Internet & directory search"),
    ("website", "Official website discovery & crawl"),
    ("social", "Social profile research"),
    ("reputation", "Reviews & reputation research"),
    ("competitors", "Competitor discovery & analysis"),
    ("sentiment", "AI sentiment analysis"),
    ("gaps", "Gap detection & follow-up research"),
    ("synthesis", "Evidence, conflicts & completeness check"),
    ("report", "Business intelligence report"),
]
STEP_INDEX = {key: index for index, (key, _label) in enumerate(STEPS)}
TOTAL_STEPS = len(STEPS)
JOB_TTL_SECONDS = 60 * 60
MAX_JOBS = 40

_jobs = {}
_jobs_lock = threading.Lock()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ProgressTracker:
    """Thread-safe step tracker passed to the agent for live progress updates."""

    def __init__(self):
        self._lock = threading.Lock()
        self.order = [key for key, _ in STEPS]
        self.steps = {
            key: {"key": key, "label": label, "status": "pending", "detail": ""}
            for key, label in STEPS
        }
        self.percent = 0
        self.message = "Queued for research…"
        self.events = []
        self.started_at = _now()

    def _log_event(self, key, status, detail=""):
        self.events.append({
            "time": datetime.now(timezone.utc).strftime("%H:%M:%S"),
            "step": key, "status": status, "detail": detail,
        })
        if len(self.events) > 80:
            self.events = self.events[-80:]

    def _recompute_percent(self):
        done = 0.0
        for key in self.order:
            status = self.steps[key]["status"]
            if status in ("done", "skipped", "failed"):
                done += 1
            elif status == "running":
                done += 0.35
        self.percent = int(min(99, max(0, round(done * 100 / TOTAL_STEPS))))

    def start(self, key, detail=""):
        with self._lock:
            if key not in self.steps:
                return
            self.steps[key]["status"] = "running"
            if detail:
                self.steps[key]["detail"] = detail
            self.message = detail or self.steps[key]["label"]
            self._log_event(key, "running", detail)
            self._recompute_percent()

    # Semantic alias
    update_running = start

    def complete(self, key, detail=""):
        with self._lock:
            if key not in self.steps:
                return
            self.steps[key]["status"] = "done"
            if detail:
                self.steps[key]["detail"] = detail
            self._log_event(key, "done", detail)
            self._recompute_percent()

    def skip(self, key, detail=""):
        with self._lock:
            if key not in self.steps:
                return
            self.steps[key]["status"] = "skipped"
            if detail:
                self.steps[key]["detail"] = detail
            self._log_event(key, "skipped", detail)
            self._recompute_percent()

    def fail(self, key, detail=""):
        with self._lock:
            if key not in self.steps:
                return
            self.steps[key]["status"] = "failed"
            if detail:
                self.steps[key]["detail"] = detail
            self._log_event(key, "failed", detail)
            self._recompute_percent()

    def set_message(self, message):
        with self._lock:
            self.message = message

    def snapshot(self):
        with self._lock:
            steps = [dict(self.steps[key]) for key in self.order]
            return {
                "percent": self.percent,
                "message": self.message,
                "steps": steps,
                "events": list(self.events[-10:]),
                "started_at": self.started_at,
            }


class NullTracker:
    """No-op tracker used for synchronous runs."""

    def start(self, key, detail=""):
        pass

    update_running = start

    def complete(self, key, detail=""):
        pass

    def skip(self, key, detail=""):
        pass

    def fail(self, key, detail=""):
        pass

    def set_message(self, message):
        pass

    def snapshot(self):
        return {"percent": 0, "message": "", "steps": [], "events": []}


def _prune_jobs():
    now = time.time()
    stale = [
        job_id for job_id, job in _jobs.items()
        if now - job.get("_created_ts", now) > JOB_TTL_SECONDS
    ]
    for job_id in stale:
        _jobs.pop(job_id, None)
    if len(_jobs) > MAX_JOBS:
        ordered = sorted(_jobs.items(), key=lambda item: item[1].get("_created_ts", 0))
        for job_id, _job in ordered[: len(_jobs) - MAX_JOBS]:
            _jobs.pop(job_id, None)


def _worker(job_id, business, tracker, user_id=None):
    from app.agent.research_pipeline import run_research_pipeline

    started = time.time()
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job["status"] = "running"
        job["updated_at"] = _now()

    try:
        result = run_research_pipeline(business, progress=tracker, user_id=user_id)
        with _jobs_lock:
            job = _jobs.get(job_id)
            if not job:
                return
            job["status"] = "completed"
            job["result"] = {
                "report_id": result.get("report_id"),
                "business_name": result.get("business_name"),
                "report": result.get("report"),
                "results": result.get("results", {}),
                "intelligence": result.get("intelligence", {}),
                "duration_seconds": result.get("duration_seconds"),
                "created_at": result.get("created_at"),
                "updated_at": result.get("updated_at"),
                "search_count": result.get("search_count"),
            }
            job["duration_seconds"] = round(time.time() - started, 2)
            job["updated_at"] = _now()
            job["progress"] = tracker
    except Exception as error:
        logger.exception("Research job %s failed: %s", job_id, error)
        tracker.fail("report", f"Research failed: {error}")
        with _jobs_lock:
            job = _jobs.get(job_id)
            if not job:
                return
            job["status"] = "failed"
            job["error"] = str(error)[:500]
            job["duration_seconds"] = round(time.time() - started, 2)
            job["updated_at"] = _now()
            job["progress"] = tracker


def start_research_job(business, user_id=None):
    """Create a background research job and return its job_id."""

    job_id = uuid.uuid4().hex[:12]
    tracker = ProgressTracker()
    tracker.set_message("Research job queued…")
    now = _now()
    with _jobs_lock:
        _prune_jobs()
        _jobs[job_id] = {
            "job_id": job_id,
            "business": business,
            "status": "queued",
            "created_at": now,
            "updated_at": now,
            "duration_seconds": None,
            "error": None,
            "result": None,
            "progress": tracker,
            "user_id": user_id,
            "_created_ts": time.time(),
        }
    thread = threading.Thread(
        target=_worker, args=(job_id, business, tracker, user_id),
        name=f"research-{job_id}", daemon=True,
    )
    thread.start()
    return job_id


def get_job(job_id, user_id=None):
    """Return a JSON-friendly snapshot of a research job, or None."""

    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return None
        if user_id is not None and job.get("user_id") not in (None, user_id):
            return None
        tracker = job["progress"]
        snapshot = {
            "job_id": job["job_id"],
            "business": job["business"],
            "status": job["status"],
            "created_at": job["created_at"],
            "updated_at": job["updated_at"],
            "duration_seconds": job.get("duration_seconds"),
            "error": job.get("error"),
            "progress": tracker.snapshot(),
            "result": job.get("result"),
        }
        return snapshot
