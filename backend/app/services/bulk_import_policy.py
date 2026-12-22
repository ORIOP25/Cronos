"""Pure contracts, parsing and validation for administrative CSV imports."""

from __future__ import annotations

import base64
import csv
import io
import re
import unicodedata
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import time
from decimal import Decimal
from email.utils import parseaddr
from typing import Literal

from app.core.subject_blocks import (
    BLOCK_ERROR_MESSAGES,
    BLOCK_FIELDS,
    TECHNOLOGICAL_BLOCK_DEFAULT,
    block_error_code,
)
from app.scheduler.domain.availability_marks import ADDITIONAL_SCORE, LESSONS_SCORE, ROLES_SCORE

MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_LINES = 5_000
TEACHER_NAME_HEADER = "Nome do professor"
TEACHER_EMAIL_HEADER = "Email do professor"
SUBJECT_NAME_HEADER = "Nome da disciplina"
COURSE_ABBREVIATION_HEADER = "Sigla do curso"
CLASS_NAME_HEADER = "Nome da turma"
EXAMPLE_SUBJECT = "Disciplina de Exemplo"
NO_DATA_MESSAGE = "Selecione um ficheiro com pelo menos uma linha real."
FIELD_REQUIRED_MESSAGE = "Campo obrigatório."
CLASS_AVAILABILITY = "class_availability"
TEACHER_AVAILABILITY = "teacher_availability"
TEACHER_PRESENCE = "teacher_presence"
TEACHER_PRESENCE_FILENAME = "Cronos_PresencaProfessores_Template.csv"
TEACHER_PRESENCE_HEADERS = (
    TEACHER_NAME_HEADER,
    TEACHER_EMAIL_HEADER,
    "Hora de almoço",
    "Mínimo de horas por presença",
    "Furo máximo (horas)",
)
TEACHER_PRESENCE_FIELDS = ("name", "email", "lunch", "minimum_hours", "max_gap_hours")
OPENING_HOURS = "opening_hours"
MAX_OPENING_HOURS = 100_000
OPENING_HOURS_FILENAME = "Cronos_HorasJaDadas_Template.csv"
OPENING_HOURS_HEADERS = (
    COURSE_ABBREVIATION_HEADER,
    CLASS_NAME_HEADER,
    SUBJECT_NAME_HEADER,
    "Ordem do módulo",
    "Código do módulo",
    "Nome do módulo",
    TEACHER_NAME_HEADER,
    "Horas do módulo",
    "Horas já dadas",
)
OPENING_HOURS_FIELDS = (
    "course_abbreviation",
    "class_name",
    "subject_name",
    "module_order",
    "module_code",
    "module_name",
    "teacher_name",
    "module_hours",
    "hours_given",
)
IMPORT_RESOURCES = (
    "rooms",
    "subjects",
    "courses",
    "teachers",
    "assignments",
    CLASS_AVAILABILITY,
    TEACHER_AVAILABILITY,
    TEACHER_PRESENCE,
    OPENING_HOURS,
)
IssueSeverity = Literal["error", "warning"]


@dataclass(frozen=True)
class TemplateDefinition:
    headers: tuple[str, ...]
    fields: tuple[str, ...]
    example: tuple[str, ...]
    filename: str
    # Columns a file may leave out; present ones follow the fixed columns in any order.
    optional: tuple[tuple[str, str], ...] = ()


TEMPLATE_DEFINITIONS = {
    "rooms": TemplateDefinition(
        ("Nome da sala", "Tipo de sala", "Capacidade"),
        ("name", "type", "capacity"),
        ("Sala de Exemplo", "Normal", "30"),
        "Cronos_Salas_Template.csv",
        optional=(("Computadores", "computers"), ("Cursos", "courses")),
    ),
    "subjects": TemplateDefinition(
        (
            SUBJECT_NAME_HEADER,
            "Tipo de sala",
            "Nome do módulo",
            "Código do módulo",
            "Horas do módulo",
            "Ordem do módulo",
        ),
        (
            "name",
            "required_room_type",
            "module_name",
            "module_code",
            "module_hours",
            "module_order",
        ),
        (EXAMPLE_SUBJECT, "Normal", "Módulo de Exemplo", "MOD-EXEMPLO", "30", "1"),
        "Cronos_DisciplinasEModulos_Template.csv",
        optional=(
            ("Tecnológica", "is_technological"),
            ("Mínimo de tempos seguidos", "block_min"),
            ("Máximo de tempos seguidos", "block_max"),
            ("Máximo de tempos por dia", "block_day_max"),
            ("Um só turno", "block_single_shift"),
            ("Concentrada", "is_concentrated"),
            ("Precisa de computadores", "requires_computers"),
        ),
    ),
    "courses": TemplateDefinition(
        (
            COURSE_ABBREVIATION_HEADER,
            "Nome do curso",
            CLASS_NAME_HEADER,
            "Ano escolar",
            "Ano de início",
            "Ano de fim",
            "Número de alunos",
            "Sala da turma",
        ),
        (
            "abbreviation",
            "name",
            "class_name",
            "grade_level",
            "start_year",
            "end_year",
            "size",
            "home_room",
        ),
        ("EXEMPLO", "Curso de Exemplo", "Turma de Exemplo", "10", "2025", "2028", "25", ""),
        "Cronos_CursosETurmas_Template.csv",
    ),
    "teachers": TemplateDefinition(
        (TEACHER_NAME_HEADER, TEACHER_EMAIL_HEADER, SUBJECT_NAME_HEADER),
        ("name", "email", "competency_subject"),
        ("Professor de Exemplo", "professor.exemplo@example.invalid", EXAMPLE_SUBJECT),
        "Cronos_ProfessoresECompetencias_Template.csv",
    ),
    "assignments": TemplateDefinition(
        (COURSE_ABBREVIATION_HEADER, CLASS_NAME_HEADER, SUBJECT_NAME_HEADER, TEACHER_EMAIL_HEADER),
        ("course_abbreviation", "class_name", "subject_name", "teacher_email"),
        (
            "EXEMPLO",
            "Turma de Exemplo",
            EXAMPLE_SUBJECT,
            "professor.exemplo@example.invalid",
        ),
        "Cronos_Atribuicoes_Template.csv",
    ),
}

FILE_READ_ERROR_MESSAGE = (
    "Não foi possível ler este ficheiro. Descarregue novamente o modelo e guarde-o como CSV."
)
RESOURCE_MISMATCH_MESSAGE = (
    "Este ficheiro não corresponde à secção escolhida. Selecione o modelo correspondente."
)
ROOM_TYPE_MISSING_MESSAGE = "Escreva o tipo de sala."
ROOM_TYPE_NAME_LENGTH_MESSAGE = "Escreva um nome de tipo com até 60 caracteres."
HOME_ROOM_NOT_FOUND_MESSAGE = (
    "Sala não encontrada. Escreva o nome de uma sala existente ou do ficheiro de salas."
)
HOME_ROOM_CAPACITY_MESSAGE = "{subject} não tem lugares para os {size} alunos da turma."
AVAILABILITY_DAY_ERROR_MESSAGE = "Escreva um dia com blocos na grelha, por exemplo Segunda."
AVAILABILITY_MARK_ERROR_MESSAGE = "Escreva Aulas, Adicionais ou Cargos, ou deixe em branco."
CLASS_AVAILABILITY_MARK_ERROR_MESSAGE = "Escreva Aulas ou Adicionais, ou deixe em branco."
CLASS_CARGOS_ERROR_MESSAGE = "Cargos só existe para professores. Escreva Aulas ou Adicionais."
AVAILABILITY_WEEK_ERROR_MESSAGE = "Escreva a semana 1 ou 2, ou deixe a célula em branco."
AVAILABILITY_WEEK_WITHOUT_ALTERNATION_MESSAGE = (
    "Este professor não tem alternância de semanas. Ative-a na disponibilidade do professor."
)
TEACHER_PRESENCE_LUNCH_ERROR_MESSAGE = "Escreva Sim ou Não."
TEACHER_PRESENCE_MINIMUM_ERROR_MESSAGE = "Escreva um número inteiro de horas entre 1 e 12."
TEACHER_PRESENCE_GAP_ERROR_MESSAGE = "Escreva um número inteiro de horas entre 0 e 12."
TEACHER_PRESENCE_GAP_WITHOUT_MINIMUM_MESSAGE = "O furo máximo só se aplica com um mínimo de horas."
TEACHER_PRESENCE_UNKNOWN_TEACHER_MESSAGE = "Professor não encontrado."
TEACHER_PRESENCE_DUPLICATE_EMAIL_MESSAGE = "Este email aparece em mais de uma linha."
OPENING_YEAR_MISSING_MESSAGE = (
    "Falta configurar o ano letivo: indique as datas de início e de fim em Configurações "
    "antes de carregar as horas já dadas."
)
OPENING_CLASS_MESSAGE = "A turma não existe nesse curso ou não decorre neste ano letivo."
OPENING_CLASS_AMBIGUOUS_MESSAGE = (
    "Há duas turmas com este nome neste curso. Mude o nome de uma delas antes de carregar horas."
)
OPENING_MODULE_AMBIGUOUS_MESSAGE = "Há dois módulos com esta ordem nesta disciplina."
OPENING_SUBJECT_MESSAGE = "A disciplina não está atribuída a esta turma."
OPENING_MODULE_MESSAGE = "O módulo não existe nesta disciplina."
OPENING_DUPLICATE_MESSAGE = "Este módulo aparece em mais de uma linha."
OPENING_HOURS_INVALID_MESSAGE = (
    "Escreva as horas como número, por exemplo 10 ou 12,5, em minutos inteiros."
)
OPENING_HOURS_NEGATIVE_MESSAGE = "Escreva zero ou mais horas."
OPENING_NO_TEACHER_MESSAGE = (
    "Este módulo não tem professor. Atribua um professor ao módulo antes de carregar horas."
)

YES_NO_ERROR_MESSAGE = "Escreva Sim ou Não."
ROOM_COMPUTERS_ERROR_MESSAGE = "Escreva um número inteiro de computadores entre 0 e 10000."
ROOM_COURSE_NOT_FOUND_MESSAGE = (
    "Curso não encontrado. Escreva siglas de cursos existentes ou do ficheiro de cursos, "
    "separadas por vírgulas."
)
MAX_ROOM_COMPUTERS = 10_000
_SUBJECT_FLAGS = (
    "is_technological",
    "block_single_shift",
    "is_concentrated",
    "requires_computers",
)

MAX_ROOM_TYPE_NAME_LENGTH = 60
WEEK_HEADER = "Semana"
BUILDING_HEADER = "Edifício"
BUILDING_REQUIRED_MESSAGE = "Indique o edifício (código) em cada linha."
BUILDING_UNKNOWN_MESSAGE = "Edifício não encontrado. Escreva o código de um edifício da escola."
BUILDING_NO_GRID_MESSAGE = "Este edifício não tem grelha própria."
_HOUR_PATTERN = re.compile(r"^(\d{1,2}):([0-5]\d)(?::[0-5]\d)?$")
# School marks: Aulas 2, Adicionais 0, Cargos 3. A blank cell has no score.
_MARK_SCORES = {"aulas": LESSONS_SCORE, "adicionais": ADDITIONAL_SCORE, "cargos": ROLES_SCORE}
_MARK_LABELS = {LESSONS_SCORE: "Aulas", ADDITIONAL_SCORE: "Adicionais", ROLES_SCORE: "Cargos"}
_LEGACY_MARK_MESSAGES = {
    "preferencial": "Preferencial já não existe. Escreva Aulas.",
    "evitar": "Evitar já não existe. Escreva Adicionais.",
    "impossivel": "Impossível já não existe. Deixe a célula em branco.",
    "neutro": "Neutro já não existe. Escreva Aulas ou Adicionais.",
}
_DAY_VALUES = {
    "segunda": 0,
    "terca": 1,
    "quarta": 2,
    "quinta": 3,
    "sexta": 4,
    "sabado": 5,
    "domingo": 6,
}
_DAY_LABELS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")


