import enum
from datetime import UTC, datetime, time
from datetime import date as date_type
from typing import NamedTuple, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Table,
    Text,
    Time,
    UniqueConstraint,
    and_,
    event,
    false,
    func,
    or_,
    select,
    text,
)
from sqlalchemy import (
    Enum as SAEnum,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship
from sqlalchemy.types import JSON

from app.db.database import Base

# --- FK Reference Constants (SonarQube S1192) ---
FK_ORG_ID = "organization.id"
FK_TEACHER_ID = "teacher.id"
FK_SUBJECT_ID = "subject.id"
FK_CLASS_ID = "class.id"
FK_TIMESLOT_ID = "timeslot.id"
FK_MEMBERSHIP_ID = "organization_membership.id"
FK_USER_ID = "user.id"
FK_MODULE_ID = "module.id"
FK_ROOM_ID = "room.id"
CASCADE_ALL_DELETE = "all, delete-orphan"
ON_DELETE_SET_NULL = "SET NULL"


class CalendarEventType(enum.StrEnum):
    national_holiday = "national_holiday"
    school_break = "school_break"
    exam_period = "exam_period"
    other = "other"
    internship_flow = "internship_flow"


class CalendarEventSource(enum.StrEnum):
    auto = "auto"
    manual = "manual"


class LessonOccurrenceStatus(enum.StrEnum):
    GIVEN = "GIVEN"
    GAP = "GAP"
    SUBSTITUTED = "SUBSTITUTED"
    REVOKED = "REVOKED"


class LessonLogStatus(enum.StrEnum):
    """Estado de execução de um bloco de aula gerado pelo Solver."""

    PENDING = "PENDING"  # Aula ainda não registada (padrão)
    COMPLETED = "COMPLETED"  # Professor confirmou que a aula foi dada
    OCCURRENCE = "OCCURRENCE"  # Falta/Ocorrência registada para este bloco
    SUBMITTED = "SUBMITTED"  # Professor enviou a aula — aguarda aprovação do administrador
    REJECTED = "REJECTED"  # Administrador rejeitou a aula — o professor pode corrigir e reenviar


class OperationalBlockStatus(enum.StrEnum):
    ACTIVE = "ACTIVE"
    CANCELLED = "CANCELLED"


class OperationalBlockExecutionStatus(enum.StrEnum):
    PENDING_LOG = "PENDING_LOG"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class OperationalBlockOrigin(enum.StrEnum):
    """Fonte da ocorrência que criou o bloco operacional."""

    V1 = "V1"


class SchoolYearPublicationState(enum.StrEnum):
    UNPUBLISHED = "UNPUBLISHED"
    PUBLISHED = "PUBLISHED"


class ScheduleGenerationStrategy(enum.StrEnum):
    COMPLETE_GENERATION = "COMPLETE_GENERATION"
    ADAPTIVE_REPAIR = "ADAPTIVE_REPAIR"
    GRID_CHANGE = "GRID_CHANGE"


class ScheduleGenerationTrigger(enum.StrEnum):
    FIRST_GENERATION = "FIRST_GENERATION"
    EXPLICIT_DEBT = "EXPLICIT_DEBT"
    SCHEDULER_CHANGE = "SCHEDULER_CHANGE"
    MIXED = "MIXED"
    GRID_CHANGE = "GRID_CHANGE"


class ScheduleGenerationResultCategory(enum.StrEnum):
    COMPLETE_SUCCESS = "COMPLETE_SUCCESS"
    PARTIAL_RECOVERY = "PARTIAL_RECOVERY"
    NO_VALID_OUTPUT = "NO_VALID_OUTPUT"


class GridVersionState(enum.StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    REJECTED = "REJECTED"


class SchedulerStateChangeOperation(enum.StrEnum):
    CREATE = "CREATE"
    UPDATE = "UPDATE"
    DELETE = "DELETE"
    BULK_IMPORT = "BULK_IMPORT"


class SchedulerStateChangeScope(enum.StrEnum):
    FUTURE_IMPACTING = "FUTURE_IMPACTING"
    PAST_ONLY = "PAST_ONLY"
    NO_OP = "NO_OP"
    INACTIVE_RESOURCE = "INACTIVE_RESOURCE"


class MembershipLifecycleStatus(enum.StrEnum):
    active = "active"
    archived = "archived"


class MembershipAccessStatus(enum.StrEnum):
    none = "none"
    pending_invite = "pending_invite"
    invite_expired = "invite_expired"
    active = "active"
    blocked = "blocked"
    sync_error = "sync_error"


class TeacherAccessMode(enum.StrEnum):
    platform = "platform"
    scheduler_only = "scheduler_only"


class MembershipCapability(enum.StrEnum):
    teacher = "teacher"
    admin = "admin"


class MembershipCapabilityView(NamedTuple):
    capability: MembershipCapability


class ClerkOrganizationRole(enum.StrEnum):
    member = "org:member"
    admin = "org:admin"


class ClerkInvitationStatus(enum.StrEnum):
    pending = "pending"
    accepted = "accepted"
    revoked = "revoked"
    expired = "expired"


class MemberAccessOperationType(enum.StrEnum):
    create_invitation = "create_invitation"
    revoke_invitation = "revoke_invitation"
    revoke_membership = "revoke_membership"
    change_role = "change_role"
    resend_invitation = "resend_invitation"
    restore_access = "restore_access"
    block_access = "block_access"


class MemberAccessOperationStatus(enum.StrEnum):
    pending = "pending"
    clerk_succeeded = "clerk_succeeded"
    local_committed = "local_committed"
    failed = "failed"
    compensated = "compensated"
    compensation_failed = "compensation_failed"
    support_required = "support_required"


class ClerkWebhookProcessingStatus(enum.StrEnum):
    received = "received"
    processing = "processing"
    processed = "processed"
    ignored = "ignored"
    retryable_failed = "retryable_failed"
    sync_error = "sync_error"
    dead_letter = "dead_letter"


class OrganizationPlanStatus(enum.StrEnum):
    inactive = "inactive"
    active = "active"
    suspended = "suspended"


class OrganizationFoundationStatus(enum.StrEnum):
    NOT_STARTED = "NOT_STARTED"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"


class ConstraintType(enum.StrEnum):
    # Regras de Sala/Tempo
    specific_room = "specific_room"
    lock_time = "lock_time"

    # Regras de Professor
    teacher_unavailable = "teacher_unavailable"
    teacher_preferred = "teacher_preferred"


class PreferenceLevel(int, enum.Enum):
    PREFERRED = 2  # Verde: "Preferencial" (Bónus no score)
    NEUTRAL = 1  # Amarelo: "Neutro" (Padrão)
    AVOID = 0  # Laranja: "Evitar" (Penalização no score)
    IMPOSSIBLE = -1  # Vermelho: "Impossível" (Hard Constraint)


# Tabela Relacional entre Cursos e Disciplinas
course_subject_link = Table(
    "course_subject_link",
    Base.metadata,
    Column(
        "organization_id",
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    ),
    Column("course_id", ForeignKey("course.id", ondelete="CASCADE"), primary_key=True),
    Column("subject_id", ForeignKey(FK_SUBJECT_ID, ondelete="CASCADE"), primary_key=True),
    Index("ix_course_subject_link_organization_id", "organization_id"),
)

# Tabela Relacional entre Professores e Disciplinas
teacher_subject_link = Table(
    "teacher_subject_link",
    Base.metadata,
    Column(
        "organization_id",
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    ),
    Column("teacher_id", ForeignKey(FK_TEACHER_ID, ondelete="CASCADE"), primary_key=True),
    Column("subject_id", ForeignKey(FK_SUBJECT_ID, ondelete="CASCADE"), primary_key=True),
    Index("ix_teacher_subject_link_organization_id", "organization_id"),
)

# Tabela Relacional: Módulos selecionados numa ligação turma-disciplina.
# Uma linha representa um módulo marcado na checklist de módulos da turma.
# teacher_id, required_minutes e order são opcionais: vazio herda (professor da ligação,
# horas e ordem do catálogo). Lê-se só por scheduler/infrastructure/class_modules.py.
class_subject_module = Table(
    "class_subject_module",
    Base.metadata,
    Column(
        "organization_id",
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    ),
    Column("class_subject_link_id", Integer, nullable=False, primary_key=True),
    Column("module_id", Integer, nullable=False, primary_key=True),
    Column("teacher_id", Integer, nullable=True),
    Column("required_minutes", Integer, nullable=True),
    Column("order", Integer, nullable=True),
    ForeignKeyConstraint(
        ["organization_id", "class_subject_link_id"],
        ["class_subject_link.organization_id", "class_subject_link.id"],
        name="fk_class_subject_module_link_org",
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["organization_id", "teacher_id"],
        ["teacher.organization_id", FK_TEACHER_ID],
        name="fk_class_subject_module_teacher_org",
    ),
    CheckConstraint(
        "required_minutes IS NULL OR required_minutes > 0",
        name="ck_class_subject_module_required_minutes",
    ),
    CheckConstraint(
        '"order" IS NULL OR "order" >= 0', name="ck_class_subject_module_order_nonnegative"
    ),
    ForeignKeyConstraint(
        ["organization_id", "module_id"],
        ["module.organization_id", FK_MODULE_ID],
        name="fk_class_subject_module_module_org",
        ondelete="CASCADE",
    ),
    Index("ix_class_subject_module_organization_id", "organization_id"),
    Index(
        "ix_class_subject_module_organization_id_teacher_id",
        "organization_id",
        "teacher_id",
    ),
    Index(
        "ix_class_subject_module_organization_id_module_id",
        "organization_id",
        "module_id",
    ),
)


def _external_code_not_blank(table: str) -> CheckConstraint:
    return CheckConstraint(
        "external_code IS NULL OR btrim(external_code) <> ''",
        name=f"ck_{table}_external_code_not_blank",
    )


def _external_code_unique(table: str) -> Index:
    """One live row per code in a school; an archived row does not hold its code."""
    return Index(
        f"uq_{table}_external_code",
        "organization_id",
        "external_code",
        unique=True,
        postgresql_where=text("external_code IS NOT NULL AND NOT is_archived"),
    )


# Tabela Relacional: Disciplinas de uma Turma (com professor opcional)
# Esta tabela define que disciplinas uma turma tem num determinado grade_level
# e quem é o professor atribuído a cada uma.
class ClassSubjectLink(Base):
    __tablename__ = "class_subject_link"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    class_id: Mapped[int] = mapped_column(ForeignKey(FK_CLASS_ID, ondelete="CASCADE"), index=True)
    subject_id: Mapped[int] = mapped_column(
        ForeignKey(FK_SUBJECT_ID, ondelete="CASCADE"), index=True
    )
    grade_level: Mapped[int] = mapped_column(Integer, nullable=False)  # 10, 11, 12
    teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_TEACHER_ID, ondelete=ON_DELETE_SET_NULL), nullable=True, index=True
    )
    # Overrides the subject code for this class only (eSchooling).
    external_code: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # Relacionamentos
    class_: Mapped["Class"] = relationship()
    subject: Mapped["Subject"] = relationship()
    teacher: Mapped[Optional["Teacher"]] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "class_id",
            "subject_id",
            "grade_level",
            name="uq_class_subject_grade",
        ),
        _external_code_not_blank("class_subject_link"),
    )


