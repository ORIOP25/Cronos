"""Runner for phase 4 local school acceptance (S26b)."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scripts import school_acceptance as core
from scripts import school_acceptance_phase3 as p3
from scripts import school_acceptance_phase4 as p4

fold = p4.fold_text
_CHOICE_KEYS = frozenset(
    {
        "shift_days",
        "lunch_turns",
        "lunch_window",
        "lunch_minutes",
        "concentrated_subjects",
        "max_day_minutes",
        "max_week_minutes",
        "computer_subjects",
        "group_subject",
        "subject_together",
        "class_hours",
        "shift_before",
    }
)


@dataclass(frozen=True)
class Phase4Choices:
    school: p4.SchoolChoices
    computer_subjects: tuple[str, ...]
    group_subject: str
    subject_together: int | None
    class_hours: dict[str, Any] | None
    shift_before: date | None


@dataclass(frozen=True)
class GroupClass:
    name: str
    student_count: int
    linked: bool


@dataclass(frozen=True)
class GroupPlan:
    teacher_process: str
    classes: tuple[GroupClass, ...]


@dataclass
class _Phase4State:
    swap_skips: set[tuple[int, date, int | None]] = field(default_factory=set)


def parse_phase4_choices(data: Mapping[str, Any]) -> Phase4Choices:
    """Read and validate the phase 4 choices JSON object."""
    if not isinstance(data, Mapping):
        raise ValueError(f"Phase 4 choices must be a JSON object, got {type(data).__name__}.")
    if unknown := sorted(set(data) - _CHOICE_KEYS):
        raise ValueError(f"Unknown phase 4 choice(s): {', '.join(unknown)}.")
    try:
        school = p4.SchoolChoices.from_mapping(data)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid phase 4 choices: {exc}") from exc
    raw = data.get("computer_subjects")
    if raw is not None and not isinstance(raw, (list, tuple)):
        raise ValueError("Phase 4 choices computer_subjects must be a list of names.")
    computers: list[str] = []
    for item in raw or ():
        if not isinstance(item, str) or not item.strip():
            raise ValueError("Phase 4 choices computer_subjects entries must be names.")
        if item.strip() not in computers:
            computers.append(item.strip())
    subject = data.get("group_subject")
    if not isinstance(subject, str) or not subject.strip():
        raise ValueError("Phase 4 choices group_subject must be a subject name.")
    level = data.get("subject_together")
    if level is not None and (type(level) is not int or not 0 <= level <= 5):
        raise ValueError("Phase 4 choices subject_together must be an integer from 0 to 5 or null.")
    hours = data.get("class_hours")
    if hours is not None and not isinstance(hours, Mapping):
        raise ValueError("Phase 4 choices class_hours must be an object or null.")
    raw_shift, shift = data.get("shift_before"), None
    if raw_shift is not None:
        try:
            shift = (
                raw_shift
                if isinstance(raw_shift, date)
                else date.fromisoformat(raw_shift if isinstance(raw_shift, str) else "")
            )
        except ValueError:
            shift = None
        if shift is None:
            raise ValueError(
                f"Phase 4 choices shift_before must be an ISO date, got {raw_shift!r}."
            )
    return Phase4Choices(
        school,
        tuple(computers),
        subject.strip(),
        level,
        dict(hours) if hours is not None else None,
        shift,
    )


def load_phase4_choices(path: Path) -> Phase4Choices:
    """Load the phase 4 choices file, refusing missing or malformed files clearly."""
    if not path.is_file():
        raise ValueError(f"Phase 4 choices file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Cannot read phase 4 choices file {path}: {exc}") from exc
    try:
        return parse_phase4_choices(data)
    except ValueError as exc:
        raise ValueError(f"{exc} ({path})") from exc


def class_name_matches(sheet_name: str, class_name: str) -> bool:
    """Match a sheet class name by its name or by the name followed by a dash."""
    left, right = fold(sheet_name), fold(class_name)
    if left == right:
        return True
    short, long = (left, right) if len(left) <= len(right) else (right, left)
    return long.startswith(short + "-") or long.startswith(short + " -")


def split_groups(
    rows: Sequence[Mapping[str, Any]], teacher_of_class: Mapping[str, Any]
) -> list[GroupPlan]:
    """Split 07_PLNM rows: linked classes with the same subject teacher stay apart."""

    def teacher_of(name: str) -> Any:
        key = fold(name)
        return next(
            (
                value
                for teacher, value in teacher_of_class.items()
                if fold(teacher) == key or class_name_matches(name, teacher)
            ),
            None,
        )

    def teachers(value: Any) -> set[Any]:
        if isinstance(value, (list, tuple, set, frozenset)):
            return set(value)
        return {value} if value is not None else set()

    groups: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        name = str(row.get("Turma") or "").strip()
        if not name:
            continue
        raw_count = row.get("N.º alunos")
        try:
            count = int(str(raw_count).strip())
        except (TypeError, ValueError):
            raise ValueError(f"Invalid 07_PLNM student count {raw_count!r} for {name!r}.") from None
        if count < 1:
            raise ValueError(f"Invalid 07_PLNM student count {count} for {name!r}.")
        process = str(row.get("Docente PLNM") or "").strip()
        entry = GroupClass(name, count, fold(row.get("PORT conjunto?")) == "sim")
        teacher, mine, target = teacher_of(name), teachers(teacher_of(name)), None
        for group in groups:
            if group["process"] != process:
                continue
            if entry.linked and any(
                prior.linked and mine & teachers(other) for other, prior in group["classes"]
            ):
                continue
            target = group
            break
        if target is None:
            target = {"process": process, "classes": []}
            groups.append(target)
        target["classes"].append((teacher, entry))
    return [GroupPlan(g["process"], tuple(entry for _, entry in g["classes"])) for g in groups]


def technological_subject_names(cfg: Mapping[str, Any]) -> tuple[str, ...]:
    """Subjects marked technological in the school's 04_DISCIPLINAS sheet."""
    rows = (cfg.get("folhas_operacionais") or {}).get("04_DISCIPLINAS") or ()
    names: list[str] = []
    for row in rows:
        if isinstance(row, Mapping) and fold(row.get("Componente")).startswith("tecnol"):
            name = str(row.get("Disciplina") or "").strip()
            if name and fold(name) not in {fold(old) for old in names}:
                names.append(name)
    return tuple(names)


