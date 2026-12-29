from fastapi import APIRouter

from app.api.v1.endpoints import (
    analytics,
    buildings,
    classes,
    client_errors,
    contact,
    courses,
    dashboard,
    exports,
    foundation,
    free_rooms,
    health,
    imports,
    joint_lesson_groups,
    legal,
    lesson_approvals,
    lesson_edits,
    meetings,
    members,
    occurrences,
    org_settings,
    progression,
    public_timetable,
    readiness,
    roles,
    room_types,
    rooms,
    schedule,
    scheduler,
    school_rules,
    session,
    student_groups,
    subjects,
    teachers,
    timeslots,
    webhooks,
)

api_router = APIRouter()

api_router.include_router(contact.router, prefix="/contact", tags=["Contacto"])
api_router.include_router(client_errors.router, prefix="/client-errors", tags=["Client errors"])
api_router.include_router(
    public_timetable.router, prefix="/public/timetables", tags=["Horário público"]
)
api_router.include_router(free_rooms.router, prefix="/public/free-rooms", tags=["Salas livres"])

# --- Registar Rotas ---
# Nota: Aqui definimos apenas o "caminho relativo".
# O prefixo "/api/v1" será adicionado no main.py, garantindo centralização.

api_router.include_router(members.router, prefix="/members", tags=["Equipa"])
api_router.include_router(imports.router, prefix="/imports", tags=["Importação CSV"])
api_router.include_router(teachers.router, prefix="/teachers", tags=["Teacher self-service/domain"])
api_router.include_router(classes.router, prefix="/classes", tags=["Turmas"])
api_router.include_router(subjects.router, prefix="/subjects", tags=["Disciplinas"])
api_router.include_router(
    joint_lesson_groups.router,
    prefix="/joint-lesson-groups",
    tags=["Aulas Conjuntas"],
)
api_router.include_router(rooms.router, prefix="/rooms", tags=["Salas"])
api_router.include_router(buildings.router, prefix="/buildings", tags=["Edifícios"])
api_router.include_router(
    buildings.class_router, prefix="/classes", tags=["Dias da Turma no Edifício"]
)
api_router.include_router(room_types.router, prefix="/room-types", tags=["Tipos de Sala"])
api_router.include_router(roles.router, prefix="/role-types", tags=["Cargos"])
api_router.include_router(roles.settings_router, prefix="/role-settings", tags=["Cargos"])
api_router.include_router(
    roles.teacher_roles_router, prefix="/teachers", tags=["Cargos dos Professores"]
)
api_router.include_router(meetings.router, prefix="/meetings", tags=["Reuniões"])
api_router.include_router(school_rules.router, prefix="/school-rules", tags=["Regras do horário"])
api_router.include_router(
    student_groups.router, prefix="/student-groups", tags=["Regras do horário"]
)
api_router.include_router(timeslots.router, prefix="/timeslots", tags=["timeslots"])
api_router.include_router(scheduler.router, prefix="/scheduler", tags=["Scheduler"])
api_router.include_router(progression.router, prefix="/progression", tags=["Progressão"])

api_router.include_router(schedule.router, prefix="/schedule", tags=["Gerador de Horários"])
api_router.include_router(lesson_edits.router, prefix="/lesson-edits", tags=["Edição de aulas"])
api_router.include_router(analytics.router, prefix="/analytics", tags=["Analytics"])
api_router.include_router(exports.router, prefix="/exports", tags=["Exportações"])
api_router.include_router(courses.router, prefix="/courses", tags=["courses"])
api_router.include_router(org_settings.router, prefix="/school", tags=["Configurações da Escola"])
api_router.include_router(occurrences.router, prefix="/occurrences", tags=["Ocorrências de Aulas"])
api_router.include_router(
    lesson_approvals.router,
    prefix="/lesson-approvals",
    tags=["Aprovação de aulas"],
)
api_router.include_router(dashboard.router, tags=["Dashboard"])
api_router.include_router(readiness.router, prefix="/readiness", tags=["Prontidão"])
api_router.include_router(webhooks.router, prefix="/webhooks", tags=["Webhooks"])
api_router.include_router(foundation.router, tags=["Fundação"])
api_router.include_router(session.router, prefix="/session", tags=["Session"])
api_router.include_router(legal.router)

# Health Check (Geralmente não leva prefixo dentro da API ou usa /ops)
# Mas para ficar organizado, deixamos na raiz da API ou sob /ops
api_router.include_router(health.router, tags=["Operações (Health)"])