# Junção de aulas conjuntas: disciplina, turmas membro e módulos conjuntos.
# Uma ligação turma-disciplina pertence, no máximo, a uma junção (J04).
class JointLessonGroup(Base):
    __tablename__ = "joint_lesson_group"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    subject_id: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "subject_id"],
            ["subject.organization_id", FK_SUBJECT_ID],
            name="fk_joint_lesson_group_subject_org",
        ),
        UniqueConstraint("organization_id", "id", name="uq_joint_lesson_group_org_id"),
    )


# Turmas membro de uma junção. PK (organization_id, class_subject_link_id) garante J04.
joint_lesson_group_member = Table(
    "joint_lesson_group_member",
    Base.metadata,
    Column(
        "organization_id",
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    ),
    Column("group_id", Integer, nullable=False),
    Column("class_subject_link_id", Integer, nullable=False, primary_key=True),
    ForeignKeyConstraint(
        ["organization_id", "group_id"],
        ["joint_lesson_group.organization_id", "joint_lesson_group.id"],
        name="fk_joint_lesson_group_member_group_org",
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["organization_id", "class_subject_link_id"],
        ["class_subject_link.organization_id", "class_subject_link.id"],
        name="fk_joint_lesson_group_member_link_org",
    ),
    Index(
        "ix_joint_lesson_group_member_organization_id_group_id",
        "organization_id",
        "group_id",
    ),
)


# Módulos conjuntos de uma junção. PK (organization_id, group_id, module_id).
joint_lesson_group_module = Table(
    "joint_lesson_group_module",
    Base.metadata,
    Column(
        "organization_id",
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"),
        nullable=False,
        primary_key=True,
    ),
    Column("group_id", Integer, nullable=False, primary_key=True),
    Column("module_id", Integer, nullable=False, primary_key=True),
    ForeignKeyConstraint(
        ["organization_id", "group_id"],
        ["joint_lesson_group.organization_id", "joint_lesson_group.id"],
        name="fk_joint_lesson_group_module_group_org",
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["organization_id", "module_id"],
        ["module.organization_id", FK_MODULE_ID],
        name="fk_joint_lesson_group_module_module_org",
    ),
)


class Availability(Base):
    __tablename__ = "availability"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    teacher_id: Mapped[int] = mapped_column(ForeignKey(FK_TEACHER_ID), index=True)
    timeslot_id: Mapped[int] = mapped_column(ForeignKey(FK_TIMESLOT_ID), index=True)

    # Marca da escola: Aulas 2, Adicionais 0, Cargos 3 (ver availability_marks).
    score: Mapped[int] = mapped_column(Integer, nullable=False)
    # Semana 1 ou 2 da alternância do professor (1 sem alternância).
    week: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default=text("1")
    )

    # Relacionamentos (Ajusta os nomes se as tuas classes Teacher/Timeslot forem diferentes)
    teacher: Mapped["Teacher"] = relationship(back_populates="availabilities")
    timeslot: Mapped["Timeslot"] = relationship()

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "teacher_id",
            "timeslot_id",
            "week",
            name="uq_teacher_timeslot_week_availability",
        ),
        CheckConstraint("score IN (0, 2, 3)", name="ck_availability_score"),
        CheckConstraint("week IN (1, 2)", name="ck_availability_week"),
    )


class ClassAvailability(Base):
    """Weekly availability marks of a class: Aulas 2 or Adicionais 0.

    A missing row is blank (not available) once ``Class.availability_submitted`` is true;
    a class that has not submitted is free everywhere.

    The composed primary key and tenant-scoped foreign keys keep every row inside
    one organization. The service replaces rows with explicit ``insert`` and
    ``delete``, so no ORM relationship is declared on ``Class``.
    """

    __tablename__ = "class_availability"

    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, primary_key=True
    )
    class_id: Mapped[int] = mapped_column(Integer, nullable=False, primary_key=True)
    timeslot_id: Mapped[int] = mapped_column(Integer, nullable=False, primary_key=True)
    score: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", FK_CLASS_ID],
            name="fk_class_availability_class_tenant_scoped",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "timeslot_id"],
            ["timeslot.organization_id", FK_TIMESLOT_ID],
            name="fk_class_availability_timeslot_tenant_scoped",
            ondelete="CASCADE",
        ),
        CheckConstraint("score IN (0, 2)", name="ck_class_availability_score"),
        Index("ix_class_availability_org_timeslot", "organization_id", "timeslot_id"),
    )


class SchoolBuilding(Base):
    """A school building: the main site or one of its poles (F3-D01..D03)."""

    __tablename__ = "school_building"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    code: Mapped[str] = mapped_column(String(20), nullable=False)
    has_own_grid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_school_building_org_id"),
        UniqueConstraint("organization_id", "code", name="uq_school_building_org_code"),
        UniqueConstraint("organization_id", "name", name="uq_school_building_org_name"),
    )

    def __repr__(self) -> str:
        return f"<SchoolBuilding(id={self.id}, code='{self.code}', name='{self.name}')>"


class ClassBuildingDay(Base):
    """Weekdays when a class stays in another building, with optional date bounds (F3-D08)."""

    __tablename__ = "class_building_day"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False
    )
    class_id: Mapped[int] = mapped_column(Integer, nullable=False)
    building_id: Mapped[int] = mapped_column(Integer, nullable=False)
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    valid_from: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    valid_until: Mapped[date_type | None] = mapped_column(Date, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", FK_CLASS_ID],
            name="fk_class_building_day_class_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            name="fk_class_building_day_building_org",
            ondelete="CASCADE",
        ),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_class_building_day_weekday"),
        CheckConstraint(
            "valid_from IS NULL OR valid_until IS NULL OR valid_from <= valid_until",
            name="ck_class_building_day_date_range",
        ),
        Index("ix_class_building_day_class_weekday", "organization_id", "class_id", "weekday"),
    )

    def __repr__(self) -> str:
        return (
            f"<ClassBuildingDay(id={self.id}, class_id={self.class_id}, "
            f"weekday={self.weekday}, building_id={self.building_id})>"
        )


class TeacherLunchPreference(Base):
    """Lunch start a teacher chose for one weekday of one alternation week."""

    __tablename__ = "teacher_lunch_preference"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False
    )
    teacher_id: Mapped[int] = mapped_column(Integer, nullable=False)
    weekday: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    week: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "teacher_id"],
            ["teacher.organization_id", FK_TEACHER_ID],
            name="fk_teacher_lunch_preference_teacher_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "teacher_id",
            "weekday",
            "week",
            name="uq_teacher_lunch_preference_slot",
        ),
        CheckConstraint("weekday BETWEEN 0 AND 6", name="ck_teacher_lunch_preference_weekday"),
        CheckConstraint("week IN (1, 2)", name="ck_teacher_lunch_preference_week"),
    )


class SchoolRoleType(Base):
    """A role type owned by one school (F3-D31)."""

    __tablename__ = "school_role_type"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_school_role_type_organization"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    code: Mapped[str] = mapped_column(String(50), nullable=False)
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    sort_order: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    is_archived: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_school_role_type_org_id"),
        UniqueConstraint("organization_id", "name", name="uq_school_role_type_org_name"),
        UniqueConstraint("organization_id", "code", name="uq_school_role_type_org_code"),
    )

    def __repr__(self) -> str:
        return f"<SchoolRoleType(id={self.id}, code='{self.code}', name='{self.name}')>"


class TeacherRole(Base):
    """Annual role hours of a teacher (F3-D31..D33, W21)."""

    __tablename__ = "teacher_role"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_teacher_role_organization"),
        nullable=False,
    )
    teacher_id: Mapped[int] = mapped_column(Integer, nullable=False)
    role_type_id: Mapped[int] = mapped_column(Integer, nullable=False)
    annual_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    protected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    class_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    course_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(
        String(20), nullable=False, default="manual", server_default=text("'manual'")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "teacher_id"],
            ["teacher.organization_id", FK_TEACHER_ID],
            name="fk_teacher_role_teacher_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "role_type_id"],
            ["school_role_type.organization_id", "school_role_type.id"],
            name="fk_teacher_role_role_type_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", FK_CLASS_ID],
            name="fk_teacher_role_class_org",
            ondelete="SET NULL (class_id)",
        ),
        ForeignKeyConstraint(
            ["organization_id", "course_id"],
            ["course.organization_id", "course.id"],
            name="fk_teacher_role_course_org",
            ondelete="SET NULL (course_id)",
        ),
        UniqueConstraint("organization_id", "id", name="uq_teacher_role_org_id"),
        CheckConstraint("annual_minutes > 0", name="ck_teacher_role_annual_minutes"),
        CheckConstraint("source IN ('manual', 'dsd_import')", name="ck_teacher_role_source"),
    )

    def __repr__(self) -> str:
        return (
            f"<TeacherRole(id={self.id}, teacher_id={self.teacher_id}, "
            f"role_type_id={self.role_type_id}, annual_minutes={self.annual_minutes})>"
        )


class TeacherRoleSlot(Base):
    """Protected weekly slot of a teacher role (F3-D34, W21)."""

    __tablename__ = "teacher_role_slot"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_teacher_role_slot_organization"),
        nullable=False,
    )
    teacher_role_id: Mapped[int] = mapped_column(Integer, nullable=False)
    timeslot_id: Mapped[int] = mapped_column(Integer, nullable=False)
    week: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "teacher_role_id"],
            ["teacher_role.organization_id", "teacher_role.id"],
            name="fk_teacher_role_slot_teacher_role_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "timeslot_id"],
            ["timeslot.organization_id", FK_TIMESLOT_ID],
            name="fk_teacher_role_slot_timeslot_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "teacher_role_id",
            "timeslot_id",
            "week",
            name="uq_teacher_role_slot_slot",
        ),
        CheckConstraint("week IN (1, 2)", name="ck_teacher_role_slot_week"),
    )

    def __repr__(self) -> str:
        return (
            f"<TeacherRoleSlot(id={self.id}, teacher_role_id={self.teacher_role_id}, "
            f"timeslot_id={self.timeslot_id}, week={self.week})>"
        )