@dataclass(frozen=True)
class BulkImportIssue:
    code: str
    severity: IssueSeverity
    resource: str
    line: int | None
    field: str | None
    message: str

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "resource": self.resource,
            "line": self.line,
            "field": self.field,
            "message": self.message,
        }


@dataclass(frozen=True)
class ParsedResourceFile:
    resource: str
    filename: str
    rows: tuple[dict[str, str | int], ...] = ()
    issues: tuple[BulkImportIssue, ...] = ()
    decoded_bytes: int = 0
    # weekly availability grid dynamic header: normalized ``HH:MM`` hours and their
    # original column titles, in header order.
    hours: tuple[str, ...] = ()
    hour_titles: tuple[str, ...] = ()
    # Optional availability columns present in the file, in header order.
    optional_fields: tuple[str, ...] = ()


@dataclass(frozen=True)
class RoomImport:
    name: str
    room_type_name: str
    capacity: int
    line: int
    computers: int = 0
    course_abbreviations: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModuleImport:
    name: str
    code: str | None
    hours: int
    order: int
    line: int


@dataclass(frozen=True)
class RoomTypeImport:
    """A school room type that the batch uses; ``is_new`` when the school has no active one."""

    name: str
    is_new: bool


@dataclass(frozen=True)
class SubjectImport:
    name: str
    room_type_name: str
    modules: tuple[ModuleImport, ...]
    line: int
    # Block limits and flags the file stated (SubjectCreate field names).
    settings: dict[str, int | bool] = field(default_factory=dict)


@dataclass(frozen=True)
class ClassImport:
    name: str
    grade_level: int
    start_year: int
    end_year: int
    size: int
    line: int
    # Name typed in "Sala da turma"; None keeps the class automatic.
    home_room: str | None = None


@dataclass(frozen=True)
class CourseImport:
    abbreviation: str
    name: str
    classes: tuple[ClassImport, ...]
    line: int


@dataclass(frozen=True)
class TeacherImport:
    name: str
    email: str
    competency_subjects: tuple[str, ...]
    line: int


@dataclass(frozen=True)
class AssignmentImport:
    course_abbreviation: str
    class_name: str
    subject_name: str
    teacher_email: str | None
    line: int


@dataclass(frozen=True)
class ExistingRoom:
    id: int
    name: str
    capacity: int


@dataclass(frozen=True)
class ExistingRoomType:
    id: int
    name: str


@dataclass(frozen=True)
class ExistingSubject:
    id: int
    name: str


@dataclass(frozen=True)
class ExistingCourse:
    id: int
    abbreviation: str
    name: str


@dataclass(frozen=True)
class ExistingClass:
    id: int
    course_id: int
    course_abbreviation: str
    name: str


@dataclass(frozen=True)
class ExistingTeacher:
    id: int
    email: str
    name: str
    is_active: bool = False
    lunch_required: bool = True
    minimum_hours: int | None = None
    max_gap_hours: int | None = None
    process_number: str | None = None
    # The teacher alternates two school weeks (a week 2 row is allowed in the file).
    alternation: bool = False

    @property
    def identifier(self) -> str:
        """What the school writes in the files' email column: the email, else the process number."""
        return self.email or self.process_number or ""


@dataclass(frozen=True)
class ExistingAssignment:
    course_abbreviation: str
    class_name: str
    subject_name: str


@dataclass(frozen=True)
class ExistingBuilding:
    id: int
    code: str
    has_own_grid: bool = True


@dataclass(frozen=True)
class ExistingTimeslot:
    id: int
    day_of_week: int
    start_time: time
    building_id: int | None = None


@dataclass(frozen=True)
class ClassAvailabilityImport:
    course_abbreviation: str
    class_name: str
    line: int
    scores: dict[tuple[int, int], int]
    changed_blocks: int = 0
    building_id: int | None = None


@dataclass(frozen=True)
class TeacherAvailabilityImport:
    teacher_name: str
    teacher_email: str
    line: int
    # Marks by (timeslot id, week); a blank cell has no entry.
    scores: dict[tuple[int, int], int]
    changed_blocks: int = 0
    # Alternation weeks the file speaks about; the other week keeps its stored marks.
    weeks: tuple[int, ...] = (1,)
    building_id: int | None = None


@dataclass(frozen=True)
class TeacherPresenceImport:
    email: str
    lunch_required: bool
    minimum_hours: int | None
    max_gap_hours: int | None
    line: int


@dataclass(frozen=True)
class ExistingOpeningModule:
    """One selected module of a class, with the values of that class (F1-D33)."""

    class_id: int
    subject_id: int
    module_id: int
    course_abbreviation: str
    class_name: str
    subject_name: str
    module_order: int
    module_code: str
    module_name: str
    required_minutes: int
    teacher_name: str = ""
    has_teacher: bool = False
    # Net minutes recorded before Cronos, and minutes every other origin counted.
    recorded_minutes: int = 0
    other_minutes: int = 0
    assignment_id: int | None = None
    # Minutes of the holder's assignment not yet taken by open debt; None without debt.
    debt_room_minutes: int | None = None
    joint_group_id: int | None = None


@dataclass(frozen=True)
class OpeningHoursImport:
    """A line with hours, resolved to its class module. ``minutes`` replaces the recorded value."""

    class_id: int
    subject_id: int
    module_id: int
    minutes: int
    current_minutes: int
    line: int


@dataclass
class ImportSnapshot:
    rooms: list[ExistingRoom] = field(default_factory=list)
    subjects: list[ExistingSubject] = field(default_factory=list)
    room_types: list[ExistingRoomType] = field(default_factory=list)
    courses: list[ExistingCourse] = field(default_factory=list)
    classes: list[ExistingClass] = field(default_factory=list)
    teachers: list[ExistingTeacher] = field(default_factory=list)
    assignments: list[ExistingAssignment] = field(default_factory=list)
    buildings: list[ExistingBuilding] = field(default_factory=list)
    timeslots: list[ExistingTimeslot] = field(default_factory=list)
    # Current stored levels per class and teacher, loaded only for availability files.
    class_availability: dict[int, dict[tuple[int, int], int]] = field(default_factory=dict)
    teacher_availability: dict[int, dict[tuple[int, int], int]] = field(default_factory=dict)
    # Loaded only for the hours-before-Cronos file; no year means it is not configured.
    opening_year_id: int | None = None
    opening_modules: list[ExistingOpeningModule] = field(default_factory=list)


