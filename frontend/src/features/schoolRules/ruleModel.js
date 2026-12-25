import { BLOCK_ERROR_MESSAGES, blockErrorCode } from '../../utils/subjectBlocks'
import { formatTimeOfDay, normalizeTimeOfDay } from '../../utils/timeOfDay'

export const KIND_LABELS = Object.freeze({
  UNAVAILABLE: 'Não disponível',
  SWAP_DAY: 'Trocar um dia',
  NO_LESSONS: 'Sem aulas de uma disciplina',
  SUBJECT_WINDOW: 'Disciplina só em certas horas',
  MAX_SIMULTANEOUS: 'Aulas ao mesmo tempo',
  TEACHER_HOURS: 'Horas de um professor',
  TEACHER_DAYS: 'Dias de aulas de um professor',
  BALANCE_CLASSES: 'Equilíbrio entre turmas',
  PRIORITY_CLASSES: 'Prioridade entre turmas',
  ROLE_MARGIN: 'Margem dos cargos',
  BLOCK_EXCEPTION: 'Exceção aos blocos',
  ROOM_REQUIRED: 'Sala obrigatória',
  ROOM_PREFERRED: 'Sala preferida',
  ROOM_RESERVED: 'Sala reservada',
  ROOM_FORBIDDEN: 'Sala proibida',
  ROOM_EXCEPTION: 'Exceção de sala',
  FIXED_LESSON: 'Aula em hora marcada',
  OUTSIDE_ACTIVITY: 'Atividade fora da escola',
})

export const ROOM_KINDS = new Set(['ROOM_REQUIRED', 'ROOM_PREFERRED', 'ROOM_RESERVED', 'ROOM_FORBIDDEN'])

/** One kind on the server, two types on screen: an outside activity is a fixed lesson with a place. */
export const FIXED_TYPES = new Set(['FIXED_LESSON', 'OUTSIDE_ACTIVITY'])

export const ruleType = (rule) => (
  rule.kind === 'FIXED_LESSON' && rule.targets.some((target) => target.kind === 'building')
    ? 'OUTSIDE_ACTIVITY'
    : rule.kind
)

/** The server only accepts these as preferences. */
const PREFERENCE_KINDS = new Set(['ROOM_PREFERRED', 'BALANCE_CLASSES', 'PRIORITY_CLASSES'])

/** Rules limited to hours of the day. Only a subject window requires them. */
export const KINDS_WITH_TIMES = new Set(['UNAVAILABLE', 'NO_LESSONS', 'SUBJECT_WINDOW', ...FIXED_TYPES])

export const HOURS_MODES = [
  ['exactly', 'Exatamente'],
  ['atLeast', 'No mínimo'],
  ['atMost', 'No máximo'],
  ['between', 'Entre … e …'],
]

export const WEEKDAY_LABELS = [
  'Segunda-feira', 'Terça-feira', 'Quarta-feira', 'Quinta-feira', 'Sexta-feira', 'Sábado', 'Domingo',
]

export const emptyForm = () => ({
  kind: '',
  who: 'teacher',
  teacherIds: [],
  classIds: [],
  classScope: 'ALL',
  subjectIds: [],
  courseIds: [],
  roomIds: [],
  buildingIds: [],
  moduleId: '',
  when: 'always',
  startsOn: '',
  endsOn: '',
  weekdays: [],
  dates: [''],
  anchor: '',
  startTime: '',
  endTime: '',
  fromDate: '',
  toDate: '',
  toConfirm: false,
  hoursMode: 'exactly',
  hours: '',
  hoursMax: '',
  proportional: false,
  maxDays: '',
  maxTeachers: '',
  maxDifference: '1',
  margin: '',
  blockMin: '',
  blockMax: '',
  blockDayMax: '',
  lessons: '',
  bothShifts: false,
  technologicalOnly: false,
  otherRooms: false,
  withoutComputers: false,
})

const targetIds = (rule, kind, role = 'INCLUDE') => rule.targets
  .filter((target) => target.kind === kind && target.role === role)
  .map((target) => target.id)

function whenOf(rule) {
  if (rule.dates.length) return 'dates'
  if (rule.repeat_weeks === 2) return 'fortnight'
  if (rule.weekdays.length) return 'weekdays'
  return rule.starts_on || rule.ends_on ? 'range' : 'always'
}

