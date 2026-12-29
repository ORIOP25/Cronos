import { BLOCK_ERROR_MESSAGES } from './subjectBlocks'
import { humanizeOperationalDetail, TXT } from './terminology'
import { homeRoomSentenceSubject } from './presentation'

const PRESENTATIONS = {
  SUBJECT_BLOCK_RANGE: { title: 'Blocos de aulas', message: BLOCK_ERROR_MESSAGES.SUBJECT_BLOCK_RANGE },
  SUBJECT_BLOCK_ORDER: { title: 'Blocos de aulas', message: BLOCK_ERROR_MESSAGES.SUBJECT_BLOCK_ORDER },
  authentication_required: { title: 'Sessão terminada', message: 'A sua sessão terminou. Entre novamente para continuar.', retryable: true },
  access_forbidden: { title: 'Acesso não disponível', message: 'Não tem permissão para realizar esta ação.' },
  resource_not_found: { title: 'Não encontrámos o que procura', message: 'O item pedido já não existe ou não está disponível.' },
  conflict: { title: 'Os dados foram alterados', message: 'Atualize a página e tente novamente.', retryable: true },
  external_code_in_use: { title: 'Código já usado', message: 'Este código do eSchooling já está a ser usado por outra turma ou sala.' },
  process_number_in_use: { title: 'Número já usado', message: 'Este número de processo já está a ser usado por outro professor.' },
  resource_in_use: { title: 'Em utilização', message: 'Este item está a ser utilizado no horário atual. Remova ou republique o horário primeiro.' },
  grid_regeneration_blocked: { title: 'Grelha em utilização', message: 'Não é possível regenerar a grelha enquanto existirem horários, rascunhos ou registos operacionais. Se pretende apagar esses dados, use “Período letivo > Recomeçar ano letivo” e confirme a operação antes de tentar novamente.' },
  course_has_classes: { title: 'Turmas atuais', message: 'Remova primeiro as turmas atuais deste curso.' },
  validation_error: { title: 'Reveja os dados', message: 'Reveja os dados indicados e tente novamente.' },
  schedule_priorities_invalid: { title: 'Prioridades inválidas', message: 'Escolha um nível de 0 a 4 em cada critério.' },
  lesson_edit_not_last: { title: 'Não é possível desfazer', message: 'Só pode desfazer a última mudança de cada aula.' },
  lesson_edit_unavailable: { title: 'Horário não pode ser mudado', message: 'O horário publicado não pode ser mudado agora. Reveja a preparação do ano letivo.' },
  lesson_edit_no_schedule: { title: 'Sem horário publicado', message: 'Ainda não há um horário publicado para mudar.' },
  bad_request: { title: 'Não foi possível concluir', message: 'Não foi possível concluir o pedido. Tente novamente.' },
  too_many_requests: { title: 'Aguarde um momento', message: 'Foram efetuadas demasiadas tentativas. Aguarde e tente novamente.', retryable: true },
  service_unavailable: { title: 'Serviço temporariamente indisponível', message: 'Tente novamente dentro de instantes.', retryable: true },
  unexpected_error: { title: 'Algo correu mal', message: 'Ocorreu um erro inesperado. Tente novamente.', retryable: true, supportRequired: true },
  request_body_too_large: { title: 'Pedido demasiado grande', message: 'Reduza os dados enviados e tente novamente.' },
  NO_ELIGIBLE_ROOM: { title: 'Salas incompatíveis', message: 'Existem turmas sem sala compatível com o tipo e a lotação. Ajuste as salas e tente novamente.' },
  TEACHER_PRESENCE_IMPOSSIBLE: { title: 'Presença na escola impossível', message: 'Existem professores cujo mínimo de presença não cabe nos blocos disponíveis. Reveja as regras e a disponibilidade na Equipa.' },
  generation_dispatch_failed: { title: 'Geração não iniciada', message: 'Não foi possível iniciar a geração do horário. Tente novamente.', retryable: true },
  CANCELED: { title: 'Geração cancelada', message: 'A geração foi cancelada. Pode iniciar uma nova geração.', retryable: true },
  TIMED_OUT: { title: 'Geração demorou demasiado', message: 'A geração excedeu o limite de cinco minutos. Os dados e o horário aprovado foram preservados.', retryable: true },
  NO_VALID_OUTPUT: { title: 'Não foi possível gerar um horário válido', message: 'Reveja a disponibilidade e as regras da escola antes de tentar novamente.' },
  FAILED_VALIDATION: { title: 'Rascunho rejeitado', message: 'O rascunho gerado foi rejeitado antes da publicação. Reveja a configuração.' },
  SYSTEM_ERROR: { title: 'Problema durante a geração', message: 'Ocorreu um problema inesperado durante a geração. Tente novamente.', retryable: true, supportRequired: true },
  DISPATCH_STALLED: { title: 'Geração em espera', message: 'A geração ainda não começou. Tente novamente.', retryable: true, supportRequired: true },
  WORKER_STALLED: { title: 'Execução interrompida', message: 'A execução da geração foi interrompida. Tente novamente.', retryable: true, supportRequired: true },
  FAILED: { title: 'Erro na geração', message: 'Ocorreu um problema inesperado durante a geração. Tente novamente.', retryable: true, supportRequired: true },
  member_sync_error: { title: 'Acesso por confirmar', message: 'O acesso ainda está a ser confirmado. Tente novamente dentro de instantes.', retryable: true, supportRequired: true },
  invitation_delivery_failed: { title: 'Convite não enviado', message: 'Não foi possível enviar o convite. Tente novamente dentro de instantes.', retryable: true },
  HOLIDAY_SYNC_FAILED: { title: 'Feriados não atualizados', message: 'Não foi possível obter os feriados. Desative a atualização automática ou tente novamente.', retryable: true },
  CALENDAR_EVENT_CONFIRMATION_REQUIRED: { title: 'Confirmação necessária', message: 'O estágio remove aulas do horário. Pré-visualize e confirme a alteração.' },
  CALENDAR_EVENT_STALE: { title: 'O horário mudou', message: 'As aulas afetadas mudaram desde a pré-visualização. Repita a pré-visualização antes de guardar.', retryable: true },
  INTERNSHIP_FLOW_INVALID: { title: 'Dados do fluxo inválidos', message: 'Verifique o ano letivo, as datas e se selecionou apenas turmas ativas da escola.' },
  teacher_competency_missing: { title: 'Competência não atribuída', message: 'O professor não tem competência para lecionar esta disciplina.' },
  duplicate_timeslot: { title: 'Horário repetido', message: 'A disponibilidade contém um horário duplicado. Reveja os horários e tente novamente.' },
  publication_not_enabled: { title: 'Publicar por períodos', message: 'Ligue primeiro a opção Publicar por períodos.' },
  publication_no_schedule: { title: 'Sem horário aprovado', message: 'Aprove primeiro um horário.' },
  publication_proposal_pending: { title: 'Proposta por decidir', message: 'Aprove ou rejeite primeiro a proposta.' },
  publication_generation_active: { title: 'Geração em curso', message: 'Aguarde que a geração termine.' },
  publication_week_started: { title: 'Semana já começou', message: 'Esta semana já começou.' },
  publication_date_out_of_range: { title: 'Data fora do período', message: 'Escolha uma data dentro do período permitido.' },
  publication_conflict: { title: 'O último dia publicado mudou', message: 'O último dia publicado mudou entretanto. Atualize e tente novamente.', retryable: true },
  LEGAL_ACCEPTANCE_REQUIRED: { title: 'Aceitação necessária', message: 'A organização deve aceitar os documentos legais antes de continuar.' },
  FOUNDATION_REQUIRED: { title: 'Configuração ainda não concluída', message: 'Conclua a configuração inicial da escola antes de continuar.' },
}

