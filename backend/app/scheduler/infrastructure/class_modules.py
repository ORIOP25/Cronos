"""The one reader of the teacher, hours and order of each module of a class.

A row of ``class_subject_module`` can hold its own teacher, hours and order. An
empty value inherits the teacher of the class subject link, the catalogue hours or
the catalogue order. Every reader that plans or shows a module of a class reads it
here, so the inheritance rule lives in one place.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Set
from dataclasses import dataclass

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app import models
from app.scheduler.domain.class_curriculum import ClassModule
from app.scheduler.infrastructure.steady_reads import steady

ClassSubjectKey = tuple[int, int]


@dataclass(frozen=True)
class ClassSubjectModules:
    """The modules of one live class subject link, with the values of that class."""

    class_id: int
    subject_id: int
    class_name: str
    subject_name: str
    link_teacher_id: int | None
    modules: tuple[ClassModule, ...]

    @property
    def selected(self) -> tuple[ClassModule, ...]:
        return tuple(module for module in self.modules if module.selected)

    @property
    def has_teacher(self) -> bool:
        """Planning needs a teacher on the link or on a selected module."""
        return self.link_teacher_id is not None or any(
            module.teacher_id is not None for module in self.selected
        )


@steady
async def load_class_modules(
    db: AsyncSession,
    organization_id: int,
    *,
    keys: Collection[ClassSubjectKey] | None = None,
    year_start: int | None = None,
) -> dict[ClassSubjectKey, ClassSubjectModules]:
    """Live links of unarchived classes at their grade, ordered by class and subject.

    ``keys`` limits the result to those class and subject pairs. ``year_start`` keeps
    only the classes that run in that school year. A link with an empty selection is
    present with every module unselected.
    """
    link = models.ClassSubjectLink
    selection = models.class_subject_module
    query = (
        select(
            link.class_id,
            link.subject_id,
            link.teacher_id,
            models.Class.name,
            models.Subject.name,
            selection.c.module_id,
            selection.c.teacher_id,
            selection.c.required_minutes,
            selection.c.order,
        )
        .join(
            models.Class,
            (models.Class.organization_id == link.organization_id)
            & (models.Class.id == link.class_id),
        )
        .join(
            models.Subject,
            (models.Subject.organization_id == link.organization_id)
            & (models.Subject.id == link.subject_id),
        )
        .outerjoin(
            selection,
            (selection.c.organization_id == link.organization_id)
            & (selection.c.class_subject_link_id == link.id),
        )
        .where(
            link.organization_id == organization_id,
            link.grade_level == models.Class.grade_level,
            models.Class.is_archived.is_(False),
        )
        .order_by(link.class_id, link.subject_id)
    )
    if keys is not None:
        if not keys:
            return {}
        query = query.where(
            link.class_id.in_({class_id for class_id, _ in keys}),
            link.subject_id.in_({subject_id for _, subject_id in keys}),
        )
    if year_start is not None:
        query = query.where(
            models.Class.start_year <= year_start, models.Class.end_year >= year_start
        )
    heads: dict[ClassSubjectKey, tuple[int | None, str, str]] = {}
    own: dict[ClassSubjectKey, dict[int, tuple[int | None, int | None, int | None]]] = defaultdict(
        dict
    )
    for (
        class_id,
        subject_id,
        link_teacher_id,
        class_name,
        subject_name,
        module_id,
        teacher_id,
        required_minutes,
        order,
    ) in (await db.execute(query)).all():
        key = (class_id, subject_id)
        if keys is not None and key not in keys:
            continue
        heads[key] = (link_teacher_id, class_name, subject_name)
        if module_id is not None:
            own[key][module_id] = (teacher_id, required_minutes, order)
    catalogue = await _catalogue(db, organization_id, {subject_id for _, subject_id in heads})
    return {
        key: ClassSubjectModules(
            class_id=key[0],
            subject_id=key[1],
            class_name=class_name,
            subject_name=subject_name,
            link_teacher_id=link_teacher_id,
            modules=tuple(
                effective_module(module, link_teacher_id, own[key].get(module.id))
                for module in catalogue.get(key[1], ())
            ),
        )
        for key, (link_teacher_id, class_name, subject_name) in heads.items()
    }


def effective_module(
    module: models.Module,
    link_teacher_id: int | None,
    own: tuple[int | None, int | None, int | None] | None,
) -> ClassModule:
    """The values of a catalogue module in a class: ``own`` is teacher, minutes, order."""
    teacher_id, required_minutes, order = own or (None, None, None)
    return ClassModule(
        module_id=module.id,
        teacher_id=link_teacher_id if teacher_id is None else teacher_id,
        required_minutes=module.required_minutes if required_minutes is None else required_minutes,
        order=module.order if order is None else order,
        selected=own is not None,
    )


async def _catalogue(
    db: AsyncSession, organization_id: int, subject_ids: Iterable[int]
) -> dict[int, tuple[models.Module, ...]]:
    subject_ids = list(subject_ids)
    if not subject_ids:
        return {}
    modules = (
        await db.scalars(
            select(models.Module)
            .where(
                models.Module.organization_id == organization_id,
                models.Module.subject_id.in_(subject_ids),
            )
            .order_by(models.Module.subject_id, models.Module.order, models.Module.id)
        )
    ).all()
    catalogue: dict[int, list[models.Module]] = defaultdict(list)
    for module in modules:
        catalogue[module.subject_id].append(module)
    return {subject_id: tuple(rows) for subject_id, rows in catalogue.items()}


async def keys_without_link(
    db: AsyncSession, organization_id: int, keys: Collection[ClassSubjectKey]
) -> Set[ClassSubjectKey]:
    """Pairs whose subject left the class. A link of another grade or year still counts."""
    link = models.ClassSubjectLink
    rows = await db.execute(
        select(link.class_id, link.subject_id).where(
            link.organization_id == organization_id,
            tuple_(link.class_id, link.subject_id).in_(list(keys)),
        )
    )
    return keys - {(class_id, subject_id) for class_id, subject_id in rows.all()}