const text = (value) => (value === undefined || value === null ? '' : String(value))
// Two decimals at most; validation refuses anything but whole hours, so the value is never saved rounded.
const hoursText = (minutes) => (minutes === undefined ? '' : String(Math.round((minutes / 60) * 100) / 100).replace('.', ','))

function limitsFromParams(params = {}) {
  const { min_minutes: minimum, max_minutes: maximum } = params
  let hoursMode = 'exactly'
  if (minimum && maximum) hoursMode = minimum === maximum ? 'exactly' : 'between'
  else if (minimum) hoursMode = 'atLeast'
  else if (maximum) hoursMode = 'atMost'
  return {
    hoursMode,
    hours: hoursText(minimum ?? maximum),
    hoursMax: hoursMode === 'between' ? hoursText(maximum) : '',
    proportional: Boolean(params.proportional),
    maxDays: text(params.max_days),
    maxTeachers: text(params.max_teachers),
    maxDifference: hoursText(params.max_difference_minutes ?? 60),
    margin: text(params.margin_percent),
    blockMin: text(params.block_min),
    blockMax: text(params.block_max),
    blockDayMax: text(params.block_day_max),
    lessons: text(params.lessons),
    bothShifts: params.block_single_shift === false,
    technologicalOnly: Boolean(params.technological_only),
    otherRooms: Boolean(params.other_rooms),
    withoutComputers: Boolean(params.without_computers),
  }
}

export function formFromRule(rule) {
  const teacherIds = targetIds(rule, 'teacher')
  const included = targetIds(rule, 'class')
  const excepted = targetIds(rule, 'class', 'EXCEPT')
  // A lost target may have been the teacher: never read the classes left as the subject of the rule.
  const classesAreWho = rule.kind === 'UNAVAILABLE' && !lostTarget(rule)
    && teacherIds.length === 0 && included.length > 0
  const scope = included.length ? 'ONLY' : excepted.length ? 'EXCEPT' : 'ALL'
  const rooms = targetIds(rule, 'room')
  const orderedRooms = (rule.params?.room_order ?? []).filter((id) => rooms.includes(id))
  return {
    ...emptyForm(),
    kind: ruleType(rule),
    who: classesAreWho ? 'class' : 'teacher',
    teacherIds,
    classScope: classesAreWho ? 'ALL' : scope,
    classIds: included.length ? included.filter((id) => !excepted.includes(id)) : excepted,
    subjectIds: targetIds(rule, 'subject'),
    courseIds: targetIds(rule, 'course'),
    roomIds: [...orderedRooms, ...rooms.filter((id) => !orderedRooms.includes(id))],
    moduleId: targetIds(rule, 'module').slice(0, 1).map(String)[0] ?? '',
    buildingIds: targetIds(rule, 'building'),
    when: whenOf(rule),
    startsOn: rule.starts_on ?? '',
    endsOn: rule.ends_on ?? '',
    weekdays: [...rule.weekdays],
    dates: rule.dates.length ? [...rule.dates] : [''],
    anchor: rule.repeat_anchor ?? '',
    startTime: formatTimeOfDay(rule.start_time ?? ''),
    endTime: formatTimeOfDay(rule.end_time ?? ''),
    fromDate: rule.params?.from_date ?? '',
    toDate: rule.params?.to_date ?? '',
    toConfirm: rule.status === 'TO_CONFIRM',
    ...limitsFromParams(rule.params),
  }
}

/** Saving could apply the rule to more people than the original: someone has to say who (F4-R47). */
export const needsPeopleConfirmation = (rule, isCopy) => Boolean(rule)
  && (lostTarget(rule) || (isCopy && rule.targets.some((target) => target.archived)))

/** A new rule cannot point at archived records, and an ended one needs new dates. */
export function formForCopy(rule) {
  const form = formFromRule(rule)
  const archived = (kind) => new Set(rule.targets
    .filter((target) => target.kind === kind && target.archived)
    .map((target) => target.id))
  const kept = (ids, kind) => ids.filter((id) => !archived(kind).has(id))
  const ended = rule.state === 'ENDED'
  const moduleId = form.moduleId
    && !archived('module').has(Number(form.moduleId)) ? form.moduleId : ''
  return {
    ...form,
    teacherIds: kept(form.teacherIds, 'teacher'),
    classIds: kept(form.classIds, 'class'),
    subjectIds: kept(form.subjectIds, 'subject'),
    courseIds: kept(form.courseIds, 'course'),
    roomIds: kept(form.roomIds, 'room'),
    moduleId,
    buildingIds: kept(form.buildingIds, 'building'),
    ...(ended && { startsOn: '', endsOn: '', dates: [''], anchor: '', fromDate: '', toDate: '' }),
  }
}