class SchoolMeeting(Base):
    """A school meeting and its participant mode (F3-D36, W21)."""

    __tablename__ = "school_meeting"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_school_meeting_organization"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(150), nullable=False)
    date: Mapped[date_type] = mapped_column(Date, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)
    building_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    role_type_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    participant_mode: Mapped[str] = mapped_column(String(20), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            name="fk_school_meeting_building_org",
            ondelete="SET NULL (building_id)",
        ),
        ForeignKeyConstraint(
            ["organization_id", "role_type_id"],
            ["school_role_type.organization_id", "school_role_type.id"],
            name="fk_school_meeting_role_type_org",
            ondelete="SET NULL (role_type_id)",
        ),
        UniqueConstraint("organization_id", "id", name="uq_school_meeting_org_id"),
        CheckConstraint("start_time < end_time", name="ck_school_meeting_time_range"),
        CheckConstraint(
            "participant_mode IN ('ALL', 'LISTED', 'ALL_EXCEPT')",
            name="ck_school_meeting_participant_mode",
        ),
    )

    def __repr__(self) -> str:
        return f"<SchoolMeeting(id={self.id}, title='{self.title}', date='{self.date}')>"


class SchoolMeetingTeacher(Base):
    """A teacher listed as participant or exception of a meeting (W21)."""

    __tablename__ = "school_meeting_teacher"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_school_meeting_teacher_organization"),
        nullable=False,
    )
    meeting_id: Mapped[int] = mapped_column(Integer, nullable=False)
    teacher_id: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "meeting_id"],
            ["school_meeting.organization_id", "school_meeting.id"],
            name="fk_school_meeting_teacher_meeting_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "teacher_id"],
            ["teacher.organization_id", FK_TEACHER_ID],
            name="fk_school_meeting_teacher_teacher_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id", "meeting_id", "teacher_id", name="uq_school_meeting_teacher_attendee"
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<SchoolMeetingTeacher(id={self.id}, meeting_id={self.meeting_id}, "
            f"teacher_id={self.teacher_id})>"
        )


# Modelo "Organization" (O Colégio)
# Esta é a tabela "mãe" de quase todas as outras.
_RULE_TARGET_COLUMNS = (
    "teacher",
    "class",
    "subject",
    "module",
    "course",
    "room",
    "building",
)


def _rule_target_constraints() -> list:
    """One tenant key and one delete index per kind of target."""
    constraints: list = []
    for kind in _RULE_TARGET_COLUMNS:
        column = f"{kind}_id"
        table = "school_building" if kind == "building" else kind
        constraints.append(
            ForeignKeyConstraint(
                ["organization_id", column],
                [f"{table}.organization_id", f"{table}.id"],
                name=f"fk_school_rule_target_{kind}_org",
                ondelete="CASCADE",
            )
        )
        constraints.append(
            Index(
                f"ix_school_rule_target_{kind}",
                "organization_id",
                column,
                postgresql_where=text(f"{column} IS NOT NULL"),
            )
        )
    return constraints


class SchoolRule(Base):
    """A rule with dates written by the school (F4-D18..D26, W01)."""

    __tablename__ = "school_rule"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_school_rule_organization"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    strength: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ACTIVE", server_default=text("'ACTIVE'")
    )
    starts_on: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    ends_on: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    weekdays: Mapped[list[int] | None] = mapped_column(ARRAY(SmallInteger), nullable=True)
    dates: Mapped[list[date_type] | None] = mapped_column(ARRAY(Date), nullable=True)
    repeat_weeks: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default=text("1")
    )
    repeat_anchor: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    start_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    end_time: Mapped[time | None] = mapped_column(Time, nullable=True)
    params: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    target_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_membership_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    targets: Mapped[list["SchoolRuleTarget"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="SchoolRuleTarget.id"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "created_by_membership_id"],
            ["organization_membership.organization_id", FK_MEMBERSHIP_ID],
            name="fk_school_rule_created_by_membership_id_org",
            ondelete="SET NULL (created_by_membership_id)",
        ),
        UniqueConstraint("organization_id", "id", name="uq_school_rule_org_id"),
        CheckConstraint(
            "kind IN ('UNAVAILABLE', 'SWAP_DAY', 'NO_LESSONS', 'SUBJECT_WINDOW', "
            "'ROLE_MARGIN', 'TEACHER_HOURS', 'TEACHER_DAYS', 'MAX_SIMULTANEOUS', "
            "'BLOCK_EXCEPTION', 'BALANCE_CLASSES', 'PRIORITY_CLASSES', 'ROOM_REQUIRED', "
            "'ROOM_PREFERRED', 'ROOM_RESERVED', 'ROOM_FORBIDDEN', 'ROOM_EXCEPTION', "
            "'FIXED_LESSON')",
            name="ck_school_rule_kind",
        ),
        CheckConstraint("strength IN ('HARD', 'PREFERENCE')", name="ck_school_rule_strength"),
        CheckConstraint("status IN ('ACTIVE', 'OFF', 'TO_CONFIRM')", name="ck_school_rule_status"),
        CheckConstraint("ends_on >= starts_on", name="ck_school_rule_date_range"),
        CheckConstraint(
            "(start_time IS NULL) = (end_time IS NULL) AND start_time < end_time",
            name="ck_school_rule_time_range",
        ),
        CheckConstraint(
            "repeat_weeks IN (1, 2) AND (repeat_weeks = 1 OR repeat_anchor IS NOT NULL)",
            name="ck_school_rule_repeat",
        ),
        CheckConstraint("target_count >= 0", name="ck_school_rule_target_count"),
    )


class SchoolRuleTarget(Base):
    """One target of a rule; deleting the target deletes only this row."""

    __tablename__ = "school_rule_target"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_school_rule_target_organization"),
        nullable=False,
    )
    rule_id: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(
        String(10), nullable=False, default="INCLUDE", server_default=text("'INCLUDE'")
    )
    teacher_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    class_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    subject_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    module_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    course_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    room_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    building_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "rule_id"],
            ["school_rule.organization_id", "school_rule.id"],
            name="fk_school_rule_target_rule_org",
            ondelete="CASCADE",
        ),
        *_rule_target_constraints(),
        # Also the lookup index by rule; NULLs compare equal so duplicates are refused.
        UniqueConstraint(
            "organization_id",
            "rule_id",
            *(f"{kind}_id" for kind in _RULE_TARGET_COLUMNS),
            name="uq_school_rule_target_target",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            f"num_nonnulls({', '.join(f'{kind}_id' for kind in _RULE_TARGET_COLUMNS)}) = 1",
            name="ck_school_rule_target_one",
        ),
        CheckConstraint("role IN ('INCLUDE', 'EXCEPT')", name="ck_school_rule_target_role"),
    )


class Organization(Base):
    __tablename__ = "organization"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    clerk_org_id: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)

    courses: Mapped[list["Course"]] = relationship(
        back_populates="organization", cascade=CASCADE_ALL_DELETE
    )

    # Campo para o plano de subscrição (do Ponto 3.6 do Charter)
    plan_status: Mapped[OrganizationPlanStatus] = mapped_column(
        SAEnum(OrganizationPlanStatus), default=OrganizationPlanStatus.inactive, nullable=False
    )

    foundation_status: Mapped[OrganizationFoundationStatus] = mapped_column(
        SAEnum(
            OrganizationFoundationStatus,
            name="organizationfoundationstatus",
            native_enum=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        default=OrganizationFoundationStatus.NOT_STARTED,
        server_default=text("'NOT_STARTED'"),
        nullable=False,
    )
    foundation_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    first_real_schedule_approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # --- Relacionamentos ---
    # Isto cria "atalhos" em Python para aceder aos dados ligados.
    # Ex: my_organization.users, my_organization.teachers, etc.
    teachers: Mapped[list["Teacher"]] = relationship(back_populates="organization")
    classes: Mapped[list["Class"]] = relationship(back_populates="organization")
    rooms: Mapped[list["Room"]] = relationship(back_populates="organization")
    subjects: Mapped[list["Subject"]] = relationship(back_populates="organization")
    timeslots: Mapped[list["Timeslot"]] = relationship(back_populates="organization")

    settings: Mapped[Optional["OrganizationSettings"]] = relationship(
        back_populates="organization", cascade=CASCADE_ALL_DELETE, uselist=False
    )
    grid_settings: Mapped[Optional["OrganizationGridSettings"]] = relationship(
        back_populates="organization", cascade=CASCADE_ALL_DELETE, uselist=False
    )
    calendar_events: Mapped[list["SchoolCalendarEvent"]] = relationship(
        back_populates="organization", cascade=CASCADE_ALL_DELETE
    )
    foundation_draft: Mapped[Optional["OrganizationFoundationDraft"]] = relationship(
        back_populates="organization", cascade=CASCADE_ALL_DELETE, uselist=False
    )

    __table_args__ = (
        CheckConstraint(
            "foundation_status != 'COMPLETED' OR foundation_completed_at IS NOT NULL",
            name="chk_organization_foundation_completed_at_required",
        ),
        CheckConstraint(
            "first_real_schedule_approved_at IS NULL OR foundation_status = 'COMPLETED'",
            name="chk_organization_first_real_schedule_requires_completed",
        ),
    )

    def __repr__(self) -> str:
        return f"<Organization(id={self.id}, name='{self.name}')>"


class OrganizationFoundationDraft(Base):
    __tablename__ = "organization_foundation_draft"

    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(
        Integer, default=1, server_default=text("1"), nullable=False
    )
    current_step: Mapped[int] = mapped_column(
        SmallInteger, default=1, server_default=text("1"), nullable=False
    )
    payload_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_by_membership_id: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        server_default=text("CURRENT_TIMESTAMP"),
        nullable=False,
    )

    organization: Mapped["Organization"] = relationship(back_populates="foundation_draft")

    __table_args__ = (
        CheckConstraint("version > 0", name="chk_organization_foundation_draft_version"),
        CheckConstraint(
            "current_step BETWEEN 1 AND 10",
            name="chk_organization_foundation_draft_current_step",
        ),
        ForeignKeyConstraint(
            ["organization_id", "updated_by_membership_id"],
            ["organization_membership.organization_id", FK_MEMBERSHIP_ID],
            name="fk_org_foundation_draft_membership_tenant_scoped",
            ondelete="RESTRICT",
        ),
    )


# Modelo "User" (O Diretor/Admin)
class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    email: Mapped[str] = mapped_column(String(100), unique=True, index=True, nullable=False)
    clerk_user_id: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    clerk_primary_email_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    clerk_profile_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_clerk_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    memberships: Mapped[list["OrganizationMembership"]] = relationship(
        back_populates="account",
        foreign_keys="OrganizationMembership.account_id",
    )

    def __repr__(self) -> str:
        return f"<User(id={self.id}, email='{self.email}')>"