@dataclass(frozen=True)
class ValidationResult:
    issues: tuple[BulkImportIssue, ...]
    rooms: tuple[RoomImport, ...] = ()
    subjects: tuple[SubjectImport, ...] = ()
    courses: tuple[CourseImport, ...] = ()
    teachers: tuple[TeacherImport, ...] = ()
    assignments: tuple[AssignmentImport, ...] = ()
    class_availability: tuple[ClassAvailabilityImport, ...] = ()
    teacher_availability: tuple[TeacherAvailabilityImport, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    preview: tuple[dict, ...] = ()
    inferred_competencies: dict[str, tuple[str, ...]] = field(default_factory=dict)
    teacher_presence: tuple[TeacherPresenceImport, ...] = ()
    room_types: tuple[RoomTypeImport, ...] = ()
    opening_hours: tuple[OpeningHoursImport, ...] = ()

    @property
    def can_commit(self) -> bool:
        return not any(issue.severity == "error" for issue in self.issues)


def _issue(
    resource: str,
    code: str,
    message: str,
    *,
    line: int | None = None,
    field: str | None = None,
    severity: IssueSeverity = "error",
) -> BulkImportIssue:
    return BulkImportIssue(code, severity, resource, line, field, message)


def _clean(value: object) -> str:
    return " ".join(str(value or "").strip().split())


def _key(value: str) -> str:
    return _clean(value).casefold()


def fold_text(value: str) -> str:
    """Lowercase and strip accents, so users may type ``Impossível`` or ``impossivel``."""
    return "".join(
        character
        for character in unicodedata.normalize("NFKD", _clean(value).casefold())
        if not unicodedata.combining(character)
    )


def normalize_room_type(value: str, snapshot: ImportSnapshot) -> ExistingRoomType | None:
    """O tipo de sala da escola com este nome, dobrado por maiúsculas e acentos."""
    folded = fold_text(value)
    for room_type in snapshot.room_types:
        if fold_text(room_type.name) == folded:
            return room_type
    return None


def normalize_hour(value: str) -> str | None:
    """Accept ``H:MM``, ``HH:MM`` and ``HH:MM:SS`` and return ``HH:MM``."""
    match = _HOUR_PATTERN.match(_clean(value))
    if match is None or int(match.group(1)) > 23:
        return None
    return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"


def normalize_day(value: str) -> int | None:
    """Accept a Portuguese day name with or without ``-feira``, accents or case."""
    plain = fold_text(value)
    for suffix in ("-feira", "feira"):
        if plain.endswith(suffix):
            plain = plain[: -len(suffix)]
            break
    return _DAY_VALUES.get(plain.strip())


def parse_mark(value: str, *, allow_cargos: bool) -> tuple[int | None, str]:
    """Score of a non-blank availability cell, or the message that explains the error."""
    folded = fold_text(value)
    score = _MARK_SCORES.get(folded)
    if score is not None and (allow_cargos or score != ROLES_SCORE):
        return score, ""
    if folded in _LEGACY_MARK_MESSAGES:
        return None, _LEGACY_MARK_MESSAGES[folded]
    if score is not None:
        return None, CLASS_CARGOS_ERROR_MESSAGE
    return None, (
        AVAILABILITY_MARK_ERROR_MESSAGE if allow_cargos else CLASS_AVAILABILITY_MARK_ERROR_MESSAGE
    )


def normalize_yes_no(value: str) -> bool | None:
    """Accept ``Sim``/``Não`` without case or accents; an empty cell means Sim."""
    folded = fold_text(value)
    if not folded:
        return True
    if folded == "sim":
        return True
    if folded == "nao":
        return False
    return None


def _email(value: str) -> str:
    """Key of a teacher cell: emails ignore case, process numbers are matched exactly."""
    cleaned = _clean(value)
    return cleaned.lower() if "@" in cleaned else cleaned


def _unknown_teacher_message(
    value: str, email_message: str, teachers: Iterable[ExistingTeacher]
) -> str:
    """Name the process number in the error when the file gave one instead of an email."""
    if value and "@" not in value:
        if any(item.email and item.process_number == value for item in teachers):
            return "Este professor tem email. Use o email em vez do número de processo."
        return "Não existe nenhum professor com este número de processo."
    return email_message


def _valid_email(value: str) -> bool:
    parsed = parseaddr(value)[1]
    return parsed == value and "@" in value and not value.endswith("@") and " " not in value


@dataclass(frozen=True)
class AvailabilityResource:
    """A weekly availability grid resource: headers, fields, filename and row accessors."""

    filename: str
    fixed_headers: tuple[str, ...]
    fields: tuple[str, ...]
    values: Callable[[object], tuple[str, str]]
    sort_key: Callable[[object], tuple]
    # Teachers may alternate two weeks, so their file may carry a ``Semana`` column.
    week_column: bool = False


AVAILABILITY_RESOURCES: dict[str, AvailabilityResource] = {
    CLASS_AVAILABILITY: AvailabilityResource(
        filename="Cronos_DisponibilidadeTurmas_Template.csv",
        fixed_headers=(COURSE_ABBREVIATION_HEADER, CLASS_NAME_HEADER, "Dia"),
        fields=("course_abbreviation", "class_name", "day"),
        values=lambda item: (item.course_abbreviation, item.name),
        sort_key=lambda item: (item.course_abbreviation, item.name),
    ),
    TEACHER_AVAILABILITY: AvailabilityResource(
        filename="Cronos_DisponibilidadeProfessores_Template.csv",
        fixed_headers=(TEACHER_NAME_HEADER, TEACHER_EMAIL_HEADER, "Dia"),
        fields=("teacher_name", "teacher_email", "day"),
        values=lambda item: (item.name, item.identifier),
        sort_key=lambda item: (item.name.casefold(), _email(item.identifier)),
        week_column=True,
    ),
}


def _matches_availability_grid(headers: list[str], *, except_resource: str | None = None) -> bool:
    return any(
        resource != except_resource
        and tuple(headers[: len(definition.fixed_headers)]) == definition.fixed_headers
        for resource, definition in AVAILABILITY_RESOURCES.items()
    )


def _file_fields(definition: TemplateDefinition, headers: list[str]) -> tuple[str, ...] | None:
    """Field of each column of a file with these headers; None when they do not fit the model."""
    fixed = len(definition.headers)
    if headers[:fixed] != list(definition.headers):
        return None
    optional = {fold_text(header): name for header, name in definition.optional}
    extra = [optional.pop(fold_text(header), None) for header in headers[fixed:]]
    if None in extra:
        return None
    return (*definition.fields, *extra)


def _matches_template(headers: list[str], *, except_resource: str | None = None) -> bool:
    return any(
        resource != except_resource and _file_fields(definition, headers) is not None
        for resource, definition in TEMPLATE_DEFINITIONS.items()
    )


def render_template(resource: str) -> bytes:
    definition = TEMPLATE_DEFINITIONS.get(resource)
    if definition is None:
        raise KeyError(resource)
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    writer.writerow((*definition.headers, *(header for header, _ in definition.optional)))
    writer.writerow((*definition.example, *("" for _ in definition.optional)))
    return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")


def template_filename(resource: str) -> str:
    if resource in AVAILABILITY_RESOURCES:
        return AVAILABILITY_RESOURCES[resource].filename
    if resource == TEACHER_PRESENCE:
        return TEACHER_PRESENCE_FILENAME
    if resource == OPENING_HOURS:
        return OPENING_HOURS_FILENAME
    return TEMPLATE_DEFINITIONS[resource].filename


def zip_templates(templates: list[tuple[str, bytes]]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as bundle:
        for filename, content in templates:
            bundle.writestr(filename, content)
    return output.getvalue()


def render_availability_template(
    resource: str,
    timeslots: list[ExistingTimeslot] | tuple[ExistingTimeslot, ...],
    entities: list[ExistingClass | ExistingTeacher] | tuple[ExistingClass | ExistingTeacher, ...],
    scores: dict[int, dict[tuple[int, int], int]],
    *,
    buildings: list[ExistingBuilding] | tuple[ExistingBuilding, ...] = (),
) -> bytes:
    """Render a weekly availability model from the visible grid, its entities and marks.

    A teacher file gets a ``Semana`` column, with one line per week, once any teacher alternates.
    With more than one grid building the file gets an ``Edifício`` column and one group of
    lines per building.
    """
    definition = AVAILABILITY_RESOURCES[resource]
    grid_buildings = [building for building in buildings if building.has_own_grid]
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    weekly = definition.week_column and any(item.alternation for item in entities)
    if len(grid_buildings) > 1:
        hours = sorted({block.start_time.strftime("%H:%M") for block in timeslots})
        writer.writerow(
            [
                *definition.fixed_headers,
                BUILDING_HEADER,
                *([WEEK_HEADER] if weekly else []),
                *hours,
            ]
        )
        for item in sorted(entities, key=definition.sort_key):
            item_scores = scores.get(item.id, {})
            weeks = (1, 2) if weekly and item.alternation else (1,)
            for building in grid_buildings:
                blocks = [block for block in timeslots if block.building_id == building.id]
                if not blocks:
                    continue
                building_hours = {block.start_time.strftime("%H:%M") for block in blocks}
                timeslot_by_day_hour = {
                    (block.day_of_week, block.start_time.strftime("%H:%M")): block.id
                    for block in blocks
                }
                for day in sorted({block.day_of_week for block in blocks}):
                    for week in weeks:
                        cells = [
                            _MARK_LABELS.get(
                                item_scores.get((timeslot_by_day_hour.get((day, hour)), week)), ""
                            )
                            if hour in building_hours
                            else ""
                            for hour in hours
                        ]
                        writer.writerow(
                            [
                                *definition.values(item),
                                _DAY_LABELS[day],
                                building.code,
                                *([str(week)] if weekly else []),
                                *cells,
                            ]
                        )
        return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")
    hours = sorted({block.start_time.strftime("%H:%M") for block in timeslots})
    timeslot_by_day_hour = {
        (block.day_of_week, block.start_time.strftime("%H:%M")): block.id for block in timeslots
    }
    days = sorted({block.day_of_week for block in timeslots})
    writer.writerow([*definition.fixed_headers, *([WEEK_HEADER] if weekly else []), *hours])
    for item in sorted(entities, key=definition.sort_key):
        item_scores = scores.get(item.id, {})
        weeks = (1, 2) if weekly and item.alternation else (1,)
        for day in days:
            for week in weeks:
                cells = [
                    _MARK_LABELS.get(
                        item_scores.get((timeslot_by_day_hour.get((day, hour)), week)), ""
                    )
                    for hour in hours
                ]
                writer.writerow(
                    [
                        *definition.values(item),
                        _DAY_LABELS[day],
                        *([str(week)] if weekly else []),
                        *cells,
                    ]
                )
    return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")


def render_teacher_presence_template(
    teachers: list[ExistingTeacher] | tuple[ExistingTeacher, ...],
) -> bytes:
    """Render the teacher-presence model from the active teachers and their current rule."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    writer.writerow(TEACHER_PRESENCE_HEADERS)
    for item in sorted(teachers, key=lambda teacher: (_key(teacher.name), teacher.id)):
        writer.writerow(
            [
                item.name,
                item.identifier,
                "Sim" if item.lunch_required else "Não",
                "" if item.minimum_hours is None else str(item.minimum_hours),
                "" if item.max_gap_hours is None else str(item.max_gap_hours),
            ]
        )
    return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")


def format_hours(minutes: int) -> str:
    """Minutes as hours the way the school writes them: ``10`` or ``12,5``."""
    hours = Decimal(minutes) / 60
    text = f"{hours:.4f}".rstrip("0").rstrip(".")
    return text.replace(".", ",")


def render_opening_hours_template(modules: Iterable[ExistingOpeningModule]) -> bytes:
    """Render the opening-hours model: every class module, with what is recorded now."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")
    writer.writerow(OPENING_HOURS_HEADERS)
    for item in sorted(modules, key=_opening_sort_key):
        writer.writerow(
            [
                item.course_abbreviation,
                item.class_name,
                item.subject_name,
                str(item.module_order),
                item.module_code,
                item.module_name,
                item.teacher_name,
                format_hours(item.required_minutes),
                format_hours(item.recorded_minutes) if item.recorded_minutes > 0 else "",
            ]
        )
    return b"\xef\xbb\xbf" + output.getvalue().encode("utf-8")


def _opening_sort_key(item: ExistingOpeningModule) -> tuple:
    return (
        _key(item.course_abbreviation),
        _key(item.class_name),
        _key(item.subject_name),
        item.module_order,
    )


def parse_resource_file(resource: str, filename: str, content_base64: str) -> ParsedResourceFile:
    if (
        resource not in TEMPLATE_DEFINITIONS
        and resource not in AVAILABILITY_RESOURCES
        and resource not in (TEACHER_PRESENCE, OPENING_HOURS)
    ):
        return ParsedResourceFile(
            resource,
            filename,
            issues=(_issue(resource, "resource_unknown", "Secção de importação desconhecida."),),
        )
    try:
        raw = base64.b64decode(content_base64, validate=True)
    except (ValueError, TypeError):
        return ParsedResourceFile(
            resource,
            filename,
            issues=(_issue(resource, "base64_invalid", FILE_READ_ERROR_MESSAGE),),
        )
    if len(raw) > MAX_FILE_BYTES:
        return ParsedResourceFile(
            resource,
            filename,
            issues=(_issue(resource, "file_too_large", "O ficheiro excede 1 MB."),),
            decoded_bytes=len(raw),
        )
    try:
        text = (
            raw[3:].decode("utf-8", errors="strict")
            if raw.startswith(b"\xef\xbb\xbf")
            else raw.decode("utf-8", errors="strict")
        )
    except UnicodeDecodeError:
        return ParsedResourceFile(
            resource,
            filename,
            issues=(_issue(resource, "utf8_invalid", FILE_READ_ERROR_MESSAGE),),
            decoded_bytes=len(raw),
        )
    if "\x00" in text:
        return ParsedResourceFile(
            resource,
            filename,
            issues=(_issue(resource, "nul_byte", FILE_READ_ERROR_MESSAGE),),
            decoded_bytes=len(raw),
        )
    physical_lines = len(text.splitlines())
    if physical_lines > MAX_LINES:
        return ParsedResourceFile(
            resource,
            filename,
            issues=(_issue(resource, "line_limit_exceeded", FILE_READ_ERROR_MESSAGE),),
            decoded_bytes=len(raw),
        )

    if resource in AVAILABILITY_RESOURCES:
        return _parse_availability_file(
            resource, AVAILABILITY_RESOURCES[resource], filename, text, len(raw)
        )
    if resource == TEACHER_PRESENCE:
        return _parse_fixed_columns_file(
            resource, filename, text, len(raw), TEACHER_PRESENCE_HEADERS, TEACHER_PRESENCE_FIELDS
        )
    if resource == OPENING_HOURS:
        return _parse_fixed_columns_file(
            resource, filename, text, len(raw), OPENING_HOURS_HEADERS, OPENING_HOURS_FIELDS
        )

    definition = TEMPLATE_DEFINITIONS[resource]
    delimiter = None
    resource_mismatch = False
    for candidate in (",", ";"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=candidate)
        try:
            headers = next(reader)
        except StopIteration:
            headers = []
        fields = _file_fields(definition, headers)
        if fields is not None:
            delimiter = candidate
            break
        if _matches_template(headers, except_resource=resource):
            resource_mismatch = True
        if _matches_availability_grid(headers):
            resource_mismatch = True
    if delimiter is None:
        return ParsedResourceFile(
            resource,
            filename,
            issues=(
                _issue(
                    resource,
                    "resource_mismatch" if resource_mismatch else "header_invalid",
                    RESOURCE_MISMATCH_MESSAGE if resource_mismatch else FILE_READ_ERROR_MESSAGE,
                    line=1,
                ),
            ),
            decoded_bytes=len(raw),
        )

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    next(reader, None)
    rows: list[dict[str, str | int]] = []
    issues: list[BulkImportIssue] = []
    for values in reader:
        line = reader.line_num
        if not any(_clean(value) for value in values):
            continue
        if len(values) != len(fields):
            issues.append(
                _issue(
                    resource,
                    "column_count_invalid",
                    FILE_READ_ERROR_MESSAGE,
                    line=line,
                )
            )
            continue
        row = {name: _clean(value) for name, value in zip(fields, values, strict=True)}
        row["line"] = line
        rows.append(row)
        if tuple(row[field] for field in definition.fields) == definition.example:
            issues.append(
                _issue(
                    resource,
                    "template_example_present",
                    "Substitua a linha oficial de exemplo antes de importar.",
                    line=line,
                )
            )
    if not rows:
        issues.append(_issue(resource, "no_data", NO_DATA_MESSAGE))
    return ParsedResourceFile(resource, filename, tuple(rows), tuple(issues), len(raw))


def _parse_availability_file(
    resource: str,
    definition: AvailabilityResource,
    filename: str,
    text: str,
    decoded_bytes: int,
) -> ParsedResourceFile:
    """Parse the dynamic header: three fixed columns then sorted distinct hour columns."""
    delimiter = None
    resource_mismatch = False
    for candidate in (",", ";"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=candidate)
        try:
            headers = next(reader)
        except StopIteration:
            headers = []
        if tuple(headers[: len(definition.fixed_headers)]) == definition.fixed_headers:
            delimiter = candidate
            break
        if _matches_template(headers):
            resource_mismatch = True
        if _matches_availability_grid(headers, except_resource=resource):
            resource_mismatch = True
    if delimiter is None:
        return ParsedResourceFile(
            resource,
            filename,
            issues=(
                _issue(
                    resource,
                    "resource_mismatch" if resource_mismatch else "header_invalid",
                    RESOURCE_MISMATCH_MESSAGE if resource_mismatch else FILE_READ_ERROR_MESSAGE,
                    line=1,
                ),
            ),
            decoded_bytes=decoded_bytes,
        )

    fixed_count = len(definition.fixed_headers)
    optional_fields: list[str] = []
    cursor = fixed_count
    while cursor < len(headers):
        folded = fold_text(headers[cursor])
        if folded == fold_text(BUILDING_HEADER) and "building_code" not in optional_fields:
            optional_fields.append("building_code")
        elif (
            definition.week_column
            and folded == fold_text(WEEK_HEADER)
            and "week" not in optional_fields
        ):
            optional_fields.append("week")
        else:
            break
        cursor += 1
    hours: list[str] = []
    hour_titles: list[str] = []
    for title in headers[cursor:]:
        cleaned = _clean(title)
        hour = normalize_hour(cleaned)
        if hour is None or hour in hours:
            return ParsedResourceFile(
                resource,
                filename,
                issues=(_issue(resource, "header_invalid", FILE_READ_ERROR_MESSAGE, line=1),),
                decoded_bytes=decoded_bytes,
            )
        hours.append(hour)
        hour_titles.append(cleaned)

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    next(reader, None)
    rows: list[dict[str, str | int]] = []
    issues: list[BulkImportIssue] = []
    field_names = (*definition.fields, *optional_fields)
    for values in reader:
        line = reader.line_num
        if not any(_clean(value) for value in values):
            continue
        if len(values) != len(headers):
            issues.append(
                _issue(resource, "column_count_invalid", FILE_READ_ERROR_MESSAGE, line=line)
            )
            continue
        row: dict[str, str | int] = {
            field_name: _clean(value)
            for field_name, value in zip(field_names, values[: len(field_names)], strict=True)
        }
        row.update(
            {
                title: _clean(value)
                for title, value in zip(hour_titles, values[len(field_names) :], strict=True)
            }
        )
        row["line"] = line
        rows.append(row)
    if not rows:
        issues.append(_issue(resource, "no_data", NO_DATA_MESSAGE))
    return ParsedResourceFile(
        resource,
        filename,
        tuple(rows),
        tuple(issues),
        decoded_bytes,
        tuple(hours),
        tuple(hour_titles),
        tuple(optional_fields),
    )


def _parse_fixed_columns_file(
    resource: str,
    filename: str,
    text: str,
    decoded_bytes: int,
    expected_headers: tuple[str, ...],
    fields: tuple[str, ...],
) -> ParsedResourceFile:
    """Parse a model with fixed columns and no example row (teacher presence, opening hours)."""
    delimiter = None
    resource_mismatch = False
    for candidate in (",", ";"):
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=candidate)
        try:
            headers = next(reader)
        except StopIteration:
            headers = []
        if tuple(headers) == expected_headers:
            delimiter = candidate
            break
        if _matches_template(headers):
            resource_mismatch = True
    if delimiter is None:
        return ParsedResourceFile(
            resource,
            filename,
            issues=(
                _issue(
                    resource,
                    "resource_mismatch" if resource_mismatch else "header_invalid",
                    RESOURCE_MISMATCH_MESSAGE if resource_mismatch else FILE_READ_ERROR_MESSAGE,
                    line=1,
                ),
            ),
            decoded_bytes=decoded_bytes,
        )

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
    next(reader, None)
    rows: list[dict[str, str | int]] = []
    issues: list[BulkImportIssue] = []
    for values in reader:
        line = reader.line_num
        if not any(_clean(value) for value in values):
            continue
        if resource == OPENING_HOURS and len(values) == len(fields) - 1:
            values = [*values, ""]  # Excel drops the empty last column
        if len(values) != len(fields):
            issues.append(
                _issue(resource, "column_count_invalid", FILE_READ_ERROR_MESSAGE, line=line)
            )
            continue
        row = {field: _clean(value) for field, value in zip(fields, values, strict=True)}
        row["line"] = line
        rows.append(row)
    if not rows:
        issues.append(_issue(resource, "no_data", NO_DATA_MESSAGE))
    return ParsedResourceFile(resource, filename, tuple(rows), tuple(issues), decoded_bytes)