def lessons_from_records(
    records: Sequence[Mapping[str, Any]],
    *,
    teachers: Mapping[int, str],
    classes: Mapping[int, str],
    subjects: Mapping[int, str],
    rooms: Mapping[int, str],
    buildings: Mapping[int, str],
    modules: Mapping[int, frozenset[str]],
) -> list[p4.Lesson]:
    """Build phase 4 lessons from phase 3 records, joining joint sisters by stable key."""
    by_key: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for record in records:
        by_key[str(record.get("stable_key") or record["lesson_id"])].append(record)
    lessons = []
    for key, group in by_key.items():
        ordered = sorted(group, key=lambda row: int(row["lesson_id"]))
        first, building_id = ordered[0], ordered[0].get("building_id")
        lessons.append(
            p4.Lesson(
                key=key,
                assignment_id=int(first["assignment_id"]),
                classes=tuple(sorted({classes[int(row["class_id"])] for row in ordered})),
                teacher=teachers[int(first["teacher_id"])],
                subject=subjects[int(first["assignment_id"])],
                room=rooms[int(first["room_id"])],
                building=buildings.get(int(building_id)) if building_id is not None else None,
                day=first["school_date"],
                start=int(first["start_minute"]),
                end=int(first["end_minute"]),
                modules=frozenset().union(
                    *(modules.get(int(r["lesson_id"]), frozenset()) for r in ordered)
                ),
            )
        )
    return sorted(lessons, key=lambda item: (item.day, item.start, item.end, item.key))


def _rule_violations(results: Mapping[Any, Sequence[Mapping[str, Any]]]) -> int:
    return sum(int(item.get("violations", 0)) for items in results.values() for item in items)


def _reason(response: Any) -> str:
    try:
        payload = response.json()
    except (ValueError, TypeError):
        payload = None
    detail = payload.get("detail") if isinstance(payload, Mapping) else None
    if isinstance(detail, Mapping):
        detail = detail.get("message") or detail.get("code") or detail
    return str(detail if detail is not None else getattr(response, "text", "") or "sem detalhe")


