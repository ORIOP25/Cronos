"""Load, preview and commit the school availability proposals workbook (.xlsx).

The workbook reader and the pure rules live elsewhere; this service only loads the
school's teachers, their building grids and their stored availability in a fixed
number of queries, and writes the selected proposals with the shared teacher writer.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.auth import Actor
from app.core.exceptions import AppError
from app.services import availability_proposal_policy as policy
from app.services import (
    grid_version_service,
    teacher_service,
)
from app.services.bulk_import_policy import BulkImportIssue
from app.services.joint_lesson_service import _lock_scheduler_state
from app.services.scheduler_state_service import (
    SchedulerStateService,
    record_scheduler_change,
)
from app.services.workbook_reader import WorkbookReadError, read_workbook, sheet_key

KIND = policy.KIND
EMPTY_STORED = policy.StoredAvailability(False, None, (), ())
ENTITY_TYPE = "AVAILABILITY_PROPOSALS"
SCHOOL_YEAR_REQUIRED_MESSAGE = "Configure o ano letivo em /config antes de importar as propostas."


@dataclass
class _Analysis:
    raw: bytes
    preview: schemas.AvailabilityProposalPreview
    selected: tuple[policy.TeacherSelection, ...] = ()
    stored: dict[int, policy.StoredAvailability] = field(default_factory=dict)
    teachers: dict[int, models.Teacher] = field(default_factory=dict)
    visible_timeslot_ids: frozenset[int] = frozenset()


def _read_proposal_rows(raw: bytes):
    """The PROPOSTAS sheet rows of the workbook, or None when the sheet is absent."""
    sheets = read_workbook(raw, only={policy.PROPOSALS_SHEET})
    wanted = sheet_key(policy.PROPOSALS_SHEET)
    for name, rows in sheets.items():
        if sheet_key(name) == wanted:
            return rows
    return None


def _error_preview(issue: BulkImportIssue) -> schemas.AvailabilityProposalPreview:
    return schemas.AvailabilityProposalPreview(
        can_commit=False,
        counts={},
        questions=[],
        issues=[schemas.BulkImportIssue(**issue.as_dict())],
    )


async def _load_school(
    db: AsyncSession, organization_id: int
) -> tuple[policy.SchoolContext, dict[int, models.Teacher]]:
    teachers = list(
        (
            await db.scalars(
                select(models.Teacher)
                .where(models.Teacher.organization_id == organization_id)
                .order_by(models.Teacher.id)
            )
        ).all()
    )
    teacher_models = {teacher.id: teacher for teacher in teachers}
    teachers_by_process: dict[str, policy.TeacherInfo] = {}
    for teacher in teachers:
        if teacher.process_number:
            teachers_by_process[teacher.process_number] = policy.TeacherInfo(
                id=teacher.id,
                name=teacher.organization_membership.organization_display_name,
            )
    buildings = await _load_buildings(db, organization_id)
    return policy.SchoolContext(teachers_by_process, buildings), teacher_models


async def _load_buildings(
    db: AsyncSession, organization_id: int
) -> tuple[policy.GridBuilding, ...]:
    buildings = list(
        (
            await db.scalars(
                select(models.SchoolBuilding)
                .where(models.SchoolBuilding.organization_id == organization_id)
                .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
            )
        ).all()
    )
    if not buildings:
        return ()
    today = await grid_version_service.school_today(db, organization_id)
    grid_buildings = [building for building in buildings if building.has_own_grid]
    blocks_by_building: dict[int, tuple[models.Timeslot, ...]] = {}
    for building in grid_buildings:
        resolved = await grid_version_service.resolve_grid(
            db, organization_id, today, building_id=building.id
        )
        blocks_by_building[building.id] = resolved.blocks
    # A building without its own grid uses the first building that owns one.
    shared_blocks = blocks_by_building[grid_buildings[0].id] if grid_buildings else ()
    result: list[policy.GridBuilding] = []
    for building in buildings:
        blocks = blocks_by_building.get(building.id, shared_blocks)
        result.append(
            policy.GridBuilding(
                id=building.id,
                code=building.code,
                has_own_grid=building.has_own_grid,
                blocks=tuple(
                    policy.GridBlock(timeslot_id=block.id, day_of_week=block.day_of_week)
                    for block in blocks
                ),
            )
        )
    return tuple(result)


async def _load_stored(
    db: AsyncSession,
    organization_id: int,
    teachers: dict[int, models.Teacher],
    teacher_ids: list[int],
) -> dict[int, policy.StoredAvailability]:
    marks: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
    lunch: dict[int, list[tuple[int, int, object]]] = defaultdict(list)
    if teacher_ids:
        for teacher_id, timeslot_id, week, score in (
            await db.execute(
                select(
                    models.Availability.teacher_id,
                    models.Availability.timeslot_id,
                    models.Availability.week,
                    models.Availability.score,
                ).where(
                    models.Availability.organization_id == organization_id,
                    models.Availability.teacher_id.in_(teacher_ids),
                )
            )
        ).all():
            marks[teacher_id].append((timeslot_id, week, score))
        for teacher_id, weekday, week, start_time in (
            await db.execute(
                select(
                    models.TeacherLunchPreference.teacher_id,
                    models.TeacherLunchPreference.weekday,
                    models.TeacherLunchPreference.week,
                    models.TeacherLunchPreference.start_time,
                ).where(
                    models.TeacherLunchPreference.organization_id == organization_id,
                    models.TeacherLunchPreference.teacher_id.in_(teacher_ids),
                )
            )
        ).all():
            lunch[teacher_id].append((weekday, week, start_time))
    result: dict[int, policy.StoredAvailability] = {}
    for teacher_id in teacher_ids:
        teacher = teachers[teacher_id]
        result[teacher_id] = policy.StoredAvailability(
            submitted=teacher.availability_submitted,
            alternation_start=teacher.availability_alternation_start,
            marks=tuple(marks[teacher_id]),
            lunches=tuple(lunch[teacher_id]),  # type: ignore[arg-type]
        )
    return result


def _preview(
    analysis: policy.ProposalAnalysis, replaced: int
) -> schemas.AvailabilityProposalPreview:
    counts = {**analysis.counts, "replaced": replaced}
    questions = [
        schemas.AvailabilityProposalQuestion(
            teacher_id=question.teacher_id,
            teacher_name=question.teacher_name,
            options=[
                schemas.AvailabilityProposalOption(
                    proposal_id=option.proposal_id,
                    lessons=option.lessons,
                    extras=option.extras,
                    roles=option.roles,
                    total_mode=option.total_mode,
                    full_days=option.full_days,
                )
                for option in question.options
            ],
        )
        for question in analysis.questions
    ]
    return schemas.AvailabilityProposalPreview(
        can_commit=analysis.can_commit,
        counts=counts,
        questions=questions,
        issues=[schemas.BulkImportIssue(**issue.as_dict()) for issue in analysis.issues],
    )


async def _analyse(
    db: AsyncSession, request: schemas.AvailabilityProposalRequest, organization_id: int
) -> _Analysis:
    filename = request.file.filename
    try:
        raw = base64.b64decode(request.file.content_base64, validate=True)
    except (binascii.Error, ValueError):
        return _Analysis(
            b"",
            _error_preview(
                BulkImportIssue(
                    "base64_invalid",
                    "error",
                    filename,
                    None,
                    None,
                    "Não foi possível ler o ficheiro.",
                )
            ),
        )
    try:
        # openpyxl is synchronous and CPU-bound: keep it off the event loop.
        rows = await asyncio.to_thread(_read_proposal_rows, raw)
    except WorkbookReadError as error:
        return _Analysis(
            raw,
            _error_preview(
                BulkImportIssue(error.code, "error", filename, None, None, error.message)
            ),
        )
    parsed = policy.parse_proposal_sheet(rows)
    school, teacher_models = await _load_school(db, organization_id)
    answers = [(item.teacher_id.strip(), item.proposal_id.strip()) for item in request.answers]
    result = policy.analyse_proposals(parsed, school, answers)
    valid_ids = [
        school.teachers_by_process[process].id
        for process in result.valid_teacher_processes
        if process in school.teachers_by_process
    ]
    stored = await _load_stored(db, organization_id, teacher_models, valid_ids)
    replaced = sum(1 for item in stored.values() if item.has_any)
    visible_timeslot_ids = frozenset(
        block.timeslot_id for building in school.buildings for block in building.blocks
    )
    preview = _preview(result, replaced)
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    if year is None:
        preview = schemas.AvailabilityProposalPreview(
            can_commit=False,
            counts=preview.counts,
            questions=preview.questions,
            issues=[
                schemas.BulkImportIssue(
                    code="school_year_required",
                    severity="error",
                    resource="Ano letivo",
                    line=None,
                    field=None,
                    message=SCHOOL_YEAR_REQUIRED_MESSAGE,
                ),
                *preview.issues,
            ],
        )
    return _Analysis(
        raw,
        preview,
        result.selected,
        stored,
        teacher_models,
        visible_timeslot_ids,
    )


async def validate(
    db: AsyncSession, request: schemas.AvailabilityProposalRequest, organization_id: int
) -> schemas.AvailabilityProposalPreview:
    return (await _analyse(db, request, organization_id)).preview


def _refused(preview: schemas.AvailabilityProposalPreview) -> AppError:
    return AppError(
        kind="validation",
        code="bulk_import_validation_failed",
        detail="As propostas de disponibilidade contêm erros.",
        public_context=preview.model_dump(mode="json"),
    )


async def commit_import(
    db: AsyncSession,
    request: schemas.AvailabilityProposalRequest,
    organization_id: int,
    admin: Actor,
) -> schemas.AvailabilityProposalCommitResponse:
    """Revalidate under the school-year locks, then write everything or nothing."""
    year = await _lock_scheduler_state(db, organization_id)
    analysis = await _analyse(db, request, organization_id)
    preview = analysis.preview
    if not preview.can_commit or year is None:
        raise _refused(preview)
    changed: list[policy.TeacherSelection] = []
    mark_rows: list[tuple[int, int, int, int]] = []
    lunch_rows: list[tuple[int, int, int, object]] = []
    visible_timeslot_ids = analysis.visible_timeslot_ids
    for selection in analysis.selected:
        stored = analysis.stored.get(selection.teacher_id, EMPTY_STORED)
        if policy.selection_changes(stored, selection, visible_timeslot_ids):
            changed.append(selection)
            mark_rows.extend(
                (selection.teacher_id, timeslot_id, 1, score)
                for timeslot_id, score in selection.marks
            )
            lunch_rows.extend(
                (selection.teacher_id, weekday, 1, start_time)
                for weekday, start_time in selection.lunches
            )
    changed_count = len(changed)
    if changed:
        await teacher_service.write_teacher_availability(
            db,
            organization_id,
            [analysis.teachers[selection.teacher_id] for selection in changed],
            slots=mark_rows,
            lunch=lunch_rows,
            alternation_start=None,
            delete_scope_timeslot_ids=set(visible_timeslot_ids),
        )
        await record_scheduler_change(
            db,
            organization_id,
            entity_type=ENTITY_TYPE,
            entity_id=None,
            operation=models.SchedulerStateChangeOperation.BULK_IMPORT,
            before=None,
            after={"changed_teachers": changed_count},
            changed_by_membership_id=admin.membership_id,
            metadata={"changed_teachers": changed_count},
        )
    record = models.SchoolImport(
        organization_id=organization_id,
        kind=KIND,
        filename=request.file.filename,
        sha256=hashlib.sha256(analysis.raw).hexdigest(),
        totals={"counts": preview.counts, "changed_teachers": changed_count},
        school_year_start_year=year.start_date.year,
        created_by_membership_id=admin.membership_id,
    )
    db.add(record)
    await db.flush()
    return schemas.AvailabilityProposalCommitResponse(
        import_id=record.id,
        changed_teachers=changed_count,
        counts=preview.counts,
        warnings=[issue for issue in preview.issues if issue.severity == "warning"],
        message="Nada mudou." if changed_count == 0 else "Disponibilidade importada.",
    )
