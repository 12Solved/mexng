import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy import func, or_, cast, Boolean

from mailextractor.models import Email, WorkflowRun, WorkflowModel, Checkpoint, Log, RunState, LogLevel
from mailextractor.app.app_logging import event_types

VALID_PRESETS = frozenset({"last_24h", "last_7d", "last_28d", "all"})
RECENT_RUNS_LIMIT = 20
POLL_COMPLETE_COUNT_RE = re.compile(r"Poll complete - (\d+) ")


def normalize_period(period: str | None) -> str:
    if not period or period.strip().lower() == "all":
        return "all"
    p = period.strip().lower()
    return p if p in VALID_PRESETS else "all"


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso_utc(dt: datetime | None) -> str | None:
    """Serialize a naive-UTC timestamp with a "Z" so browsers don't read it as local time."""
    return dt.isoformat() + "Z" if dt else None


def period_window(preset: str) -> tuple[datetime | None, datetime | None, datetime | None]:
    """
    Returns (start_inclusive, end_exclusive, display_end) as naive UTC.
    When end_exclusive is None, upper bound is \"now\" in queries.
    display_end is included in API metadata for clients.
    """
    now = _utc_now_naive()

    if preset == "all":
        return None, None, now

    if preset == "last_24h":
        return now - timedelta(hours=24), None, now

    if preset == "last_7d":
        return now - timedelta(days=7), None, now

    if preset == "last_28d":
        return now - timedelta(days=28), None, now

    return None, None, now


def _count_in_range(db: Session, model, start: datetime | None, end_exclusive: datetime | None, *filters) -> int:
    """Rows of `model` created in [start, end); an open end means up to now, unless there's
    no start either (all time), which counts every row."""
    q = db.query(func.count(model.id)).filter(*filters)
    if start is not None:
        q = q.filter(model.created_at >= start)
    if end_exclusive is not None:
        q = q.filter(model.created_at < end_exclusive)
    elif start is not None:
        q = q.filter(model.created_at <= _utc_now_naive())
    return q.scalar() or 0


def _latest_runs_by_state(
    db: Session, start: datetime | None, end_exclusive: datetime | None, workflow_ids: list[int] | None = None
) -> dict[RunState, int]:
    """
    Counts the latest run per (email_id, workflow_id) by state.
    Only considers runs in [start, end); end open means up to now.
    """
    from sqlalchemy import and_

    # Subquery to find the max run ID for each (email_id, workflow_id) pair
    max_run_subq = db.query(
        WorkflowRun.email_id,
        WorkflowRun.workflow_id,
        func.max(WorkflowRun.id).label("max_id"),
    ).filter(~WorkflowRun.run_options.contains({"@dry_run": True}))
    
    if start is not None:
        max_run_subq = max_run_subq.filter(WorkflowRun.created_at >= start)
    if end_exclusive is not None:
        max_run_subq = max_run_subq.filter(WorkflowRun.created_at < end_exclusive)
    else:
        max_run_subq = max_run_subq.filter(WorkflowRun.created_at <= _utc_now_naive())

    if workflow_ids is not None:
        max_run_subq = max_run_subq.filter(WorkflowRun.workflow_id.in_(workflow_ids))

    max_run_subq = max_run_subq.group_by(
        WorkflowRun.email_id, WorkflowRun.workflow_id
    ).subquery()

    # Join back to get the state of those latest runs
    rows = db.query(WorkflowRun.state, func.count(WorkflowRun.id)).join(
        max_run_subq,
        and_(
            WorkflowRun.id == max_run_subq.c.max_id,
            WorkflowRun.email_id == max_run_subq.c.email_id,
            WorkflowRun.workflow_id == max_run_subq.c.workflow_id,
        ),
    ).group_by(WorkflowRun.state).all()

    return {state: count for state, count in rows}


def _running_count_latest(db: Session) -> int:
    """Count latest runs that are in running state."""
    from sqlalchemy import and_

    max_run_subq = db.query(
        WorkflowRun.email_id,
        WorkflowRun.workflow_id,
        func.max(WorkflowRun.id).label("max_id"),
    ).filter(~WorkflowRun.run_options.contains({"@dry_run": True})).group_by(
        WorkflowRun.email_id, WorkflowRun.workflow_id
    ).subquery()

    return db.query(func.count(WorkflowRun.id)).join(
        max_run_subq,
        and_(
            WorkflowRun.id == max_run_subq.c.max_id,
            WorkflowRun.email_id == max_run_subq.c.email_id,
            WorkflowRun.workflow_id == max_run_subq.c.workflow_id,
        ),
    ).filter(WorkflowRun.state == RunState.running).scalar() or 0


def normalize_run_state(state: str | None) -> RunState | None:
    """Unknown or empty values mean no filter, like an unknown period means "all"."""
    try:
        return RunState(state.strip().lower()) if state else None
    except ValueError:
        return None