def _need(response: Any, expected: int, what: str) -> None:
    core._require(
        response.status_code == expected,
        f"{what} failed with HTTP {response.status_code}: {_reason(response)}",
    )


def _bodies_for(fact: p4.RuleFact, find: Callable[[str, Any], int]) -> list[dict[str, Any]]:
    bodies = p4.rule_bodies(fact, find)
    if fact.kind == "fixed" and fact.values.get("outside") and fact.weekdays:
        hours = tuple((weekday, fact.start_min, fact.end_min) for weekday in fact.weekdays)
        window = replace(
            fact, id=f"{fact.id}:window", kind="window", values={"hours": hours}, teachers=()
        )
        bodies.extend(p4.rule_bodies(window, find))
    return bodies


async def post_rule_facts(
    client: Any, api: str, facts: Sequence[p4.RuleFact], find: Callable[[str, Any], int]
) -> dict[str, Any]:
    """Preview and create every rule body; refusals and lookups are recorded, not raised."""
    created, created_ids, refused = 0, [], []
    for fact in facts:
        try:
            bodies = _bodies_for(fact, find)
        except LookupError as exc:
            refused.append({"rule_id": fact.id, "reason": str(exc), "bodies": []})
            continue
        complete = True
        for body in bodies:
            preview = await client.post(f"{api}/school-rules/preview", json=body)
            if preview.status_code not in (200, 201):
                refused.append({"rule_id": fact.id, "reason": _reason(preview), "bodies": bodies})
                complete = False
                break
            saved = await client.post(f"{api}/school-rules", json=body)
            if saved.status_code not in (200, 201):
                refused.append({"rule_id": fact.id, "reason": _reason(saved), "bodies": bodies})
                complete = False
                break
            created += 1
        if complete:
            created_ids.append(fact.id)
    return {"created": created, "created_ids": created_ids, "refused": refused}


@asynccontextmanager
async def _api_client(loaded: Any) -> AsyncIterator[tuple[Any, str]]:
    """A real ASGI client with tenant DB and actor overrides, as phase 3 generates."""
    from httpx import ASGITransport, AsyncClient

    from app import main as app_main
    from app.api import deps
    from app.config import settings
    from app.db.tenant import set_async_tenant_context

    app = app_main.app

    class _NoopDispatcher:
        def dispatch(self, *, organization_id: int, job_id: int, task_id: str) -> None:
            return None

    async def _get_db():
        async with loaded.session_factory() as session:
            await set_async_tenant_context(session, loaded.org_id)
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    overrides = {
        deps.get_db: _get_db,
        deps.get_current_active_user: lambda: loaded.actor,
        deps.get_current_active_admin: lambda: loaded.actor,
        deps.get_scheduler_task_dispatcher: _NoopDispatcher,
    }
    app.dependency_overrides.update(overrides)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://acceptance.local"
        ) as client:
            yield client, settings.API_V1_STR
    finally:
        for key in overrides:
            app.dependency_overrides.pop(key, None)


def _class_row(classes: Sequence[Any], name: str) -> Any:
    exact = [row for row in classes if fold(row.name) == fold(name)]
    found = exact or [row for row in classes if class_name_matches(name, row.name)]
    if not found:
        raise LookupError(f"class {name!r} not found")
    return sorted(found, key=lambda row: (len(fold(row.name)), int(row.id)))[0]


