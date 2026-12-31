import { getApiErrorMessage } from './apiErrors'

const FALLBACK = 'Não é possível'

const REASON_LABELS = {
  PAST: 'Hora já passada',
  OUT_OF_CALENDAR: 'Sem aulas neste dia',
  NO_HOURS_LEFT: 'Sem horas por dar',
  OTHER_LENGTH: 'Duração diferente',
  CLASS_BUSY: 'Turma ocupada',
  TEACHER_BUSY: 'Professor ocupado',
  CLASS_UNAVAILABLE: 'Turma indisponível',
  TEACHER_UNAVAILABLE: 'Professor indisponível',
  SCHOOL_RULE: 'Regra da escola',
  LUNCH: 'Almoço',
  CLASS_HOURS: 'Limite de horas da turma',
  SHORT_DAY: 'Deixa um dia curto',
  TEACHER_HOURS: 'Limite de horas do professor',
  TEACHER_PRESENCE: 'Presença do professor',
  BLOCK: 'Bloco da disciplina',
  MODULE_ORDER: 'Ordem dos módulos',
  TRAVEL: 'Sem tempo para a viagem',
  NO_ROOM: 'Sem sala livre',
  INVALID: 'Não é possível',
}

const NOTICE_LABELS = {
  TEACHER_DISCOURAGED: 'Bloco Adicional do professor',
  CLASS_GAP: 'Abre um tempo livre na turma',
  OTHER_ROOM: 'Muda de sala',
  SHORT_DAY: 'Deixa um dia curto',
  GROUP_DAY_HOURS: 'Dia com muitas horas por causa de um grupo',
}

const LOCK_LABELS = {
  STARTED: 'Esta aula já começou.',
  RECORDED: 'Esta aula já tem registo.',
  FIXED_TIME: 'Esta aula tem hora marcada numa regra. Mude-a em Regras.',
  OUTDATED: 'O professor, os módulos ou as horas desta disciplina mudaram. Atualize o horário antes de mudar esta aula.',
}

const labelOf = (labels, code) => (
  typeof code === 'string' && Object.hasOwn(labels, code) ? labels[code] : FALLBACK
)

export const reasonLabel = (code) => labelOf(REASON_LABELS, code)
const noticeLabel = (code) => labelOf(NOTICE_LABELS, code)
/** The notices of one place in one sentence: "Muda de sala, abre um tempo livre na turma". */
export const noticesText = (codes) => (codes ?? []).map((code, index) => (
  index === 0 ? noticeLabel(code) : lowerFirst(noticeLabel(code))
)).join(', ')
export const lockLabel = (code) => labelOf(LOCK_LABELS, code)

export const lowerFirst = (text) => text.charAt(0).toLowerCase() + text.slice(1)

export function lessonRemovedToast(codes) {
  const notices = noticesText(codes)
  return `Aula removida. As horas ficaram por colocar.${notices ? ` ${notices}.` : ''}`
}

const REFUSAL_PREFIXES = {
  remove: 'A aula não pode ser removida',
  undo: 'A mudança não pode ser desfeita',
}

export function lessonEditErrorMessage(error, fallback, action = 'move') {
  const detail = error?.response?.data?.detail
  const code = detail && typeof detail === 'object' && !Array.isArray(detail) ? detail.code : null
  if (code === 'lesson_edit_refused') {
    const reasons = Array.isArray(detail?.context?.reasons) ? detail.context.reasons : []
    const prefix = REFUSAL_PREFIXES[action] ?? 'A aula não pode ficar aí'
    return `${prefix}: ${lowerFirst(reasonLabel(reasons[0]))}. Nada foi mudado.`
  }
  if (code === 'lesson_changed') {
    return 'Esta aula mudou entretanto. O horário foi atualizado.'
  }
  if (code === 'lesson_edit_locked') {
    return lockLabel(detail?.context?.lock)
  }
  return getApiErrorMessage(error, fallback)
}
