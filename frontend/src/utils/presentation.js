export function formatGradeLevel(gradeLevel) {
  return gradeLevel == null || gradeLevel === '' ? '—' : `${gradeLevel}.º ano`
}

// A room named "Sala 101" already says what it is; "L-03" needs the prefix.
// The word must end at the prefix, so "Salão 2" still gets it.
const hasSalaPrefix = (name) => {
  const folded = String(name ?? '').normalize('NFD').replace(/\p{M}/gu, '').trim().toLowerCase()
  return /^sala(?![a-z])/.test(folded)
}

export function homeRoomHeading(roomName) {
  const name = String(roomName ?? '').trim()
  return hasSalaPrefix(name) ? name : `Sala ${name}`
}

export function homeRoomSentenceSubject(roomName) {
  const name = String(roomName ?? '').trim()
  return hasSalaPrefix(name) ? `A ${name}` : `A sala ${name}`
}

const TIMESHEET_STATUSES = Object.freeze({
  OPEN: { label: 'Aberta', color: 'secondary', background: '#f8f9fa' },
  SUBMITTED: { label: 'Submetida', color: 'info', background: '#fff3cd' },
  APPROVED: { label: 'Aprovada', color: 'success', background: '#d1e7dd' },
})

export function getTimesheetStatus(status) {
  return TIMESHEET_STATUSES[status] ?? { label: status || '—', color: 'secondary', background: '#e7f1ff' }
}

const LESSON_LOG_STATUSES = Object.freeze({
  PENDING: { label: 'Planeado', stateClass: 'zen-state-planned', badge: 'secondary' },
  COMPLETED: { label: 'Concluída ✓', stateClass: 'zen-state-given', badge: 'success' },
  OCCURRENCE: { label: 'Ocorrência', stateClass: 'zen-state-gap', badge: 'warning' },
  SUBMITTED: { label: 'A aguardar aprovação', stateClass: 'zen-state-open', badge: 'info' },
  REJECTED: { label: 'Rejeitada', stateClass: 'zen-state-gap', badge: 'warning' },
})

export function getLessonLogStatus(status) {
  return LESSON_LOG_STATUSES[status] ?? LESSON_LOG_STATUSES.PENDING
}

export const GENERATION_STATUS_LABELS = Object.freeze({
  QUEUED: 'Geração em fila',
  RUNNING: 'A gerar horário',
  CANCEL_REQUESTED: 'A cancelar geração',
  CANCELED: 'Geração cancelada',
  SUCCEEDED: 'Rascunho pronto para revisão',
  NO_VALID_OUTPUT: 'Não foi possível gerar um horário válido',
  FAILED: 'Erro na geração',
})