async def _load_lookups(loaded: Any) -> dict[str, Any]:
    from sqlalchemy import select

    from app import models as m
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure.models import CurricularAssignment as A

    org = loaded.org_id
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, org)

        async def rows(model: Any, *where: Any) -> list[Any]:
            return list(await db.scalars(select(model).where(model.organization_id == org, *where)))

        buildings = await rows(m.SchoolBuilding)
        rooms = await rows(m.Room, m.Room.is_archived.is_(False))
        subjects = await rows(m.Subject)
        courses = await rows(m.Course)
        teachers = await rows(m.Teacher)
        classes = await rows(m.Class)
        modules = await rows(m.Module)
        assignments = await rows(A)
    names = {int(row.id): row.name for row in subjects}
    room_names = {int(row.id): row.name for row in rooms}

    def subject_name(subject_id: Any) -> str:
        key = int(subject_id)
        if key not in names:
            raise ValueError(f"Subject {key} not found")
        return names[key]

    keys: dict[str, int] = {}
    info: dict[int, dict[str, Any]] = {}
    for row in teachers:
        info[int(row.id)] = {
            "process": row.process_number or "",
            "name": row.name or "",
            "submitted": bool(row.availability_submitted),
            "alternation": row.availability_alternation_start,
        }
        keys.update({fold(v): int(row.id) for v in (row.process_number, row.name) if v})
    return {
        "rooms": rooms,
        "classes": classes,
        "courses": courses,
        "assignments": assignments,
        "building_by_code": {fold(b.code): int(b.id) for b in buildings},
        "building_by_name": {fold(b.name): int(b.id) for b in buildings},
        "building_code_by_id": {int(b.id): b.code for b in buildings},
        "subject_by_name": {fold(s.name): int(s.id) for s in subjects},
        "subject_name_by_id": names,
        "room_name_by_id": room_names,
        "course_by_id": {int(c.id): c for c in courses},
        "class_name_by_id": {int(c.id): c.name for c in classes},
        "teacher_keys": keys,
        "teacher_info": info,
        "module_by_key": {
            (fold(subject_name(r.subject_id)), fold(r.code)): int(r.id) for r in modules if r.code
        },
        "assignment_subject": {int(a.id): subject_name(a.subject_id) for a in assignments},
    }


def _finder(lookups: Mapping[str, Any]) -> Callable[[str, Any], int]:
    def find(kind: str, name: Any) -> int:
        if kind == "class":
            return int(_class_row(lookups["classes"], str(name)).id)
        if kind == "teacher":
            found = lookups["teacher_keys"].get(fold(name))
        elif kind == "building":
            key = fold(name)
            found = lookups["building_by_code"].get(key) or lookups["building_by_name"].get(key)
        elif kind == "course":
            key = fold(name)
            found = next(
                (
                    int(c.id)
                    for c in lookups["courses"]
                    if key in {fold(c.abbreviation), fold(c.name)}
                ),
                None,
            )
        elif kind == "module":
            subject, code = name
            found = lookups["module_by_key"].get((fold(subject), fold(code)))
        elif kind == "room":
            found = next((int(r.id) for r in lookups["rooms"] if fold(r.name) == fold(name)), None)
        elif kind == "subject":
            found = lookups["subject_by_name"].get(fold(name))
        else:
            found = None
        if found is None:
            raise LookupError(f"{kind} {name!r} not found")
        return int(found)

    return find


def _class_hours_body(data: Mapping[str, Any], building_by_code: Mapping[str, int]) -> dict:
    body = dict(data)
    turns = []
    for entry in data.get("lunch_turns") or ():
        code = entry.get("building") if isinstance(entry, Mapping) else None
        key = fold(code)
        if code is None or key not in building_by_code:
            raise LookupError(f"class_hours lunch turn building {code!r} not found")
        turns.append(
            {"building_id": building_by_code[key], "turns": list(entry.get("turns") or ())}
        )
    body["lunch_turns"] = turns
    return body


def _subject_ids(lookups: Mapping[str, Any], names: Sequence[str], label: str) -> list[int]:
    ids = []
    for name in names:
        found = lookups["subject_by_name"].get(fold(name))
        if found is None:
            raise LookupError(f"subject {name!r} ({label}) not found")
        ids.append(int(found))
    return sorted(set(ids))


def _swap_skips(
    facts: Sequence[p4.RuleFact], lookups: Mapping[str, Any]
) -> set[tuple[int, date, int | None]]:
    skips: set[tuple[int, date, int | None]] = set()
    for fact in facts:
        target = fact.values.get("to_date")
        if fact.kind != "swap" or not fact.active or not fact.confirmed:
            continue
        if not isinstance(target, date):
            continue
        building = (
            None if fact.building is None else lookups["building_by_code"].get(fold(fact.building))
        )
        for name in fact.teachers:
            teacher_id = lookups["teacher_keys"].get(fold(name))
            if teacher_id is not None:
                skips.add((int(teacher_id), target, building))
    return skips


