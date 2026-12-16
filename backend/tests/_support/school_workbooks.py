"""Invented school plan workbooks for tests.

``school_plan_sheets`` returns plain rows (the shape that ``workbook_reader`` gives);
``workbook_bytes`` writes them as .xlsx. Every name and code is made up.
"""

from __future__ import annotations

import io

SHEET_HEADERS = {
    "DSD": ["Número de Processo", "Docente: Nome", "", "", "", "Carga anual"]
    + [""] * 15
    + ["Ativo"],
    "Matrizes": ["", "Ano", "Curso", "Disciplina", "N.º", "Módulos/UFCD", "Horas", "Docente"],
    "Abreviaturas": ["", "Disciplina", "Abreviatura E-Schooling"],
}


def school_plan_sheets(
    *,
    classes: int = 2,
    teachers: int = 4,
    subjects_per_class: int = 2,
    modules_per_subject: int = 2,
    joint_pairs: int = 0,
    inactive_teachers: int = 0,
    noise_abbreviations: int = 0,
) -> dict[str, list[list]]:
    """Plan of ``classes`` classes; classes 2j and 2j+1 share one grade.

    The first subject of the second class of each joint pair has hours 0 and the same teacher
    as the first class, so the pair can be deduced from the file alone.
    """
    names = [f"Professor {index:03d}" for index in range(teachers)]
    hours_by_teacher = [0.0] * teachers
    matrix_rows: list[list] = []
    used_subjects: list[str] = []
    for class_index in range(classes):
        grade = 10 + (class_index // 2) % 3
        course = f"ABC-G{class_index:02d}"
        is_joint_copy = class_index % 2 == 1 and class_index // 2 < joint_pairs
        for subject_index in range(subjects_per_class):
            subject = (
                f"Disciplina {(class_index // 2 * subjects_per_class + subject_index) % 50:02d}"
            )
            if subject not in used_subjects:
                used_subjects.append(subject)
            teacher = (class_index // 2 * 7 + subject_index) % teachers
            for module_index in range(modules_per_subject + subject_index % 2):
                hours = 6.0 + module_index * 1.5 + subject_index % 3
                joint_zero = is_joint_copy and subject_index == 0
                matrix_rows.append(
                    [
                        "",
                        grade,
                        course,
                        subject,
                        f"{subject_index:02d}{module_index}",
                        f"Módulo {subject_index}-{module_index}",
                        0 if joint_zero else hours,
                        names[teacher],
                    ]
                )
                if not joint_zero:
                    hours_by_teacher[teacher] += hours
    first_inactive = teachers - inactive_teachers
    dsd = [
        [f"{index + 1:05d}", names[index], "", "", "", hours_by_teacher[index]]
        + [""] * 15
        + ["Sim" if index < first_inactive else "Não"]
        for index in range(teachers)
    ]
    abbreviations = [
        ["", subject, f"AB{number:03d}"] for number, subject in enumerate(used_subjects)
    ]
    abbreviations += [["", f"Outra disciplina {n}", f"OX{n}"] for n in range(noise_abbreviations)]
    return {
        "DSD": [list(SHEET_HEADERS["DSD"]), *dsd],
        "Matrizes": [list(SHEET_HEADERS["Matrizes"]), *matrix_rows],
        "Abreviaturas": [list(SHEET_HEADERS["Abreviaturas"]), *abbreviations],
    }


def real_scale_sheets() -> dict[str, list[list]]:
    """About 1 500 module rows, 36 classes, 92 teachers, 6 joint pairs (the pilot size)."""
    return school_plan_sheets(
        classes=36,
        teachers=92,
        subjects_per_class=12,
        modules_per_subject=3,
        joint_pairs=6,
        inactive_teachers=4,
        noise_abbreviations=8000,
    )


def workbook_bytes(sheets: dict[str, list[list]]) -> bytes:
    from openpyxl import Workbook

    workbook = Workbook(write_only=True)
    for name, rows in sheets.items():
        sheet = workbook.create_sheet(name)
        for row in rows:
            sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def school_plan_workbook(**options) -> bytes:
    return workbook_bytes(school_plan_sheets(**options))