# 5. Modelo "Teacher"
class Teacher(Base):
    __tablename__ = "teacher"

    id: Mapped[int] = mapped_column(primary_key=True)
    # Chave Estrangeira: Liga o Professor à sua Organization
    organization_id: Mapped[int] = mapped_column(ForeignKey(FK_ORG_ID))
    organization_membership_id: Mapped[int] = mapped_column(
        ForeignKey(
            FK_MEMBERSHIP_ID,
            name="fk_teacher_organization_membership",
            use_alter=True,
        ),
        nullable=False,
        unique=True,
        index=True,
    )

    # Relacionamento: Permite-nos fazer my_teacher.organization
    organization: Mapped["Organization"] = relationship(back_populates="teachers")
    organization_membership: Mapped["OrganizationMembership"] = relationship(
        back_populates="teacher_profile", lazy="joined"
    )

    @hybrid_property
    def name(self) -> str:
        return self.organization_membership.organization_display_name

    @name.expression
    def name(cls):
        return (
            select(OrganizationMembership.organization_display_name)
            .where(OrganizationMembership.id == cls.organization_membership_id)
            .correlate_except(OrganizationMembership)
            .scalar_subquery()
        )

    subjects: Mapped[list["Subject"]] = relationship(
        secondary=teacher_subject_link, back_populates="teachers"
    )

    @property
    def subject_ids(self) -> list[int]:
        """
        Permite ao Pydantic ler 'teacher.subject_ids' e receber [1, 2]
        em vez de crashar a tentar ler objetos complexos.
        """
        return [s.id for s in self.subjects]

    availabilities: Mapped[list["Availability"]] = relationship(
        back_populates="teacher", cascade=CASCADE_ALL_DELETE
    )
    # Presença na escola (regra opcional definida pela direção).
    lunch_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    minimum_presence_hours: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    maximum_presence_gap_hours: Mapped[int | None] = mapped_column(SmallInteger, nullable=True)
    # Text so leading zeros survive; identifies the teacher in the school's files.
    process_number: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # Sem proposta (false) o professor está livre; com proposta, uma célula sem linha é branco.
    availability_submitted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # Segunda-feira de referência da semana 1; nula é sem alternância.
    availability_alternation_start: Mapped[date_type | None] = mapped_column(Date, nullable=True)

    __table_args__ = (
        UniqueConstraint("organization_id", "process_number", name="uq_teacher_org_process_number"),
        CheckConstraint(
            "process_number IS NULL OR btrim(process_number) <> ''",
            name="ck_teacher_process_number_not_blank",
        ),
        CheckConstraint(
            "minimum_presence_hours BETWEEN 1 AND 12",
            name="ck_teacher_minimum_presence_hours_range",
        ),
        CheckConstraint(
            "maximum_presence_gap_hours BETWEEN 0 AND 12",
            name="ck_teacher_maximum_presence_gap_hours_range",
        ),
        CheckConstraint(
            "(minimum_presence_hours IS NULL) = (maximum_presence_gap_hours IS NULL)",
            name="ck_teacher_presence_pair",
        ),
    )

    def __repr__(self) -> str:
        return f"<Teacher(id={self.id}, name='{self.name}')>"


class OrganizationMembership(Base):
    __tablename__ = "organization_membership"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_USER_ID, ondelete="CASCADE"), nullable=True, index=True
    )
    organization_display_name: Mapped[str] = mapped_column(String(150), nullable=False)
    lifecycle_status: Mapped[MembershipLifecycleStatus] = mapped_column(
        SAEnum(MembershipLifecycleStatus),
        default=MembershipLifecycleStatus.active,
        nullable=False,
        index=True,
    )
    access_status: Mapped[MembershipAccessStatus] = mapped_column(
        SAEnum(MembershipAccessStatus),
        default=MembershipAccessStatus.none,
        nullable=False,
        index=True,
    )
    teacher_access_mode: Mapped[TeacherAccessMode | None] = mapped_column(
        SAEnum(TeacherAccessMode), nullable=True
    )
    can_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    can_teach: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    clerk_membership_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    clerk_invitation_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    clerk_invitation_status: Mapped[ClerkInvitationStatus | None] = mapped_column(
        SAEnum(ClerkInvitationStatus), nullable=True
    )
    invitation_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    access_error_category: Mapped[str | None] = mapped_column(String(80), nullable=True)
    access_error_safe_message: Mapped[str | None] = mapped_column(String(240), nullable=True)
    access_block_reason: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    updated_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    organization: Mapped["Organization"] = relationship()
    account: Mapped[Optional["User"]] = relationship(
        back_populates="memberships", foreign_keys=[account_id]
    )
    teacher_profile: Mapped[Optional["Teacher"]] = relationship(
        back_populates="organization_membership", uselist=False
    )
    created_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship(
        foreign_keys=[created_by_membership_id]
    )
    updated_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship(
        foreign_keys=[updated_by_membership_id]
    )

    @property
    def capabilities(self) -> list[MembershipCapabilityView]:
        values = []
        if self.can_admin:
            values.append(MembershipCapabilityView(MembershipCapability.admin))
        if self.can_teach:
            values.append(MembershipCapabilityView(MembershipCapability.teacher))
        return values

    @property
    def expected_clerk_role(self) -> ClerkOrganizationRole | None:
        if self.can_admin:
            return ClerkOrganizationRole.admin
        if self.can_teach and self.teacher_access_mode == TeacherAccessMode.platform:
            return ClerkOrganizationRole.member
        return None

    @expected_clerk_role.setter
    def expected_clerk_role(self, value: ClerkOrganizationRole | None) -> None:
        # Compatibility for command code; capability columns remain authoritative.
        del value

    __table_args__ = (
        UniqueConstraint("organization_id", "account_id", name="uq_org_membership_account"),
        Index(
            "uq_org_membership_clerk_membership",
            "clerk_membership_id",
            unique=True,
            postgresql_where=clerk_membership_id.is_not(None),
        ),
        Index(
            "uq_org_membership_clerk_invitation",
            "clerk_invitation_id",
            unique=True,
            postgresql_where=clerk_invitation_id.is_not(None),
        ),
        CheckConstraint(
            "access_status != 'active' OR account_id IS NOT NULL",
            name="ck_membership_active_has_account",
        ),
        # IS NOT DISTINCT FROM: with "=" a missing mode gives NULL and the check would pass.
        CheckConstraint(
            "account_id IS NOT NULL OR teacher_access_mode IS NOT DISTINCT FROM 'scheduler_only'",
            name="ck_membership_account_required",
        ),
        CheckConstraint("can_admin OR can_teach", name="ck_membership_has_capability"),
        CheckConstraint(
            "can_teach = (teacher_access_mode IS NOT NULL)",
            name="ck_membership_teacher_mode",
        ),
        CheckConstraint(
            "NOT (can_admin AND teacher_access_mode = 'scheduler_only')",
            name="ck_membership_admin_not_scheduler_only",
        ),
    )


class OrganizationLegalAcceptance(Base):
    """Append-only evidence that an organization accepted current documents."""

    __tablename__ = "organization_legal_acceptance"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="RESTRICT"), nullable=False, index=True
    )
    accepted_by_membership_id_snapshot: Mapped[int] = mapped_column(Integer, nullable=False)
    controller_legal_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    controller_registration_number: Mapped[str | None] = mapped_column(String(50), nullable=True)
    controller_registered_address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    controller_contact_email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    representative_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    representative_role: Mapped[str | None] = mapped_column(String(100), nullable=True)
    authority_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    terms_version: Mapped[str] = mapped_column(String(40), nullable=False)
    dpa_version: Mapped[str] = mapped_column(String(40), nullable=False)
    privacy_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    accepted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=text("CURRENT_TIMESTAMP"), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "terms_version",
            "dpa_version",
            "privacy_version",
            name="uq_organization_legal_acceptance_versions",
        ),
        CheckConstraint(
            "char_length(trim(controller_legal_name)) BETWEEN 1 AND 200",
            name="chk_legal_acceptance_controller_name",
        ),
        CheckConstraint(
            "char_length(trim(controller_registration_number)) BETWEEN 1 AND 50",
            name="chk_legal_acceptance_registration_number",
        ),
        CheckConstraint(
            "char_length(trim(controller_registered_address)) BETWEEN 1 AND 500",
            name="chk_legal_acceptance_address",
        ),
        CheckConstraint(
            "char_length(trim(controller_contact_email)) BETWEEN 3 AND 254",
            name="chk_legal_acceptance_contact_email",
        ),
        CheckConstraint(
            "char_length(trim(representative_name)) BETWEEN 1 AND 150",
            name="chk_legal_acceptance_representative_name",
        ),
        CheckConstraint(
            "char_length(trim(representative_role)) BETWEEN 1 AND 100",
            name="chk_legal_acceptance_representative_role",
        ),
        CheckConstraint("authority_confirmed IS TRUE", name="chk_legal_acceptance_authority"),
    )


class MemberAccessOperation(Base):
    __tablename__ = "member_access_operation"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL),
        nullable=True,
        index=True,
    )
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_USER_ID, ondelete=ON_DELETE_SET_NULL), nullable=True, index=True
    )
    target_email: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    operation_type: Mapped[MemberAccessOperationType] = mapped_column(
        SAEnum(MemberAccessOperationType), nullable=False
    )
    operation_status: Mapped[MemberAccessOperationStatus] = mapped_column(
        SAEnum(MemberAccessOperationStatus),
        default=MemberAccessOperationStatus.pending,
        nullable=False,
        index=True,
    )
    idempotency_key: Mapped[str] = mapped_column(
        String(160), nullable=False, unique=True, index=True
    )
    intended_capabilities_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    intended_clerk_role: Mapped[str | None] = mapped_column(String(40), nullable=True)
    previous_access_snapshot_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    draft_payload_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    clerk_org_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    clerk_user_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    clerk_membership_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    clerk_invitation_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    provider_error_category: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provider_error_safe_message: Mapped[str | None] = mapped_column(String(240), nullable=True)
    provider_error_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    compensation_attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    support_required_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    support_resolution_action: Mapped[str | None] = mapped_column(String(80), nullable=True)
    support_resolved_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_USER_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    support_resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    support_resolution_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_by_membership_id: Mapped[int] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    __table_args__ = (
        Index(
            "uq_member_operation_unresolved_membership",
            "organization_id",
            "membership_id",
            unique=True,
            postgresql_where=(
                operation_status.in_(
                    [
                        MemberAccessOperationStatus.pending,
                        MemberAccessOperationStatus.clerk_succeeded,
                        MemberAccessOperationStatus.compensation_failed,
                        MemberAccessOperationStatus.support_required,
                    ]
                )
                & membership_id.is_not(None)
            ),
        ),
        Index(
            "uq_member_operation_unresolved_email",
            "organization_id",
            func.lower(target_email),
            unique=True,
            postgresql_where=operation_status.in_(
                [
                    MemberAccessOperationStatus.pending,
                    MemberAccessOperationStatus.clerk_succeeded,
                    MemberAccessOperationStatus.compensation_failed,
                    MemberAccessOperationStatus.support_required,
                ]
            ),
        ),
    )


