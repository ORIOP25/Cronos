"""Preview (and, later, commit) of the school plan workbook.

The service reads the school with a fixed number of set-based queries, hands the plain facts to the
pure rules in ``school_plan_diff_policy`` and turns the answer into the API contract. Validate
writes nothing (F1-I06).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
from collections import defaultdict
from dataclasses import asdict, dataclass, replace

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app import models, schemas
from app.core.auth import Actor
from app.core.exceptions import AppError
from app.scheduler.infrastructure.class_modules import load_class_modules
from app.scheduler.infrastructure.curriculum import project_with_moved_debt
from app.scheduler.infrastructure.models import CurricularAssignment
from app.scheduler.infrastructure.occurrences import load_open_debt_by_module
from app.scheduler.infrastructure.progress import load_executed_minutes, load_open_debt
from app.services import school_plan_diff_policy as diff
from app.services import school_plan_writer
from app.services.availability_proposal_policy import PROPOSALS_SHEET
from app.services.bulk_import_policy import BulkImportIssue
from app.services.joint_lesson_service import _lock_scheduler_state
from app.services.scheduler_state_service import SchedulerStateService, record_scheduler_change
from app.services.school_plan_policy import (
    ABBREVIATIONS,
    DSD,
    MATRIX,
    SchoolPlanParse,
    parse_school_plan,
)
from app.services.workbook_reader import (
    WorkbookReadError,
    read_workbook,
    sheet_key,
)

WORKBOOK_KIND = "school_plan"
_SHEETS = frozenset({DSD, MATRIX, ABBREVIATIONS})


@dataclass(frozen=True)
class Analysis:
    """What the file says compared with the school; ``comparison`` is None when not recognised."""

    issues: tuple[BulkImportIssue, ...]
    comparison: diff.PlanComparison | None
    parse: SchoolPlanParse | None
    state: diff.SchoolState | None = None
    raw: bytes = b""
    proposals_sheet: bool = False


def _parse_workbook(raw: bytes) -> tuple[SchoolPlanParse, bool]:
    sheets = read_workbook(raw, only=_SHEETS | {PROPOSALS_SHEET})
    has_proposals = any(sheet_key(name) == sheet_key(PROPOSALS_SHEET) for name in sheets)
    return parse_school_plan(sheets), has_proposals


def _read_issue(code: str, message: str, filename: str) -> BulkImportIssue:
    return BulkImportIssue(code, "error", filename, None, None, message)


async def load_state(
    db: AsyncSession, organization_id: int, school_year_start: int | None
) -> diff.SchoolState:
    """The school as the pure rules need it, in a fixed number of queries."""
    teachers = await _load_teachers(db, organization_id)
    subjects = await _load_subjects(db, organization_id)
    classes = await load_class_modules(db, organization_id)
    class_rows = (
        await db.execute(
            select(
                models.Class.id,
                models.Class.name,
                models.Class.external_code,
                models.Class.grade_level,
                models.Class.size,
            )
            .where(
                models.Class.organization_id == organization_id,
                models.Class.is_archived.is_(False),
            )
            .order_by(models.Class.id)
        )
    ).all()
    links_by_class: dict[int, list[diff.StateClassSubject]] = defaultdict(list)
    for (class_id, subject_id), class_subject in classes.items():
        links_by_class[class_id].append(
            diff.StateClassSubject(
                subject_id,
                class_subject.link_teacher_id,
                tuple(
                    diff.StateClassModule(m.module_id, m.teacher_id, m.required_minutes, m.order)
                    for m in class_subject.selected
                ),
            )
        )
    state_classes = tuple(
        diff.StateClass(
            row.id,
            row.name,
            row.external_code,
            row.grade_level,
            row.size,
            tuple(links_by_class[row.id]),
        )
        for row in class_rows
    )
    return diff.SchoolState(
        school_year_start,
        teachers,
        subjects,
        state_classes,
        await _load_joint_groups(db, organization_id),
        {},
        {},
    )


async def _load_teachers(db: AsyncSession, organization_id: int) -> tuple[diff.StateTeacher, ...]:
    membership = models.OrganizationMembership
    rows = (
        await db.execute(
            select(
                models.Teacher.id,
                models.Teacher.process_number,
                membership.organization_display_name,
                membership.lifecycle_status,
                membership.can_teach,
                membership.account_id,
                membership.access_status,
            )
            .join(membership, membership.id == models.Teacher.organization_membership_id)
            .where(models.Teacher.organization_id == organization_id)
            .order_by(models.Teacher.id)
        )
    ).all()
    return tuple(
        diff.StateTeacher(
            row.id,
            row.process_number,
            row.organization_display_name,
            row.lifecycle_status == models.MembershipLifecycleStatus.active and row.can_teach,
            row.account_id is not None or row.access_status != models.MembershipAccessStatus.none,
        )
        for row in rows
    )


async def _load_subjects(db: AsyncSession, organization_id: int) -> tuple[diff.StateSubject, ...]:
    modules: dict[int, list[diff.StateModule]] = defaultdict(list)
    for module in (
        await db.scalars(
            select(models.Module)
            .where(models.Module.organization_id == organization_id)
            .order_by(models.Module.subject_id, models.Module.order, models.Module.id)
        )
    ).all():
        modules[module.subject_id].append(
            diff.StateModule(
                module.id, module.code, module.name, module.required_minutes, module.order
            )
        )
    rows = (
        await db.execute(
            select(models.Subject.id, models.Subject.name, models.Subject.external_code)
            .where(
                models.Subject.organization_id == organization_id,
                models.Subject.is_archived.is_(False),
            )
            .order_by(models.Subject.id)
        )
    ).all()
    return tuple(
        diff.StateSubject(r.id, r.name, r.external_code, tuple(modules[r.id])) for r in rows
    )


async def _load_joint_groups(
    db: AsyncSession, organization_id: int
) -> tuple[diff.StateJointGroup, ...]:
    group = models.JointLessonGroup
    members = models.joint_lesson_group_member
    link = models.ClassSubjectLink
    classes_of: dict[int, set[int]] = defaultdict(set)
    for group_id, class_id in (
        await db.execute(
            select(members.c.group_id, link.class_id)
            .join(
                link,
                (link.organization_id == members.c.organization_id)
                & (link.id == members.c.class_subject_link_id),
            )
            .where(members.c.organization_id == organization_id)
        )
    ).all():
        classes_of[group_id].add(class_id)
    modules_of: dict[int, set[int]] = defaultdict(set)
    joint_modules = models.joint_lesson_group_module
    for group_id, module_id in (
        await db.execute(
            select(joint_modules.c.group_id, joint_modules.c.module_id).where(
                joint_modules.c.organization_id == organization_id
            )
        )
    ).all():
        modules_of[group_id].add(module_id)
    rows = (
        await db.execute(
            select(group.id, group.subject_id)
            .where(group.organization_id == organization_id)
            .order_by(group.id)
        )
    ).all()
    return tuple(
        diff.StateJointGroup(
            r.subject_id, frozenset(classes_of[r.id]), frozenset(modules_of[r.id]), r.id
        )
        for r in rows
    )


FLOOR_CHUNK = 500  # class subjects per batch: two bind values each, far below the 32 767 limit


async def _load_floor(
    db: AsyncSession,
    organization_id: int,
    school_year_id: int,
    candidates: list[tuple[int, int, int]],
) -> tuple[dict[tuple[int, int], int], dict[tuple[int, int], int]]:
    """Given and owed minutes, only for the class subjects whose hours go down (F1-I05).

    Read in chunks of class subjects, so the queries grow with the chunks and not with the
    class subjects. Debt is read per class subject only where a claim is open.
    """
    given: dict[tuple[int, int], int] = {}
    debt: dict[tuple[int, int], int] = {}
    modules_of: dict[tuple[int, int], list[int]] = defaultdict(list)
    for class_id, subject_id, module_id in candidates:
        modules_of[(class_id, subject_id)].append(module_id)
    keys = sorted(modules_of)
    for start in range(0, len(keys), FLOOR_CHUNK):
        chunk = keys[start : start + FLOOR_CHUNK]
        assignments = (
            await db.execute(
                select(
                    CurricularAssignment.id,
                    CurricularAssignment.class_id,
                    CurricularAssignment.subject_id,
                ).where(
                    CurricularAssignment.organization_id == organization_id,
                    CurricularAssignment.school_year_id == school_year_id,
                    tuple_(CurricularAssignment.class_id, CurricularAssignment.subject_id).in_(
                        chunk
                    ),
                )
            )
        ).all()
        key_of = {row.id: (row.class_id, row.subject_id) for row in assignments}
        executed = await load_executed_minutes(db, organization_id, list(key_of))
        by_key: dict[tuple[int, int], dict[int, int]] = defaultdict(lambda: defaultdict(int))
        for assignment_id, by_module in executed.items():
            for module_id, minutes in by_module.items():
                by_key[key_of[assignment_id]][module_id] += minutes
        _, claim_assignments = await load_open_debt(db, organization_id, list(key_of))
        owing = {key_of[a] for a in claim_assignments.values() if a in key_of}
        for key in chunk:
            class_id, subject_id = key
            owed = (
                await load_open_debt_by_module(
                    db, organization_id, class_id, subject_id, modules_of[key]
                )
                if key in owing
                else {}
            )
            for module_id in modules_of[key]:
                given[(class_id, module_id)] = by_key[key].get(module_id, 0)
                debt[(class_id, module_id)] = owed.get(module_id, 0)
    return given, debt


def _answers(request: schemas.SchoolWorkbookRequest) -> diff.PlanAnswers:
    return diff.PlanAnswers(
        {a.class_code: a.size for a in request.answers.class_sizes},
        {a.class_code: a.partner_code for a in request.answers.joint_partners},
    )


async def analyse(
    db: AsyncSession, request: schemas.SchoolWorkbookRequest, organization_id: int
) -> Analysis:
    filename = request.file.filename
    try:
        raw = base64.b64decode(request.file.content_base64, validate=True)
    except (binascii.Error, ValueError):
        return Analysis(
            (_read_issue("base64_invalid", "Não foi possível ler o ficheiro.", filename),),
            None,
            None,
        )
    try:
        # openpyxl is synchronous and CPU-bound: keep it off the event loop.
        parsed, has_proposals = await asyncio.to_thread(_parse_workbook, raw)
    except WorkbookReadError as error:
        return Analysis((_read_issue(error.code, error.message, filename),), None, None)
    if not parsed.recognised:
        if has_proposals:
            return Analysis((), None, None, None, raw, True)
        message = (
            "O ficheiro não é o plano da escola: faltam as folhas DSD, Matrizes e Abreviaturas."
        )
        return Analysis((_read_issue("workbook_not_recognised", message, filename),), None, parsed)
    if any(issue.severity == "error" for issue in parsed.issues):
        return Analysis(parsed.issues, None, parsed)
    year = await SchedulerStateService(db).get_active_school_year(organization_id)
    state = await load_state(db, organization_id, year.start_date.year if year else None)
    answers = _answers(request)
    if year is not None:
        candidates = diff.floor_candidates(parsed.plan, state, answers)
        given, debt = await _load_floor(db, organization_id, year.id, candidates)
        state = replace(state, given_minutes=given, debt_minutes=debt)
    comparison = diff.compare_school_plan(parsed.plan, state, answers)
    return Analysis(parsed.issues, comparison, parsed, state, raw)


def _merged_issues(analysis: Analysis) -> list[BulkImportIssue]:
    return [*analysis.issues, *(analysis.comparison.issues if analysis.comparison else ())]


def _preview(analysis: Analysis) -> schemas.SchoolWorkbookPreview:
    if analysis.proposals_sheet:
        return schemas.SchoolWorkbookPreview(kind="availability_proposals", can_commit=False)
    comparison = analysis.comparison
    issues = [schemas.BulkImportIssue(**issue.as_dict()) for issue in _merged_issues(analysis)]
    parsed = analysis.parse
    if comparison is None and parsed is not None and parsed.recognised and parsed.plan is not None:
        # The file has errors: only its own issues and totals, nothing compared (item 11).
        differences = sum(1 for i in analysis.issues if i.code == "annual_load_differs")
        return schemas.SchoolWorkbookPreview(
            kind=WORKBOOK_KIND,
            can_commit=False,
            counts={**diff.plan_counts(parsed.plan), "load_differences": differences},
            issues=issues,
        )
    if comparison is None:
        return schemas.SchoolWorkbookPreview(kind=None, can_commit=False, issues=issues)
    load_differences = sum(1 for issue in analysis.issues if issue.code == "annual_load_differs")
    blocked = any(issue.severity == "error" for issue in analysis.issues)
    return schemas.SchoolWorkbookPreview(
        kind=WORKBOOK_KIND,
        can_commit=comparison.can_commit and not blocked,
        counts={**comparison.counts, "load_differences": load_differences},
        change_counts=dict(comparison.change_counts),
        changes=[schemas.SchoolPlanChange(**asdict(c)) for c in comparison.listed],
        new_classes=[schemas.SchoolPlanNewClass(**asdict(c)) for c in comparison.new_classes],
        joint_pairs=[schemas.SchoolPlanJointPair(**asdict(p)) for p in comparison.joint_pairs],
        questions=[schemas.SchoolPlanQuestion(**asdict(q)) for q in comparison.questions],
        issues=issues,
    )


async def validate(
    db: AsyncSession, request: schemas.SchoolWorkbookRequest, organization_id: int
) -> schemas.SchoolWorkbookPreview:
    return _preview(await analyse(db, request, organization_id))


async def commit_import(
    db: AsyncSession,
    request: schemas.SchoolWorkbookRequest,
    organization_id: int,
    admin: Actor,
) -> schemas.SchoolWorkbookCommitResponse:
    """Revalidate under the school-year locks, then write everything or nothing (F1-I03, W24)."""
    # Lock order: school year, then its state, before reading what is validated.
    year = await _lock_scheduler_state(db, organization_id)
    analysis = await analyse(db, request, organization_id)
    preview = _preview(analysis)
    if not preview.can_commit or year is None:
        raise AppError(
            kind="validation",
            code="bulk_import_validation_failed",
            detail="O plano da escola contém erros.",
            public_context=preview.model_dump(mode="json"),
        )
    comparison, state = analysis.comparison, analysis.state
    refused: list[BulkImportIssue] = []
    keys = await school_plan_writer.apply_plan(
        db, organization_id, admin, analysis.parse.plan, comparison, state, refused
    )
    if keys:
        await project_with_moved_debt(
            db, organization_id, year, keys, membership_id=admin.membership_id
        )
    totals = {"counts": preview.counts, "change_counts": preview.change_counts}
    record = models.SchoolImport(
        organization_id=organization_id,
        kind=WORKBOOK_KIND,
        filename=request.file.filename,
        sha256=hashlib.sha256(analysis.raw).hexdigest(),
        totals=totals,
        school_year_start_year=year.start_date.year,
        created_by_membership_id=admin.membership_id,
    )
    db.add(record)
    if set(preview.change_counts) - {"code_changed"}:  # a code never changes the planning
        await record_scheduler_change(
            db,
            organization_id,
            entity_type="SCHOOL_PLAN",
            entity_id=None,
            operation=models.SchedulerStateChangeOperation.BULK_IMPORT,
            before=None,
            after=totals,
            changed_by_membership_id=admin.membership_id,
        )
    await db.flush()
    return schemas.SchoolWorkbookCommitResponse(
        import_id=record.id,
        change_counts=preview.change_counts,
        warnings=[
            *(i for i in preview.issues if i.severity == "warning"),
            *(schemas.BulkImportIssue(**i.as_dict()) for i in refused),
        ],
        message="Plano da escola carregado." if preview.change_counts else "Nada mudou.",
    )
