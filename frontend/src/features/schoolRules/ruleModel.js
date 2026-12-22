import { formatTimeOfDay, normalizeTimeOfDay } from '../../utils/timeOfDay'

export const KIND_LABELS = Object.freeze({
  UNAVAILABLE: 'Não disponível',
  SWAP_DAY: 'Trocar um dia',
  NO_LESSONS: 'Sem aulas de uma disciplina',
})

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
  buildingIds: [],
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

export function formFromRule(rule) {
  const teacherIds = targetIds(rule, 'teacher')
  const included = targetIds(rule, 'class')
  const excepted = targetIds(rule, 'class', 'EXCEPT')
  // A lost target may have been the teacher: never read the classes left as the subject of the rule.
  const classesAreWho = rule.kind === 'UNAVAILABLE' && !lostTarget(rule)
    && teacherIds.length === 0 && included.length > 0
  const scope = included.length ? 'ONLY' : excepted.length ? 'EXCEPT' : 'ALL'
  return {
    ...emptyForm(),
    kind: rule.kind,
    who: classesAreWho ? 'class' : 'teacher',
    teacherIds,
    classScope: classesAreWho ? 'ALL' : scope,
    classIds: included.length ? included.filter((id) => !excepted.includes(id)) : excepted,
    subjectIds: targetIds(rule, 'subject'),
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
  return {
    ...form,
    teacherIds: kept(form.teacherIds, 'teacher'),
    classIds: kept(form.classIds, 'class'),
    subjectIds: kept(form.subjectIds, 'subject'),
    buildingIds: kept(form.buildingIds, 'building'),
    ...(ended && { startsOn: '', endsOn: '', dates: [''], anchor: '', fromDate: '', toDate: '' }),
  }
}

const targetsOf = (kind, ids, role = 'INCLUDE') => ids.map((id) => ({ kind, id, role }))

function classTargets(form) {
  if (form.classScope === 'ALL') return []
  return targetsOf('class', form.classIds, form.classScope === 'ONLY' ? 'INCLUDE' : 'EXCEPT')
}

const KIND_TARGETS = {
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
    ...targetsOf('teacher', form.teacherIds),
    ...classTargets(form),
    ...targetsOf('building', form.buildingIds),
  ],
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
  const times = {
    start_time: normalizeTimeOfDay(form.startTime) || null,
    end_time: normalizeTimeOfDay(form.endTime) || null,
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
    kind: form.kind,
    status: form.toConfirm ? 'TO_CONFIRM' : resting,
    ...whenBody(form),
    params: form.kind === 'SWAP_DAY' ? { from_date: form.fromDate, to_date: form.toDate } : {},
    targets: KIND_TARGETS[form.kind](form),
  }
}

function targetError(form, unknownWho) {
  if (form.kind === 'NO_LESSONS') {
    if (!form.subjectIds.length) return 'Escolha pelo menos uma disciplina.'
  } else if (form.kind === 'UNAVAILABLE' && form.who === 'class') {
    if (!form.classIds.length) return 'Escolha pelo menos uma turma.'
    return ''
  } else if (!form.teacherIds.length) {
    return unknownWho ? 'Escolha se a regra é de um professor ou de uma turma.' : 'Escolha pelo menos um professor.'
  }
  if (form.kind !== 'SWAP_DAY' && form.classScope !== 'ALL' && !form.classIds.length) {
    return 'Escolha as turmas ou selecione "Todas as turmas".'
  }
  return ''
}

function whenError(form, datesRequired) {
  if (form.kind === 'SWAP_DAY') {
    if (!form.fromDate || !form.toDate) return 'Indique os dois dias.'
    return form.fromDate === form.toDate ? 'Os dois dias têm de ser diferentes.' : ''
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
  if (form.kind === 'SWAP_DAY' || (!form.startTime && !form.endTime)) return ''
  const start = normalizeTimeOfDay(form.startTime)
  const end = normalizeTimeOfDay(form.endTime)
  return start && end && start < end ? '' : 'Indique a hora de início e de fim, por esta ordem.'
}

/** Mirrors the server rules that need no school data; only the fields with a problem. */
export function validateForm(form, { datesRequired = false, unknownWho = false } = {}) {
  if (!form.kind) return { kind: 'Escolha o tipo de regra.' }
  return Object.fromEntries(
    Object.entries({ targets: targetError(form, unknownWho), when: whenError(form, datesRequired), time: timeError(form) })
      .filter(([, message]) => message),
  )
}

/** A rule that lost a target is not applied until someone confirms it (F4-R47). */
export const lostTarget = (rule) => rule.targets.length < rule.target_count
