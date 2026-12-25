export const emptyForm = () => ({
  name: '',
  teacherId: '',
  roomId: '',
  subjectId: '',
  hours: '',
  minutes: '',
  lessonsPerDay: '1',
  startsOn: '',
  endsOn: '',
  classes: [],
})

export function formFromGroup(group) {
  return {
    name: group.name,
    teacherId: String(group.teacher.id),
    roomId: String(group.room.id),
    subjectId: group.subject ? String(group.subject.id) : '',
    hours: String(Math.floor(group.weekly_minutes / 60)),
    minutes: String(group.weekly_minutes % 60),
    lessonsPerDay: String(group.lessons_per_day),
    startsOn: group.starts_on ?? '',
    endsOn: group.ends_on ?? '',
    // Without a subject there is no link to keep: a subject chosen later starts linked.
    classes: group.classes.map((row) => ({
      classId: row.id,
      count: String(row.student_count),
      linked: group.subject ? row.linked : true,
    })),
  }
}

const weeklyMinutes = (form) => Number(form.hours || 0) * 60 + Number(form.minutes || 0)

export const studentTotal = (form) => form.classes.reduce((total, row) => total + Number(row.count || 0), 0)

export function groupBody(form) {
  const subjectId = form.subjectId ? Number(form.subjectId) : null
  return {
    name: form.name.trim(),
    teacher_id: Number(form.teacherId),
    room_id: Number(form.roomId),
    subject_id: subjectId,
    weekly_minutes: weeklyMinutes(form),
    lessons_per_day: Number(form.lessonsPerDay),
    starts_on: form.startsOn || null,
    ends_on: form.endsOn || null,
    classes: form.classes.map((row) => ({
      class_id: row.classId,
      student_count: Number(row.count),
      // The server refuses a linked class when there is no subject to link to.
      linked: subjectId !== null && row.linked,
    })),
  }
}

const isCount = (value) => {
  const count = Number(value)
  return Number.isInteger(count) && count >= 1 && count <= 100
}

/** Error text per field; student numbers are listed per class under `counts`. */
export function validateForm(form) {
  const errors = {}
  if (!form.name.trim()) errors.name = 'Escreva o nome do grupo.'
  if (!form.teacherId) errors.teacherId = 'Escolha o professor.'
  if (!form.roomId) errors.roomId = 'Escolha a sala.'
  const minutes = weeklyMinutes(form)
  if (!Number.isInteger(minutes) || minutes < 5 || minutes > 2400 || minutes % 5) {
    errors.time = 'Indique um tempo por semana entre 5 minutos e 40 horas, em múltiplos de 5 minutos.'
  }
  if (!form.classes.length) errors.classes = 'Escolha pelo menos uma turma.'
  else if (form.classes.length > 12) errors.classes = 'Um grupo tem no máximo 12 turmas.'
  const counts = Object.fromEntries(form.classes
    .filter((row) => !isCount(row.count))
    .map((row) => [row.classId, 'Indique o número de alunos (de 1 a 100).']))
  if (Object.keys(counts).length) errors.counts = counts
  if (form.startsOn && form.endsOn && form.endsOn < form.startsOn) {
    errors.endsOn = 'A data de fim não pode ser antes da data de início.'
  }
  return errors
}

/** A new form with the same teacher, room, subject and time, for classes set aside. */
export function followUpForm(form, classes) {
  const { teacherId, roomId, subjectId, hours, minutes, lessonsPerDay, startsOn, endsOn } = form
  return { ...emptyForm(), teacherId, roomId, subjectId, hours, minutes, lessonsPerDay, startsOn, endsOn, classes }
}