const STATUS_CODES = { 400: 'bad_request', 401: 'authentication_required', 403: 'access_forbidden', 404: 'resource_not_found', 409: 'conflict', 422: 'validation_error', 429: 'too_many_requests' }
const CONTEXT_FALLBACKS = {
  auth: ['authentication_required', 'unexpected_error'],
  organization: ['access_forbidden', 'service_unavailable'],
  'team.load': ['service_unavailable', 'resource_not_found'],
  'team.invite': ['invitation_delivery_failed', 'service_unavailable'],
  'team.sync': ['member_sync_error', 'service_unavailable'],
  'schedule.load': ['service_unavailable'],
  'schedule.generate': ['generation_dispatch_failed', 'service_unavailable'],
  'schedule.approve': ['conflict', 'service_unavailable'],
  generic: ['unexpected_error'],
}

const detailOf = (error) => error?.response?.data?.detail

export function getApiErrorCode(error) {
  const detail = detailOf(error)
  return detail && typeof detail === 'object' && !Array.isArray(detail) ? detail.code || null : null
}

// Whitelisted public-context reasons. The server sends a stable reason key and the
// client owns the copy, so no arbitrary server text ever reaches the user.
const CONTEXT_REASON_MESSAGES = {
  no_grid_blocks: 'A escola ainda não configurou blocos.',
}