def _value(row: dict, field: str) -> str:
    return _clean(row.get(field, ""))


def _int_value(
    row: dict,
    resource: str,
    field: str,
    issues: list[BulkImportIssue],
    *,
    minimum: int | None = None,
) -> int | None:
    raw = _value(row, field)
    if not raw:
        issues.append(
            _issue(
                resource,
                "field_required",
                FIELD_REQUIRED_MESSAGE,
                line=int(row["line"]),
                field=field,
            )
        )
        return None
    try:
        value = int(raw)
    except ValueError:
        issues.append(
            _issue(
                resource,
                "integer_invalid",
                "Indique um número inteiro.",
                line=int(row["line"]),
                field=field,
            )
        )
        return None
    if minimum is not None and value < minimum:
        issues.append(
            _issue(
                resource,
                "integer_out_of_range",
                f"O valor deve ser maior ou igual a {minimum}.",
                line=int(row["line"]),
                field=field,
            )
        )
        return None
    return value


def _room_type_issue(resource: str, value: str, *, line: int, field: str) -> BulkImportIssue | None:
    """O tipo tem de ter nome; um nome desconhecido cria um tipo novo (D18)."""
    name = _clean(value)
    if not name:
        return _issue(
            resource, "room_type_invalid", ROOM_TYPE_MISSING_MESSAGE, line=line, field=field
        )
    if len(name) > MAX_ROOM_TYPE_NAME_LENGTH:
        return _issue(
            resource, "room_type_invalid", ROOM_TYPE_NAME_LENGTH_MESSAGE, line=line, field=field
        )
    return None


def _batch_room_types(
    rooms: tuple[RoomImport, ...],
    subjects: tuple[SubjectImport, ...],
    snapshot: ImportSnapshot,
) -> tuple[RoomTypeImport, ...]:
    """Um tipo por nome dobrado; o primeiro escrito dá o nome (salas antes de disciplinas)."""
    spellings: dict[str, str] = {}
    for name in [item.room_type_name for item in rooms] + [
        item.room_type_name for item in subjects
    ]:
        spellings.setdefault(fold_text(name), name)
    return tuple(
        RoomTypeImport(name, normalize_room_type(name, snapshot) is None)
        for name in spellings.values()
    )


def _room_computers(row: dict, line: int, issues: list[BulkImportIssue]) -> int:
    """The computers of a room row; 0 when the cell is empty or wrong (the issue blocks)."""
    value = _value(row, "computers")
    if not value:
        return 0
    if value.isdecimal() and int(value) <= MAX_ROOM_COMPUTERS:
        return int(value)
    issues.append(
        _issue("rooms", "value_invalid", ROOM_COMPUTERS_ERROR_MESSAGE, line=line, field="computers")
    )
    return 0


def _subject_cell(row: dict, name: str, issues: list[BulkImportIssue]) -> int | bool | None:
    """One block or flag cell; None when it is empty, absent or wrong."""
    value = _value(row, name)
    if not value:
        return None
    if name in _SUBJECT_FLAGS:
        parsed = normalize_yes_no(value)
        message = YES_NO_ERROR_MESSAGE
    else:
        parsed = int(value) if value.isdecimal() else None
        message = BLOCK_ERROR_MESSAGES["SUBJECT_BLOCK_RANGE"]
    if parsed is None:
        issues.append(
            _issue("subjects", "value_invalid", message, line=int(row["line"]), field=name)
        )
    return parsed


def _subject_settings(rows: list[dict], issues: list[BulkImportIssue]) -> dict[str, int | bool]:
    """Block and flag cells of one subject, which may sit on any of its module rows."""
    settings: dict[str, int | bool] = {}
    stated: set[str] = set()
    for row in rows:
        for name in (*BLOCK_FIELDS, *_SUBJECT_FLAGS):
            if _value(row, name):
                stated.add(name)
            parsed = _subject_cell(row, name, issues)
            if parsed is not None and settings.setdefault(name, parsed) != parsed:
                issues.append(
                    _issue(
                        "subjects",
                        "parent_contradiction",
                        "A disciplina repete-se com valores contraditórios.",
                        line=int(row["line"]),
                        field=name,
                    )
                )
    if settings.get("is_technological") and not stated & set(TECHNOLOGICAL_BLOCK_DEFAULT):
        settings.update(TECHNOLOGICAL_BLOCK_DEFAULT)
    code = block_error_code(*(settings.get(name) for name in BLOCK_FIELDS))
    if code is not None:
        issues.append(
            _issue(
                "subjects",
                "block_rule_invalid",
                BLOCK_ERROR_MESSAGES[code],
                line=int(rows[0]["line"]),
                field="block_min",
            )
        )
    return settings


def _validate_rooms(
    parsed: ParsedResourceFile, snapshot: ImportSnapshot, issues: list[BulkImportIssue]
) -> tuple[RoomImport, ...]:
    result = []
    seen = set()
    existing = {_key(item.name) for item in snapshot.rooms}
    for row in parsed.rows:
        line = int(row["line"])
        name = _value(row, "name")
        raw_type = _value(row, "type")
        capacity = _int_value(row, "rooms", "capacity", issues, minimum=1)
        if not name:
            issues.append(
                _issue("rooms", "field_required", FIELD_REQUIRED_MESSAGE, line=line, field="name")
            )
        type_issue = _room_type_issue("rooms", raw_type, line=line, field="type")
        if type_issue is not None:
            issues.append(type_issue)
        normalized = _key(name)
        if normalized in seen:
            issues.append(
                _issue(
                    "rooms",
                    "duplicate_in_batch",
                    "A sala está repetida no lote.",
                    line=line,
                    field="name",
                )
            )
        if normalized in existing:
            issues.append(
                _issue(
                    "rooms",
                    "duplicate_existing",
                    "Já existe uma sala com este nome.",
                    line=line,
                    field="name",
                )
            )
        seen.add(normalized)
        computers = _room_computers(row, line, issues)
        courses = tuple(
            dict.fromkeys(
                part.strip().upper()
                for part in re.split(r"[,;|]", _value(row, "courses"))
                if part.strip()
            )
        )
        if name and type_issue is None and capacity is not None:
            result.append(RoomImport(name, raw_type, capacity, line, computers, courses))
    return tuple(result)