async def _create_groups(
    client: Any, api: str, loaded: Any, choices: Phase4Choices, lookups: Mapping[str, Any]
) -> dict[str, int]:
    rows = (loaded.cfg.get("folhas_operacionais") or {}).get("07_PLNM") or ()
    if not rows:
        return {"created": 0, "plans": 0}
    find = _finder(lookups)
    subject_id = lookups["subject_by_name"].get(fold(choices.group_subject))
    if subject_id is None:
        raise LookupError(f"group subject {choices.group_subject!r} not found")
    teachers_of: dict[str, set[int]] = defaultdict(set)
    for row in lookups["assignments"]:
        if int(row.subject_id) == subject_id:
            name = lookups["class_name_by_id"].get(int(row.class_id))
            if name is not None:
                teachers_of[name].add(int(row.teacher_id))
    plans = split_groups(rows, {name: tuple(sorted(ids)) for name, ids in teachers_of.items()})
    created = 0
    for number, plan in enumerate(plans, start=1):
        teacher_id = lookups["teacher_keys"].get(fold(plan.teacher_process))
        if teacher_id is None:
            raise LookupError(f"PLNM teacher {plan.teacher_process!r} not found")
        classes, buildings = [], []
        for entry in plan.classes:
            class_id = find("class", entry.name)
            classes.append(
                {"class_id": class_id, "student_count": entry.student_count, "linked": entry.linked}
            )
            buildings.append(int(_class_row(lookups["classes"], entry.name).building_id))
        total = sum(entry.student_count for entry in plan.classes)
        counts = Counter(buildings)
        building_id = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[0][0]
        rooms = [
            r
            for r in lookups["rooms"]
            if int(r.building_id) == building_id and int(r.capacity) >= total
        ]
        if not rooms:
            raise AssertionError(
                f"No room in building {building_id} has {total} seats for group {number}."
            )
        room_id = int(sorted(rooms, key=lambda r: (r.capacity, r.name, r.id))[0].id)
        response = await client.post(
            f"{api}/student-groups",
            json={
                "name": f"Grupo {number}",
                "teacher_id": teacher_id,
                "room_id": room_id,
                "subject_id": subject_id,
                "weekly_minutes": 120,
                "lessons_per_day": 2,
                "classes": classes,
            },
        )
        _need(response, 201, f"student group {number}")
        created += 1
    return {"created": created, "plans": len(plans)}


async def setup_phase4(
    loaded: Any, *, choices: Phase4Choices, state: _Phase4State
) -> dict[str, Any]:
    """Write class hours, priorities, rooms, subjects, rules and groups through the API."""
    lookups = await _load_lookups(loaded)
    find = _finder(lookups)
    folhas = loaded.cfg.get("folhas_operacionais") or {}
    grids = p3.parse_grid_sheet(folhas.get("09_GRELHAS") or [])
    facts = p4.read_school_rules(loaded.cfg, choices.school, grids, choices.shift_before).facts
    async with _api_client(loaded) as (client, api):
        if choices.class_hours is not None:
            body = _class_hours_body(choices.class_hours, lookups["building_by_code"])
            _need(
                await client.put(f"{api}/school/settings/class-hours", json=body),
                200,
                "class hours",
            )
        priority = None
        if choices.subject_together is not None:
            current = await client.get(f"{api}/school/settings/schedule-priorities")
            _need(current, 200, "schedule priorities")
            levels = dict(current.json()["levels"])
            priority = min(choices.subject_together, 4)
            levels["subject_together"] = priority
            saved = await client.put(
                f"{api}/school/settings/schedule-priorities", json={"levels": levels}
            )
            _need(saved, 200, "schedule priorities")
        rooms_updated = 0
        rooms_not_loaded: list[str] = []
        for row in loaded.cfg.get("salas") or ():
            try:
                room_id = find("room", row.get("codigo"))
            except LookupError:  # a room out of use is in the file and not in Cronos
                rooms_not_loaded.append(str(row.get("codigo")))
                continue
            raw = row.get("cursos") or ()
            course_ids = [find("course", name) for name in ([raw] if isinstance(raw, str) else raw)]
            response = await client.patch(
                f"{api}/rooms/{room_id}",
                json={
                    "computers": int(row.get("computadores") or 0),
                    "course_ids": sorted(set(course_ids)),
                },
            )
            _need(response, 200, f"room {row.get('codigo')}")
            rooms_updated += 1
        # The sheet also lists subjects that no class has, so Cronos did not load them.
        listed = technological_subject_names(loaded.cfg)
        technological = [name for name in listed if fold(name) in lookups["subject_by_name"]]
        subject_groups = {
            "technological": (
                _subject_ids(lookups, technological, "technological"),
                {
                    "is_technological": True,
                    "block_min": 2,
                    "block_max": 4,
                    "block_day_max": 4,
                    "block_single_shift": True,
                },
            ),
            "concentrated": (
                _subject_ids(lookups, choices.school.concentrated_subjects, "concentrated"),
                {"is_concentrated": True},
            ),
            "computers": (
                _subject_ids(lookups, choices.computer_subjects, "computers"),
                {"requires_computers": True},
            ),
        }
        for label, (ids, extra) in subject_groups.items():
            if ids:
                response = await client.patch(
                    f"{api}/subjects/block-settings", json={"subject_ids": ids, **extra}
                )
                _need(response, 200, f"subject settings ({label})")
        rule_metrics = await post_rule_facts(client, api, facts, find)
        created_ids = set(rule_metrics["created_ids"])
        state.swap_skips = _swap_skips([f for f in facts if f.id in created_ids], lookups)
        group_metrics = await _create_groups(client, api, loaded, choices, lookups)
    return {
        "class_hours": choices.class_hours is not None,
        "subject_together": priority,
        "rooms_updated": rooms_updated,
        "rooms_not_loaded": rooms_not_loaded,
        "technological_not_loaded": sorted(set(listed) - set(technological)),
        "subjects": {label: len(ids) for label, (ids, _) in subject_groups.items()},
        "rules": rule_metrics,
        "groups": group_metrics,
    }


