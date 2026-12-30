"""Add catalogue songs to Downloads the way every front end should."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..config.settings import Settings
from .catalogue import CatalogueSearchResult
from .download_queue import (
    QueueAddResult,
    QueueAddStatus,
    QueueBatchAddPlan,
    QueueBatchAddResult,
    QueueBatchAddStatus,
)
from .session_media import SessionAssetKind

QueueResult = QueueAddResult | QueueBatchAddResult


def was_added(result: QueueResult) -> bool:
    return result.status in {QueueAddStatus.ADDED, QueueBatchAddStatus.ADDED}


def plan_media_or_session_edit(
    settings: Settings,
    selections: tuple[CatalogueSearchResult, ...],
    *,
    media_planner: Callable[..., QueueResult],
    session_planner: Callable[..., QueueBatchAddResult] | None,
) -> QueueResult:
    """Songs with media download normally; songs without fall back to their
    session edit, so no extra step is needed."""

    if session_planner is None:
        return media_planner(settings, selections)
    media = tuple(selection for selection in selections if selection.downloadable and selection.media_path)
    sessions = tuple(selection for selection in selections if not (selection.downloadable and selection.media_path))
    if not sessions:
        return media_planner(settings, selections)
    session_result = session_planner(settings, sessions, SessionAssetKind.EDIT)
    if not media:
        return session_result
    media_result = media_planner(settings, media)
    if not isinstance(media_result, QueueBatchAddResult) or media_result.plan is None:
        return media_result
    if session_result.plan is None:
        return media_result if media_result.plan.eligible else session_result
    plan = QueueBatchAddPlan(media_result.plan.items + session_result.plan.items)
    if plan.eligible:
        return QueueBatchAddResult(QueueBatchAddStatus.READY, "Ready to add selected songs.", plan=plan)
    reasons = sorted({item.message for item in plan.items}) or ["Nothing to add."]
    return QueueBatchAddResult(QueueBatchAddStatus.NOTHING_TO_ADD, " · ".join(reasons), plan=plan)


def queue_song(
    settings: Settings,
    song: CatalogueSearchResult,
    *,
    media_planner: Callable[..., QueueResult],
    session_planner: Callable[..., QueueBatchAddResult] | None,
    adder: Callable[[Any], QueueResult],
) -> QueueResult:
    """Plan and add one song. Adding never starts a download."""

    planned = plan_media_or_session_edit(
        settings, (song,), media_planner=media_planner, session_planner=session_planner
    )
    ready = planned.status in {QueueAddStatus.READY, QueueBatchAddStatus.READY}
    return adder(planned.plan) if ready and planned.plan is not None else planned