def _validate_subjects(
    parsed: ParsedResourceFile, snapshot: ImportSnapshot, issues: list[BulkImportIssue]
) -> tuple[SubjectImport, ...]:
    groups: dict[str, list[dict]] = defaultdict(list)
    existing = {_key(item.name) for item in snapshot.subjects}
    for row in parsed.rows:
        groups[_key(_value(row, "name"))].append(row)
    result = []
    for normalized, rows in groups.items():
        first = rows[0]
        line = int(first["line"])
        name = _value(first, "name")
        raw_type = _value(first, "required_room_type")
        if not name:
            issues.append(
                _issue(
                    "subjects", "field_required", FIELD_REQUIRED_MESSAGE, line=line, field="name"
                )
            )
        type_issue = _room_type_issue("subjects", raw_type, line=line, field="required_room_type")
        if type_issue is not None:
            issues.append(type_issue)
        if normalized in existing:
            issues.append(
                _issue(
                    "subjects",
                    "duplicate_existing",
                    "Já existe uma disciplina com este nome.",
                    line=line,
                    field="name",
                )
            )
        modules = []
        seen_orders = set()
        for row in rows:
            row_line = int(row["line"])
            if fold_text(_value(row, "required_room_type")) != fold_text(raw_type):
                issues.append(
                    _issue(
                        "subjects",
                        "parent_contradiction",
                        "A disciplina repete-se com tipos de sala contraditórios.",
                        line=row_line,
                        field="required_room_type",
                    )
                )
            values = [
                _value(row, field)
                for field in ("module_name", "module_code", "module_hours", "module_order")
            ]
            if not any(values):
                continue
            if not all(values[0::1]):
                issues.append(
                    _issue(
                        "subjects",
                        "module_partial",
                        "Preencha todos os campos do módulo ou deixe-os todos vazios.",
                        line=row_line,
                        field="module_name",
                    )
                )
                continue
            hours = _int_value(row, "subjects", "module_hours", issues, minimum=1)
            order = _int_value(row, "subjects", "module_order", issues, minimum=1)
            if order in seen_orders:
                issues.append(
                    _issue(
                        "subjects",
                        "module_order_duplicate",
                        "A ordem do módulo está repetida.",
                        line=row_line,
                        field="module_order",
                    )
                )
            seen_orders.add(order)
            if hours is not None and order is not None:
                modules.append(
                    ModuleImport(
                        _value(row, "module_name"),
                        _value(row, "module_code") or None,
                        hours,
                        order,
                        row_line,
                    )
                )
        if not modules:
            issues.append(
                _issue(
                    "subjects",
                    "subject_without_modules",
                    "A disciplina será criada sem módulos.",
                    line=line,
                    field="module_name",
                    severity="warning",
                )
            )
        elif sorted(item.order for item in modules) != list(range(1, len(modules) + 1)):
            issues.append(
                _issue(
                    "subjects",
                    "module_order_not_continuous",
                    "As ordens dos módulos devem ser contínuas de 1 até n.",
                    line=line,
                    field="module_order",
                )
            )
        if name and type_issue is None:
            result.append(
                SubjectImport(
                    name,
                    raw_type,
                    tuple(sorted(modules, key=lambda item: item.order)),
                    line,
                    _subject_settings(rows, issues),
                )
            )
    return tuple(result)


_SALA_WORD = re.compile(r"sala(?![a-z])")


def _home_room_subject(room_name: str) -> str:
    """Como no ecrã: «Sala 101» já diz o que é; «L-03» precisa do prefixo «sala»."""
    name = _clean(room_name)
    return f"A {name}" if _SALA_WORD.match(fold_text(name)) else f"A sala {name}"


def _home_room_issue(
    home_room: str, size: int | None, rooms: dict[str, ExistingRoom | RoomImport], *, line: int
) -> BulkImportIssue | None:
    """A sala da turma tem de existir na escola ou no lote e ter lugares para os alunos."""
    room = rooms.get(fold_text(home_room))
    if room is None:
        return _issue(
            "courses",
            "home_room_not_found",
            HOME_ROOM_NOT_FOUND_MESSAGE,
            line=line,
            field="home_room",
        )
    if size is not None and room.capacity < size:
        return _issue(
            "courses",
            "home_room_capacity",
            HOME_ROOM_CAPACITY_MESSAGE.format(subject=_home_room_subject(room.name), size=size),
            line=line,
            field="home_room",
        )
    return None


def _validate_courses(
    parsed: ParsedResourceFile,
    snapshot: ImportSnapshot,
    rooms: tuple[RoomImport, ...],
    issues: list[BulkImportIssue],
) -> tuple[CourseImport, ...]:
    groups: dict[str, list[dict]] = defaultdict(list)
    existing = {item.abbreviation.upper() for item in snapshot.courses}
    # Rooms of the school and of this batch; the batch room wins a name clash.
    home_rooms: dict[str, ExistingRoom | RoomImport] = {
        fold_text(room.name): room for room in (*snapshot.rooms, *rooms)
    }
    for row in parsed.rows:
        groups[_value(row, "abbreviation").upper()].append(row)
    result = []
    for abbreviation, rows in groups.items():
        first = rows[0]
        line = int(first["line"])
        name = _value(first, "name")
        if not abbreviation:
            issues.append(
                _issue(
                    "courses",
                    "field_required",
                    FIELD_REQUIRED_MESSAGE,
                    line=line,
                    field="abbreviation",
                )
            )
        if not name:
            issues.append(
                _issue("courses", "field_required", FIELD_REQUIRED_MESSAGE, line=line, field="name")
            )
        if abbreviation in existing:
            issues.append(
                _issue(
                    "courses",
                    "duplicate_existing",
                    "Já existe um curso com esta sigla.",
                    line=line,
                    field="abbreviation",
                )
            )
        classes = []
        seen_class_names = set()
        for row in rows:
            row_line = int(row["line"])
            home_room = _value(row, "home_room")
            class_values = [
                _value(row, field)
                for field in ("class_name", "grade_level", "start_year", "end_year", "size")
            ]
            if not any(class_values):
                if home_room:
                    issues.append(
                        _issue(
                            "courses",
                            "class_partial",
                            "Preencha todos os campos da turma ou deixe-os todos vazios.",
                            line=row_line,
                            field="home_room",
                        )
                    )
                continue
            if not all(class_values):
                issues.append(
                    _issue(
                        "courses",
                        "class_partial",
                        "Preencha todos os campos da turma ou deixe-os todos vazios.",
                        line=row_line,
                        field="class_name",
                    )
                )
                continue
            grade = _int_value(row, "courses", "grade_level", issues, minimum=10)
            start = _int_value(row, "courses", "start_year", issues)
            end = _int_value(row, "courses", "end_year", issues)
            size = _int_value(row, "courses", "size", issues, minimum=1)
            if grade is not None and grade > 12:
                issues.append(
                    _issue(
                        "courses",
                        "grade_invalid",
                        "O ano deve ser 10, 11 ou 12.",
                        line=row_line,
                        field="grade_level",
                    )
                )
            if start is not None and end is not None and end <= start:
                issues.append(
                    _issue(
                        "courses",
                        "year_range_invalid",
                        "O ano final deve ser maior que o inicial.",
                        line=row_line,
                        field="end_year",
                    )
                )
            if home_room:
                home_room_issue = _home_room_issue(home_room, size, home_rooms, line=row_line)
                if home_room_issue is not None:
                    issues.append(home_room_issue)
            class_key = _key(_value(row, "class_name"))
            if class_key in seen_class_names:
                issues.append(
                    _issue(
                        "courses",
                        "duplicate_in_batch",
                        "A turma está repetida no lote.",
                        line=row_line,
                        field="class_name",
                    )
                )
            seen_class_names.add(class_key)
            if (
                grade is not None
                and 10 <= grade <= 12
                and start is not None
                and end is not None
                and end > start
                and size is not None
            ):
                classes.append(
                    ClassImport(
                        _value(row, "class_name"),
                        grade,
                        start,
                        end,
                        size,
                        row_line,
                        home_room or None,
                    )
                )
        if not classes:
            issues.append(
                _issue(
                    "courses",
                    "course_without_classes",
                    "O curso será criado sem turmas.",
                    line=line,
                    field="class_name",
                    severity="warning",
                )
            )
        if name and abbreviation:
            for row in rows[1:]:
                if _value(row, "name") and _value(row, "name") != name:
                    issues.append(
                        _issue(
                            "courses",
                            "parent_contradiction",
                            "A sigla repete-se com nomes contraditórios.",
                            line=int(row["line"]),
                            field="name",
                        )
                    )
            result.append(CourseImport(abbreviation, name, tuple(classes), line))
    return tuple(result)


def _validate_teachers(
    parsed: ParsedResourceFile, snapshot: ImportSnapshot, issues: list[BulkImportIssue]
) -> tuple[TeacherImport, ...]:
    groups: dict[str, list[dict]] = defaultdict(list)
    existing = {_email(item.identifier) for item in snapshot.teachers}
    for row in parsed.rows:
        groups[_email(_value(row, "email"))].append(row)
    result = []
    for email, rows in groups.items():
        first = rows[0]
        line = int(first["line"])
        name = _value(first, "name")
        if not name:
            issues.append(
                _issue(
                    "teachers", "field_required", FIELD_REQUIRED_MESSAGE, line=line, field="name"
                )
            )
        if not _valid_email(email):
            issues.append(
                _issue(
                    "teachers",
                    "email_invalid",
                    "Indique um email válido.",
                    line=line,
                    field="email",
                )
            )
        if email in existing:
            issues.append(
                _issue(
                    "teachers",
                    "teacher_existing_forbidden",
                    "Professores existentes não podem ser referenciados pelo importador.",
                    line=line,
                    field="email",
                )
            )
        subjects = []
        seen_subjects = set()
        for row in rows:
            current_name = _value(row, "name")
            if current_name and name and current_name != name:
                issues.append(
                    _issue(
                        "teachers",
                        "parent_contradiction",
                        "O email repete-se com nomes contraditórios.",
                        line=int(row["line"]),
                        field="name",
                    )
                )
            subject = _value(row, "competency_subject")
            if subject and _key(subject) not in seen_subjects:
                subjects.append(subject)
                seen_subjects.add(_key(subject))
        if not subjects:
            issues.append(
                _issue(
                    "teachers",
                    "teacher_without_competencies",
                    "O professor será criado sem competências.",
                    line=line,
                    field="competency_subject",
                    severity="warning",
                )
            )
        if name and _valid_email(email):
            result.append(TeacherImport(name, email, tuple(subjects), line))
    return tuple(result)