def _recent_runs(db: Session, state: RunState | None) -> list[dict[str, Any]]:
    """Newest non-dry runs, optionally in one state, regardless of the selected period."""
    query = (
        db.query(WorkflowRun, WorkflowModel.name, Email.subject)
        .join(WorkflowModel, WorkflowRun.workflow_id == WorkflowModel.id)
        .outerjoin(Email, WorkflowRun.email_id == Email.id)
        .filter(~WorkflowRun.run_options.contains({"@dry_run": True}))
    )
    if state is not None:
        query = query.filter(WorkflowRun.state == state)
    rows = (
        query
        .order_by(WorkflowRun.id.desc())
        .limit(RECENT_RUNS_LIMIT)
        .all()
    )
    return [
        {
            "id": run.id,
            "state": run.state.value,
            "workflow_id": run.workflow_id,
            "workflow_name": workflow_name,
            "email_id": run.email_id,
            "email_subject": email_subject,
            "created_at": _iso_utc(run.created_at),
        }
        for run, workflow_name, email_subject in rows
    ]


def _log_payload(log: Log) -> dict[str, Any]:
    return {
        "id": log.id,
        "message": log.message,
        "step": log.step,
        "event_type": log.event_type,
        "created_at": _iso_utc(log.created_at),
        "email_id": log.email_id,
        "workflow_id": log.workflow_id,
        "run_id": log.run_id,
    }


def _poller_status(db: Session) -> dict[str, Any]:
    """Last successful poll and, if a poll has failed since, why the latest one failed."""
    # event_type is unindexed; the backward id scan is short while polls keep succeeding.
    successes = (
        db.query(Log.id, Log.created_at, Log.message)
        .filter(Log.event_type == event_types.POLLER_POLL_COMPLETE)
        .order_by(Log.id.desc())
        .limit(2)
        .all()
    )
    last_ok = successes[0] if successes else None
    prev_ok = successes[1] if len(successes) > 1 else None

    # The inserted count is only stored in the message text (see poll()).
    match = POLL_COMPLETE_COUNT_RE.match(last_ok.message or "") if last_ok else None
    new_emails = int(match.group(1)) if match else None

    # Its message includes the error (see poll()).
    last_fail = (
        db.query(Log)
        .filter(Log.event_type == event_types.POLLER_EMAIL_INSERT_FAILED, Log.id > (last_ok.id if last_ok else 0))
        .order_by(Log.id.desc())
        .first()
    )

    return {
        "last_success_at": _iso_utc(last_ok.created_at) if last_ok else None,
        "previous_success_at": _iso_utc(prev_ok.created_at) if prev_ok else None,
        "new_emails": new_emails,
        "failure": _log_payload(last_fail) if last_fail else None,
    }


def get_stats(db: Session, period: str | None = None, runs_state: str | None = None) -> dict[str, Any]:
    preset = normalize_period(period)
    start, end_excl, display_end = period_window(preset)
    recent_state = normalize_run_state(runs_state)

    total_emails = _count_in_range(db, Email, None, None)
    emails_in_period = total_emails if preset == "all" else _count_in_range(db, Email, start, end_excl)

    if preset == "all":
        run_by_state = _latest_runs_by_state(db, None, None)
    else:
        run_by_state = _latest_runs_by_state(db, start, end_excl)
        # For non-"all" periods, running count is global latest runs
        running_count = _running_count_latest(db)
        run_by_state[RunState.running] = running_count

    runs_payload = {
        "success": run_by_state.get(RunState.success, 0),
        "failed": run_by_state.get(RunState.failed, 0),
        "running": run_by_state.get(RunState.running, 0),
        "skipped": run_by_state.get(RunState.skipped, 0),
        "re_run": run_by_state.get(RunState.re_run, 0),
    }

    total_workflows = db.query(func.count(WorkflowModel.id)).scalar() or 0
    enabled_workflows = (
        db.query(func.count(WorkflowModel.id))
        .filter(WorkflowModel.enabled == True)  # noqa: E712
        .scalar()
        or 0
    )

    checkpoint_counts: dict = dict(
        db.query(Checkpoint.status, func.count(Checkpoint.id))
        .group_by(Checkpoint.status)
        .all()
    )

    errors_in_period = _count_in_range(db, Log, start, end_excl, Log.level == LogLevel.ERROR)

    # A live feed like recent_runs: not limited to the period. Ordered by id (insert order),
    # so Postgres walks the primary key backwards instead of sorting every ERROR row.
    recent_errors = (
        db.query(Log)
        .filter(Log.level == LogLevel.ERROR)
        .order_by(Log.id.desc())
        .limit(10)
        .all()
    )

    starts_at_iso = _iso_utc(start)
    ends_at_iso = _iso_utc(end_excl if end_excl is not None else display_end)

    return {
        "period": {
            "preset": preset,
            "starts_at": starts_at_iso,
            "ends_at": ends_at_iso,
        },
        "emails": {"total": total_emails, "in_period": emails_in_period},
        "runs": runs_payload,
        "workflows": {"total": total_workflows, "enabled": enabled_workflows},
        "checkpoints": {
            "ok": checkpoint_counts.get("ok", 0),
            "missed": checkpoint_counts.get("missed", 0),
            "never_seen": checkpoint_counts.get("never_seen", 0),
        },
        # Echoed back so the client can tell whether recent_runs matches its selected filter yet.
        "recent_runs_state": recent_state.value if recent_state else None,
        "recent_runs": _recent_runs(db, recent_state),
        "errors_in_period": errors_in_period,
        "recent_errors": [_log_payload(e) for e in recent_errors],
        "poller": _poller_status(db),
    }
