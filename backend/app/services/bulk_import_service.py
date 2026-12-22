"""Application service for validating and atomically committing CSV imports."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy import literal, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app import models, schemas
from app.core.auth import Actor
from app.core.exceptions import AppError
from app.scheduler.domain.availability_marks import LESSONS_SCORE
from app.services import (
    class_availability_service,
    class_service,
    course_service,
    grid_version_service,
    member_service,
    opening_hours_service,
    room_service,
    room_type_service,
    subject_service,
    teacher_service,
)
from app.services.bulk_import_policy import (
    CLASS_AVAILABILITY,
    IMPORT_RESOURCES,
    MAX_TOTAL_BYTES,
    OPENING_HOURS,
    TEACHER_AVAILABILITY,
    TEACHER_PRESENCE,
    BulkImportIssue,
    ExistingAssignment,
    ExistingBuilding,
    ExistingClass,
    ExistingCourse,
    ExistingRoom,
    ExistingRoomType,
    ExistingSubject,
    ExistingTeacher,
    ExistingTimeslot,
    ImportSnapshot,
    ParsedResourceFile,
    ValidationResult,
    _email,
    fold_text,
    parse_resource_file,
    render_availability_template,
    render_opening_hours_template,
    render_teacher_presence_template,
    render_template,
    template_filename,
    validate_import,
    zip_templates,
)

NO_GRID_BLOCKS_MESSAGE = "A escola ainda não configurou blocos."
WEEKLY_AVAILABILITY_RESOURCES = (CLASS_AVAILABILITY, TEACHER_AVAILABILITY)


def _account_email(membership: models.OrganizationMembership) -> str:
    """Email of the account, or empty for a teacher without one."""
    return membership.account.email if membership.account else ""


def _teacher_is_active(membership: models.OrganizationMembership) -> bool:
    """A teacher is active with an active membership and the teacher capability."""
    return (
        membership.lifecycle_status == models.MembershipLifecycleStatus.active
        and membership.can_teach
    )


async def _organization_buildings(
    db: AsyncSession, organization_id: int
) -> list[models.SchoolBuilding]:
    return list(
        (
            await db.scalars(
                select(models.SchoolBuilding)
                .where(models.SchoolBuilding.organization_id == organization_id)
                .order_by(models.SchoolBuilding.sort_order, models.SchoolBuilding.id)
            )
        ).all()
    )


async def _visible_timeslots_by_building(
    db: AsyncSession, organization_id: int, buildings: list[models.SchoolBuilding]
) -> list[tuple[models.Timeslot, int | None]]:
    """The visible blocks of every grid building, paired with their building id."""
    today = await grid_version_service.school_today(db, organization_id)
    grid_buildings = [building for building in buildings if building.has_own_grid]
    pairs: list[tuple[models.Timeslot, int | None]] = []
    if len(grid_buildings) > 1:
        for building in grid_buildings:
            resolved = await grid_version_service.resolve_grid(
                db, organization_id, today, building_id=building.id
            )
            pairs.extend((block, building.id) for block in resolved.blocks)
    else:
        building_id = grid_buildings[0].id if grid_buildings else None
        resolved = await grid_version_service.resolve_grid(
            db, organization_id, today, building_id=building_id
        )
        pairs.extend((block, building_id) for block in resolved.blocks)
    pairs.sort(key=lambda item: (item[0].day_of_week, item[0].start_time, item[0].id))
    return pairs


def _no_grid_blocks_error() -> AppError:
    return AppError(
        kind="bad_request",
        code="bad_request",
        detail=NO_GRID_BLOCKS_MESSAGE,
        # Whitelisted reason: the client maps it to a fixed local message and
        # never echoes raw server text.
        public_context={"reason": "no_grid_blocks"},
    )


async def _require_visible_grid(
    db: AsyncSession, organization_id: int
) -> tuple[list[models.SchoolBuilding], list[tuple[models.Timeslot, int | None]]]:
    buildings = await _organization_buildings(db, organization_id)
    pairs = await _visible_timeslots_by_building(db, organization_id, buildings)
    if not pairs:
        raise _no_grid_blocks_error()
    return buildings, pairs


async def _availability_scores(
    db: AsyncSession,
    organization_id: int,
    timeslots: list[models.Timeslot],
    *,
    entity_model,
    entity_column,
    model,
    week_column,
) -> dict[int, dict[tuple[int, int], int]]:
    """Effective marks per entity, by (timeslot, week), in the visible grid.

    An entity that has not submitted is free everywhere, shown as Aulas in week 1.
    A submitted one has a mark only where a row exists; any other cell is blank.
    """
    visible_ids = {block.id for block in timeslots}
    rows = (
        await db.execute(
            select(entity_column, model.timeslot_id, week_column, model.score).where(
                model.organization_id == organization_id, model.timeslot_id.in_(visible_ids)
            )
        )
    ).all()
    scores: dict[int, dict[tuple[int, int], int]] = {}
    for entity_id, timeslot_id, week, score in rows:
        scores.setdefault(int(entity_id), {})[(int(timeslot_id), int(week))] = int(score)
    unsubmitted = await db.scalars(
        select(entity_model.id).where(
            entity_model.organization_id == organization_id,
            entity_model.availability_submitted.is_(False),
        )
    )
    for entity_id in unsubmitted:
        scores[entity_id] = {(timeslot_id, 1): LESSONS_SCORE for timeslot_id in visible_ids}
    return scores


async def _class_scores(db: AsyncSession, organization_id: int, timeslots):
    return await _availability_scores(
        db,
        organization_id,
        timeslots,
        entity_model=models.Class,
        entity_column=models.ClassAvailability.class_id,
        model=models.ClassAvailability,
        week_column=literal(1),
    )


async def _teacher_scores(db: AsyncSession, organization_id: int, timeslots):
    return await _availability_scores(
        db,
        organization_id,
        timeslots,
        entity_model=models.Teacher,
        entity_column=models.Availability.teacher_id,
        model=models.Availability,
        week_column=models.Availability.week,
    )


def _existing_timeslots(pairs: list[tuple[models.Timeslot, int | None]]) -> list[ExistingTimeslot]:
    return [
        ExistingTimeslot(block.id, block.day_of_week, block.start_time, building_id)
        for block, building_id in pairs
    ]


async def _class_availability_template(db: AsyncSession, organization_id: int) -> bytes:
    buildings, pairs = await _require_visible_grid(db, organization_id)
    timeslots = [block for block, _building_id in pairs]
    class_rows = (
        await db.execute(
            select(models.Class, models.Course.abbreviation)
            .join(models.Course, models.Course.id == models.Class.course_id)
            .where(
                models.Class.organization_id == organization_id,
                models.Class.is_archived.is_(False),
            )
        )
    ).all()
    scores = await _class_scores(db, organization_id, timeslots)
    return render_availability_template(
        CLASS_AVAILABILITY,
        _existing_timeslots(pairs),
        [
            ExistingClass(item.id, item.course_id, abbreviation, item.name)
            for item, abbreviation in class_rows
        ],
        scores,
        buildings=[ExistingBuilding(item.id, item.code, item.has_own_grid) for item in buildings],
    )


async def _teacher_availability_template(db: AsyncSession, organization_id: int) -> bytes:
    buildings, pairs = await _require_visible_grid(db, organization_id)
    timeslots = [block for block, _building_id in pairs]
    teacher_rows = (
        await db.scalars(
            select(models.Teacher)
            .where(models.Teacher.organization_id == organization_id)
            .options(
                selectinload(models.Teacher.organization_membership).selectinload(
                    models.OrganizationMembership.account
                )
            )
        )
    ).all()
    scores = await _teacher_scores(db, organization_id, timeslots)
    return render_availability_template(
        TEACHER_AVAILABILITY,
        _existing_timeslots(pairs),
        [
            ExistingTeacher(
                item.id,
                _account_email(item.organization_membership),
                item.name,
                process_number=item.process_number,
                alternation=item.availability_alternation_start is not None,
            )
            for item in teacher_rows
            if _teacher_is_active(item.organization_membership)
        ],
        scores,
        buildings=[ExistingBuilding(item.id, item.code, item.has_own_grid) for item in buildings],
    )


async def _teacher_presence_template(db: AsyncSession, organization_id: int) -> bytes:
    """Render the presence model from the active teachers and their current rule."""
    rows = (
        await db.execute(
            select(models.Teacher, models.User.email)
            .join(
                models.OrganizationMembership,
                models.OrganizationMembership.id == models.Teacher.organization_membership_id,
            )
            .outerjoin(models.User, models.User.id == models.OrganizationMembership.account_id)
            .where(
                models.Teacher.organization_id == organization_id,
                models.OrganizationMembership.organization_id == organization_id,
                models.OrganizationMembership.lifecycle_status
                == models.MembershipLifecycleStatus.active,
                models.OrganizationMembership.can_teach.is_(True),
            )
        )
    ).all()
    return render_teacher_presence_template(
        [
            ExistingTeacher(
                id=item.id,
                email=user_email or "",
                process_number=item.process_number,
                name=item.name,
                lunch_required=item.lunch_required,
                minimum_hours=item.minimum_presence_hours,
                max_gap_hours=item.maximum_presence_gap_hours,
            )
            for item, user_email in rows
        ]
    )


async def _opening_hours_template(db: AsyncSession, organization_id: int) -> bytes:
    year_id, modules = await opening_hours_service.load_opening_modules(db, organization_id)
    if year_id is None:
        raise AppError(
            kind="bad_request",
            code="school_year_missing",
            detail="Falta configurar o ano letivo antes de descarregar este modelo.",
            public_context={"reason": "no_school_year"},
        )
    return render_opening_hours_template(modules)


async def template_bytes(db: AsyncSession, organization_id: int, resource: str) -> bytes:
    if resource == OPENING_HOURS:
        return await _opening_hours_template(db, organization_id)
    if resource == CLASS_AVAILABILITY:
        return await _class_availability_template(db, organization_id)
    if resource == TEACHER_AVAILABILITY:
        return await _teacher_availability_template(db, organization_id)
    if resource == TEACHER_PRESENCE:
        return await _teacher_presence_template(db, organization_id)
    try:
        return render_template(resource)
    except KeyError as exc:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail="Secção de importação desconhecida.",
        ) from exc


async def template_bundle_bytes(
    db: AsyncSession, organization_id: int, resources: list[str]
) -> bytes:
    templates = []
    for resource in resources:
        content = await template_bytes(db, organization_id, resource)
        templates.append((template_filename(resource), content))
    return zip_templates(templates)


def _parsed_files(request: schemas.BulkImportFilesRequest) -> dict[str, ParsedResourceFile]:
    values = request.files.model_dump(exclude_none=True)
    parsed = {
        resource: parse_resource_file(
            resource,
            payload["filename"],
            payload["content_base64"],
        )
        for resource, payload in values.items()
    }
    if parsed and sum(item.decoded_bytes for item in parsed.values()) > MAX_TOTAL_BYTES:
        first_resource = next(iter(parsed))
        current = parsed[first_resource]
        parsed[first_resource] = replace(
            current,
            issues=current.issues
            + (
                BulkImportIssue(
                    code="total_size_too_large",
                    severity="error",
                    resource=first_resource,
                    line=None,
                    field=None,
                    message="O conjunto de ficheiros descodificado excede 5 MiB.",
                ),
            ),
        )
    return parsed


async def load_snapshot(
    db: AsyncSession,
    organization_id: int,
    *,
    include_availability: bool = False,
    include_opening_hours: bool = False,
) -> ImportSnapshot:
    rooms = (
        await db.scalars(
            select(models.Room).where(
                models.Room.organization_id == organization_id,
                models.Room.is_archived.is_(False),
            )
        )
    ).all()
    subjects = (
        await db.scalars(
            select(models.Subject).where(
                models.Subject.organization_id == organization_id,
                models.Subject.is_archived.is_(False),
            )
        )
    ).all()
    room_types = (
        await db.scalars(
            select(models.SchoolRoomType).where(
                models.SchoolRoomType.organization_id == organization_id,
                models.SchoolRoomType.is_archived.is_(False),
            )
        )
    ).all()
    courses = (
        await db.scalars(
            select(models.Course).where(
                models.Course.organization_id == organization_id,
                models.Course.is_archived.is_(False),
            )
        )
    ).all()
    class_rows = (
        await db.execute(
            select(models.Class, models.Course.abbreviation)
            .join(models.Course, models.Course.id == models.Class.course_id)
            .where(
                models.Class.organization_id == organization_id,
                models.Class.is_archived.is_(False),
            )
        )
    ).all()
    teachers = (
        await db.scalars(
            select(models.Teacher)
            .where(models.Teacher.organization_id == organization_id)
            .options(
                selectinload(models.Teacher.organization_membership).selectinload(
                    models.OrganizationMembership.account
                ),
                selectinload(models.Teacher.subjects),
            )
        )
    ).all()
    assignment_rows = (
        await db.execute(
            select(
                models.Course.abbreviation,
                models.Class.name,
                models.Subject.name,
            )
            .select_from(models.ClassSubjectLink)
            .join(models.Class, models.Class.id == models.ClassSubjectLink.class_id)
            .join(models.Course, models.Course.id == models.Class.course_id)
            .join(models.Subject, models.Subject.id == models.ClassSubjectLink.subject_id)
            .where(models.ClassSubjectLink.organization_id == organization_id)
        )
    ).all()
    buildings = await _organization_buildings(db, organization_id)
    time_pairs = await _visible_timeslots_by_building(db, organization_id, buildings)
    timeslots = [block for block, _building_id in time_pairs]
    class_availability: dict[int, dict[tuple[int, int], int]] = {}
    teacher_availability: dict[int, dict[tuple[int, int], int]] = {}
    if include_availability:
        class_availability = await _class_scores(db, organization_id, timeslots)
        teacher_availability = await _teacher_scores(db, organization_id, timeslots)
    opening_year_id, opening_modules = (
        await opening_hours_service.load_opening_modules(db, organization_id)
        if include_opening_hours
        else (None, [])
    )
    return ImportSnapshot(
        rooms=[ExistingRoom(item.id, item.name, item.capacity) for item in rooms],
        subjects=[ExistingSubject(item.id, item.name) for item in subjects],
        room_types=[ExistingRoomType(item.id, item.name) for item in room_types],
        courses=[ExistingCourse(item.id, item.abbreviation, item.name) for item in courses],
        buildings=[ExistingBuilding(item.id, item.code, item.has_own_grid) for item in buildings],
        classes=[
            ExistingClass(item.id, item.course_id, abbreviation, item.name)
            for item, abbreviation in class_rows
        ],
        teachers=[
            ExistingTeacher(
                id=item.id,
                email=_account_email(item.organization_membership),
                process_number=item.process_number,
                name=item.name,
                is_active=_teacher_is_active(item.organization_membership),
                lunch_required=item.lunch_required,
                minimum_hours=item.minimum_presence_hours,
                max_gap_hours=item.maximum_presence_gap_hours,
                alternation=item.availability_alternation_start is not None,
            )
            for item in teachers
        ],
        assignments=[
            ExistingAssignment(course, class_name, subject)
            for course, class_name, subject in assignment_rows
        ],
        timeslots=_existing_timeslots(time_pairs),
        class_availability=class_availability,
        teacher_availability=teacher_availability,
        opening_year_id=opening_year_id,
        opening_modules=opening_modules,
    )


def _response(result: ValidationResult) -> schemas.BulkImportValidationResponse:
    issues = [schemas.BulkImportIssue(**issue.as_dict()) for issue in result.issues]
    preview = schemas.BulkImportPreview(
        counts=result.counts,
        items=list(result.preview),
        can_commit=result.can_commit,
    )
    return schemas.BulkImportValidationResponse(
        can_commit=result.can_commit,
        preview=preview,
        issues=issues,
    )


async def validate(
    db: AsyncSession,
    request: schemas.BulkImportFilesRequest,
    organization_id: int,
) -> schemas.BulkImportValidationResponse:
    files = _parsed_files(request)
    snapshot = await load_snapshot(
        db,
        organization_id,
        include_availability=any(resource in files for resource in WEEKLY_AVAILABILITY_RESOURCES),
        include_opening_hours=OPENING_HOURS in files,
    )
    return _response(validate_import(files, snapshot))


def _raise_validation(result: ValidationResult) -> None:
    response = _response(result)
    raise AppError(
        kind="validation",
        code="bulk_import_validation_failed",
        detail="O lote de importação contém erros.",
        public_context=response.model_dump(mode="json"),
    )


async def commit_import(
    db: AsyncSession,
    request: schemas.BulkImportFilesRequest,
    organization_id: int,
    current_admin: Actor,
) -> schemas.BulkImportCommitResponse:
    files = _parsed_files(request)
    # Same lock order as every school-year writer, before anything is read for validation.
    locked = (
        await opening_hours_service.lock_year(db, organization_id)
        if OPENING_HOURS in files
        else None
    )
    snapshot = await load_snapshot(
        db,
        organization_id,
        include_availability=any(resource in files for resource in WEEKLY_AVAILABILITY_RESOURCES),
        include_opening_hours=OPENING_HOURS in files,
    )
    result = validate_import(files, snapshot)
    if not result.can_commit:
        _raise_validation(result)

    subject_ids = {item.name.casefold(): item.id for item in snapshot.subjects}
    class_ids = {
        (item.course_abbreviation.upper(), item.name.casefold()): item.id
        for item in snapshot.classes
    }
    room_ids = {fold_text(item.name): item.id for item in snapshot.rooms}
    teacher_ids: dict[str, int] = {}
    created_counts = dict.fromkeys(IMPORT_RESOURCES, 0)
    created_counts.update({"classes": 0, "modules": 0, "competencies": 0, "room_types": 0})

    # Room types first: rooms and subjects link to them by folded name (D18, T04).
    room_type_ids: dict[str, int] = {}
    for item in result.room_types:
        room_type = await room_type_service.ensure_room_type(db, organization_id, item.name)
        room_type_ids[fold_text(item.name)] = room_type.id
        created_counts["room_types"] += int(item.is_new)

    for item in result.rooms:
        room = await room_service.create_room(
            db,
            schemas.RoomCreate(
                name=item.name,
                room_type_id=room_type_ids[fold_text(item.room_type_name)],
                capacity=item.capacity,
                computers=item.computers,
            ),
            organization_id,
            changed_by_membership_id=current_admin.membership_id,
        )
        room_ids[fold_text(item.name)] = room.id
        created_counts["rooms"] += 1

    for item in result.subjects:
        subject = await subject_service.create_subject(
            db,
            schemas.SubjectCreate(
                name=item.name,
                room_type_id=room_type_ids[fold_text(item.room_type_name)],
                **item.settings,
                modules=[
                    schemas.ModuleCreate(
                        name=module.name,
                        code=module.code,
                        hours_total=module.hours,
                        order=module.order - 1,
                    )
                    for module in item.modules
                ],
            ),
            organization_id,
            changed_by_membership_id=current_admin.membership_id,
        )
        subject_ids[item.name.casefold()] = subject.id
        created_counts["subjects"] += 1
        created_counts["modules"] += len(item.modules)

    for item in result.teachers:
        subject_names = set(item.competency_subjects)
        subject_names.update(result.inferred_competencies.get(item.email, ()))
        teacher = await member_service.create_member(
            db,
            schemas.MemberCreate(
                organization_display_name=item.name,
                email=item.email,
                capabilities=["teacher"],
                teacher_access_mode="scheduler_only",
                subject_ids=[subject_ids[name.casefold()] for name in subject_names],
            ),
            organization_id=organization_id,
            current_admin=current_admin,
        )
        if teacher.teacher_id is None:
            raise RuntimeError("Imported teacher profile was not created.")
        teacher_ids[item.email] = teacher.teacher_id
        created_counts["teachers"] += 1
        created_counts["competencies"] += len(subject_names)

    assignments_by_course: dict[str, set[int]] = {}
    for assignment in result.assignments:
        subject_id = subject_ids[assignment.subject_name.casefold()]
        assignments_by_course.setdefault(assignment.course_abbreviation.upper(), set()).add(
            subject_id
        )

    created_course_ids: dict[str, int] = {}
    for item in result.courses:
        course = await course_service.create_course(
            db,
            schemas.CourseCreate(
                name=item.name,
                abbreviation=item.abbreviation,
                subject_ids=sorted(assignments_by_course.get(item.abbreviation.upper(), set())),
                classes_config=[
                    schemas.ClassConfigCreate(
                        name=class_item.name,
                        grade_level=class_item.grade_level,
                        size=class_item.size,
                        start_year=class_item.start_year,
                        end_year=class_item.end_year,
                    )
                    for class_item in item.classes
                ],
            ),
            organization_id,
            changed_by_membership_id=current_admin.membership_id,
        )
        created_counts["courses"] += 1
        created_course_ids[item.abbreviation.upper()] = course.id
        created_counts["classes"] += len(item.classes)
        for class_item in course.classes:
            class_ids[(item.abbreviation.upper(), class_item.name.casefold())] = class_item.id
        # The home room needs the rooms and the classes, so it is set last (D20).
        for class_item in item.classes:
            if class_item.home_room is None:
                continue
            await class_service.update_class_in_course(
                db,
                course.id,
                class_ids[(item.abbreviation.upper(), class_item.name.casefold())],
                schemas.ClassUpdateInCourse(home_room_id=room_ids[fold_text(class_item.home_room)]),
                organization_id,
                changed_by_membership_id=current_admin.membership_id,
            )

    # A room's courses may come in this batch, so they are linked after the courses.
    course_ids = {item.abbreviation.upper(): item.id for item in snapshot.courses}
    course_ids.update(created_course_ids)
    for item in result.rooms:
        if item.course_abbreviations:
            await room_service.update_room(
                db,
                room_ids[fold_text(item.name)],
                schemas.RoomUpdate(
                    course_ids=[course_ids[name] for name in item.course_abbreviations]
                ),
                organization_id,
                changed_by_membership_id=current_admin.membership_id,
            )

    for assignment in result.assignments:
        class_id = class_ids[
            (assignment.course_abbreviation.upper(), assignment.class_name.casefold())
        ]
        subject_id = subject_ids[assignment.subject_name.casefold()]
        await class_service.add_class_subject(
            db,
            class_id,
            subject_id,
            organization_id,
            changed_by_membership_id=current_admin.membership_id,
        )
        if assignment.teacher_email:
            await class_service.update_class_subject(
                db,
                class_id,
                subject_id,
                schemas.ClassSubjectUpdate(teacher_id=teacher_ids[assignment.teacher_email]),
                organization_id,
                changed_by_membership_id=current_admin.membership_id,
            )
        created_counts["assignments"] += 1

    for item in result.class_availability:
        class_id = class_ids[(item.course_abbreviation.upper(), item.class_name.casefold())]
        await class_availability_service.replace_class_availability(
            db,
            class_id,
            schemas.ClassAvailabilityWrite(
                slots=[
                    schemas.ClassAvailabilitySlot(timeslot_id=timeslot_id, score=score)
                    for (timeslot_id, _week), score in item.scores.items()
                ]
            ),
            organization_id,
            changed_by_membership_id=current_admin.membership_id,
            building_id=item.building_id,
        )
        created_counts[CLASS_AVAILABILITY] += 1

    # Teacher grids are written last, once per teacher, through the same service the
    # availability window uses (I04). The file only speaks about the weeks it lists, so
    # the other week, the alternation start and the lunch choices are kept as stored.
    existing_teacher_ids = {_email(item.identifier): item.id for item in snapshot.teachers}
    for item in result.teacher_availability:
        teacher_id = teacher_ids.get(item.teacher_email) or existing_teacher_ids[item.teacher_email]
        stored = await teacher_service.get_teacher_availability(
            db, teacher_id, organization_id, building_id=item.building_id
        )
        kept = [slot for slot in stored.slots if slot.week not in item.weeks]
        imported = [
            schemas.TeacherAvailabilitySlot(timeslot_id=timeslot_id, week=week, score=score)
            for (timeslot_id, week), score in item.scores.items()
        ]
        await teacher_service.set_teacher_availability(
            db,
            teacher_id,
            schemas.TeacherAvailabilityWrite(
                alternation_start=stored.alternation_start,
                slots=[*kept, *imported],
                lunch=stored.lunch,
            ),
            organization_id,
            changed_by_membership_id=current_admin.membership_id,
            building_id=item.building_id,
        )
        created_counts[TEACHER_AVAILABILITY] += 1

    presence_teacher_ids = {_email(item.identifier): item.id for item in snapshot.teachers}
    presence_teacher_ids.update(teacher_ids)
    existing_presence = {
        _email(item.identifier): (item.lunch_required, item.minimum_hours, item.max_gap_hours)
        for item in snapshot.teachers
    }
    for item in result.teacher_presence:
        before = existing_presence.get(item.email, (True, None, None))
        after = (item.lunch_required, item.minimum_hours, item.max_gap_hours)
        await teacher_service.set_teacher_presence(
            db,
            presence_teacher_ids[item.email],
            schemas.TeacherPresence(
                lunch_required=item.lunch_required,
                minimum_hours=item.minimum_hours,
                max_gap_hours=item.max_gap_hours,
            ),
            organization_id,
            changed_by_membership_id=current_admin.membership_id,
        )
        if before != after:
            created_counts[TEACHER_PRESENCE] += 1

    if result.opening_hours and locked is not None:
        year, state = locked
        try:
            created_counts[OPENING_HOURS] = await opening_hours_service.commit_opening_hours(
                db,
                organization_id,
                year,
                state,
                result.opening_hours,
                membership_id=current_admin.membership_id,
                now_utc=datetime.now(UTC),
            )
        except opening_hours_service.OpeningHoursWriteError as exc:
            _raise_validation(replace(result, issues=(*result.issues, exc.issue)))

    await db.flush()
    return schemas.BulkImportCommitResponse(
        created_counts=created_counts,
        warnings=[
            schemas.BulkImportIssue(**issue.as_dict())
            for issue in result.issues
            if issue.severity == "warning"
        ],
    )