const CONTEXTUAL_BLOCK_CODES = new Set(['resource_in_use', 'course_has_classes'])

export function isApiErrorBlock(error) {
  return CONTEXTUAL_BLOCK_CODES.has(getApiErrorCode(error))
}

export function isApiErrorTransient(error) {
  const status = error?.response?.status
  if (status === undefined) return true
  return status >= 500 || status === 429
}

const isNetworkError = (error) => error?.code === 'ERR_NETWORK'
  || (!error?.response && /network error/i.test(error?.message || ''))

const responseRequestId = (error) => {
  const headers = error?.response?.headers
  if (!headers) return null
  return headers['x-request-id'] || headers['X-Request-ID'] || null
}

const ROOM_REASONS = new Set(['NO_ROOM_OF_TYPE', 'INSUFFICIENT_CAPACITY', 'SPECIFIC_ROOM_RESTRICTION'])

const isText = (value) => typeof value === 'string' && value.length > 0
const isPositiveInt = (value) => Number.isInteger(value) && value > 0

function formatRoomIssue(issue) {
  if (!issue || typeof issue !== 'object') return null
  const { class_name: className, subject_name: subjectName, reason } = issue
  if (!isText(className) || !isText(subjectName) || !ROOM_REASONS.has(reason)) return null
  const roomType = isText(issue.required_room_type_name) ? issue.required_room_type_name : '—'
  if (reason === 'NO_ROOM_OF_TYPE') {
    return `${className} / ${subjectName}: não existe sala do tipo ${roomType}.`
  }
  if (!isPositiveInt(issue.required_capacity)) return null
  if (reason === 'INSUFFICIENT_CAPACITY') {
    if (!isPositiveInt(issue.max_available_capacity)) return null
    return (
      `${className} / ${subjectName}: ${issue.required_capacity} alunos, ` +
      `mas a maior sala (${roomType}) tem ${issue.max_available_capacity} lugares.`
    )
  }
  return (
    `${className} / ${subjectName}: as salas permitidas não têm ` +
    `${issue.required_capacity} lugares.`
  )
}

function formatRoomIssues(errorContext) {
  const issues = Array.isArray(errorContext?.room_issues) ? errorContext.room_issues : []
  const lines = issues.map(formatRoomIssue).filter(Boolean)
  if (lines.length === 0) return null
  return `${lines.join('\n')}\nCorrija a lotação em Salas ou as regras de sala e tente novamente.`
}

function formatTeacherPresenceIssues(errorContext) {
  const issues = Array.isArray(errorContext?.teacher_issues) ? errorContext.teacher_issues : []
  const lines = issues.filter(issue => issue && isPositiveInt(issue.teacher_id)
    && isText(issue.teacher_name) && isPositiveInt(issue.minimum_presence_hours)
    && issue.minimum_presence_hours <= 12)
    .map(issue => `${issue.teacher_name}: mínimo de ${issue.minimum_presence_hours} horas sem presença possível nos blocos disponíveis.`)
  return lines.length ? `${lines.join('\n')}\nReveja as regras e a disponibilidade na Equipa.` : null
}