class ClerkWebhookEvent(Base):
    __tablename__ = "clerk_webhook_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    svix_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    clerk_object_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    clerk_org_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    clerk_user_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    payload_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    processing_status: Mapped[ClerkWebhookProcessingStatus] = mapped_column(
        SAEnum(ClerkWebhookProcessingStatus),
        default=ClerkWebhookProcessingStatus.received,
        nullable=False,
        index=True,
    )
    error_category: Mapped[str | None] = mapped_column(String(80), nullable=True)
    support_resolution_action: Mapped[str | None] = mapped_column(String(80), nullable=True)
    support_resolved_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_USER_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    support_resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    support_resolution_note: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index(
            "ix_clerk_webhook_due_work",
            "processing_status",
            "next_retry_at",
            "created_at",
        ),
    )


# 6. Modelo "Class" (Turma)
class Class(Base):
    __tablename__ = "class"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)  # Sem default - admin define

    # Ciclo do curso (ex: 2025-2028 para 10º, 2024-2027 para 11º, 2023-2026 para 12º)
    start_year: Mapped[int] = mapped_column(Integer, nullable=False)  # Ex: 2025
    end_year: Mapped[int] = mapped_column(Integer, nullable=False)  # Ex: 2028
    grade_level: Mapped[int] = mapped_column(Integer, nullable=False)  # 10, 11, 12

    projected_end_date: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    availability_submitted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Code of the school's other system (eSchooling); optional, never blank.
    external_code: Mapped[str | None] = mapped_column(String(50), nullable=True)

    # Associação a um Curso
    course_id: Mapped[int] = mapped_column(ForeignKey("course.id"), nullable=False)
    course: Mapped["Course"] = relationship(back_populates="classes")

    # Sala da turma: nula é Automática. A chave composta mantém a sala na mesma escola.
    home_room_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Edifício da turma (F3-D03). A chave composta mantém o edifício na mesma escola.
    building_id: Mapped[int] = mapped_column(Integer, nullable=False)

    # Histórico de progresso

    # Chave Estrangeira: Liga a Turma à sua Organization
    organization_id: Mapped[int] = mapped_column(ForeignKey(FK_ORG_ID))

    # Relacionamento: Permite-nos fazer my_class.organization
    organization: Mapped["Organization"] = relationship(back_populates="classes")

    # Só de leitura; quem escreve é home_room_id.
    home_room: Mapped["Room | None"] = relationship(
        viewonly=True,
        primaryjoin=lambda: and_(
            foreign(Class.home_room_id) == Room.id,
            foreign(Class.organization_id) == Room.organization_id,
        ),
    )

    # Diretor de turma (F3-D38). Nulo quando não definido ou quando o professor é apagado.
    director_teacher_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "home_room_id"],
            ["room.organization_id", FK_ROOM_ID],
            name="fk_class_home_room_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            name="fk_class_building_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "director_teacher_id"],
            ["teacher.organization_id", FK_TEACHER_ID],
            name="fk_class_director_teacher_org",
            ondelete="SET NULL (director_teacher_id)",
        ),
        _external_code_not_blank("class"),
        _external_code_unique("class"),
    )

    def __repr__(self) -> str:
        return f"<Class(id={self.id}, name='{self.name}')>"


# 6b. Modelo "SchoolRoomType" (Tipo de Sala da escola)
class SchoolRoomType(Base):
    """School-owned room type. Exactly one active Normal type per school."""

    __tablename__ = "room_type"

    id: Mapped[int] = mapped_column(primary_key=True)

    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False
    )

    name: Mapped[str] = mapped_column(String(60), nullable=False)

    # The single Normal type; the partial unique index keeps it unique per school.
    is_normal: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Archiving only happens through removal; creating the same name restores it.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_room_type_org_id"),
        Index("ix_room_type_organization_id", "organization_id"),
        Index("uq_room_type_org_name", "organization_id", func.lower(name), unique=True),
        Index(
            "uq_room_type_org_normal",
            "organization_id",
            unique=True,
            postgresql_where=is_normal.is_(True),
        ),
    )

    def __repr__(self) -> str:
        return f"<SchoolRoomType(id={self.id}, name='{self.name}', is_normal={self.is_normal})>"


# 7. Modelo "Room" (Sala)
class Room(Base):
    __tablename__ = "room"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)

    # Adicionamos a capacidade (Lotação)
    capacity: Mapped[int] = mapped_column(Integer, default=30, nullable=False)

    # Removida da gestão atual mas preservada para referências históricas.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Code of the school's other system (eSchooling); optional, never blank.
    external_code: Mapped[str | None] = mapped_column(String(50), nullable=True)

    room_type_id: Mapped[int] = mapped_column(Integer, nullable=False)

    # Só de leitura; quem escreve é room_type_id e os leitores carregam-no em bloco.
    room_type: Mapped[SchoolRoomType] = relationship(viewonly=True)

    # Só de leitura: turmas ativas que têm esta sala como sala da turma.
    home_classes: Mapped[list[Class]] = relationship(
        viewonly=True,
        primaryjoin=lambda: and_(
            Room.id == foreign(Class.home_room_id),
            Room.organization_id == foreign(Class.organization_id),
            Class.is_archived.is_(False),
        ),
        order_by=lambda: Class.name,
    )

    # Edifício da sala (F3-D03). A chave composta mantém a sala na mesma escola.
    building_id: Mapped[int] = mapped_column(Integer, nullable=False)

    # Computers in the room; a subject that requires computers needs at least one.
    computers: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))

    # Courses this room prefers; none means no preference.
    course_links: Mapped[list["RoomCourse"]] = relationship(cascade="all, delete-orphan")

    # Chave Estrangeira: Liga a Sala à sua Organization
    organization_id: Mapped[int] = mapped_column(ForeignKey(FK_ORG_ID))

    # Relacionamento: Permite-nos fazer my_room.organization
    organization: Mapped["Organization"] = relationship(back_populates="rooms")

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "room_type_id"],
            ["room_type.organization_id", "room_type.id"],
            name="fk_room_room_type_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            name="fk_room_building_org",
            ondelete="RESTRICT",
        ),
        _external_code_not_blank("room"),
        _external_code_unique("room"),
        CheckConstraint("computers >= 0", name="ck_room_computers"),
    )

    @property
    def course_ids(self) -> list[int]:
        return sorted(link.course_id for link in self.course_links)

    def __repr__(self) -> str:
        return f"<Room(id={self.id}, name='{self.name}', room_type_id={self.room_type_id})>"


class RoomCourse(Base):
    """One course a room prefers; deleting the room or the course deletes the row."""

    __tablename__ = "room_course"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_room_course_organization")
    )
    room_id: Mapped[int] = mapped_column(Integer)
    course_id: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "room_id"],
            ["room.organization_id", "room.id"],
            ondelete="CASCADE",
            name="fk_room_course_room_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "course_id"],
            ["course.organization_id", "course.id"],
            ondelete="CASCADE",
            name="fk_room_course_course_org",
        ),
        UniqueConstraint("organization_id", "room_id", "course_id", name="uq_room_course"),
        Index("ix_room_course_course", "organization_id", "course_id"),
    )


# 8. Modelo "Subject" (Disciplina)
class Subject(Base):
    __tablename__ = "subject"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False)

    # Removida da gestão atual mas preservada para referências históricas.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Code of the school's other system (eSchooling); optional, never blank.
    external_code: Mapped[str | None] = mapped_column(String(50), nullable=True)

    room_type_id: Mapped[int] = mapped_column(Integer, nullable=False)

    # Só de leitura; quem escreve é room_type_id e os leitores carregam-no em bloco.
    room_type: Mapped[SchoolRoomType] = relationship(viewonly=True)

    modules: Mapped[list["Module"]] = relationship(
        back_populates="subject", cascade=CASCADE_ALL_DELETE
    )

    # Block rules in consecutive lesson periods (core.subject_blocks); null means no rule.
    is_technological: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    block_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_day_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    block_single_shift: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    is_concentrated: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    requires_computers: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    # Chave Estrangeira: Liga a Disciplina à sua Organization
    organization_id: Mapped[int] = mapped_column(ForeignKey(FK_ORG_ID))

    # Relacionamento: Permite-nos fazer my_subject.organization
    organization: Mapped["Organization"] = relationship(back_populates="subjects")

    # Relação N:M com Course - Define a Matriz Curricular
    courses: Mapped[list["Course"]] = relationship(
        secondary=course_subject_link, back_populates="subjects"
    )

    teachers: Mapped[list[Teacher]] = relationship(
        secondary=teacher_subject_link, back_populates="subjects"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "room_type_id"],
            ["room_type.organization_id", "room_type.id"],
            name="fk_subject_room_type_org",
        ),
        _external_code_not_blank("subject"),
        CheckConstraint("block_min BETWEEN 1 AND 12", name="ck_subject_block_min"),
        CheckConstraint("block_max BETWEEN 1 AND 12", name="ck_subject_block_max"),
        CheckConstraint("block_day_max BETWEEN 1 AND 12", name="ck_subject_block_day_max"),
        CheckConstraint(
            "block_min <= block_max AND block_max <= block_day_max AND block_min <= block_day_max",
            name="ck_subject_block_order",
        ),
    )

    def __repr__(self) -> str:
        return f"<Subject(id={self.id}, name='{self.name}')>"


# 9. Modelo "GridVersion" (Versão da Grelha Horária)
class GridVersion(Base):
    """Date-effective weekly-grid configuration owned by one organization."""

    __tablename__ = "grid_version"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    building_id: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    state: Mapped[GridVersionState] = mapped_column(
        SAEnum(
            GridVersionState,
            name="gridversionstate",
            native_enum=True,
            values_callable=lambda obj: [e.value for e in obj],
        ),
        nullable=False,
        default=GridVersionState.PENDING,
    )
    configuration_json: Mapped[dict | None] = mapped_column(JSONB, nullable=True)

    organization: Mapped["Organization"] = relationship()
    timeslots: Mapped[list["Timeslot"]] = relationship(
        back_populates="grid_version", overlaps="organization,timeslots"
    )

    __table_args__ = (
        UniqueConstraint("organization_id", "id", name="uq_grid_version_organization_id"),
        ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            name="fk_grid_version_building_org",
            ondelete="RESTRICT",
        ),
        Index("ix_grid_version_org_effective", "organization_id", "effective_date"),
        Index(
            "uq_grid_version_active_org_building",
            "organization_id",
            "building_id",
            "effective_date",
            unique=True,
            postgresql_where=text("state = 'ACTIVE'"),
        ),
        Index(
            "uq_grid_version_pending_org_building",
            "organization_id",
            "building_id",
            unique=True,
            postgresql_where=text("state = 'PENDING'"),
        ),
    )

    def __repr__(self) -> str:
        return f"<GridVersion(id={self.id}, effective={self.effective_date}, state='{self.state}')>"


