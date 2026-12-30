"""Read models for the scheduler v1 API. Reads never write.

Freshness is reported without changing the database: approval is the only
command that marks a proposal stale. GET responses expose product language
data only; the translation of stable codes belongs to the frontend.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import cast, func, select, type_coerce
from sqlalchemy.dialects.postgresql import JSONB, JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app import models
from app.scheduler.domain.diagnostics import DiagnosisCode
from app.scheduler.domain.eligibility import (
    EligibilityFacts,
    generation_eligibility,
)
from app.scheduler.infrastructure.jobs import count_pending_reviews, queue_position
from app.scheduler.infrastructure.models import (
    JOB_ACTIVE_STATUSES,
    JOB_TERMINAL_STATUSES,
    CurricularAssignment,
    SchedulerJobV1,
    SchedulerProposalV1,
    SchedulerVersionUnplacedV1,
)
from app.scheduler.infrastructure.progress import load_active_version_id


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


async def _year_and_state(db: AsyncSession, organization_id: int):
    year = await db.scalar(
        select(models.SchedulerSchoolYear).where(
            models.SchedulerSchoolYear.organization_id == organization_id,
            models.SchedulerSchoolYear.is_active.is_(True),
        )
    )
    if year is None:
        return None, None
    state = await db.scalar(
        select(models.SchedulerSchoolYearState).where(
            models.SchedulerSchoolYearState.organization_id == organization_id,
            models.SchedulerSchoolYearState.school_year_id == year.id,
        )
    )
    return year, state


async def _eligibility(
    db: AsyncSession,
    organization_id: int,
    year: models.SchedulerSchoolYear,
    state: models.SchedulerSchoolYearState,
    *,
    now_utc: datetime,
) -> dict:
    latest_terminal = await db.scalar(
        select(SchedulerJobV1)
        .where(
            SchedulerJobV1.organization_id == organization_id,
            SchedulerJobV1.school_year_id == year.id,
            SchedulerJobV1.status.in_(JOB_TERMINAL_STATUSES),
        )
        .order_by(SchedulerJobV1.id.desc())
    )
    active_job = await db.scalar(
        select(SchedulerJobV1)
        .where(
            SchedulerJobV1.organization_id == organization_id,
            SchedulerJobV1.school_year_id == year.id,
            SchedulerJobV1.status.in_(JOB_ACTIVE_STATUSES),
        )
        .order_by(SchedulerJobV1.id)
    )
    zone = ZoneInfo(year.timezone)
    last_success = state.last_successful_generation_at
    decision = generation_eligibility(
        EligibilityFacts(
            school_today=now_utc.astimezone(zone).date(),
            planning_revision=state.planning_revision,
            last_completed_planning_revision=state.last_completed_planning_revision,
            last_successful_generation_date=(
                None if last_success is None else last_success.astimezone(zone).date()
            ),
            last_attempt_incomplete=(
                latest_terminal is not None
                and (
                    latest_terminal.status != "SUCCEEDED"
                    or latest_terminal.result_code == "PARTIAL"
                )
            ),
            active_job=active_job is not None,
            pending_reviews=await count_pending_reviews(db, organization_id, year.id),
        )
    )
    return {
        "can_generate": decision.can_generate,
        "reasons": [reason.value for reason in decision.reasons],
        "blocker": decision.blocker.value if decision.blocker is not None else None,
        "active_job": active_job,
    }


async def _job_summary(db: AsyncSession, job: SchedulerJobV1) -> dict:
    position = await queue_position(db, job.id) if job.status == "QUEUED" else None
    return {
        "id": job.id,
        "strategy": job.strategy,
        "status": job.status,
        "result_code": job.result_code,
        "stop_reason": job.stop_reason,
        "queue_position": position,
        "queued_at": job.queued_at,
        "started_at": job.started_at,
        "finished_at": job.finished_at,
        "heartbeat_at": job.heartbeat_at,
        "cancellation_requested": job.cancellation_requested_at is not None,
    }


async def _proposal_unplaced_modules(
    db: AsyncSession,
    organization_id: int,
    proposal: SchedulerProposalV1,
    metrics: dict,
) -> list[dict]:
    """Load persisted unplaced items (falling back to metrics_json) and enrich tenant-scoped names."""
    raw_items: list[dict] = []
    if proposal.version_id is not None:
        db_rows = (
            await db.scalars(
                select(SchedulerVersionUnplacedV1)
                .where(
                    SchedulerVersionUnplacedV1.organization_id == organization_id,
                    SchedulerVersionUnplacedV1.school_year_id == proposal.school_year_id,
                    SchedulerVersionUnplacedV1.version_id == proposal.version_id,
                )
                .order_by(SchedulerVersionUnplacedV1.id)
            )
        ).all()
        if db_rows:
            assignment_ids = {row.assignment_id for row in db_rows}
            assignment_info = {
                row[0]: (row[1], row[2], row[3])
                for row in (
                    await db.execute(
                        select(
                            CurricularAssignment.id,
                            CurricularAssignment.class_id,
                            CurricularAssignment.subject_id,
                            CurricularAssignment.teacher_id,
                        ).where(
                            CurricularAssignment.organization_id == organization_id,
                            CurricularAssignment.id.in_(assignment_ids),
                        )
                    )
                ).all()
            }
            for row in db_rows:
                class_id, subject_id, teacher_id = assignment_info.get(
                    row.assignment_id, (None, None, None)
                )
                raw_items.append(
                    {
                        "assignment_id": row.assignment_id,
                        "teaching_unit_key": row.teaching_unit_key,
                        "class_id": class_id,
                        "subject_id": subject_id,
                        "teacher_id": teacher_id,
                        "module_id": row.module_id,
                        "unplaced_minutes": row.unplaced_minutes,
                        "cause_code": row.cause_code,
                        "cause_detail": row.cause_detail,
                    }
                )
    if not raw_items:
        for row in metrics.get("unplaced") or ():
            if not isinstance(row, dict):
                continue
            assignment_id = row.get("assignment_id")
            module_id = row.get("module_id")
            minutes = row.get("minutes")
            cause_code = row.get("cause_code")
            if (
                assignment_id is None
                or module_id is None
                or minutes is None
                or not isinstance(cause_code, str)
            ):
                continue
            class_ids = list(row.get("class_ids") or ()) or [None]
            for class_id in class_ids:
                raw_items.append(
                    {
                        "assignment_id": assignment_id,
                        "teaching_unit_key": None,
                        "class_id": class_id,
                        "subject_id": row.get("subject_id"),
                        "teacher_id": row.get("teacher_id"),
                        "module_id": module_id,
                        "unplaced_minutes": minutes,
                        "cause_code": cause_code,
                        "cause_detail": row.get("cause_detail"),
                    }
                )
    if not raw_items:
        return []
    class_ids = {item["class_id"] for item in raw_items if item["class_id"] is not None}
    subject_ids = {item["subject_id"] for item in raw_items if item["subject_id"] is not None}
    teacher_ids = {item["teacher_id"] for item in raw_items if item["teacher_id"] is not None}
    module_ids = {item["module_id"] for item in raw_items if item["module_id"] is not None}

    class_info: dict[int, tuple[str | None, int | None]] = {}
    if class_ids:
        class_info = {
            row[0]: (row[1], row[2])
            for row in (
                await db.execute(
                    select(models.Class.id, models.Class.name, models.Class.course_id).where(
                        models.Class.organization_id == organization_id,
                        models.Class.id.in_(class_ids),
                    )
                )
            ).all()
        }
    subject_names: dict[int, str] = {}
    if subject_ids:
        subject_names = {
            row[0]: row[1]
            for row in (
                await db.execute(
                    select(models.Subject.id, models.Subject.name).where(
                        models.Subject.organization_id == organization_id,
                        models.Subject.id.in_(subject_ids),
                    )
                )
            ).all()
        }
    teacher_names: dict[int, str] = {}
    if teacher_ids:
        teacher_names = {
            row[0]: row[1]
            for row in (
                await db.execute(
                    select(models.Teacher.id, models.Teacher.name).where(
                        models.Teacher.organization_id == organization_id,
                        models.Teacher.id.in_(teacher_ids),
                    )
                )
            ).all()
        }
    module_names: dict[int, str] = {}
    if module_ids:
        module_names = {
            row[0]: row[1]
            for row in (
                await db.execute(
                    select(models.Module.id, models.Module.name).where(
                        models.Module.organization_id == organization_id,
                        models.Module.id.in_(module_ids),
                    )
                )
            ).all()
        }
    enriched: list[dict] = []
    for item in raw_items:
        class_id = item["class_id"]
        class_name, course_id = (
            class_info.get(class_id, (None, None)) if class_id is not None else (None, None)
        )
        enriched.append(
            {
                "assignment_id": item["assignment_id"],
                "teaching_unit_key": item["teaching_unit_key"],
                "class_id": class_id,
                "class_name": class_name,
                "course_id": course_id,
                "subject_id": item["subject_id"],
                "subject_name": subject_names.get(item["subject_id"]),
                "teacher_id": item["teacher_id"],
                "teacher_name": teacher_names.get(item["teacher_id"]),
                "module_id": item["module_id"],
                "module_name": module_names.get(item["module_id"]),
                "unplaced_minutes": item["unplaced_minutes"],
                "cause_code": item["cause_code"],
                "cause_detail": item["cause_detail"],
            }
        )
    return enriched


async def _proposal_summary(
    db: AsyncSession,
    organization_id: int,
    proposal: SchedulerProposalV1,
    *,
    state: models.SchedulerSchoolYearState | None,
    active_version_id: int | None,
) -> dict:
    stale_reason: str | None = None
    if proposal.status == "PENDING" and state is not None:
        if (
            state.input_revision != proposal.input_revision_used
            or state.planning_revision != proposal.planning_revision_used
        ):
            stale_reason = "REVISIONS_CHANGED"
        elif active_version_id != proposal.base_version_id:
            stale_reason = "BASE_VERSION_CHANGED"
    metrics = dict(proposal.metrics_json or {})
    evidence = metrics.get("evidence") or {}
    stages = list(evidence.get("stages") or ())
    certified = int(evidence.get("certified_stages") or 0)
    unplaced_modules = await _proposal_unplaced_modules(db, organization_id, proposal, metrics)
    result_code = metrics.get("result_code") or ("PARTIAL" if unplaced_modules else "COMPLETE")
    if metrics.get("unplaced_total_minutes") is not None:
        unplaced_total_minutes = int(metrics["unplaced_total_minutes"])
    elif unplaced_modules:
        seen_units: dict[tuple[object, int], int] = {}
        for item in unplaced_modules:
            key = (item["teaching_unit_key"] or item["assignment_id"], item["module_id"])
            seen_units.setdefault(key, int(item["unplaced_minutes"]))
        unplaced_total_minutes = sum(seen_units.values())
    else:
        unplaced_total_minutes = 0
    raw_incomplete = metrics.get("incomplete_class_ids")
    incomplete_class_ids = (
        [int(class_id) for class_id in raw_incomplete]
        if raw_incomplete is not None
        else sorted({item["class_id"] for item in unplaced_modules if item["class_id"] is not None})
    )
    extra_school_days_by_class = {
        int(class_id): int(days)
        for class_id, days in (metrics.get("extra_school_days_by_class") or {}).items()
    }
    return {
        "proposal_id": proposal.id,
        "status": proposal.status,
        "created_at": proposal.created_at,
        "decided_at": proposal.decided_at,
        "base_version_id": proposal.base_version_id,
        "policy_version": proposal.policy_version,
        "is_stale": stale_reason is not None,
        "stale_reason": stale_reason,
        "can_approve": proposal.status == "PENDING" and stale_reason is None,
        "metrics": metrics,
        "warnings": list(metrics.get("warnings", ())),
        "diagnostics": list(metrics.get("diagnostics", ())),
        "quality_summary": {
            "stop_reason": metrics.get("stop_reason"),
            "objective_scope": evidence.get("objective_scope"),
            "certified_stages": certified,
            "total_stages": len(stages),
            "claims_optimum": bool(stages) and certified == len(stages),
            "policy_version": metrics.get("policy_version") or proposal.policy_version,
        },
        "result_code": result_code,
        "unplaced_total_minutes": unplaced_total_minutes,
        "unplaced_modules": unplaced_modules,
        "incomplete_class_ids": incomplete_class_ids,
        "extra_school_days_by_class": extra_school_days_by_class,
        "rule_shortfalls": list(metrics.get("rule_shortfalls") or ()),
        "exceptions": list(metrics.get("exceptions") or ()),
    }


async def scheduler_status(db: AsyncSession, organization_id: int, *, now_utc: datetime) -> dict:
    year, state = await _year_and_state(db, organization_id)
    if year is None or state is None:
        return {
            "configured": False,
            "school_year": None,
            "publication_state": "UNPUBLISHED",
            "active_version_id": None,
            "revisions": {
                "input": 0,
                "planning": 0,
                "last_completed_planning": None,
                "last_successful_generation_at": None,
            },
            "eligibility": {
                "can_generate": False,
                "reasons": [],
                "blocker": None,
            },
            "default_strategy": "COMPLETE_GENERATION",
            "active_job": None,
            "pending_proposal": None,
        }
    active_version_id = await load_active_version_id(db, organization_id, year.id)
    active_proposal_id = (
        await db.scalar(
            select(SchedulerProposalV1.id)
            .where(
                SchedulerProposalV1.organization_id == organization_id,
                SchedulerProposalV1.school_year_id == year.id,
                SchedulerProposalV1.version_id == active_version_id,
                SchedulerProposalV1.status == "APPROVED",
            )
            .order_by(SchedulerProposalV1.id.desc())
            .limit(1)
        )
        if active_version_id is not None
        else None
    )
    eligibility = await _eligibility(db, organization_id, year, state, now_utc=now_utc)
    active_job = eligibility.pop("active_job")
    proposal = await db.scalar(
        select(SchedulerProposalV1)
        .options(defer(SchedulerProposalV1.diff_json, raiseload=True))
        .where(
            SchedulerProposalV1.organization_id == organization_id,
            SchedulerProposalV1.school_year_id == year.id,
            SchedulerProposalV1.status == "PENDING",
        )
        .order_by(SchedulerProposalV1.id.desc())
    )
    return {
        "configured": True,
        "school_year": {
            "id": year.id,
            "label": year.label,
            "start_date": year.start_date,
            "preferred_end_date": year.preferred_end_date,
            "hard_end_date": year.hard_end_date,
            "timezone": year.timezone,
        },
        "publication_state": state.school_year_publication_state.value,
        "active_version_id": active_version_id,
        "active_proposal_id": active_proposal_id,
        "revisions": {
            "input": state.input_revision,
            "planning": state.planning_revision,
            "last_completed_planning": state.last_completed_planning_revision,
            "last_successful_generation_at": _iso(state.last_successful_generation_at),
        },
        "eligibility": eligibility,
        "default_strategy": (
            "ADAPTIVE_RECOVERY" if active_version_id is not None else "COMPLETE_GENERATION"
        ),
        "active_job": None if active_job is None else await _job_summary(db, active_job),
        "pending_proposal": (
            None
            if proposal is None
            else await _proposal_summary(
                db,
                organization_id,
                proposal,
                state=state,
                active_version_id=active_version_id,
            )
        ),
    }


async def get_job(db: AsyncSession, organization_id: int, job_id: int) -> dict | None:
    job = await db.scalar(
        select(SchedulerJobV1).where(
            SchedulerJobV1.id == job_id,
            SchedulerJobV1.organization_id == organization_id,
        )
    )
    if job is None:
        return None
    summary = await _job_summary(db, job)
    proposal = (
        await db.execute(
            select(SchedulerProposalV1.id, SchedulerProposalV1.metrics_json).where(
                SchedulerProposalV1.job_id == job.id,
                SchedulerProposalV1.organization_id == organization_id,
            )
        )
    ).first()
    summary["proposal_id"] = proposal.id if proposal is not None else None
    summary["summary"] = dict(proposal.metrics_json) if proposal is not None else None
    summary["diagnostics"] = await _job_diagnostics(db, organization_id, job.diagnostics_json)
    return summary


def _diagnosis_rank(row: dict) -> int:
    """Choose one proven row per affected class.

    A joint isolation outranks the class-scoped lower bound: it is the specific
    proven cause, and every member class must keep it so the read model can name
    the whole joint group. Otherwise the class-level proof wins over the
    assignment intersection that shares the same class, which adds no second row.
    """
    code = row.get("code")
    if code == DiagnosisCode.JOINT_NO_COMMON_TIME.value:
        return 2
    if code == DiagnosisCode.INSUFFICIENT_CLASS_TIME.value:
        return 1
    return 0


async def _job_diagnostics(
    db: AsyncSession, organization_id: int, diagnoses: list[dict] | None
) -> list[dict]:
    """Class rows, then one row per teacher short of time, then presence rows.

    A class gets one proven diagnostic. A teacher short of time gets one row with
    its proven minimum; a teacher-presence estimate carries no class and no
    proven deficit. The lookups are tenant-scoped. A class deleted after the
    failure keeps its stored id and is returned with ``class_name = None``, and
    a teacher from another organization is returned with ``teacher_name = None``.
    """
    if not diagnoses:
        return []
    chosen: dict[int, dict] = {}
    inactive_rows: dict[int, dict[int | None, dict]] = {}
    presence_teacher_ids: set[int] = set()
    teacher_deficits: dict[int, int] = {}
    for row in diagnoses:
        if row.get("code") == DiagnosisCode.TEACHER_PRESENCE_RULES.value:
            presence_teacher_ids.update(row.get("affected_teacher_ids") or ())
            continue
        if row.get("code") == DiagnosisCode.INSUFFICIENT_TEACHER_TIME.value:
            for teacher_id in row.get("affected_teacher_ids") or ():
                teacher_deficits[teacher_id] = row.get("minimum_missing_minutes")
            continue
        if row.get("code") == DiagnosisCode.MODULE_WITHOUT_ACTIVE_TEACHER.value:
            for class_id in row.get("affected_class_ids") or ():
                inactive_rows.setdefault(class_id, {}).setdefault(
                    row.get("affected_subject_id"), row
                )
            continue
        for class_id in row.get("affected_class_ids") or ():
            current = chosen.get(class_id)
            if current is None or _diagnosis_rank(row) > _diagnosis_rank(current):
                chosen[class_id] = row
    teacher_ids = presence_teacher_ids | set(teacher_deficits)
    class_ids = set(chosen) | set(inactive_rows)
    if not class_ids and not teacher_ids:
        return []
    class_info: dict[int, tuple[str | None, int | None]] = {}
    subject_names: dict[int, str] = {}
    if class_ids:
        class_rows = (
            await db.execute(
                select(models.Class.id, models.Class.name, models.Class.course_id).where(
                    models.Class.organization_id == organization_id,
                    models.Class.id.in_(class_ids),
                )
            )
        ).all()
        class_info = {row[0]: (row[1], row[2]) for row in class_rows}
        subject_ids = {
            row.get("affected_subject_id")
            for row in (
                *chosen.values(),
                *(
                    inactive
                    for by_subject in inactive_rows.values()
                    for inactive in by_subject.values()
                ),
            )
            if row.get("affected_subject_id") is not None
        }
        if subject_ids:
            subject_names = {
                row[0]: row[1]
                for row in (
                    await db.execute(
                        select(models.Subject.id, models.Subject.name).where(
                            models.Subject.organization_id == organization_id,
                            models.Subject.id.in_(subject_ids),
                        )
                    )
                ).all()
            }
    teacher_names: dict[int, str] = {}
    if teacher_ids:
        teacher_names = {
            row[0]: row[1]
            for row in (
                await db.execute(
                    select(models.Teacher.id, models.Teacher.name).where(
                        models.Teacher.organization_id == organization_id,
                        models.Teacher.id.in_(teacher_ids),
                    )
                )
            ).all()
        }
    result: list[dict] = []

    def class_row(class_id: int, row: dict) -> dict:
        class_name, course_id = class_info.get(class_id, (None, None))
        return {
            "code": row.get("code"),
            "minimum_missing_minutes": row.get("minimum_missing_minutes"),
            "class_id": class_id,
            "class_name": class_name,
            "course_id": course_id,
            "subject_name": subject_names.get(row.get("affected_subject_id")),
        }

    for class_id, row in sorted(chosen.items()):
        result.append(class_row(class_id, row))
    for class_id in sorted(inactive_rows):
        for row in inactive_rows[class_id].values():
            result.append(class_row(class_id, row))
    for teacher_id, minutes in sorted(teacher_deficits.items()):
        result.append(
            {
                "code": DiagnosisCode.INSUFFICIENT_TEACHER_TIME.value,
                "minimum_missing_minutes": minutes,
                "teacher_id": teacher_id,
                "teacher_name": teacher_names.get(teacher_id),
            }
        )
    for teacher_id in sorted(presence_teacher_ids):
        result.append(
            {
                "code": DiagnosisCode.TEACHER_PRESENCE_RULES.value,
                "minimum_missing_minutes": None,
                "teacher_id": teacher_id,
                "teacher_name": teacher_names.get(teacher_id),
            }
        )
    return result


async def current_proposal(db: AsyncSession, organization_id: int) -> dict | None:
    year, state = await _year_and_state(db, organization_id)
    if year is None:
        return None
    proposal = await db.scalar(
        select(SchedulerProposalV1)
        .options(defer(SchedulerProposalV1.diff_json, raiseload=True))
        .where(
            SchedulerProposalV1.organization_id == organization_id,
            SchedulerProposalV1.school_year_id == year.id,
            SchedulerProposalV1.status == "PENDING",
        )
        .order_by(SchedulerProposalV1.id.desc())
    )
    if proposal is None:
        return None
    active_version_id = await load_active_version_id(db, organization_id, year.id)
    summary = await _proposal_summary(
        db,
        organization_id,
        proposal,
        state=state,
        active_version_id=active_version_id,
    )
    job = await db.scalar(select(SchedulerJobV1).where(SchedulerJobV1.id == proposal.job_id))
    summary["strategy"] = job.strategy if job is not None else None
    published_changes, deferred_published_debt = (
        await db.execute(
            select(
                SchedulerProposalV1.diff_json["published_changes"],
                SchedulerProposalV1.diff_json["deferred_published_debt"],
            ).where(
                SchedulerProposalV1.id == proposal.id,
                SchedulerProposalV1.organization_id == organization_id,
            )
        )
    ).one()
    published_changes = published_changes or []
    if published_changes:
        group_ids = {
            row["group_id"] for row in published_changes if row.get("group_id") is not None
        }
        group_names: dict[int, str] = {}
        if group_ids:
            group = models.StudentGroup
            group_names = dict(
                (
                    await db.execute(
                        select(group.id, group.name).where(
                            group.organization_id == organization_id,
                            group.id.in_(group_ids),
                        )
                    )
                ).all()
            )
        summary["published_changes"] = await _enrich_published_changes(
            db, organization_id, published_changes, group_names
        )
    else:
        summary["published_changes"] = []
    summary["deferred_published_debt"] = list(deferred_published_debt or [])
    return summary


def _limited_diff_query(limit: int):
    stored = func.coalesce(SchedulerProposalV1.diff_json, cast({}, JSONB))
    path_vars = func.jsonb_build_object("last", limit - 1)

    def sliced(key: str):
        path = cast(f"$.{key}[0 to $last]", JSONPATH)
        return type_coerce(
            func.jsonb_path_query_array(stored, path, path_vars),
            JSONB,
        )

    total_changes = func.jsonb_array_length(
        func.coalesce(SchedulerProposalV1.diff_json["physical"], cast([], JSONB))
    ) + func.jsonb_array_length(
        func.coalesce(SchedulerProposalV1.diff_json["groups"], cast([], JSONB))
    )
    return select(
        (stored - "physical" - "groups" - "modular").label("rest"),
        sliced("physical").label("physical"),
        sliced("groups").label("groups"),
        sliced("modular").label("modular"),
        total_changes.label("total_changes"),
    )


async def proposal_diff(
    db: AsyncSession,
    organization_id: int,
    proposal_id: int,
    *,
    limit: int | None = None,
) -> dict | None:
    if limit is None:
        proposal = await db.scalar(
            select(SchedulerProposalV1).where(
                SchedulerProposalV1.id == proposal_id,
                SchedulerProposalV1.organization_id == organization_id,
            )
        )
        if proposal is None:
            return None
        diff = dict(proposal.diff_json or {})
        total_changes = len(diff.get("physical") or ()) + len(diff.get("groups") or ())
    else:
        row = (
            await db.execute(
                _limited_diff_query(limit).where(
                    SchedulerProposalV1.id == proposal_id,
                    SchedulerProposalV1.organization_id == organization_id,
                )
            )
        ).first()
        if row is None:
            return None
        diff = dict(row.rest or {})
        diff["physical"] = list(row.physical or [])
        diff["groups"] = list(row.groups or [])
        diff["modular"] = list(row.modular or [])
        total_changes = int(row.total_changes or 0)
    # A diff stored before student groups has neither key.
    groups = diff.get("groups", [])
    published_changes = diff.get("published_changes", [])
    group_ids = {row["group_id"] for row in groups if row.get("group_id") is not None} | {
        row["group_id"] for row in published_changes if row.get("group_id") is not None
    }
    names: dict[int, str] = {}
    if group_ids:
        group = models.StudentGroup
        rows = await db.execute(
            select(group.id, group.name).where(
                group.organization_id == organization_id,
                group.id.in_(group_ids),
            )
        )
        names = dict(rows.all())
    diff["groups"] = [{**row, "group_name": names.get(row["group_id"])} for row in groups]
    if published_changes:
        diff["published_changes"] = await _enrich_published_changes(
            db, organization_id, published_changes, names
        )
    diff["counts"] = {"group_changes": 0, **diff.get("counts", {})}
    diff["total_changes"] = total_changes
    return diff


async def _enrich_published_changes(
    db: AsyncSession,
    organization_id: int,
    rows: list[dict],
    group_names: dict[int, str],
) -> list[dict]:
    """Attach human-readable names to W07 published-change entries for the UI."""
    class_ids = {
        cid
        for row in rows
        for cid in ([row["class_id"]] if row.get("class_id") is not None else [])
        + list(row.get("class_ids") or ())
    }
    subject_ids = {row["subject_id"] for row in rows if row.get("subject_id") is not None}
    room_ids = {
        view["room_id"]
        for row in rows
        for view in (row.get("before"), row.get("after"))
        if isinstance(view, dict) and view.get("room_id") is not None
    }
    teacher_ids = {
        view["teacher_id"]
        for row in rows
        for view in (row.get("before"), row.get("after"))
        if isinstance(view, dict) and view.get("teacher_id") is not None
    }

    class_names: dict[int, str] = {}
    if class_ids:
        class_names = dict(
            (
                await db.execute(
                    select(models.Class.id, models.Class.name).where(
                        models.Class.organization_id == organization_id,
                        models.Class.id.in_(class_ids),
                    )
                )
            ).all()
        )
    subject_names: dict[int, str] = {}
    if subject_ids:
        subject_names = dict(
            (
                await db.execute(
                    select(models.Subject.id, models.Subject.name).where(
                        models.Subject.organization_id == organization_id,
                        models.Subject.id.in_(subject_ids),
                    )
                )
            ).all()
        )
    room_names: dict[int, str] = {}
    if room_ids:
        room_names = dict(
            (
                await db.execute(
                    select(models.Room.id, models.Room.name).where(
                        models.Room.organization_id == organization_id,
                        models.Room.id.in_(room_ids),
                    )
                )
            ).all()
        )
    teacher_names: dict[int, str] = {}
    if teacher_ids:
        teacher_names = dict(
            (
                await db.execute(
                    select(models.Teacher.id, models.Teacher.name)
                    .join(
                        models.OrganizationMembership,
                        (
                            models.OrganizationMembership.id
                            == models.Teacher.organization_membership_id
                        )
                        & (
                            models.OrganizationMembership.organization_id
                            == models.Teacher.organization_id
                        ),
                    )
                    .where(
                        models.Teacher.organization_id == organization_id,
                        models.Teacher.id.in_(teacher_ids),
                    )
                )
            ).all()
        )

    def _named_view(view: dict | None) -> dict | None:
        if not isinstance(view, dict):
            return view
        enriched = dict(view)
        if view.get("room_id") is not None:
            enriched["room_name"] = room_names.get(view["room_id"])
        if view.get("teacher_id") is not None:
            enriched["teacher_name"] = teacher_names.get(view["teacher_id"])
        return enriched

    result: list[dict] = []
    for row in rows:
        before = _named_view(row.get("before"))
        after = _named_view(row.get("after"))
        primary_view = before or after or {}
        ids = list(row.get("class_ids") or ())
        resolved_class_names = [class_names[cid] for cid in ids if cid in class_names]
        joined_class_name = (
            ", ".join(resolved_class_names)
            if resolved_class_names
            else (class_names.get(row["class_id"]) if row.get("class_id") is not None else None)
        )
        result.append(
            {
                **row,
                "group_name": (
                    group_names.get(row["group_id"]) if row.get("group_id") is not None else None
                ),
                "class_name": joined_class_name,
                "subject_name": (
                    subject_names.get(row["subject_id"])
                    if row.get("subject_id") is not None
                    else None
                ),
                "room_name": primary_view.get("room_name"),
                "teacher_name": primary_view.get("teacher_name"),
                "before": before,
                "after": after,
            }
        )
    return result