// A student group blocks the removal of what it uses, and its own lessons block its removal.
function formatGroupUse(context) {
  if (context?.resource === 'student_group') return 'Este grupo tem aulas no horário e não pode ser removido.'
  const groups = namesOf(context?.groups)
  if (groups.length === 0) return null
  return groups.length === 1
    ? `Este item é usado pelo grupo ${groups[0]}. Mude ou remova o grupo primeiro.`
    : `Este item é usado pelos grupos ${joinNames(groups)}. Mude ou remova esses grupos primeiro.`
}

export function getApiErrorPresentation(error, context = 'generic') {
  const detail = detailOf(error)
  const detailObject = detail && typeof detail === 'object' && !Array.isArray(detail) ? detail : {}
  const statusCode = error?.response?.status
  const detailCode = detailObject.code && PRESENTATIONS[detailObject.code] ? detailObject.code : null
  // An unrecognized code leans on the status: 422 reads as validation, while
  // internal failures keep the generic message instead of a specific one.
  const statusFallback = statusCode >= 500 ? 'unexpected_error' : STATUS_CODES[statusCode]
  const code = detailCode || statusFallback || null
  const candidates = code ? [code] : (CONTEXT_FALLBACKS[context] || CONTEXT_FALLBACKS.generic)
  const knownCode = candidates.find((candidate) => PRESENTATIONS[candidate]) || 'unexpected_error'
  const copy = PRESENTATIONS[knownCode]
  const roomMessage = knownCode === 'NO_ELIGIBLE_ROOM' ? formatRoomIssues(detailObject.context) : null
  const presenceMessage = knownCode === 'TEACHER_PRESENCE_IMPOSSIBLE' ? formatTeacherPresenceIssues(detailObject.context) : null
  const groupsMessage = knownCode === 'resource_in_use' ? formatGroupUse(detailObject.context) : null
  const contextReason = detailObject.context?.reason
  // Only own keys count: inherited names such as __proto__ or toString must fall back.
  const reasonMessage = knownCode === 'bad_request' && Object.hasOwn(CONTEXT_REASON_MESSAGES, contextReason)
    ? CONTEXT_REASON_MESSAGES[contextReason]
    : null
  return {
    code: code || knownCode,
    title: isNetworkError(error) ? 'Ligação indisponível' : copy.title,
    message: isNetworkError(error)
      ? 'Não foi possível ligar. Verifique a ligação e tente novamente.'
      : humanizeOperationalDetail(roomMessage || presenceMessage || reasonMessage || groupsMessage || copy.message),
    reference: typeof detailObject.reference === 'string' ? detailObject.reference : responseRequestId(error),
    retryable: detailObject.retryable ?? copy.retryable ?? false,
    supportRequired: detailObject.support_required ?? copy.supportRequired ?? false,
  }
}

export function getApiErrorMessage(error, fallbackMessage = TXT.ERROR_UNKNOWN, context = 'generic') {
  const presentation = getApiErrorPresentation(error, context)
  if (!error?.response && !error?.code && fallbackMessage) return fallbackMessage
  return presentation.message
}

export const ROOM_TYPE_NAME_MESSAGE = 'Escreva um nome de tipo com até 60 caracteres.'

// Scoped to the room type window: these codes and statuses read differently on
// other screens, so the generic presentations above stay unchanged.
export const ROOM_TYPE_MESSAGES = {
  validation_error: ROOM_TYPE_NAME_MESSAGE,
  resource_not_found: 'Tipo de sala não encontrado.',
  room_type_name_taken: 'Já existe um tipo de sala com este nome.',
  room_type_fixed: 'O tipo Normal é fixo: não pode mudar de nome nem ser removido.',
}

export const joinNames = (names) => (names.length > 1 ? `${names.slice(0, -1).join(', ')} e ${names.at(-1)}` : names[0])

const namesOf = (value) => (Array.isArray(value) ? value.filter(isText) : [])

function roomTypeInUseMessage(context) {
  const rooms = namesOf(context?.rooms)
  const subjects = namesOf(context?.subjects)
  const groups = []
  if (rooms.length) groups.push(`salas ${joinNames(rooms)}`)
  if (subjects.length) groups.push(`disciplinas ${joinNames(subjects)}`)
  return groups.length ? `Este tipo é usado por: ${groups.join('; ')}. Mude-lhes o tipo primeiro.` : null
}