const targetsOf = (kind, ids, role = 'INCLUDE') => ids.map((id) => ({ kind, id, role }))

function roomRuleTargets(form) {
  return [
    ...targetsOf('room', form.roomIds),
    ...targetsOf('teacher', form.teacherIds),
    ...targetsOf('subject', form.subjectIds),
    ...targetsOf('course', form.courseIds),
    ...classTargets(form),
  ]
}

function classTargets(form) {
  if (form.classScope === 'ALL') return []
  return targetsOf('class', form.classIds, form.classScope === 'ONLY' ? 'INCLUDE' : 'EXCEPT')
}

const teacherAndClassTargets = (form) => [...targetsOf('teacher', form.teacherIds), ...targetsOf('class', form.classIds)]

const fixedTargets = (form) => [
  ...teacherAndClassTargets(form),
  ...targetsOf('subject', form.subjectIds),
  ...targetsOf('building', form.buildingIds),
]

const KIND_TARGETS = {
  FIXED_LESSON: fixedTargets,
  OUTSIDE_ACTIVITY: fixedTargets,
  UNAVAILABLE: (form) => [
    ...(form.who === 'class'
      ? targetsOf('class', form.classIds)
      : [...targetsOf('teacher', form.teacherIds), ...classTargets(form)]),
    ...targetsOf('building', form.buildingIds),
  ],
  SWAP_DAY: (form) => [
    ...targetsOf('teacher', form.teacherIds),
    ...targetsOf('building', form.buildingIds),
  ],
  NO_LESSONS: (form) => [
    ...targetsOf('subject', form.subjectIds),
    ...(form.moduleId ? targetsOf('module', [Number(form.moduleId)]) : []),
    ...targetsOf('teacher', form.teacherIds),
    ...classTargets(form),
    ...targetsOf('building', form.buildingIds),
  ],
  SUBJECT_WINDOW: (form) => [
    ...targetsOf('subject', form.subjectIds),
    ...classTargets(form),
    ...targetsOf('building', form.buildingIds),
  ],
  MAX_SIMULTANEOUS: (form) => targetsOf('subject', form.subjectIds),
  ROOM_REQUIRED: roomRuleTargets,
  ROOM_PREFERRED: roomRuleTargets,
  ROOM_RESERVED: roomRuleTargets,
  ROOM_FORBIDDEN: roomRuleTargets,
  ROOM_EXCEPTION: (form) => [
    ...targetsOf('teacher', form.teacherIds),
    ...targetsOf('subject', form.subjectIds),
    ...classTargets(form),
  ],
  TEACHER_HOURS: teacherAndClassTargets,
  TEACHER_DAYS: teacherAndClassTargets,
  BALANCE_CLASSES: teacherAndClassTargets,
  PRIORITY_CLASSES: teacherAndClassTargets,
  ROLE_MARGIN: (form) => targetsOf('teacher', form.teacherIds),
  BLOCK_EXCEPTION: (form) => [
    ...targetsOf('teacher', form.teacherIds),
    ...targetsOf('class', form.classIds),
    ...targetsOf('subject', form.subjectIds),
  ],
}

const optionalNumber = (value) => (value === '' ? null : Number(value))
const blockLimits = (form) => [form.blockMin, form.blockMax, form.blockDayMax].map(optionalNumber)

function hourLimits(form) {
  const minutes = Number(form.hours) * 60
  if (form.hoursMode === 'atLeast') return { min_minutes: minutes }
  if (form.hoursMode === 'atMost') return { max_minutes: minutes }
  const maximum = form.hoursMode === 'between' ? Number(form.hoursMax) * 60 : minutes
  return { min_minutes: minutes, max_minutes: maximum }
}

