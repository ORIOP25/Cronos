from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload, selectinload

from app import models, schemas
from app.core.exceptions import AppError
from app.services import building_service, class_service, external_codes, resource_removal
from app.services.room_type_service import resolve_active_room_type
from app.services.scheduler_state_service import record_scheduler_change


def _room_snapshot(room: models.Room) -> dict:
    return {
        "room_type_id": room.room_type_id,
        "capacity": room.capacity,
        "building_id": room.building_id,
        "computers": room.computers,
        "course_ids": room.course_ids,
    }


async def _course_links(
    db: AsyncSession,
    organization_id: int,
    course_ids: list[int],
    current: list[models.RoomCourse],
) -> list[models.RoomCourse]:
    """The room's links for these courses of the school, reusing the existing rows."""
    wanted = set(course_ids)
    found = set(
        await db.scalars(
            select(models.Course.id).where(
                models.Course.organization_id == organization_id,
                models.Course.id.in_(wanted),
                models.Course.is_archived.is_(False),
            )
        )
    )
    if found != wanted:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"A course was not found in organization {organization_id}.",
        )
    kept = {link.course_id: link for link in current}
    return [
        kept.get(course_id)
        or models.RoomCourse(organization_id=organization_id, course_id=course_id)
        for course_id in sorted(wanted)
    ]


async def _room_with_type(
    db: AsyncSession, room_id: int, organization_id: int
) -> models.Room | None:
    """A sala da escola com o tipo e as turmas da sala já carregados, para a resposta."""
    return await db.scalar(
        select(models.Room)
        .options(
            joinedload(models.Room.room_type),
            selectinload(models.Room.home_classes),
            selectinload(models.Room.course_links),
        )
        .where(
            models.Room.id == room_id,
            models.Room.organization_id == organization_id,
        )
    )


# --- ASYNC (API) ---
async def get_rooms_by_org(db: AsyncSession, organization_id: int):
    # Tipo e turmas da sala na mesma consulta: a lista não ganha uma consulta por sala.
    result = await db.execute(
        select(models.Room)
        .options(
            joinedload(models.Room.room_type),
            joinedload(models.Room.home_classes),
            joinedload(models.Room.course_links),
        )
        .where(
            models.Room.organization_id == organization_id,
            models.Room.is_archived.is_(False),
        )
    )
    return result.unique().scalars().all()


async def create_room(
    db: AsyncSession,
    item: schemas.RoomCreate,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    room_type = await resolve_active_room_type(db, organization_id, item.room_type_id)
    building = await building_service.resolve_building(db, organization_id, item.building_id)
    await external_codes.ensure_code_free(db, models.Room, organization_id, item.external_code)
    db_item = models.Room(
        name=item.name,
        external_code=item.external_code,
        room_type_id=room_type.id,
        capacity=item.capacity,
        building_id=building.id,
        organization_id=organization_id,
        computers=item.computers,
        course_links=await _course_links(db, organization_id, item.course_ids, []),
    )
    db.add(db_item)
    await db.flush()
    await record_scheduler_change(
        db,
        organization_id,
        entity_type="ROOM",
        entity_id=db_item.id,
        operation=models.SchedulerStateChangeOperation.CREATE,
        before=None,
        after=_room_snapshot(db_item),
        changed_by_membership_id=changed_by_membership_id,
    )
    await db.flush()
    return await _room_with_type(db, db_item.id, organization_id)


async def update_room(
    db: AsyncSession,
    room_id: int,
    room_in: schemas.RoomUpdate,
    organization_id: int,
    changed_by_membership_id: int | None = None,
):
    room_type = None
    if "room_type_id" in room_in.model_fields_set:
        room_type = await resolve_active_room_type(db, organization_id, room_in.room_type_id)

    room = await _room_with_type(db, room_id, organization_id)

    if not room:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Room {room_id} was not found in organization {organization_id}.",
        )

    before = _room_snapshot(room)
    update_data = room_in.model_dump(exclude_unset=True)
    if "building_id" in update_data:
        if update_data["building_id"] is None:
            raise AppError(
                kind="validation",
                code="bad_request",
                detail="Room building cannot be empty.",
            )
        building = await building_service.resolve_building(
            db, organization_id, update_data["building_id"]
        )
        update_data["building_id"] = building.id
    if room_type is not None:
        update_data["room_type_id"] = room_type.id
    if "external_code" in update_data:
        await external_codes.ensure_code_free(
            db, models.Room, organization_id, update_data["external_code"], own_id=room.id
        )
    course_ids = update_data.pop("course_ids", None)
    if course_ids is not None:
        room.course_links = await _course_links(db, organization_id, course_ids, room.course_links)
    for field, value in update_data.items():
        setattr(room, field, value)

    db.add(room)
    if course_ids is not None or not external_codes.only_a_code_changes(update_data):
        await record_scheduler_change(
            db,
            organization_id,
            entity_type="ROOM",
            entity_id=room.id,
            operation=models.SchedulerStateChangeOperation.UPDATE,
            before=before,
            after=_room_snapshot(room),
            changed_by_membership_id=changed_by_membership_id,
        )
    await db.flush()
    await db.refresh(room)
    return await _room_with_type(db, room.id, organization_id)


async def delete_room(
    db: AsyncSession,
    room_id: int,
    organization_id: int,
    changed_by_membership_id: int | None = None,
) -> str:
    """Remove uma sala da gestão atual e devolve o efeito aplicado.

    Uma sala publicada ou com operação em curso fica bloqueada. Uma sala com
    histórico é arquivada; sem qualquer referência é eliminada fisicamente.
    As regras de configuração que apontam para a sala são retiradas na mesma
    transação.
    """
    query = (
        select(models.Room)
        .options(selectinload(models.Room.course_links))
        .where(models.Room.id == room_id, models.Room.organization_id == organization_id)
    )
    result = await db.execute(query)
    room = result.scalars().first()

    if not room:
        raise AppError(
            kind="not_found",
            code="resource_not_found",
            detail=f"Room {room_id} was not found in organization {organization_id}.",
        )

    if groups := await resource_removal.group_names(
        db, organization_id, models.StudentGroup.room_id == room_id
    ):
        raise resource_removal.group_block("room", groups)

    if await resource_removal.room_in_use(db, organization_id, room_id):
        raise AppError(
            kind="conflict",
            code="resource_in_use",
            detail=f"Room {room_id} is used by the active schedule.",
        )

    before = _room_snapshot(room)
    effect = (
        "archive"
        if await resource_removal.room_has_history(db, organization_id, room_id)
        else "hard_delete"
    )
    await class_service.clear_home_room(
        db, organization_id, room_id, changed_by_membership_id=changed_by_membership_id
    )
    await resource_removal.remove_room_configuration(db, organization_id, room_id)
    room.course_links = []

    if effect == "hard_delete":
        operation = models.SchedulerStateChangeOperation.DELETE
        after = None
        await db.delete(room)
    else:
        operation = models.SchedulerStateChangeOperation.UPDATE
        room.is_archived = True
        after = {**before, "is_archived": True}

    await record_scheduler_change(
        db,
        organization_id,
        entity_type="ROOM",
        entity_id=room.id,
        operation=operation,
        before=before,
        after=after,
        changed_by_membership_id=changed_by_membership_id,
        active_resource=False,
    )
    await db.flush()
    return effect