def _validate_assignments(
    parsed: ParsedResourceFile, snapshot: ImportSnapshot, issues: list[BulkImportIssue]
) -> tuple[AssignmentImport, ...]:
    result = []
    seen = set()
    existing = {
        (_key(item.course_abbreviation), _key(item.class_name), _key(item.subject_name))
        for item in snapshot.assignments
    }
    for row in parsed.rows:
        line = int(row["line"])
        course = _value(row, "course_abbreviation").upper()
        class_name = _value(row, "class_name")
        subject = _value(row, "subject_name")
        teacher = _email(_value(row, "teacher_email")) or None
        for field_name, value in (
            ("course_abbreviation", course),
            ("class_name", class_name),
            ("subject_name", subject),
        ):
            if not value:
                issues.append(
                    _issue(
                        "assignments",
                        "field_required",
                        FIELD_REQUIRED_MESSAGE,
                        line=line,
                        field=field_name,
                    )
                )
        key = (_key(course), _key(class_name), _key(subject))
        if key in seen:
            issues.append(
                _issue(
                    "assignments",
                    "duplicate_in_batch",
                    "A atribuição está repetida no lote.",
                    line=line,
                )
            )
        if key in existing:
            issues.append(
                _issue(
                    "assignments",
                    "assignment_existing",
                    "A atribuição já existe na organização.",
                    line=line,
                )
            )
        seen.add(key)
        if teacher is None:
            issues.append(
                _issue(
                    "assignments",
                    "teacher_missing_warning",
                    "A atribuição ficará sem professor.",
                    line=line,
                    field="teacher_email",
                    severity="warning",
                )
            )
        result.append(AssignmentImport(course, class_name, subject, teacher, line))
    return tuple(result)


@dataclass(frozen=True)
class _AvailabilityTarget:
    """Where an availability row points: current-scores key, grouping key and identity."""

    current_key: int | None
    duplicate_key: object
    identity: tuple[str, str]
    alternation: bool = False


@dataclass
class _MergedAvailability:
    target: _AvailabilityTarget
    line: int
    scores: dict[tuple[int, int], int]
    changed_blocks: int = 0
    weeks: set[int] = field(default_factory=set)
    building_id: int | None = None
    building_code: str | None = None


def _row_week(
    resource: str,
    row: dict,
    target: _AvailabilityTarget,
    issues: list[BulkImportIssue],
) -> int | None:
    """Week of an availability line: blank means week 1; week 2 needs the teacher's alternation."""
    raw = _value(row, "week")
    line = int(row["line"])
    if raw not in ("", "1", "2"):
        issues.append(
            _issue(
                resource, "week_invalid", AVAILABILITY_WEEK_ERROR_MESSAGE, line=line, field="week"
            )
        )
        return None
    if raw == "2" and not target.alternation:
        issues.append(
            _issue(
                resource,
                "week_without_alternation",
                AVAILABILITY_WEEK_WITHOUT_ALTERNATION_MESSAGE,
                line=line,
                field="week",
            )
        )
        return None
    return int(raw or 1)


def _grid_buildings(snapshot: ImportSnapshot) -> list[ExistingBuilding]:
    return [building for building in snapshot.buildings if building.has_own_grid]


def _building_by_code(snapshot: ImportSnapshot, code: str) -> ExistingBuilding | None:
    folded = fold_text(code)
    for building in snapshot.buildings:
        if fold_text(building.code) == folded:
            return building
    return None


def _timeslots_for_building(
    snapshot: ImportSnapshot, building_id: int | None
) -> list[ExistingTimeslot]:
    if building_id is None:
        return list(snapshot.timeslots)
    tagged = [block for block in snapshot.timeslots if block.building_id == building_id]
    if tagged:
        return tagged
    if (
        not any(block.building_id is not None for block in snapshot.timeslots)
        and len(_grid_buildings(snapshot)) <= 1
    ):
        return list(snapshot.timeslots)
    return tagged


def _validate_availability(
    resource: str,
    parsed: ParsedResourceFile,
    snapshot: ImportSnapshot,
    current_scores: dict[int, dict[tuple[int, int], int]],
    resolve: Callable[[dict, list[BulkImportIssue]], _AvailabilityTarget | None],
    issues: list[BulkImportIssue],
    *,
    duplicate_code: str,
    duplicate_message: str,
    all_blank_message: str,
    allow_cargos: bool,
) -> list[_MergedAvailability]:
    """Validate a weekly grid shared by classes and teachers.

    ``resolve`` maps a row to its entity and records the resource-specific
    reference errors. Hours, days, weeks, cells, duplicates, the merged grid,
    changed blocks and the all-blank warning are shared by both resources.
    """
    grid_buildings = _grid_buildings(snapshot)
    requires_building = len(grid_buildings) > 1
    has_building_column = "building_code" in parsed.optional_fields
    if requires_building and not has_building_column:
        issues.append(
            _issue(
                resource,
                "building_required",
                BUILDING_REQUIRED_MESSAGE,
                line=1,
                field="building_code",
            )
        )
        return []
    grid_hours = sorted({block.start_time.strftime("%H:%M") for block in snapshot.timeslots})
    header_hours = set(parsed.hours)
    for hour, title in zip(parsed.hours, parsed.hour_titles, strict=True):
        if hour not in grid_hours:
            issues.append(
                _issue(
                    resource,
                    "unknown_hour",
                    f"A grelha não tem blocos que comecem às {hour}. Descarregue um modelo novo.",
                    line=1,
                    field=title,
                )
            )
    for hour in grid_hours:
        if hour not in header_hours:
            issues.append(
                _issue(
                    resource,
                    "missing_hour",
                    f"Falta a coluna {hour}. Descarregue um modelo novo.",
                    line=1,
                )
            )

    # Every day line of an entity merges into one aggregate, so the commit
    # replaces the whole grid exactly once per entity (D05, D14).
    entries: dict[object, _MergedAvailability] = {}
    seen: set[tuple[object, int, int]] = set()
    for row in parsed.rows:
        line = int(row["line"])
        target = resolve(row, issues)
        building_id: int | None = None
        building_code: str | None = None
        if target is not None:
            if has_building_column:
                raw_code = _value(row, "building_code")
                if not raw_code:
                    if requires_building:
                        issues.append(
                            _issue(
                                resource,
                                "building_required",
                                BUILDING_REQUIRED_MESSAGE,
                                line=line,
                                field="building_code",
                            )
                        )
                        continue
                    if len(grid_buildings) == 1:
                        building_id = grid_buildings[0].id
                        building_code = grid_buildings[0].code
                else:
                    building = _building_by_code(snapshot, raw_code)
                    if building is None:
                        issues.append(
                            _issue(
                                resource,
                                "building_unknown",
                                BUILDING_UNKNOWN_MESSAGE,
                                line=line,
                                field="building_code",
                            )
                        )
                        continue
                    if not building.has_own_grid:
                        issues.append(
                            _issue(
                                resource,
                                "building_no_grid",
                                BUILDING_NO_GRID_MESSAGE,
                                line=line,
                                field="building_code",
                            )
                        )
                        continue
                    building_id = building.id
                    building_code = building.code
            elif len(grid_buildings) == 1:
                building_id = grid_buildings[0].id
                building_code = grid_buildings[0].code
        row_blocks = _timeslots_for_building(snapshot, building_id)
        days_with_blocks = {block.day_of_week for block in row_blocks}
        timeslot_by_day_hour = {
            (block.day_of_week, block.start_time.strftime("%H:%M")): block.id
            for block in row_blocks
        }
        day = normalize_day(_value(row, "day"))
        day_valid = day is not None and day in days_with_blocks
        if not day_valid:
            issues.append(
                _issue(
                    resource,
                    "day_invalid",
                    AVAILABILITY_DAY_ERROR_MESSAGE,
                    line=line,
                    field="day",
                )
            )
        week = _row_week(resource, row, target, issues) if target is not None else None
        if target is not None:
            row_key = (
                (target.duplicate_key, building_id),
                day if day is not None else -1,
                week or 0,
            )
            if row_key in seen:
                issues.append(_issue(resource, duplicate_code, duplicate_message, line=line))
            seen.add(row_key)
        # A line without a valid day or entity cannot map cells to blocks. Its own
        # errors are already recorded, so skip cell lookups to avoid block noise.
        if target is None or not day_valid or week is None:
            continue
        entry_key = (target.duplicate_key, building_id)
        entry = entries.get(entry_key)
        if entry is None:
            entry = _MergedAvailability(
                target, line, {}, building_id=building_id, building_code=building_code
            )
            entries[entry_key] = entry
        entry.weeks.add(week)
        for title, hour in zip(parsed.hour_titles, parsed.hours, strict=True):
            cell = _value(row, title)
            if not cell:
                continue
            score, error_message = parse_mark(cell, allow_cargos=allow_cargos)
            if score is None:
                issues.append(
                    _issue(
                        resource,
                        "level_invalid",
                        error_message,
                        line=line,
                        field=title,
                    )
                )
                continue
            timeslot_id = timeslot_by_day_hour.get((day, hour))
            if timeslot_id is None:
                issues.append(
                    _issue(
                        resource,
                        "hour_without_block",
                        f"Este dia não tem bloco às {hour}. Deixe a célula vazia.",
                        line=line,
                        field=title,
                    )
                )
                continue
            entry.scores[(timeslot_id, week)] = score

    for entry in entries.values():
        visible_blocks = _timeslots_for_building(snapshot, entry.building_id)
        current = (
            current_scores.get(entry.target.current_key, {})
            if entry.target.current_key is not None
            else {}
        )
        entry.changed_blocks = sum(
            1
            for week in entry.weeks
            for block in visible_blocks
            if entry.scores.get((block.id, week)) != current.get((block.id, week))
        )
        visible_ids = {block.id for block in visible_blocks}
        resulting = {
            **{
                key: score
                for key, score in current.items()
                if key[1] not in entry.weeks or key[0] not in visible_ids
            },
            **entry.scores,
        }
        if visible_blocks and not resulting:
            issues.append(
                _issue(resource, "all_blocks_blank", all_blank_message, severity="warning")
            )
    return list(entries.values())


def _validate_class_availability(
    parsed: ParsedResourceFile,
    snapshot: ImportSnapshot,
    class_names: set[tuple[str, str]],
    class_ids: dict[tuple[str, str], int],
    issues: list[BulkImportIssue],
) -> tuple[ClassAvailabilityImport, ...]:
    def resolve(row: dict, issues: list[BulkImportIssue]) -> _AvailabilityTarget | None:
        course = _value(row, "course_abbreviation").upper()
        class_name = _value(row, "class_name")
        key = (course, _key(class_name))
        if key not in class_names:
            issues.append(
                _issue(
                    CLASS_AVAILABILITY,
                    "class_reference_missing",
                    "A turma referenciada não existe nesse curso.",
                    line=int(row["line"]),
                    field="class_name",
                )
            )
            return None
        return _AvailabilityTarget(class_ids.get(key), key, (course, class_name))

    merged = _validate_availability(
        CLASS_AVAILABILITY,
        parsed,
        snapshot,
        snapshot.class_availability,
        resolve,
        issues,
        duplicate_code="duplicate_class_day",
        duplicate_message="Esta turma já tem uma linha para este dia.",
        all_blank_message=(
            "A turma fica com todos os blocos em branco. "
            "Se tiver aulas, a geração do horário fica bloqueada."
        ),
        allow_cargos=False,
    )
    return tuple(
        ClassAvailabilityImport(
            entry.target.identity[0],
            entry.target.identity[1],
            entry.line,
            entry.scores,
            entry.changed_blocks,
            entry.building_id,
        )
        for entry in merged
    )