const KIND_PARAMS = {
  FIXED_LESSON: (form) => (form.lessons === '' ? {} : { lessons: Number(form.lessons) }),
  SWAP_DAY: (form) => ({ from_date: form.fromDate, to_date: form.toDate }),
  MAX_SIMULTANEOUS: (form) => ({ max_teachers: Number(form.maxTeachers) }),
  TEACHER_HOURS: (form) => ({ ...hourLimits(form), proportional: form.proportional }),
  TEACHER_DAYS: (form) => ({ max_days: Number(form.maxDays) }),
  ROLE_MARGIN: (form) => ({ margin_percent: Number(form.margin) }),
  BALANCE_CLASSES: (form) => ({ max_difference_minutes: Number(form.maxDifference) * 60 }),
  BLOCK_EXCEPTION: (form) => {
    const [block_min, block_max, block_day_max] = blockLimits(form)
    return Object.fromEntries(Object.entries({
      block_min,
      block_max,
      block_day_max,
      block_single_shift: form.bothShifts ? false : null,
    }).filter(([, value]) => value !== null))
  },
  ROOM_REQUIRED: roomRuleParams,
  ROOM_PREFERRED: (form) => ({ ...roomRuleParams(form), room_order: [...form.roomIds] }),
  ROOM_RESERVED: roomRuleParams,
  ROOM_FORBIDDEN: roomRuleParams,
  ROOM_EXCEPTION: (form) => Object.fromEntries(Object.entries({
    other_rooms: form.otherRooms,
    without_computers: form.withoutComputers,
  }).filter(([, value]) => value)),
}

function roomRuleParams(form) {
  return form.technologicalOnly ? { technological_only: true } : {}
}

function whenBody(form) {
  const empty = {
    starts_on: null,
    ends_on: null,
    weekdays: [],
    dates: [],
    repeat_weeks: 1,
    repeat_anchor: null,
    start_time: null,
    end_time: null,
  }
  if (form.kind === 'SWAP_DAY') return empty
  const times = KINDS_WITH_TIMES.has(form.kind)
    ? { start_time: normalizeTimeOfDay(form.startTime) || null, end_time: normalizeTimeOfDay(form.endTime) || null }
    : {}
  if (form.kind === 'SUBJECT_WINDOW') {
    return {
      ...empty,
      ...times,
      starts_on: form.startsOn || null,
      ends_on: form.endsOn || null,
      weekdays: [...form.weekdays].sort((left, right) => left - right),
    }
  }
  if (form.when === 'always') return { ...empty, ...times }
  if (form.when === 'dates') return { ...empty, ...times, dates: [...new Set(form.dates.filter(Boolean))].sort() }
  return {
    ...empty,
    ...times,
    starts_on: form.startsOn || null,
    ends_on: form.endsOn || null,
    weekdays: form.when === 'range' ? [] : [...form.weekdays].sort((left, right) => left - right),
    repeat_weeks: form.when === 'fortnight' ? 2 : 1,
    repeat_anchor: form.when === 'fortnight' ? form.anchor || null : null,
  }
}

/** The request body. `status` of an edited rule is kept unless "to confirm" changes it. */
export function ruleBody(form, currentStatus = 'ACTIVE') {
  const resting = currentStatus === 'OFF' ? 'OFF' : 'ACTIVE'
  return {
    kind: form.kind === 'OUTSIDE_ACTIVITY' ? 'FIXED_LESSON' : form.kind,
    ...(PREFERENCE_KINDS.has(form.kind) ? { strength: 'PREFERENCE' } : {}),
    status: form.toConfirm ? 'TO_CONFIRM' : resting,
    ...whenBody(form),
    params: KIND_PARAMS[form.kind]?.(form) ?? {},
    targets: KIND_TARGETS[form.kind](form),
  }
}

const hasRoomAudience = (form) => form.teacherIds.length > 0
  || form.subjectIds.length > 0
  || form.courseIds.length > 0
  || (form.classScope === 'ONLY' && form.classIds.length > 0)
const hasExceptionAudience = (form) => form.teacherIds.length > 0
  || form.subjectIds.length > 0
  || (form.classScope === 'ONLY' && form.classIds.length > 0)
const onlyExcludedClasses = (form) => form.classScope === 'EXCEPT' && form.classIds.length > 0
const ROOM_AUDIENCE_ERROR = 'Escolha pelo menos um professor, disciplina, turma ou curso.'
const EXCLUDED_CLASSES_ROOM_ERROR = 'As turmas excluídas não bastam. Escolha também um professor, uma disciplina ou um curso.'
const EXCLUDED_CLASSES_EXCEPTION_ERROR = 'As turmas excluídas não bastam. Escolha também um professor ou uma disciplina.'