async def _version_data(
    loaded: Any, lookups: Mapping[str, Any], version_id: int
) -> tuple[dict[int, frozenset[str]], list[p4.GroupFact], list[p4.GroupHour], dict[Any, set]]:
    from sqlalchemy import select

    from app import models as m
    from app.db.tenant import set_async_tenant_context
    from app.scheduler.infrastructure import models as sm

    L, SL, GL = sm.SchedulerLessonV1, sm.SchedulerLessonSliceV1, sm.SchedulerGroupLessonV1
    org = loaded.org_id
    async with loaded.session_factory() as db:
        await set_async_tenant_context(db, org)
        zone_name = await db.scalar(
            select(m.SchedulerSchoolYear.timezone)
            .where(
                m.SchedulerSchoolYear.organization_id == org,
                m.SchedulerSchoolYear.is_active.is_(True),
            )
            .limit(1)
        )
        if not zone_name:
            raise AssertionError("The school has no timezone.")
        zone = ZoneInfo(zone_name)
        module_rows = (
            await db.execute(
                select(SL.lesson_id, m.Module.code)
                .join(L, (L.id == SL.lesson_id) & (L.organization_id == org))
                .join(m.Module, (m.Module.id == SL.module_id) & (m.Module.organization_id == org))
                .where(SL.organization_id == org, L.version_id == version_id)
            )
        ).all()
        G, GC, C = m.StudentGroup, m.StudentGroupClass, m.Class
        groups = list(await db.scalars(select(G).where(G.organization_id == org).order_by(G.id)))
        member_rows = (
            await db.execute(
                select(GC.group_id, C.name, GC.linked)
                .join(C, (C.id == GC.class_id) & (C.organization_id == org))
                .where(GC.organization_id == org)
            )
        ).all()
        lesson_rows = (
            await db.execute(
                select(GL.group_id, GL.teacher_id, GL.room_id, GL.starts_at, GL.ends_at).where(
                    GL.organization_id == org, GL.version_id == version_id
                )
            )
        ).all()
        A, T = m.Availability, m.Timeslot
        mark_rows = (
            await db.execute(
                select(A.teacher_id, A.week, T.day_of_week, T.start_time, T.end_time)
                .join(T, (T.id == A.timeslot_id) & (T.organization_id == org))
                .where(A.organization_id == org)
            )
        ).all()
    modules: dict[int, set[str]] = defaultdict(set)
    for lesson_id, code in module_rows:
        if code:
            modules[int(lesson_id)].add(str(code))
    members: dict[int, list[tuple[str, bool]]] = defaultdict(list)
    for group_id, class_name, linked in member_rows:
        members[int(group_id)].append((class_name, bool(linked)))
    teacher_info, room_names, subject_names = (
        lookups["teacher_info"],
        lookups["room_name_by_id"],
        lookups["subject_name_by_id"],
    )

    def teacher_process(teacher_id: Any) -> str:
        info = teacher_info.get(int(teacher_id))
        if info is None:
            raise ValueError(f"Teacher {int(teacher_id)} not found")
        return info.get("process", "")

    def room_name(room_id: Any) -> str:
        key = int(room_id)
        if key not in room_names:
            raise ValueError(f"Room {key} not found")
        return room_names[key]

    def subject_name(subject_id: Any) -> str:
        key = int(subject_id)
        if key not in subject_names:
            raise ValueError(f"Subject {key} not found")
        return subject_names[key]

    group_facts = []
    for group in groups:
        subject = subject_name(group.subject_id) if group.subject_id else ""
        group_facts.append(
            p4.GroupFact(
                int(group.id),
                teacher_process(group.teacher_id),
                room_name(group.room_id),
                subject,
                int(group.weekly_minutes),
                tuple(sorted(members.get(int(group.id), []), key=lambda item: item[0])),
            )
        )
    group_hours = []
    for group_id, teacher_id, room_id, starts, ends in lesson_rows:
        start, end = starts.astimezone(zone), ends.astimezone(zone)
        group_hours.append(
            p4.GroupHour(
                int(group_id),
                teacher_process(teacher_id),
                room_name(room_id),
                start.date(),
                start.hour * 60 + start.minute,
                end.hour * 60 + end.minute,
            )
        )
    marks: dict[Any, set] = defaultdict(set)
    for teacher_id, week, weekday, start_time, end_time in mark_rows:
        marks[(int(teacher_id), int(week), int(weekday))].add(
            (start_time.hour * 60 + start_time.minute, end_time.hour * 60 + end_time.minute)
        )
    return (
        {key: frozenset(value) for key, value in modules.items()},
        group_facts,
        group_hours,
        marks,
    )


