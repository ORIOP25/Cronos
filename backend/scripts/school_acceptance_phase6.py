"""Phase 6 local school acceptance harness (WBS Func. 4d / Func. 8).

Runs locally against the real handover data (never in CI) and verifies that:
1. Publishing 4 weeks takes at most 2 seconds.
2. Every difference inside the 4 published weeks between the before- and after-generation
   database rows is listed in ``proposal.diff_json["published_changes"]``.
"""

from __future__ import annotations

try:
    import resource
except ImportError:  # Windows unit-test host
    resource = None
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app import models, schemas
from app.db.tenant import set_async_tenant_context
from app.scheduler.infrastructure import publication
from app.scheduler.infrastructure.models import (
    SchedulerLessonV1,
    SchedulerProposalV1,
)
from app.services import eschooling_service, export_service
from scripts import school_acceptance as core
from scripts import school_acceptance_phase3 as p3
from scripts import school_acceptance_phase4_run as p4run
from scripts import school_acceptance_phase5 as p5

PHASE6_LIMITS: dict[str, float] = {
    "publish": 2.0,
    "pdf_export": 10.0,
    "eschooling_verify": 5.0,
}


@dataclass
class PublicationAcceptanceState:
    published_until: date | None = None
    published_before: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    exports: dict[str, Any] = field(default_factory=dict)


def _row_identity(row: Mapping[str, Any]) -> tuple[str, int]:
    key = row.get("stable_key")
    if key is not None:
        return (str(key), int(row["assignment_id"]))
    return (str(row["lesson_id"]), int(row["assignment_id"]))


def _lesson_key(row: Mapping[str, Any]) -> tuple:
    return (
        row["school_date"],
        row["start_time"],
        row["end_time"],
        row["room_id"],
        row["teacher_id"],
        row["assignment_id"],
    )


def published_period_diff(
    before: Iterable[Mapping[str, Any]],
    after: Iterable[Mapping[str, Any]],
    *,
    published_until: date,
) -> list[dict[str, Any]]:
    """Independently compare published lessons inside ``<= published_until`` across versions."""
    before_map = {
        _row_identity(row): row for row in before if row["school_date"] <= published_until
    }
    after_map = {_row_identity(row): row for row in after if row["school_date"] <= published_until}
    diffs: list[dict[str, Any]] = []
    for identity in sorted(before_map):
        old = before_map[identity]
        new = after_map.get(identity)
        base = {
            "lesson_id": int(old["lesson_id"]),
            "stable_key": str(old.get("stable_key") or old["lesson_id"]),
            "assignment_id": int(old["assignment_id"]),
        }
        if new is None:
            diffs.append({**base, "kind": "REMOVED"})
        elif (old["school_date"], old["start_time"], old["end_time"]) != (
            new["school_date"],
            new["start_time"],
            new["end_time"],
        ):
            diffs.append({**base, "kind": "MOVED"})
        elif old["room_id"] != new["room_id"]:
            diffs.append({**base, "kind": "ROOM_CHANGED"})
        elif old["teacher_id"] != new["teacher_id"]:
            diffs.append({**base, "kind": "TEACHER_CHANGED"})
        elif _lesson_key(old) != _lesson_key(new):
            diffs.append({**base, "kind": "CHANGED"})
    for identity in sorted(set(after_map) - set(before_map)):
        added = after_map[identity]
        diffs.append(
            {
                "lesson_id": int(added["lesson_id"]),
                "stable_key": str(added.get("stable_key") or added["lesson_id"]),
                "assignment_id": int(added["assignment_id"]),
                "kind": "ADDED",
            }
        )
    return diffs