export function getRoomTypeErrorMessage(error) {
  const code = getApiErrorCode(error) ?? STATUS_CODES[error?.response?.status]
  if (code === 'resource_in_use') {
    return roomTypeInUseMessage(detailOf(error)?.context) ?? getApiErrorMessage(error)
  }
  return Object.hasOwn(ROOM_TYPE_MESSAGES, code) ? ROOM_TYPE_MESSAGES[code] : getApiErrorMessage(error)
}

// Field feedback for the class home room. Null means the error is not a room
// block, so the caller keeps its generic message.
export function getClassHomeRoomErrorMessage(error) {
  const code = getApiErrorCode(error)
  if (code === 'resource_not_found') {
    return detailOf(error)?.context?.resource === 'room' ? 'Sala não encontrada.' : null
  }
  if (code === 'home_room_capacity') {
    const { room_name: roomName, room_capacity: roomCapacity, class_size: classSize } = detailOf(error)?.context ?? {}
    if (isText(roomName) && isPositiveInt(roomCapacity) && isPositiveInt(classSize)) {
      return `${homeRoomSentenceSubject(roomName)} tem ${roomCapacity} lugares e a turma tem ${classSize} alunos.`
    }
  }
  return null
}

const hoursOf = (minutes) => new Intl.NumberFormat('pt-PT', { maximumFractionDigits: 2 }).format(minutes / 60)

// Refusals of the teacher, hours and order of a module of a class, in plain Portuguese.
export function getClassModuleErrorMessage(error, fallbackMessage) {
  const code = getApiErrorCode(error)
  const { given_minutes: given, required_minutes: required } = detailOf(error)?.context ?? {}
  if (code === 'module_hours_below_given' && isPositiveInt(given) && isPositiveInt(required)) {
    return `O módulo já tem ${hoursOf(given)} h dadas e não pode ficar com ${hoursOf(required)} h.`
  }
  const { debt_minutes: debt } = detailOf(error)?.context ?? {}
  if (code === 'module_hours_below_debt' && isPositiveInt(given) && isPositiveInt(debt) && isPositiveInt(required)) {
    return `O módulo já tem ${hoursOf(given)} h dadas e ${hoursOf(debt)} h em dívida e não pode ficar com ${hoursOf(required)} h.`
  }
  if (code === 'joint_module_values_differ') {
    return 'Este módulo é dado em conjunto: o professor, as horas e a ordem dos módulos conjuntos têm de ser iguais em todas as turmas.'
  }
  if (code === 'teacher_inactive') return 'O professor já não leciona na escola.'
  if (code === 'module_order_invalid') {
    return 'Indique a ordem de todos os módulos, sem repetir posições, ou de nenhum.'
  }
  return getApiErrorMessage(error, fallbackMessage)
}

// Refusals when saving a student group, naming what the server says is wrong.
export function getStudentGroupErrorMessage(error, fallbackMessage) {
  const code = getApiErrorCode(error)
  const context = detailOf(error)?.context ?? {}
  const classNames = (rows) => joinNames(namesOf(rows?.map((row) => row.name)))
  if (code === 'group_name_exists') return 'Já existe um grupo com este nome.'
  if (code === 'group_room_too_small') {
    return `A sala tem ${context.room_capacity} lugares e o grupo tem ${context.student_total} alunos.`
  }
  if (code === 'group_too_many_students') {
    return `Há mais alunos no grupo do que na turma: ${classNames(context.classes)}.`
  }
  if (code === 'group_subject_missing') {
    return `Estas turmas não têm a disciplina ligada: ${classNames(context.classes)}. Tire-as da ligação ou escolha outra disciplina.`
  }
  if (code === 'group_impossible') {
    const teachers = (context.teachers ?? []).map((teacher) => `${teacher.name} teria de estar em dois sítios ao mesmo tempo (${classNames(teacher.classes)})`)
    return `Grupo impossível: ${teachers.join('; ')}.`
  }
  if (code === 'resource_in_use' && context.resource === 'student_group') {
    return `${getApiErrorMessage(error)} Para acabar com o grupo, escreva a data de fim e atualize o horário.`
  }
  return getApiErrorMessage(error, fallbackMessage)
}
