import asyncio
import json
from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from mailextractor.backend.db import get_db, SessionLocal
from mailextractor.backend.services import stat_service

router = APIRouter(prefix="/stats", tags=["stats"])


@router.get("/")
def get_stats(
    db: Session = Depends(get_db),
    period: str | None = Query(None, description="last_24h, last_7d, last_28d, or all"),
    runs_state: str | None = Query(None, description="Only list recent runs in this state: success, failed, running, skipped, re_run"),
):
    return stat_service.get_stats(db, period, runs_state)


@router.get("/stream")
async def stream_stats(
    period: str | None = Query(None, description="last_24h, last_7d, last_28d, or all"),
    runs_state: str | None = Query(None, description="Only list recent runs in this state: success, failed, running, skipped, re_run"),
):
    def load_stats():
        db = SessionLocal()
        try:
            return stat_service.get_stats(db, period, runs_state)
        finally:
            db.close()

    async def event_generator():
        try:
            while True:
                # Sync DB work in a thread so it doesn't block the event loop.
                data = await asyncio.to_thread(load_stats)
                yield f"data: {json.dumps(data)}\n\n"
                await asyncio.sleep(5)
        except asyncio.CancelledError:
            pass

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