def unexplained_published_changes(
    diffs: Iterable[Mapping[str, Any]],
    proposal_changes: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return every independent DB difference missing from ``published_changes``."""
    explained_ids = {
        str(row["lesson_id"]) for row in proposal_changes if row.get("lesson_id") is not None
    }
    return [
        dict(row)
        for row in diffs
        if str(row.get("stable_key") or row["lesson_id"]) not in explained_ids
        and str(row["lesson_id"]) not in explained_ids
    ]


def over_phase6_limit(timings: Mapping[str, float]) -> dict[str, float]:
    """Return measured operations exceeding WBS phase 6 time limits."""
    return {
        name: elapsed
        for name, elapsed in timings.items()
        if name in PHASE6_LIMITS and elapsed > PHASE6_LIMITS[name]
    }


async def _load_published_lessons(
    loaded: Any, version_id: int, published_until: date
) -> list[dict[str, Any]]:
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        year = await db.scalar(
            select(models.SchedulerSchoolYear).where(
                models.SchedulerSchoolYear.organization_id == loaded.org_id,
                models.SchedulerSchoolYear.is_active.is_(True),
            )
        )
        zone = ZoneInfo(year.timezone if year is not None else "Europe/Lisbon")
        rows = (
            await db.scalars(
                select(SchedulerLessonV1).where(
                    SchedulerLessonV1.organization_id == loaded.org_id,
                    SchedulerLessonV1.version_id == version_id,
                    SchedulerLessonV1.school_date <= published_until,
                )
            )
        ).all()
    return [
        {
            "lesson_id": int(row.id),
            "stable_key": str(row.stable_key),
            "school_date": row.school_date,
            "start_time": row.starts_at.astimezone(zone).time(),
            "end_time": row.ends_at.astimezone(zone).time(),
            "room_id": row.room_id,
            "teacher_id": row.teacher_id,
            "assignment_id": int(row.assignment_id),
        }
        for row in rows
    ]


async def _latest_proposal_published_changes(loaded: Any, version_id: int) -> list[dict[str, Any]]:
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        proposal = await db.scalar(
            select(SchedulerProposalV1)
            .where(
                SchedulerProposalV1.organization_id == loaded.org_id,
                SchedulerProposalV1.version_id == version_id,
            )
            .order_by(SchedulerProposalV1.id.desc())
            .limit(1)
        )
    if proposal is None or not proposal.diff_json:
        return []
    return list(proposal.diff_json.get("published_changes") or [])


async def _publish_four_weeks(loaded: Any, pub_state: PublicationAcceptanceState) -> date:
    now_utc = datetime.now(UTC)
    started = perf_counter()
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        await publication.set_publish_by_periods(
            db,
            loaded.org_id,
            enabled=True,
            changed_by_membership_id=loaded.membership_id,
            now_utc=now_utc,
        )
        info = await publication.publication_state(db, loaded.org_id, now_utc=now_utc)
        target = info["proposed_until"]
        if info["published_until"] is not None:
            target = min(info["published_until"] + timedelta(days=28), info["max_publish_date"])
        await publication.set_published_until(
            db,
            loaded.org_id,
            published_until=target,
            expected_published_until=info["published_until"],
            changed_by_membership_id=loaded.membership_id,
            now_utc=now_utc,
        )
        await db.commit()
    pub_state.timings["publish"] = round(perf_counter() - started, 3)
    pub_state.published_until = target
    return target


def _rss_mib() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0 if resource else 0.0


async def _measure_exports_and_eschooling(
    loaded: Any,
    published_until: date,
    pub_state: PublicationAcceptanceState,
) -> dict[str, Any]:
    date_from = published_until - timedelta(days=27)
    rss_before = _rss_mib()
    t0 = perf_counter()
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        classes_pdf = await export_service.export_pdf(
            db,
            loaded.org_id,
            membership_id=loaded.membership_id,
            payload=schemas.ExportPdfRequest(
                date_from=date_from, date_to=published_until, mode="classes"
            ),
        )
        await db.commit()
    t_classes = perf_counter() - t0
    t1 = perf_counter()
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, loaded.org_id)
        teachers_pdf = await export_service.export_pdf(
            db,
            loaded.org_id,
            membership_id=loaded.membership_id,
            payload=schemas.ExportPdfRequest(
                date_from=date_from, date_to=published_until, mode="teachers"
            ),
        )
        await db.commit()
    t_teachers = perf_counter() - t1
    rss_after_pdf = _rss_mib()

    try:
        async with loaded.session_factory() as db:
            await set_async_tenant_context(db, loaded.org_id)
            await eschooling_service.set_settings(db, loaded.org_id, True)
            await db.commit()
        t2 = perf_counter()
        async with loaded.session_factory() as db:
            await set_async_tenant_context(db, loaded.org_id)
            verify = await eschooling_service.verify(
                db, loaded.org_id, date_from=date_from, date_to=published_until
            )
            await db.commit()
        t_verify = perf_counter() - t2
    finally:
        async with loaded.session_factory() as db:
            await set_async_tenant_context(db, loaded.org_id)
            await eschooling_service.set_settings(db, loaded.org_id, False)
            await db.commit()

    pub_state.timings["pdf_export"] = round(t_classes + t_teachers, 3)
    pub_state.timings["eschooling_verify"] = round(t_verify, 3)
    pub_state.exports = {
        "date_from": date_from.isoformat(),
        "date_to": published_until.isoformat(),
        "pdf_classes_s": round(t_classes, 3),
        "pdf_classes_bytes": len(classes_pdf.content),
        "pdf_teachers_s": round(t_teachers, 3),
        "pdf_teachers_bytes": len(teachers_pdf.content),
        "pdf_total_s": pub_state.timings["pdf_export"],
        "pdf_rss_delta_mib": round(rss_after_pdf - rss_before, 1),
        "eschooling_verify_s": pub_state.timings["eschooling_verify"],
        "eschooling_total_rows": verify.total_rows,
        "eschooling_ready_count": verify.ready_count,
        "eschooling_missing_code_lessons": verify.missing_code_lessons,
        "eschooling_missing_entities": len(verify.missing_codes),
        "eschooling_manual_items": len(verify.manual_items),
    }
    return pub_state.exports


async def run_phase_6(config: Any) -> dict[str, Any]:
    """Run phase 5 with 4 published weeks verified before and after regeneration."""
    choices = p4run.load_phase4_choices(Path(config.phase4_choices))
    rules, ops_state, pub_state = p4run._Phase4State(), p5.DayToDay(), PublicationAcceptanceState()
    skip = p4run._skip_blank_mark(rules)

    async def after_version(
        loaded: Any, version_id: int, records: list[dict[str, Any]]
    ) -> dict[str, Any]:
        checked = await p4run.after_version_phase4(loaded, version_id, records, choices=choices)
        if not ops_state.removed:
            checked["day_to_day"] = await p5.day_to_day(loaded, version_id, records, ops_state)
            target = await _publish_four_weeks(loaded, pub_state)
            pub_state.published_before = await _load_published_lessons(loaded, version_id, target)
            checked["publication"] = {
                "published_until": target.isoformat(),
                "published_lessons": len(pub_state.published_before),
                "publish_seconds": pub_state.timings["publish"],
            }
            checked["exports_and_eschooling"] = await _measure_exports_and_eschooling(
                loaded, target, pub_state
            )
            p5._require_school_rules("Before the edits", checked)
        else:
            core._require(pub_state.published_until is not None, "Missing published_until date.")
            after_rows = await _load_published_lessons(
                loaded, version_id, pub_state.published_until
            )
            diffs = published_period_diff(
                pub_state.published_before,
                after_rows,
                published_until=pub_state.published_until,
            )
            explained = await _latest_proposal_published_changes(loaded, version_id)
            unexplained = unexplained_published_changes(diffs, explained)
            checked["publication_verification"] = {
                "published_until": pub_state.published_until.isoformat(),
                "db_diffs": len(diffs),
                "explained_changes": len(explained),
                "unexplained_changes": unexplained,
            }
            core._require(
                not unexplained,
                f"Unexplained changes inside published period: {unexplained}",
            )
        return checked

    report = await core._run_acceptance_phase(
        config,
        label="P6",
        prefix="p6",
        checks_step="phase_6_checks",
        checks=lambda *args: p3._run_phase_3_checks(
            *args,
            hooks=p3.Phase3Hooks(
                after_setup=lambda loaded: p4run.setup_phase4(loaded, choices=choices, state=rules),
                after_version=after_version,
                skip_blank_mark=skip,
                given_out_again=lambda: ops_state.given_out_again,
            ),
        ),
    )
    slow = over_phase6_limit(pub_state.timings)
    core._require(not slow, f"Phase 6 slower than limits: {slow}")
    report["phase6_timings"] = pub_state.timings
    report["phase6_exports"] = pub_state.exports
    return report