# 10. Modelo "Timeslot" (Bloco Horário)
class Timeslot(Base):
    __tablename__ = "timeslot"

    id: Mapped[int] = mapped_column(primary_key=True)

    # 0=Segunda, 1=Terça, ..., 6=Domingo
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)
    start_time: Mapped[time] = mapped_column(Time, nullable=False)
    end_time: Mapped[time] = mapped_column(Time, nullable=False)

    # Chave Estrangeira: Liga o Bloco Horário à sua Organization
    # Isto confirma a nossa decisão: cada escola define os seus próprios blocos
    organization_id: Mapped[int] = mapped_column(ForeignKey(FK_ORG_ID))

    # Versão da grelha a que este bloco pertence (FK composta com a organização)
    grid_version_id: Mapped[int | None] = mapped_column(nullable=True, index=True)

    # Relacionamento: Permite-nos fazer my_timeslot.organization
    organization: Mapped["Organization"] = relationship(back_populates="timeslots")
    grid_version: Mapped["GridVersion | None"] = relationship(
        back_populates="timeslots", overlaps="organization,timeslots"
    )

    # Garante que não há blocos duplicados na mesma versão da grelha
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "grid_version_id",
            "day_of_week",
            "start_time",
            name="uq_timeslot_grid_version",
        ),
        ForeignKeyConstraint(
            ["organization_id", "grid_version_id"],
            ["grid_version.organization_id", "grid_version.id"],
            name="fk_timeslot_grid_version_tenant_scoped",
            ondelete="RESTRICT",
        ),
    )

    def __repr__(self) -> str:
        return f"<Timeslot(id={self.id}, day={self.day_of_week}, start='{self.start_time}')>"


class Constraint(Base):
    __tablename__ = "constraint"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), index=True
    )
    rule_type: Mapped[ConstraintType] = mapped_column(SAEnum(ConstraintType), nullable=False)
    class_id: Mapped[int | None] = mapped_column(ForeignKey(FK_CLASS_ID), nullable=True)
    subject_id: Mapped[int | None] = mapped_column(ForeignKey(FK_SUBJECT_ID), nullable=True)
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey(FK_TEACHER_ID), nullable=True)
    room_id: Mapped[int | None] = mapped_column(ForeignKey(FK_ROOM_ID), nullable=True)
    timeslot_id: Mapped[int | None] = mapped_column(ForeignKey(FK_TIMESLOT_ID), nullable=True)
    constraint_date: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    day_of_week: Mapped[int | None] = mapped_column(Integer, nullable=True)

    organization: Mapped["Organization"] = relationship()

    @property
    def rule_payload(self) -> dict:
        values = {
            "class_id": self.class_id,
            "subject_id": self.subject_id,
            "teacher_id": self.teacher_id,
            "room_id": self.room_id,
            "timeslot_id": self.timeslot_id,
            "date": self.constraint_date,
            "day_of_week": self.day_of_week,
        }
        return {key: value for key, value in values.items() if value is not None}

    __table_args__ = (
        CheckConstraint(
            "day_of_week IS NULL OR day_of_week BETWEEN 0 AND 6", name="ck_constraint_day"
        ),
        CheckConstraint(
            "(rule_type = 'specific_room' AND class_id IS NOT NULL AND subject_id IS NOT NULL "
            "AND room_id IS NOT NULL AND teacher_id IS NULL AND timeslot_id IS NULL "
            "AND constraint_date IS NULL AND day_of_week IS NULL) OR "
            "(rule_type = 'lock_time' AND class_id IS NOT NULL AND subject_id IS NOT NULL "
            "AND timeslot_id IS NOT NULL AND teacher_id IS NULL AND room_id IS NULL "
            "AND constraint_date IS NULL AND day_of_week IS NULL) OR "
            "(rule_type = 'teacher_preferred' AND teacher_id IS NOT NULL AND timeslot_id IS NOT NULL "
            "AND class_id IS NULL AND subject_id IS NULL AND room_id IS NULL "
            "AND constraint_date IS NULL AND day_of_week IS NULL) OR "
            "(rule_type = 'teacher_unavailable' AND teacher_id IS NOT NULL "
            "AND class_id IS NULL AND subject_id IS NULL AND room_id IS NULL "
            "AND ((timeslot_id IS NOT NULL AND constraint_date IS NULL AND day_of_week IS NULL) OR "
            "(timeslot_id IS NULL AND constraint_date IS NOT NULL AND day_of_week IS NULL) OR "
            "(timeslot_id IS NULL AND constraint_date IS NULL AND day_of_week IS NOT NULL) OR "
            "(timeslot_id IS NOT NULL AND constraint_date IS NOT NULL AND day_of_week IS NULL)))",
            name="ck_constraint_typed_shape",
        ),
    )

    def __repr__(self) -> str:
        return f"<Constraint(id={self.id}, type='{self.rule_type}')>"


class OrganizationSettings(Base):
    """Configurações da escola (única por organização)."""

    __tablename__ = "organization_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), unique=True, index=True
    )
    school_start_date: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    school_hard_end_date: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    repair_stability_window_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schedule_priorities: Mapped[dict[str, int] | None] = mapped_column(JSONB, nullable=True)
    automatic_holidays_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    public_timetable_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    public_timetable_token: Mapped[str | None] = mapped_column(
        String(32), nullable=True, unique=True
    )
    lesson_logs_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    lesson_approval_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    __table_args__ = (
        CheckConstraint(
            "lesson_logs_enabled OR NOT lesson_approval_enabled",
            name="ck_org_settings_logs_off_approval_off",
        ),
    )

    organization: Mapped["Organization"] = relationship(back_populates="settings")

    def __repr__(self) -> str:
        return f"<OrganizationSettings(organization_id={self.organization_id})>"


class SchedulerSchoolYear(Base):
    """Stable tenant-scoped identity for one scheduler school year."""

    __tablename__ = "scheduler_school_year"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    label: Mapped[str] = mapped_column(String(20), nullable=False)
    start_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    preferred_end_date: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    hard_end_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Europe/Lisbon")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        UniqueConstraint("id", "organization_id", name="uq_scheduler_school_year_id_org"),
        UniqueConstraint("organization_id", "label", name="uq_scheduler_school_year_org_label"),
        CheckConstraint("hard_end_date >= start_date", name="ck_scheduler_school_year_date_order"),
        CheckConstraint(
            "preferred_end_date IS NULL OR "
            "(start_date <= preferred_end_date AND preferred_end_date <= hard_end_date)",
            name="ck_scheduler_school_year_preferred_order",
        ),
        Index(
            "uq_scheduler_school_year_active_org",
            "organization_id",
            unique=True,
            postgresql_where=(is_active.is_(True)),
        ),
    )


class SchedulerSchoolYearState(Base):
    """Publication lifecycle state for one tenant and school year."""

    __tablename__ = "scheduler_school_year_state"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    school_year_id: Mapped[int] = mapped_column(
        nullable=False,
        index=True,
    )
    school_year_publication_state: Mapped[SchoolYearPublicationState] = mapped_column(
        SAEnum(SchoolYearPublicationState),
        nullable=False,
        default=SchoolYearPublicationState.UNPUBLISHED,
    )
    active_schedule_version_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    scheduler_state_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    input_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    planning_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    last_completed_planning_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_successful_generation_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    approved_scheduler_state_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reset_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL),
        nullable=True,
    )
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["school_year_id", "organization_id"],
            ["scheduler_school_year.id", "scheduler_school_year.organization_id"],
            name="fk_scheduler_school_year_state_year_scope",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "school_year_id",
            name="uq_scheduler_school_year_state_org_year",
        ),
        CheckConstraint(
            "scheduler_state_version >= 0",
            name="ck_scheduler_school_year_state_version_nonnegative",
        ),
        CheckConstraint(
            "input_revision >= 0", name="ck_scheduler_state_input_revision_nonnegative"
        ),
        CheckConstraint(
            "planning_revision >= 0", name="ck_scheduler_state_planning_revision_nonnegative"
        ),
        CheckConstraint(
            "last_completed_planning_revision IS NULL OR last_completed_planning_revision >= 0",
            name="ck_scheduler_state_completed_revision_nonnegative",
        ),
        CheckConstraint(
            "lock_version >= 0",
            name="ck_scheduler_school_year_state_lock_version_nonnegative",
        ),
        CheckConstraint(
            "school_year_publication_state <> 'PUBLISHED' OR active_schedule_version_id IS NOT NULL",
            name="ck_scheduler_school_year_state_published_has_version",
        ),
    )


class SchedulerStateVersionEvent(Base):
    """Append-only audit event explaining a scheduler state version decision."""

    __tablename__ = "scheduler_state_version_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(nullable=False, index=True)
    school_year_id: Mapped[int] = mapped_column(nullable=False, index=True)
    version_before: Mapped[int] = mapped_column(Integer, nullable=False)
    version_after: Mapped[int] = mapped_column(Integer, nullable=False)
    entity_type: Mapped[str] = mapped_column(String(80), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    operation: Mapped[SchedulerStateChangeOperation] = mapped_column(
        SAEnum(SchedulerStateChangeOperation), nullable=False
    )
    change_scope: Mapped[SchedulerStateChangeScope] = mapped_column(
        SAEnum(SchedulerStateChangeScope), nullable=False
    )
    changed_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    before_metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after_metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    metadata_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "school_year_id"],
            [
                "scheduler_school_year_state.organization_id",
                "scheduler_school_year_state.school_year_id",
            ],
            name="fk_scheduler_state_version_events_state_scope",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "version_before >= 0 AND version_after >= 0",
            name="ck_scheduler_state_version_events_versions_nonnegative",
        ),
        CheckConstraint(
            "(change_scope = 'FUTURE_IMPACTING' AND version_after = version_before + 1) OR "
            "(change_scope <> 'FUTURE_IMPACTING' AND version_after = version_before)",
            name="ck_scheduler_state_version_events_increment",
        ),
        CheckConstraint(
            "length(trim(entity_type)) > 0",
            name="ck_scheduler_state_version_events_entity_type_nonempty",
        ),
        Index(
            "uq_scheduler_state_version_events_increment",
            "organization_id",
            "school_year_id",
            "version_after",
            unique=True,
            postgresql_where=(change_scope == SchedulerStateChangeScope.FUTURE_IMPACTING),
        ),
    )