function targetError(form, unknownWho) {
  if (FIXED_TYPES.has(form.kind)) {
    if (!form.classIds.length) return 'Escolha a turma.'
    if (!form.teacherIds.length) return 'Escolha o professor.'
    return form.kind === 'OUTSIDE_ACTIVITY' && !form.buildingIds.length ? 'Escolha o local.' : ''
  }
  if (form.kind === 'BLOCK_EXCEPTION') {
    return form.teacherIds.length || form.classIds.length ? '' : 'Escolha pelo menos um professor ou uma turma.'
  }
  if (form.kind === 'TEACHER_HOURS') return form.teacherIds.length === 1 ? '' : 'Escolha um professor.'
  if (form.kind === 'BALANCE_CLASSES') {
    if (form.teacherIds.length !== 1) return 'Escolha um professor.'
    return form.classIds.length >= 2 ? '' : 'Escolha pelo menos duas turmas.'
  }
  if (form.kind === 'PRIORITY_CLASSES' && form.teacherIds.length && !form.classIds.length) {
    return 'Escolha pelo menos uma turma.'
  }
  if (['NO_LESSONS', 'SUBJECT_WINDOW', 'MAX_SIMULTANEOUS'].includes(form.kind)) {
    if (!form.subjectIds.length) return 'Escolha pelo menos uma disciplina.'
    if (form.kind === 'NO_LESSONS' && form.moduleId && form.subjectIds.length !== 1) {
      return 'Escolha só uma disciplina para limitar a um módulo.'
    }
    if (form.kind === 'MAX_SIMULTANEOUS') return ''
    if (form.classScope !== 'ALL' && !form.classIds.length) {
      return 'Escolha as turmas ou selecione "Todas as turmas".'
    }
    return ''
  }
  if (ROOM_KINDS.has(form.kind)) {
    if (!form.roomIds.length) return 'Escolha pelo menos uma sala.'
    if (form.classScope !== 'ALL' && !form.classIds.length) {
      return 'Escolha as turmas ou selecione "Todas as turmas".'
    }
    if (form.kind === 'ROOM_FORBIDDEN') {
      if (form.classScope !== 'EXCEPT' || hasRoomAudience(form)) return ''
      return onlyExcludedClasses(form) ? EXCLUDED_CLASSES_ROOM_ERROR : ROOM_AUDIENCE_ERROR
    }
    if (hasRoomAudience(form)) return ''
    return onlyExcludedClasses(form) ? EXCLUDED_CLASSES_ROOM_ERROR : ROOM_AUDIENCE_ERROR
  }
  if (form.kind === 'ROOM_EXCEPTION') {
    if (form.classScope !== 'ALL' && !form.classIds.length) {
      return 'Escolha as turmas ou selecione "Todas as turmas".'
    }
    if (hasExceptionAudience(form)) return ''
    return onlyExcludedClasses(form) ? EXCLUDED_CLASSES_EXCEPTION_ERROR : 'Escolha pelo menos um professor, disciplina ou turma.'
  }
  if (form.kind === 'UNAVAILABLE' && form.who === 'class') {
    if (!form.classIds.length) return 'Escolha pelo menos uma turma.'
    return ''
  }
  if (!form.teacherIds.length) {
    return unknownWho ? 'Escolha se a regra é de um professor ou de uma turma.' : 'Escolha pelo menos um professor.'
  }
  if (KINDS_WITH_TIMES.has(form.kind) && form.classScope !== 'ALL' && !form.classIds.length) {
    return 'Escolha as turmas ou selecione "Todas as turmas".'
  }
  return ''
}