def _validate_teacher_availability(
    parsed: ParsedResourceFile,
    snapshot: ImportSnapshot,
    batch_teachers: tuple[TeacherImport, ...],
    issues: list[BulkImportIssue],
) -> tuple[TeacherAvailabilityImport, ...]:
    existing = {_email(teacher.identifier): teacher for teacher in snapshot.teachers}
    batch_names = {_email(teacher.email): teacher.name for teacher in batch_teachers}

    def resolve(row: dict, issues: list[BulkImportIssue]) -> _AvailabilityTarget | None:
        email = _email(_value(row, "teacher_email"))
        line = int(row["line"])
        # Resolution order (D04, D07, D08): missing email, then inactive, then active.
        if not email or (email not in existing and email not in batch_names):
            issues.append(
                _issue(
                    TEACHER_AVAILABILITY,
                    "teacher_reference_missing",
                    _unknown_teacher_message(
                        email, "Não existe nenhum professor com este email.", snapshot.teachers
                    ),
                    line=line,
                    field="teacher_email",
                )
            )
            return None
        if email in batch_names:
            # A teacher created in the same batch starts from an all-neutral grid (D08).
            return _AvailabilityTarget(None, email, (batch_names[email], email))
        teacher = existing[email]
        if not teacher.is_active:
            issues.append(
                _issue(
                    TEACHER_AVAILABILITY,
                    "teacher_inactive",
                    "Este professor está arquivado ou já não leciona. Retire a linha ou "
                    "reative-o na Equipa.",
                    line=line,
                    field="teacher_email",
                )
            )
            return None
        return _AvailabilityTarget(teacher.id, email, (teacher.name, email), teacher.alternation)

    merged = _validate_availability(
        TEACHER_AVAILABILITY,
        parsed,
        snapshot,
        snapshot.teacher_availability,
        resolve,
        issues,
        duplicate_code="duplicate_teacher_day",
        duplicate_message="Este professor já tem uma linha para este dia.",
        all_blank_message=(
            "O professor fica com todos os blocos em branco. "
            "Se tiver aulas, a geração do horário fica bloqueada."
        ),
        allow_cargos=True,
    )
    return tuple(
        TeacherAvailabilityImport(
            entry.target.identity[0],
            entry.target.identity[1],
            entry.line,
            entry.scores,
            entry.changed_blocks,
            tuple(sorted(entry.weeks)),
            entry.building_id,
        )
        for entry in merged
    )


def _strict_hour(value: str) -> int | None:
    try:
        return int(value)
    except ValueError:
        return None


def _teacher_presence_hours(
    row: dict, issues: list[BulkImportIssue]
) -> tuple[int | None, int | None]:
    """Return ``(minimum, max_gap)``; no minimum means no rule, gap defaults to 1."""
    line = int(row["line"])
    raw_minimum = _value(row, "minimum_hours")
    raw_gap = _value(row, "max_gap_hours")
    minimum = _strict_hour(raw_minimum) if raw_minimum else None
    if raw_minimum and (minimum is None or not 1 <= minimum <= 12):
        issues.append(
            _issue(
                TEACHER_PRESENCE,
                "minimum_hours_invalid",
                TEACHER_PRESENCE_MINIMUM_ERROR_MESSAGE,
                line=line,
                field="minimum_hours",
            )
        )
        minimum = None
    if raw_gap and not raw_minimum:
        issues.append(
            _issue(
                TEACHER_PRESENCE,
                "max_gap_hours_without_minimum",
                TEACHER_PRESENCE_GAP_WITHOUT_MINIMUM_MESSAGE,
                line=line,
                field="max_gap_hours",
            )
        )
        return None, None
    max_gap = _strict_hour(raw_gap) if raw_gap else None
    if raw_gap and (max_gap is None or not 0 <= max_gap <= 12):
        issues.append(
            _issue(
                TEACHER_PRESENCE,
                "max_gap_hours_invalid",
                TEACHER_PRESENCE_GAP_ERROR_MESSAGE,
                line=line,
                field="max_gap_hours",
            )
        )
        max_gap = None
    if raw_minimum and not raw_gap and minimum is not None:
        max_gap = 1
    return minimum, max_gap


def _validate_teacher_presence(
    parsed: ParsedResourceFile,
    known_teacher_emails: set[str],
    existing_teachers: Iterable[ExistingTeacher],
    issues: list[BulkImportIssue],
) -> tuple[TeacherPresenceImport, ...]:
    result = []
    seen: set[str] = set()
    for row in parsed.rows:
        line = int(row["line"])
        before = len(issues)
        email = _email(_value(row, "email"))
        lunch = normalize_yes_no(_value(row, "lunch"))
        if lunch is None:
            issues.append(
                _issue(
                    TEACHER_PRESENCE,
                    "lunch_invalid",
                    TEACHER_PRESENCE_LUNCH_ERROR_MESSAGE,
                    line=line,
                    field="lunch",
                )
            )
        minimum, max_gap = _teacher_presence_hours(row, issues)
        if email in seen:
            issues.append(
                _issue(
                    TEACHER_PRESENCE,
                    "duplicate_in_batch",
                    TEACHER_PRESENCE_DUPLICATE_EMAIL_MESSAGE,
                    line=line,
                    field="email",
                )
            )
        elif email not in known_teacher_emails:
            issues.append(
                _issue(
                    TEACHER_PRESENCE,
                    "teacher_reference_missing",
                    _unknown_teacher_message(
                        email, TEACHER_PRESENCE_UNKNOWN_TEACHER_MESSAGE, existing_teachers
                    ),
                    line=line,
                    field="email",
                )
            )
        seen.add(email)
        if len(issues) == before:
            result.append(TeacherPresenceImport(email, lunch, minimum, max_gap, line))
    return tuple(result)


def _hours_to_minutes(raw: str) -> int | None:
    """Whole minutes of a typed number of hours; 10,333 is the 10,3333 the model prints."""
    try:
        hours = Decimal(raw.replace(",", "."))
        minutes = hours * 60
    except ArithmeticError:  # not a number, or an exponent too large to compute
        return None
    if not hours.is_finite() or abs(hours) > MAX_OPENING_HOURS:
        return None
    rounded = int(minutes.to_integral_value())
    return rounded if abs(minutes - rounded) <= Decimal("0.05") else None


def _opening_label(item: ExistingOpeningModule) -> str:
    return f"{item.course_abbreviation} {item.class_name}"


def _opening_issue(code: str, message: str, line: int | None, field: str | None = None):
    return _issue(OPENING_HOURS, code, message, line=line, field=field)


class _OpeningIndex:
    """The class modules of the file's school year, keyed by what a line names."""

    def __init__(self, modules: Iterable[ExistingOpeningModule]) -> None:
        self.class_ids: dict[tuple[str, str], set[int]] = defaultdict(set)
        self.subjects: set[tuple[str, str, str]] = set()
        self.modules: dict[tuple[str, str, str, int], list[ExistingOpeningModule]] = defaultdict(
            list
        )
        for item in modules:
            course, class_name = item.course_abbreviation.upper(), _key(item.class_name)
            subject = _key(item.subject_name)
            self.class_ids[(course, class_name)].add(item.class_id)
            self.subjects.add((course, class_name, subject))
            self.modules[(course, class_name, subject, item.module_order)].append(item)


def _opening_reference(
    row: dict, index: _OpeningIndex
) -> tuple[ExistingOpeningModule | None, BulkImportIssue | None]:
    """Find the class module a line names, or the first part of it that is wrong."""
    line = int(row["line"])
    course = _value(row, "course_abbreviation").upper()
    class_name = _key(_value(row, "class_name"))
    subject = _key(_value(row, "subject_name"))
    classes = index.class_ids.get((course, class_name), set())
    if not classes:
        return None, _opening_issue(
            "class_reference_missing", OPENING_CLASS_MESSAGE, line, "class_name"
        )
    if len(classes) > 1:
        return None, _opening_issue(
            "class_ambiguous", OPENING_CLASS_AMBIGUOUS_MESSAGE, line, "class_name"
        )
    if (course, class_name, subject) not in index.subjects:
        return None, _opening_issue(
            "subject_reference_missing", OPENING_SUBJECT_MESSAGE, line, "subject_name"
        )
    order = _strict_hour(_value(row, "module_order"))
    found = index.modules.get((course, class_name, subject, order), []) if order else []
    if len(found) > 1:
        return None, _opening_issue(
            "module_ambiguous", OPENING_MODULE_AMBIGUOUS_MESSAGE, line, "module_order"
        )
    typed_name = _value(row, "module_name")
    if not found or (typed_name and _key(typed_name) != _key(found[0].module_name)):
        return None, _opening_issue(
            "module_reference_missing", OPENING_MODULE_MESSAGE, line, "module_order"
        )
    return found[0], None


def _opening_where(module: ExistingOpeningModule) -> str:
    return f"{_opening_label(module)}, módulo {module.module_name}: "


def _opening_checks(
    module: ExistingOpeningModule, minutes: int, line: int
) -> BulkImportIssue | None:
    """The first rule the hours of one line break: teacher, module hours, hours already counted."""
    required = format_hours(module.required_minutes)
    where = _opening_where(module)
    if minutes > 0 and not module.has_teacher:
        return _opening_issue(
            "module_without_teacher", where + OPENING_NO_TEACHER_MESSAGE, line, "hours_given"
        )
    if minutes > module.required_minutes:
        return _opening_issue(
            "hours_above_module",
            f"{where}{format_hours(minutes)} h passam as {required} h que o módulo tem nesta turma.",
            line,
            "hours_given",
        )
    if minutes + module.other_minutes > module.required_minutes:
        return _opening_issue(
            "hours_above_counted",
            f"{where}{format_hours(minutes)} h mais as {format_hours(module.other_minutes)} h que o "
            f"Cronos já contou passam as {required} h que o módulo tem nesta turma.",
            line,
            "hours_given",
        )
    return None


def _joint_warnings(
    snapshot: ImportSnapshot,
    final: dict[tuple[int, int], int],
    lines: dict[tuple[int, int], int],
) -> list[BulkImportIssue]:
    """W12: a joint module whose classes end with different hours given; the late class catches up."""
    groups: dict[tuple[int, int], list[ExistingOpeningModule]] = defaultdict(list)
    for module in snapshot.opening_modules:
        if module.joint_group_id is not None:
            groups[(module.joint_group_id, module.module_id)].append(module)
    warnings = []
    for members in groups.values():
        totals = {
            (item.class_id, item.module_id): final.get(
                (item.class_id, item.module_id), item.recorded_minutes
            )
            + item.other_minutes
            for item in members
        }
        if len(set(totals.values())) < 2:
            continue
        detail = "; ".join(
            f"{_opening_label(item)}: {format_hours(totals[(item.class_id, item.module_id)])} h"
            for item in sorted(members, key=_opening_sort_key)
        )
        warnings.extend(
            _issue(
                OPENING_HOURS,
                "joint_hours_differ",
                f"Aula conjunta com horas dadas diferentes ({detail}). "
                "A turma atrasada recupera sozinha.",
                line=lines[(item.class_id, item.module_id)],
                field="hours_given",
                severity="warning",
            )
            for item in sorted(members, key=_opening_sort_key)
            if (item.class_id, item.module_id) in lines
        )
    return warnings