class OrganizationGridSettings(Base):
    """Configurações da grelha horária da organização."""

    __tablename__ = "organization_grid_settings"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), unique=True, index=True
    )
    lunch_window_start: Mapped[time | None] = mapped_column(Time, nullable=True)
    lunch_window_end: Mapped[time | None] = mapped_column(Time, nullable=True)
    lunch_min_duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    travel_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=30, server_default=text("30")
    )
    role_weeks_per_year: Mapped[int] = mapped_column(
        Integer, nullable=False, default=40, server_default=text("40")
    )
    role_margin_percent: Mapped[int] = mapped_column(
        Integer, nullable=False, default=50, server_default=text("50")
    )
    # Null means no limit.
    class_max_day_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    class_max_week_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    short_day_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    short_day_single_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=180, server_default=text("180")
    )
    short_day_each_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=120, server_default=text("120")
    )
    short_day_with_group_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=180, server_default=text("180")
    )

    organization: Mapped["Organization"] = relationship(back_populates="grid_settings")

    __table_args__ = (
        CheckConstraint("travel_minutes >= 0", name="ck_organization_grid_settings_travel_minutes"),
        CheckConstraint(
            "role_weeks_per_year > 0",
            name="ck_organization_grid_settings_role_weeks_per_year",
        ),
        CheckConstraint(
            "role_margin_percent >= 0 AND role_margin_percent <= 100",
            name="ck_organization_grid_settings_role_margin_percent",
        ),
        *(
            CheckConstraint(f"{column} > 0", name=f"ck_organization_grid_settings_{column}")
            for column in (
                "class_max_day_minutes",
                "class_max_week_minutes",
                "short_day_single_minutes",
                "short_day_each_minutes",
                "short_day_with_group_minutes",
            )
        ),
    )

    def __repr__(self) -> str:
        return f"<OrganizationGridSettings(organization_id={self.organization_id})>"


class BuildingLunchTurn(Base):
    """A lunch turn of one building. A building has at most two, never overlapping."""

    __tablename__ = "building_lunch_turn"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_building_lunch_turn_organization")
    )
    building_id: Mapped[int] = mapped_column(Integer)
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "building_id"],
            ["school_building.organization_id", "school_building.id"],
            ondelete="CASCADE",
            name="fk_building_lunch_turn_building_org",
        ),
        UniqueConstraint(
            "organization_id", "building_id", "start_time", name="uq_building_lunch_turn_start"
        ),
        CheckConstraint("start_time < end_time", name="ck_building_lunch_turn_range"),
    )


class SchoolCalendarEvent(Base):
    """Pausas letivas e feriados (hard constraint para o solver).
    source=AUTO: importado via package holidays Python.
    source=MANUAL: adicionado pelo diretor.
    """

    __tablename__ = "school_calendar_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), index=True
    )
    school_year_start_year: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    start_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    end_date: Mapped[date_type] = mapped_column(Date, nullable=False)
    event_type: Mapped[CalendarEventType] = mapped_column(SAEnum(CalendarEventType), nullable=False)
    source: Mapped[CalendarEventSource] = mapped_column(
        SAEnum(CalendarEventSource), nullable=False, default=CalendarEventSource.manual
    )

    organization: Mapped["Organization"] = relationship(back_populates="calendar_events")
    class_links: Mapped[list["SchoolCalendarEventClass"]] = relationship(
        back_populates="calendar_event",
        cascade=CASCADE_ALL_DELETE,
        lazy="selectin",
    )

    @property
    def class_ids(self) -> list[int]:
        # Never trigger a lazy load: callers outside a greenlet may not await it.
        links = self.__dict__.get("class_links")
        if links is None:
            return []
        return sorted(link.class_id for link in links)

    @classmethod
    def applies_to_school_year(cls, school_year_start_year: int):
        """Events without a school year apply to every year; others only to their own."""
        return or_(
            cls.school_year_start_year.is_(None),
            cls.school_year_start_year == school_year_start_year,
        )

    def __repr__(self) -> str:
        return f"<SchoolCalendarEvent(id={self.id}, name='{self.name}', date='{self.start_date}')>"


class SchoolCalendarEventClass(Base):
    """Turmas abrangidas por um evento do calendário (fluxo de estágio)."""

    __tablename__ = "school_calendar_event_class"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    calendar_event_id: Mapped[int] = mapped_column(nullable=False, index=True)
    class_id: Mapped[int] = mapped_column(nullable=False, index=True)

    calendar_event: Mapped["SchoolCalendarEvent"] = relationship(back_populates="class_links")
    class_: Mapped["Class"] = relationship(viewonly=True, overlaps="calendar_event,class_links")

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "calendar_event_id"],
            ["school_calendar_event.organization_id", "school_calendar_event.id"],
            name="fk_school_calendar_event_class_event_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", FK_CLASS_ID],
            name="fk_school_calendar_event_class_class_scope",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id",
            "calendar_event_id",
            "class_id",
            name="uq_school_calendar_event_class",
        ),
    )

    def __repr__(self) -> str:
        return (
            f"<SchoolCalendarEventClass(event_id={self.calendar_event_id}, "
            f"class_id={self.class_id})>"
        )


# -- SUBSTITUIÇÕES --
class LessonOccurrence(Base):
    """Immutable operational record for one published schedule block."""

    __tablename__ = "lesson_occurrence"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), index=True
    )

    # Data em que deveria ter ocorrido
    date: Mapped[date_type] = mapped_column(Date, nullable=False, index=True)

    # Contexto imutável de turma/disciplina (preservado mesmo se schedule_output for NULL)
    class_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_CLASS_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    subject_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_SUBJECT_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )

    # Decisao final. NULL significa ocorrencia aberta/pendente.
    status: Mapped[LessonOccurrenceStatus | None] = mapped_column(
        SAEnum(LessonOccurrenceStatus), nullable=True
    )

    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    creation_source: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(250), nullable=True)

    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    revoked_reason: Mapped[str | None] = mapped_column(String(250), nullable=True)

    planned_timeslot_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_TIMESLOT_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    planned_room_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_ROOM_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    planned_generation_id: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Horas planeadas do bloco (preservadas mesmo se o slot for removido)
    planned_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Substituição (preenchido quando status=SUBSTITUTED)
    substitute_teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_TEACHER_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    substitute_subject_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_SUBJECT_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )

    # Docente previsto e docente que efetivamente executou
    planned_teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_TEACHER_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    executed_teacher_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_TEACHER_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )

    # Módulo planeado e módulo efetivamente executado
    planned_module_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MODULE_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    executed_module_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MODULE_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )

    # Horas efetivamente dadas na execução (0.0 quando GAP)
    given_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    @property
    def planned_hours(self) -> float:
        return self.planned_minutes / 60

    @planned_hours.setter
    def planned_hours(self, value: float) -> None:
        self.planned_minutes = int(round(value * 60))

    @property
    def hours_given(self) -> float:
        return self.given_minutes / 60

    @hours_given.setter
    def hours_given(self, value: float) -> None:
        self.given_minutes = int(round(value * 60))

    # Quem decidiu e quando decidiu o estado final
    decided_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Auditoria
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=True,
    )

    # Relacionamentos
    organization: Mapped["Organization"] = relationship()
    class_: Mapped[Optional["Class"]] = relationship(foreign_keys=[class_id])
    subject: Mapped[Optional["Subject"]] = relationship(foreign_keys=[subject_id])
    substitute_teacher: Mapped[Optional["Teacher"]] = relationship(
        foreign_keys=[substitute_teacher_id]
    )
    substitute_subject: Mapped[Optional["Subject"]] = relationship(
        foreign_keys=[substitute_subject_id]
    )
    planned_teacher: Mapped[Optional["Teacher"]] = relationship(foreign_keys=[planned_teacher_id])
    executed_teacher: Mapped[Optional["Teacher"]] = relationship(foreign_keys=[executed_teacher_id])
    planned_module: Mapped[Optional["Module"]] = relationship(foreign_keys=[planned_module_id])
    executed_module: Mapped[Optional["Module"]] = relationship(foreign_keys=[executed_module_id])
    decided_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship(
        foreign_keys=[decided_by_membership_id]
    )
    created_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship(
        foreign_keys=[created_by_membership_id]
    )
    revoked_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship(
        foreign_keys=[revoked_by_membership_id]
    )
    planned_timeslot: Mapped[Optional["Timeslot"]] = relationship(
        foreign_keys=[planned_timeslot_id]
    )
    planned_room: Mapped[Optional["Room"]] = relationship(foreign_keys=[planned_room_id])

    # Uma ocorrência por slot planeado (evita duplicados do cron)
    __table_args__ = (
        UniqueConstraint(
            "id",
            "organization_id",
            "revision",
            name="uq_lesson_occurrence_id_org_revision",
        ),
        Index("ix_lesson_occurrence_org_active_date", "organization_id", "is_active", "date"),
        CheckConstraint("planned_minutes >= 0", name="ck_occurrence_planned_minutes"),
        CheckConstraint("given_minutes >= 0", name="ck_occurrence_given_minutes"),
    )

    def __repr__(self) -> str:
        return f"<LessonOccurrence(id={self.id}, date='{self.date}', status='{self.status}')>"


class OperationalScheduleBlock(Base):
    """Bloco operacional derivado de uma ocorrencia, separado do horario curricular."""

    __tablename__ = "operational_schedule_block"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    source_occurrence_id: Mapped[int | None] = mapped_column(
        ForeignKey("lesson_occurrence.id", ondelete="CASCADE"), nullable=True, index=True
    )
    source_occurrence_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    origin_kind: Mapped[OperationalBlockOrigin] = mapped_column(
        SAEnum(OperationalBlockOrigin),
        nullable=False,
        default=OperationalBlockOrigin.V1,
        server_default=OperationalBlockOrigin.V1.value,
    )
    source_v1_lesson_log_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    substitute_curricular_assignment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    date: Mapped[date_type] = mapped_column(Date, nullable=False, index=True)
    timeslot_id: Mapped[int] = mapped_column(ForeignKey(FK_TIMESLOT_ID), nullable=False, index=True)
    room_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_ROOM_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    class_id: Mapped[int] = mapped_column(ForeignKey(FK_CLASS_ID), nullable=False, index=True)
    teacher_id: Mapped[int] = mapped_column(ForeignKey(FK_TEACHER_ID), nullable=False, index=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey(FK_SUBJECT_ID), nullable=False, index=True)
    module_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MODULE_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    status: Mapped[OperationalBlockStatus] = mapped_column(
        SAEnum(OperationalBlockStatus), nullable=False, default=OperationalBlockStatus.ACTIVE
    )
    execution_status: Mapped[OperationalBlockExecutionStatus] = mapped_column(
        SAEnum(OperationalBlockExecutionStatus),
        nullable=False,
        default=OperationalBlockExecutionStatus.PENDING_LOG,
    )
    created_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    organization: Mapped["Organization"] = relationship()
    source_occurrence: Mapped["LessonOccurrence"] = relationship()
    timeslot: Mapped["Timeslot"] = relationship()
    room: Mapped[Optional["Room"]] = relationship()
    class_: Mapped["Class"] = relationship()
    teacher: Mapped["Teacher"] = relationship()
    subject: Mapped["Subject"] = relationship()
    module: Mapped[Optional["Module"]] = relationship()
    created_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship()

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "source_v1_lesson_log_id"],
            ["scheduler_lesson_log_v1.organization_id", "scheduler_lesson_log_v1.id"],
            name="fk_operational_block_v1_log_org",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["organization_id", "substitute_curricular_assignment_id"],
            ["curricular_assignment.organization_id", "curricular_assignment.id"],
            name="fk_operational_block_substitute_assignment_org",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "origin_kind = 'V1' AND source_v1_lesson_log_id IS NOT NULL "
            "AND substitute_curricular_assignment_id IS NOT NULL AND source_occurrence_id IS NULL",
            name="ck_operational_block_v1_origin",
        ),
        CheckConstraint(
            "source_occurrence_revision > 0",
            name="ck_operational_block_revision_positive",
        ),
        Index(
            "ix_operational_block_org_teacher_date_slot",
            "organization_id",
            "teacher_id",
            "date",
            "timeslot_id",
        ),
        Index("ix_operational_block_org_class_date", "organization_id", "class_id", "date"),
        Index(
            "uq_operational_block_active_v1",
            "organization_id",
            "source_v1_lesson_log_id",
            "source_occurrence_revision",
            unique=True,
            postgresql_where=text("status = 'ACTIVE' AND origin_kind = 'V1'"),
        ),
    )