def _swap_targets(
    facts: Sequence[p4.RuleFact],
    lessons: Sequence[p4.Lesson],
    lookups: Mapping[str, Any],
    marks: Mapping[Any, set],
) -> dict[Any, dict[str, Any]]:
    results: dict[Any, dict[str, Any]] = {}
    for fact in facts:
        source, target = fact.values.get("from_date"), fact.values.get("to_date")
        if fact.kind != "swap" or not fact.active or not fact.confirmed:
            continue
        if not isinstance(source, date) or not isinstance(target, date):
            continue
        reached = violations = 0
        samples: list[str] = []
        for name in fact.teachers:
            teacher_id = lookups["teacher_keys"].get(fold(name))
            if teacher_id is None:
                continue
            info = lookups["teacher_info"].get(int(teacher_id), {})
            week = p3.alternation_week_for(source, info.get("alternation"))
            allowed = marks.get((int(teacher_id), week, source.weekday()), set())
            process = fold(info.get("process", ""))
            for lesson in lessons:
                if lesson.day != target or fold(lesson.teacher) != process:
                    continue
                if fact.building and fold(lesson.building or "") != fold(fact.building):
                    continue
                reached += 1
                if info.get("submitted") and (lesson.start, lesson.end) not in allowed:
                    violations += 1
                    samples = (
                        samples
                        + [f"{lesson.key} {lesson.day.isoformat()} {lesson.start}-{lesson.end}"]
                    )[:5]
        results[fact.id] = {
            "kind": "swap_target",
            "reached": reached,
            "violations": violations,
            "samples": samples,
        }
    return results