def _validate_opening_hours(
    parsed: ParsedResourceFile, snapshot: ImportSnapshot, issues: list[BulkImportIssue]
) -> tuple[OpeningHoursImport, ...]:
    if snapshot.opening_year_id is None:
        issues.append(_opening_issue("school_year_missing", OPENING_YEAR_MISSING_MESSAGE, None))
        return ()
    index = _OpeningIndex(snapshot.opening_modules)
    result: list[OpeningHoursImport] = []
    seen: set[tuple[int, int]] = set()
    lines: dict[tuple[int, int], int] = {}
    final: dict[tuple[int, int], int] = {}
    used_room: dict[int, int] = defaultdict(int)
    for row in parsed.rows:
        line = int(row["line"])
        raw = _value(row, "hours_given")
        module, problem = _opening_reference(row, index)
        if problem is not None:
            # An ambiguous line with an empty cell changes nothing, so it must not block.
            if raw or not problem.code.endswith("_ambiguous"):
                issues.append(problem)
            continue
        identity = (module.class_id, module.module_id)
        if identity in seen:
            issues.append(
                _opening_issue(
                    "duplicate_in_batch", OPENING_DUPLICATE_MESSAGE, line, "module_order"
                )
            )
            continue
        seen.add(identity)
        lines[identity] = line
        if not raw:
            continue
        minutes = _hours_to_minutes(raw)
        if minutes is None:
            issues.append(
                _opening_issue("hours_invalid", OPENING_HOURS_INVALID_MESSAGE, line, "hours_given")
            )
            continue
        if minutes < 0:
            issues.append(
                _opening_issue(
                    "hours_negative", OPENING_HOURS_NEGATIVE_MESSAGE, line, "hours_given"
                )
            )
            continue
        # The value already recorded changes nothing, so an untouched model always loads.
        if minutes != module.recorded_minutes:
            problem = _opening_checks(module, minutes, line) or _opening_debt_room(
                module, minutes, line, used_room
            )
            if problem is not None:
                issues.append(problem)
                continue
        final[identity] = minutes
        result.append(
            OpeningHoursImport(
                module.class_id,
                module.subject_id,
                module.module_id,
                minutes,
                module.recorded_minutes,
                line,
            )
        )
    issues.extend(_joint_warnings(snapshot, final, lines))
    return tuple(result)


def _opening_debt_room(
    module: ExistingOpeningModule, minutes: int, line: int, used_room: dict[int, int]
) -> BulkImportIssue | None:
    """Open debt keeps minutes free: the increases of one assignment must fit in what is left."""
    if module.debt_room_minutes is None or not module.assignment_id:
        return None
    used_room[module.assignment_id] += max(0, minutes - module.recorded_minutes)
    if used_room[module.assignment_id] <= module.debt_room_minutes:
        return None
    return _opening_issue(
        "hours_above_open_debt",
        f"{_opening_where(module)}há horas por recuperar nesta disciplina: só cabem mais "
        f"{format_hours(module.debt_room_minutes)} h antes de as saldar.",
        line,
        "hours_given",
    )


def _opening_preview(changed: list[OpeningHoursImport], snapshot: ImportSnapshot) -> list[dict]:
    """Every changed line, outside the generic 100-item cut: the screen lists them all."""
    by_identity = {(item.class_id, item.module_id): item for item in snapshot.opening_modules}
    items = []
    for change in changed:
        module = by_identity[(change.class_id, change.module_id)]
        items.append(
            {
                "resource": OPENING_HOURS,
                "course_abbreviation": module.course_abbreviation,
                "class_name": module.class_name,
                "subject_name": module.subject_name,
                "module_name": module.module_name,
                "minutes_before": change.current_minutes,
                "minutes_after": change.minutes,
                "line": change.line,
            }
        )
    return items


def _validate_room_courses(
    rooms: tuple[RoomImport, ...],
    courses: tuple[CourseImport, ...],
    snapshot: ImportSnapshot,
    issues: list[BulkImportIssue],
) -> None:
    known = {item.abbreviation.upper() for item in (*courses, *snapshot.courses)}
    issues.extend(
        _issue(
            "rooms",
            "course_not_found",
            ROOM_COURSE_NOT_FOUND_MESSAGE,
            line=room.line,
            field="courses",
        )
        for room in rooms
        if not known.issuperset(room.course_abbreviations)
    )


def validate_import(
    files: dict[str, ParsedResourceFile], snapshot: ImportSnapshot
) -> ValidationResult:
    issues: list[BulkImportIssue] = [issue for parsed in files.values() for issue in parsed.issues]
    rooms = _validate_rooms(files["rooms"], snapshot, issues) if "rooms" in files else ()
    subjects = (
        _validate_subjects(files["subjects"], snapshot, issues) if "subjects" in files else ()
    )
    courses = (
        _validate_courses(files["courses"], snapshot, rooms, issues) if "courses" in files else ()
    )
    _validate_room_courses(rooms, courses, snapshot, issues)
    room_types = _batch_room_types(rooms, subjects, snapshot)
    teachers = (
        _validate_teachers(files["teachers"], snapshot, issues) if "teachers" in files else ()
    )
    assignments = (
        _validate_assignments(files["assignments"], snapshot, issues)
        if "assignments" in files
        else ()
    )

    subject_names = {_key(item.name) for item in subjects} | {
        _key(item.name) for item in snapshot.subjects
    }
    course_abbreviations = {item.abbreviation.upper() for item in courses} | {
        item.abbreviation.upper() for item in snapshot.courses
    }
    class_names = {(item.course_abbreviation.upper(), _key(item.name)) for item in snapshot.classes}
    class_ids = {
        (item.course_abbreviation.upper(), _key(item.name)): item.id for item in snapshot.classes
    }
    class_names.update(
        (course.abbreviation.upper(), _key(cls.name))
        for course in courses
        for cls in course.classes
    )
    class_availability = (
        _validate_class_availability(
            files[CLASS_AVAILABILITY], snapshot, class_names, class_ids, issues
        )
        if CLASS_AVAILABILITY in files
        else ()
    )
    teacher_availability = (
        _validate_teacher_availability(files[TEACHER_AVAILABILITY], snapshot, teachers, issues)
        if TEACHER_AVAILABILITY in files
        else ()
    )
    teacher_emails = {_email(item.email) for item in teachers}
    existing_teacher_emails = {_email(item.identifier) for item in snapshot.teachers}
    inferred: dict[str, set[str]] = defaultdict(set)
    for teacher in teachers:
        inferred[teacher.email].update(teacher.competency_subjects)
        for competency_subject in teacher.competency_subjects:
            if _key(competency_subject) not in subject_names:
                issues.append(
                    _issue(
                        "teachers",
                        "competency_subject_reference_missing",
                        "A disciplina da competência não existe.",
                        line=teacher.line,
                        field="competency_subject",
                    )
                )
    for assignment in assignments:
        if assignment.course_abbreviation.upper() not in course_abbreviations:
            issues.append(
                _issue(
                    "assignments",
                    "course_reference_missing",
                    "O curso referenciado não existe.",
                    line=assignment.line,
                    field="course_abbreviation",
                )
            )
        if (assignment.course_abbreviation.upper(), _key(assignment.class_name)) not in class_names:
            issues.append(
                _issue(
                    "assignments",
                    "class_reference_missing",
                    "A turma referenciada não existe nesse curso.",
                    line=assignment.line,
                    field="class_name",
                )
            )
        if _key(assignment.subject_name) not in subject_names:
            issues.append(
                _issue(
                    "assignments",
                    "subject_reference_missing",
                    "A disciplina referenciada não existe.",
                    line=assignment.line,
                    field="subject_name",
                )
            )
        if assignment.teacher_email:
            if assignment.teacher_email in existing_teacher_emails:
                issues.append(
                    _issue(
                        "assignments",
                        "teacher_existing_forbidden",
                        "Professores existentes não podem ser usados em atribuições importadas.",
                        line=assignment.line,
                        field="teacher_email",
                    )
                )
            elif assignment.teacher_email not in teacher_emails:
                issues.append(
                    _issue(
                        "assignments",
                        "teacher_not_in_batch",
                        "O professor deve ser criado no mesmo lote.",
                        line=assignment.line,
                        field="teacher_email",
                    )
                )
            else:
                inferred[assignment.teacher_email].add(assignment.subject_name)

    known_teacher_emails = teacher_emails | existing_teacher_emails
    teacher_presence = (
        _validate_teacher_presence(
            files[TEACHER_PRESENCE], known_teacher_emails, snapshot.teachers, issues
        )
        if TEACHER_PRESENCE in files
        else ()
    )

    opening_hours = (
        _validate_opening_hours(files[OPENING_HOURS], snapshot, issues)
        if OPENING_HOURS in files
        else ()
    )
    opening_changed = [item for item in opening_hours if item.minutes != item.current_minutes]

    new_room_types = [item for item in room_types if item.is_new]
    counts = {
        "room_types": len(new_room_types),
        "rooms": len(rooms),
        "subjects": len(subjects),
        "modules": sum(len(item.modules) for item in subjects),
        "courses": len(courses),
        "classes": sum(len(item.classes) for item in courses),
        "teachers": len(teachers),
        "competencies": sum(len(values) for values in inferred.values()),
        "assignments": len(assignments),
        CLASS_AVAILABILITY: len(class_availability),
        TEACHER_AVAILABILITY: len(teacher_availability),
        TEACHER_PRESENCE: len(teacher_presence),
        OPENING_HOURS: len(opening_hours),
        f"{OPENING_HOURS}_changed": len(opening_changed),
    }
    # Availability rows sit outside the generic 100-item cut (D15); the interface
    # tables show every class and teacher row they receive.
    generic_preview = (
        [{"resource": "room_types", "name": item.name} for item in new_room_types]
        + [{"resource": "rooms", "name": item.name, "line": item.line} for item in rooms]
        + [
            {
                "resource": "subjects",
                "name": item.name,
                "modules": len(item.modules),
                "line": item.line,
            }
            for item in subjects
        ]
        + [
            {
                "resource": "courses",
                "abbreviation": item.abbreviation,
                "classes": len(item.classes),
                "line": item.line,
            }
            for item in courses
        ]
        + [{"resource": "teachers", "email": item.email, "line": item.line} for item in teachers]
        + [
            {
                "resource": "assignments",
                "course_abbreviation": item.course_abbreviation,
                "class_name": item.class_name,
                "subject_name": item.subject_name,
                "line": item.line,
            }
            for item in assignments
        ]
    )
    availability_preview = [
        {
            "resource": CLASS_AVAILABILITY,
            "course_abbreviation": item.course_abbreviation,
            "class_name": item.class_name,
            "changed_blocks": item.changed_blocks,
            "line": item.line,
        }
        for item in sorted(
            class_availability,
            key=lambda item: (-item.changed_blocks, item.course_abbreviation, item.class_name),
        )
    ] + [
        {
            "resource": TEACHER_AVAILABILITY,
            "teacher_name": item.teacher_name,
            "teacher_email": item.teacher_email,
            "changed_blocks": item.changed_blocks,
            "line": item.line,
        }
        for item in sorted(
            teacher_availability,
            key=lambda item: (
                -item.changed_blocks,
                item.teacher_name.casefold(),
                item.teacher_email,
            ),
        )
    ]
    preview = tuple(
        generic_preview[:100] + availability_preview + _opening_preview(opening_changed, snapshot)
    )
    return ValidationResult(
        tuple(issues),
        rooms,
        subjects,
        courses,
        teachers,
        assignments,
        class_availability,
        teacher_availability,
        counts,
        preview,
        {email: tuple(sorted(values, key=_key)) for email, values in inferred.items()},
        teacher_presence,
        room_types=room_types,
        opening_hours=opening_hours,
    )