@event.listens_for(LessonOccurrence, "before_delete")
def _prevent_lesson_occurrence_delete(mapper, connection, target) -> None:
    raise ValueError("LessonOccurrence é histórico imutável e não pode ser removida")


class LessonLog(Base):
    """Execution log for either a published or operational block."""

    __tablename__ = "lesson_log"

    id: Mapped[int] = mapped_column(primary_key=True)

    # Tenant isolation — obrigatório em todas as tabelas
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )

    # Estado de execução da aula
    operational_block_id: Mapped[int] = mapped_column(
        ForeignKey("operational_schedule_block.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )

    status: Mapped[LessonLogStatus] = mapped_column(
        SAEnum(LessonLogStatus), nullable=False, default=LessonLogStatus.PENDING
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Conteúdo pedagógico (ambos opcionais)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # Sumário da aula
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)  # Notas livres

    # Auditoria — quem registou e quando
    logged_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    logged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Aula contada pelo Cronos, sem registo de professor (escola sem sumários).
    counted_automatically: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    # Revisão do administrador
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    # Relacionamentos
    organization: Mapped["Organization"] = relationship()
    operational_block: Mapped[Optional["OperationalScheduleBlock"]] = relationship()
    logged_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship(
        foreign_keys=[logged_by_membership_id]
    )

    def __repr__(self) -> str:
        return (
            f"<LessonLog(id={self.id}, operational_block_id={self.operational_block_id}, "
            f"status='{self.status}')>"
        )


# --- ENSINO PROFISSIONAL / MODULAR ---


class Course(Base):
    """Ex: Técnico de Gestão e Programação de Sistemas Informáticos"""

    __tablename__ = "course"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    abbreviation: Mapped[str] = mapped_column(String(10), nullable=False)

    # Removido da gestão atual mas preservado para referências históricas.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    # Diretor de curso (F3-D38). Nulo quando não definido ou quando o professor é apagado.
    director_teacher_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    organization_id: Mapped[int] = mapped_column(ForeignKey(FK_ORG_ID))

    organization: Mapped["Organization"] = relationship(back_populates="courses")
    classes: Mapped[list["Class"]] = relationship(back_populates="course")

    subjects: Mapped[list["Subject"]] = relationship(
        secondary=course_subject_link, back_populates="courses"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "director_teacher_id"],
            ["teacher.organization_id", FK_TEACHER_ID],
            name="fk_course_director_teacher_org",
            ondelete="SET NULL (director_teacher_id)",
        ),
        Index(
            "uq_course_active_org_abbreviation",
            "organization_id",
            "abbreviation",
            unique=True,
            postgresql_where=is_archived.is_(False),
        ),
    )

    @property
    def subject_ids(self) -> list[int]:
        """
        Propriedade virtual que o Pydantic lê automaticamente
        devido ao 'from_attributes=True' no schema.
        """
        return [s.id for s in self.subjects]

    def __repr__(self) -> str:
        return f"<Course(id={self.id}, name='{self.name}')>"


class Module(Base):
    """Ex: UFCD 0789 - Fundamentos de Programação (50h)"""

    __tablename__ = "module"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    code: Mapped[str | None] = mapped_column(String(50), nullable=True)  # Ex: "0789"
    required_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    order: Mapped[int] = mapped_column(
        Integer, nullable=False
    )  # Sequência no currículo (1, 2, 3...)

    # Um módulo pertence a uma disciplina macro (ex: pertence a "Programação")
    subject_id: Mapped[int] = mapped_column(ForeignKey(FK_SUBJECT_ID))
    subject: Mapped["Subject"] = relationship(back_populates="modules")

    # Garante ordem única por disciplina
    __table_args__ = (
        UniqueConstraint(
            "organization_id", "subject_id", "order", name="uq_module_order_per_subject"
        ),
        CheckConstraint("required_minutes > 0", name="ck_module_required_minutes"),
        CheckConstraint('"order" >= 0', name="ck_module_order_nonnegative"),
    )

    @property
    def hours_total(self) -> float:
        return self.required_minutes / 60

    @hours_total.setter
    def hours_total(self, value: float) -> None:
        self.required_minutes = int(round(value * 60))

    def __repr__(self) -> str:
        return f"<Module(id={self.id}, code='{self.code}', hours={self.hours_total})>"


class ProgressLedgerEntry(Base):
    """Ledger idempotente dos deltas aplicados a progresso/divida curricular."""

    __tablename__ = "progress_ledger_entry"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    source_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    source_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    source_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    class_id: Mapped[int] = mapped_column(ForeignKey(FK_CLASS_ID), nullable=False, index=True)
    module_id: Mapped[int] = mapped_column(ForeignKey(FK_MODULE_ID), nullable=False, index=True)
    completed_minutes_delta: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    debt_minutes_delta: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    idempotency_key: Mapped[str] = mapped_column(
        String(160), nullable=False, unique=True, index=True
    )
    created_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    reverses_ledger_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey("progress_ledger_entry.id", ondelete=ON_DELETE_SET_NULL),
        nullable=True,
    )

    organization: Mapped["Organization"] = relationship()
    class_: Mapped["Class"] = relationship()
    module: Mapped["Module"] = relationship()
    created_by_membership: Mapped[Optional["OrganizationMembership"]] = relationship()
    reverses_ledger_entry: Mapped[Optional["ProgressLedgerEntry"]] = relationship(remote_side=[id])

    __table_args__ = (
        Index("ix_progress_ledger_org_source", "organization_id", "source_type", "source_id"),
        CheckConstraint(
            "completed_minutes_delta <> 0 OR debt_minutes_delta <> 0",
            name="ck_progress_ledger_nonzero_delta",
        ),
    )


class SchoolImport(Base):
    """Record of one school plan workbook that was loaded (kept for audit, never edited)."""

    __tablename__ = "school_import"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    totals: Mapped[dict] = mapped_column(JSONB, nullable=False)
    school_year_start_year: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_membership_id: Mapped[int | None] = mapped_column(
        ForeignKey(FK_MEMBERSHIP_ID, ondelete=ON_DELETE_SET_NULL), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class StudentGroup(Base):
    """Students of several classes taught together by one teacher in one room.

    Only the number of students is stored. A linked subject makes the linked
    classes have it at the same time.
    """

    __tablename__ = "student_group"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_student_group_organization"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    teacher_id: Mapped[int] = mapped_column(Integer, nullable=False)
    room_id: Mapped[int] = mapped_column(Integer, nullable=False)
    subject_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weekly_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    lessons_per_day: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    starts_on: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    ends_on: Mapped[date_type | None] = mapped_column(Date, nullable=True)
    # How many classes the group was given; fewer rows means one was deleted.
    class_count: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_membership_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    classes: Mapped[list["StudentGroupClass"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="StudentGroupClass.id"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "teacher_id"],
            ["teacher.organization_id", FK_TEACHER_ID],
            name="fk_student_group_teacher_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "room_id"],
            ["room.organization_id", FK_ROOM_ID],
            name="fk_student_group_room_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "subject_id"],
            ["subject.organization_id", FK_SUBJECT_ID],
            name="fk_student_group_subject_org",
        ),
        ForeignKeyConstraint(
            ["organization_id", "created_by_membership_id"],
            ["organization_membership.organization_id", FK_MEMBERSHIP_ID],
            name="fk_student_group_created_by_membership_id_org",
            ondelete="SET NULL (created_by_membership_id)",
        ),
        UniqueConstraint("organization_id", "id", name="uq_student_group_org_id"),
        Index("uq_student_group_org_name", "organization_id", func.lower(name), unique=True),
        Index("ix_student_group_teacher_id", "organization_id", "teacher_id"),
        Index("ix_student_group_room_id", "organization_id", "room_id"),
        Index("ix_student_group_subject_id", "organization_id", "subject_id"),
        CheckConstraint("length(trim(name)) > 0", name="ck_student_group_name"),
        CheckConstraint(
            "weekly_minutes > 0 AND weekly_minutes <= 2400",
            name="ck_student_group_weekly_minutes",
        ),
        CheckConstraint("lessons_per_day IN (1, 2)", name="ck_student_group_lessons_per_day"),
        CheckConstraint("ends_on >= starts_on", name="ck_student_group_date_range"),
        CheckConstraint("class_count >= 0", name="ck_student_group_class_count"),
    )


class StudentGroupClass(Base):
    """How many students of one class are in a group; deleted with the class."""

    __tablename__ = "student_group_class"

    id: Mapped[int] = mapped_column(primary_key=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey(FK_ORG_ID, ondelete="CASCADE", name="fk_student_group_class_organization"),
        nullable=False,
    )
    group_id: Mapped[int] = mapped_column(Integer, nullable=False)
    class_id: Mapped[int] = mapped_column(Integer, nullable=False)
    student_count: Mapped[int] = mapped_column(Integer, nullable=False)
    linked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["organization_id", "group_id"],
            ["student_group.organization_id", "student_group.id"],
            name="fk_student_group_class_group_org",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["organization_id", "class_id"],
            ["class.organization_id", FK_CLASS_ID],
            name="fk_student_group_class_class_org",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "organization_id", "group_id", "class_id", name="uq_student_group_class_class"
        ),
        Index("ix_student_group_class_class_id", "organization_id", "class_id"),
        CheckConstraint(
            "student_count >= 1 AND student_count <= 100",
            name="ck_student_group_class_student_count",
        ),
    )


# Register the replacement curricular tables in the shared Alembic metadata.
from app.scheduler.infrastructure import models as scheduler_v1_models  # noqa: E402,F401