function whenError(form, datesRequired) {
  if (form.kind === 'SWAP_DAY') {
    if (!form.fromDate || !form.toDate) return 'Indique os dois dias.'
    return form.fromDate === form.toDate ? 'Os dois dias têm de ser diferentes.' : ''
  }
  if (form.kind === 'SUBJECT_WINDOW') {
    if (datesRequired && form.when !== 'always' && !form.startsOn && !form.endsOn) {
      return 'Indique a data de início ou a data de fim.'
    }
    if (form.startsOn && form.endsOn && form.endsOn < form.startsOn) {
      return 'A data de fim não pode ser anterior à data de início.'
    }
    return ''
  }
  const needsPeriod = form.when === 'range' || (datesRequired && ['weekdays', 'fortnight'].includes(form.when))
  if (needsPeriod && !form.startsOn && !form.endsOn) return 'Indique a data de início ou a data de fim.'
  if (form.when === 'weekdays' && !form.weekdays.length) return 'Escolha pelo menos um dia da semana.'
  if (form.when === 'dates' && !form.dates.some(Boolean)) return 'Indique pelo menos uma data.'
  if (form.when === 'fortnight' && !form.anchor) return 'Indique a data de início da quinzena.'
  if (!['always', 'dates'].includes(form.when) && form.startsOn && form.endsOn && form.endsOn < form.startsOn) {
    return 'A data de fim não pode ser anterior à data de início.'
  }
  return ''
}

function timeError(form) {
  if (!KINDS_WITH_TIMES.has(form.kind)) return ''
  if (form.kind === 'NO_LESSONS' && form.moduleId && (form.startTime || form.endTime)) {
    return 'Com um módulo, a regra não pode ter horas.'
  }
  const required = form.kind === 'SUBJECT_WINDOW' || FIXED_TYPES.has(form.kind)
  if (!required && !form.startTime && !form.endTime) return ''
  const start = normalizeTimeOfDay(form.startTime)
  const end = normalizeTimeOfDay(form.endTime)
  return start && end && start < end ? '' : 'Indique a hora de início e de fim, por esta ordem.'
}

const isWholeNumber = (value, minimum, maximum = Infinity) => value !== ''
  && Number.isInteger(Number(value)) && Number(value) >= minimum && Number(value) <= maximum

const PARAM_ERRORS = {
  FIXED_LESSON: (form) => (form.lessons === '' || isWholeNumber(form.lessons, 1, 12)
    ? ''
    : 'O número de aulas é um número inteiro entre 1 e 12, ou fica vazio.'),
  MAX_SIMULTANEOUS: (form) => (isWholeNumber(form.maxTeachers, 1, 50)
    ? ''
    : 'Indique um número inteiro de professores, entre 1 e 50.'),
  TEACHER_HOURS: (form) => {
    const between = form.hoursMode === 'between'
    if (!isWholeNumber(form.hours, 1) || (between && !isWholeNumber(form.hoursMax, 1))) {
      return 'Indique um número inteiro de horas, maior que 0.'
    }
    return between && Number(form.hours) > Number(form.hoursMax) ? 'O mínimo não pode passar o máximo.' : ''
  },
  TEACHER_DAYS: (form) => (form.maxDays ? '' : 'Escolha o número de dias.'),
  ROLE_MARGIN: (form) => (isWholeNumber(form.margin, 0, 100) ? '' : 'A margem tem de estar entre 0 e 100.'),
  BALANCE_CLASSES: (form) => (isWholeNumber(form.maxDifference, 0, 40)
    ? ''
    : 'Indique um número inteiro de horas, entre 0 e 40.'),
  BLOCK_EXCEPTION: (form) => {
    const limits = blockLimits(form)
    if (!form.bothShifts && limits.every((value) => value === null)) {
      return 'Indique pelo menos um limite ou marque "Pode usar a manhã e a tarde".'
    }
    return BLOCK_ERROR_MESSAGES[blockErrorCode(limits)] ?? ''
  },
  ROOM_EXCEPTION: (form) => (
    form.otherRooms || form.withoutComputers
      ? ''
      : 'Marque "Pode usar outras salas" ou "Não precisa de computadores".'
  ),
}

/** Mirrors the server rules that need no school data; only the fields with a problem. */
export function validateForm(form, { datesRequired = false, unknownWho = false } = {}) {
  if (!form.kind) return { kind: 'Escolha o tipo de regra.' }
  return Object.fromEntries(
    Object.entries({
      targets: targetError(form, unknownWho),
      params: PARAM_ERRORS[form.kind]?.(form) ?? '',
      when: whenError(form, datesRequired),
      time: timeError(form),
    })
      .filter(([, message]) => message),
  )
}

/** A rule that lost a target is not applied until someone confirms it (F4-R47). */
export const lostTarget = (rule) => rule.targets.length < rule.target_count