async def after_version_phase4(
    loaded: Any, version_id: int, records: list[dict[str, Any]], *, choices: Phase4Choices
) -> dict[str, Any]:
    """Run every phase 4 check on one published version and count violations."""
    lookups = await _load_lookups(loaded)
    modules, group_facts, group_hours, marks = await _version_data(loaded, lookups, version_id)
    lessons = lessons_from_records(
        records,
        teachers={int(key): value["process"] for key, value in lookups["teacher_info"].items()},
        classes=lookups["class_name_by_id"],
        subjects=lookups["assignment_subject"],
        rooms=lookups["room_name_by_id"],
        buildings=lookups["building_code_by_id"],
        modules=modules,
    )
    folhas = loaded.cfg.get("folhas_operacionais") or {}
    grids = p3.parse_grid_sheet(folhas.get("09_GRELHAS") or [])
    facts = p4.read_school_rules(loaded.cfg, choices.school, grids, choices.shift_before).facts
    course_of_class = {}
    for row in lookups["classes"]:
        course = lookups["course_by_id"].get(int(row.course_id))
        if course is not None:
            course_of_class[row.name] = course.abbreviation
    context = p4.CheckContext(
        technological_subjects=technological_subject_names(loaded.cfg),
        room_computers={room.name: int(room.computers) for room in lookups["rooms"]},
        computer_subjects=choices.computer_subjects,
        course_of_class=course_of_class,
    )
    rules = p4.check_rules(lessons, facts, context)
    blocks = p4.check_blocks(lessons, facts, grids, choices.school, context)
    hours = p4.check_class_hours(
        lessons, choices.school, groups=group_facts, group_hours=group_hours
    )
    groups = p4.check_groups(group_facts, group_hours, lessons)
    swaps = _swap_targets(facts, lessons, lookups, marks)
    gaps = {
        str(group.id): p4.class_gap_hours(
            lessons,
            grids,
            choices.school,
            groups=[group],
            group_hours=[h for h in group_hours if h.group_id == group.id],
            classes=[name for name, _linked in group.members],
        )
        for group in group_facts
    }
    total = (
        _rule_violations(rules)
        + int(blocks["blocks"]["violations"])
        + int(blocks["concentrated"]["violations"])
        + int(hours["violations"])
        + sum(int(item.get("violations", 0)) for item in groups.values())
        + sum(int(item.get("violations", 0)) for item in swaps.values())
    )
    return {
        "version_id": version_id,
        "lessons": len(lessons),
        "group_hours": len(group_hours),
        "rules": {str(key): items for key, items in rules.items()},
        "blocks": blocks,
        "class_hours": hours,
        "groups": {str(key): result for key, result in groups.items()},
        "swap_targets": {str(key): result for key, result in swaps.items()},
        "class_gap_hours": gaps,
        "violations_total": total,
        "asked_and_missing": sum(
            int(item.get("missing", 0)) for items in rules.values() for item in items
        ),
    }


def _skip_blank_mark(state: _Phase4State) -> Callable[[Mapping[str, Any]], bool]:
    def skip(record: Mapping[str, Any]) -> bool:
        building_id = record.get("building_id")
        return any(
            int(record["teacher_id"]) == teacher
            and record["school_date"] == day
            and (building is None or building_id == building)
            for teacher, day, building in state.swap_skips
        )

    return skip


async def run_phase_4(config: Any) -> dict[str, Any]:
    """Run phase 4 through phase 3's load and generation pipeline with phase 4 hooks."""
    choices_path = getattr(config, "phase4_choices", None)
    core._require(choices_path is not None, "Phase 4 requires --phase4-choices.")
    choices = load_phase4_choices(Path(choices_path))
    state = _Phase4State()
    hooks = p3.Phase3Hooks(
        after_setup=lambda loaded: setup_phase4(loaded, choices=choices, state=state),
        after_version=lambda loaded, version_id, records: after_version_phase4(
            loaded, version_id, records, choices=choices
        ),
        skip_blank_mark=_skip_blank_mark(state),
    )
    report = await core._run_acceptance_phase(
        config,
        label="P4",
        prefix="p4",
        checks_step="phase_4_checks",
        checks=lambda *args: p3._run_phase_3_checks(*args, hooks=hooks),
    )
    totals = [
        int(metrics.get("violations_total", 0))
        for key, metrics in report.get("metrics", {}).items()
        if key.startswith("phase_4_round_") and isinstance(metrics, Mapping)
    ]
    total = sum(totals)
    core._require(total == 0, f"Phase 4 timetable violates the school rules: {total} violations.")
    return report
