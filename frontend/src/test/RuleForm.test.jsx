import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithRouter } from './testUtils'
import { server } from './msw.setup'
import RuleForm from '../features/schoolRules/RuleForm'

const TEACHERS = [
  { id: 1, name: 'Ana Silva' },
  { id: 2, name: 'Rui Costa' },
  { id: 3, name: 'Saiu da Escola', is_active: false },
]
const LISTS = {
  teachers: { data: TEACHERS },
  classes: { data: [{ id: 10, name: '10.º A' }, { id: 11, name: '10.º B' }] },
  subjects: { data: [
    { id: 20, name: 'Matemática', modules: [{ id: 200, name: 'Módulo de Matemática' }] },
    { id: 21, name: 'Programação', modules: [{ id: 210, name: 'Módulo de Programação' }] },
  ] },
  buildings: { data: [
    { id: 30, name: 'Sede', has_own_grid: true },
    { id: 31, name: 'Polo', has_own_grid: false },
  ] },
  rooms: { data: [{ id: 40, name: 'Sala 1' }, { id: 41, name: 'Sala 2' }] },
  courses: { data: [{ id: 50, name: 'Curso A' }, { id: 51, name: 'Curso B' }] },
}
const PREVIEW = { sentence: 'Ana Silva não está disponível em todos os dias', affected_lessons: 0, conflicts: [] }

function setupApi(preview = () => HttpResponse.json(PREVIEW)) {
  const previews = []
  const writes = []
  server.use(
    http.post('*/api/v1/school-rules/preview', async ({ request }) => {
      const body = await request.json()
      previews.push(body)
      return preview(body, previews.length)
    }),
    http.post('*/api/v1/school-rules', async ({ request }) => {
      writes.push(await request.json())
      return HttpResponse.json({ id: 1 }, { status: 201 })
    }),
    http.put('*/api/v1/school-rules/:id', async ({ request }) => {
      writes.push(await request.json())
      return HttpResponse.json({ id: 7 })
    }),
  )
  return { previews, writes }
}

const renderForm = (props = {}) => renderWithRouter(<RuleForm {...LISTS} onSaved={vi.fn()} onCancel={vi.fn()} {...props} />)
const choose = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const check = (name) => fireEvent.click(screen.getByRole('checkbox', { name }))
const type = (label, value) => {
  const input = screen.getByLabelText(label)
  fireEvent.change(input, { target: { value } })
  fireEvent.blur(input)
}
const save = () => fireEvent.click(screen.getByRole('button', { name: 'Criar regra' }))

const BASE = {
  kind: 'UNAVAILABLE',
  status: 'ACTIVE',
  starts_on: null,
  ends_on: null,
  weekdays: [],
  dates: [],
  repeat_weeks: 1,
  repeat_anchor: null,
  start_time: null,
  end_time: null,
  params: {},
  targets: [{ kind: 'teacher', id: 1, role: 'INCLUDE' }],
}

beforeEach(() => {
  resetClerkState()
  setClerkState({ organization: { id: 'org_1' } })
})

describe('RuleForm fields per type', () => {
  it('asks only the type first, then only the fields of that type', () => {
    setupApi()
    renderForm()
    expect(screen.queryByLabelText('Quando')).not.toBeInTheDocument()

    choose('Tipo de regra', 'UNAVAILABLE')
    expect(screen.getByRole('radio', { name: 'Professor' })).toBeChecked()
    expect(screen.getByRole('group', { name: 'Professores' })).toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Disciplinas' })).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Dia a trocar')).not.toBeInTheDocument()

    choose('Tipo de regra', 'SWAP_DAY')
    expect(screen.getByLabelText('Dia a trocar')).toBeInTheDocument()
    expect(screen.getByLabelText('Pelo dia')).toBeInTheDocument()
    expect(screen.queryByLabelText('Quando')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Hora de início')).not.toBeInTheDocument()
    expect(screen.queryByRole('option', { name: 'Polo' })).not.toBeInTheDocument()

    choose('Tipo de regra', 'NO_LESSONS')
    expect(screen.getByRole('group', { name: 'Disciplinas' })).toBeInTheDocument()
    expect(screen.getByLabelText('Em que turmas')).toBeInTheDocument()
    expect(screen.queryByRole('radio', { name: 'Professor' })).not.toBeInTheDocument()
  })

  it('blocks saving and says what is missing', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'UNAVAILABLE')
    choose('Quando', 'range')
    type('Hora de início', '10:00')
    save()
    expect(screen.getByText('Escolha pelo menos um professor.')).toBeInTheDocument()
    expect(screen.getByText('Indique a data de início ou a data de fim.')).toBeInTheDocument()
    expect(screen.getByText('Indique a hora de início e de fim, por esta ordem.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })
})

describe('RuleForm body', () => {
  async function body(prepare) {
    const api = setupApi()
    renderForm()
    prepare()
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    return api.writes[0]
  }
  const unavailableTeacher = () => {
    choose('Tipo de regra', 'UNAVAILABLE')
    check('Ana Silva')
  }

  it('sends "always"', async () => {
    expect(await body(unavailableTeacher)).toEqual(BASE)
  })

  it('sends a period with hours, excluded classes and to-confirm', async () => {
    expect(await body(() => {
      unavailableTeacher()
      choose('Em que turmas', 'EXCEPT')
      check('10.º B')
      choose('Quando', 'range')
      type('Desde', '09/09/2030')
      type('Até', '18/09/2030')
      type('Hora de início', '09:00')
      type('Hora de fim', '10:00')
      check('Por confirmar (não se aplica até ser confirmada)')
    })).toEqual({
      ...BASE,
      status: 'TO_CONFIRM',
      starts_on: '2030-09-09',
      ends_on: '2030-09-18',
      start_time: '09:00',
      end_time: '10:00',
      targets: [...BASE.targets, { kind: 'class', id: 11, role: 'EXCEPT' }],
    })
  })

  it('sends weekdays', async () => {
    expect(await body(() => {
      unavailableTeacher()
      choose('Quando', 'weekdays')
      check('Sexta-feira')
      check('Segunda-feira')
    })).toEqual({ ...BASE, weekdays: [0, 4] })
  })

  it('sends loose dates', async () => {
    expect(await body(() => {
      unavailableTeacher()
      choose('Quando', 'dates')
      type('Data 1', '09/09/2030')
      fireEvent.click(screen.getByRole('button', { name: 'Acrescentar data' }))
      type('Data 2', '11/09/2030')
    })).toEqual({ ...BASE, dates: ['2030-09-09', '2030-09-11'] })
  })

  it('sends every second week with its own start date', async () => {
    expect(await body(() => {
      unavailableTeacher()
      choose('Quando', 'fortnight')
      type('Data de início da quinzena', '02/09/2030')
      check('Quarta-feira')
    })).toEqual({ ...BASE, repeat_weeks: 2, repeat_anchor: '2030-09-02', weekdays: [2] })
  })

  it('sends a class unavailability in one building', async () => {
    expect(await body(() => {
      choose('Tipo de regra', 'UNAVAILABLE')
      fireEvent.click(screen.getByRole('radio', { name: 'Turma' }))
      check('10.º A')
      check('Polo')
    })).toEqual({
      ...BASE,
      targets: [{ kind: 'class', id: 10, role: 'INCLUDE' }, { kind: 'building', id: 31, role: 'INCLUDE' }],
    })
  })

  it('sends a swapped day', async () => {
    expect(await body(() => {
      choose('Tipo de regra', 'SWAP_DAY')
      check('Rui Costa')
      choose('Edifício', '30')
      type('Dia a trocar', '09/09/2030')
      type('Pelo dia', '10/09/2030')
    })).toEqual({
      ...BASE,
      kind: 'SWAP_DAY',
      params: { from_date: '2030-09-09', to_date: '2030-09-10' },
      targets: [{ kind: 'teacher', id: 2, role: 'INCLUDE' }, { kind: 'building', id: 30, role: 'INCLUDE' }],
    })
  })

  it('sends a subject without lessons for one teacher and class', async () => {
    expect(await body(() => {
      choose('Tipo de regra', 'NO_LESSONS')
      check('Matemática')
      choose('Em que turmas', 'ONLY')
      check('10.º A')
      check('Ana Silva')
    })).toEqual({
      ...BASE,
      kind: 'NO_LESSONS',
      targets: [
        { kind: 'subject', id: 20, role: 'INCLUDE' },
        { kind: 'teacher', id: 1, role: 'INCLUDE' },
        { kind: 'class', id: 10, role: 'INCLUDE' },
      ],
    })
  })
})

describe('RuleForm preview', () => {
  const fill = () => {
    choose('Tipo de regra', 'UNAVAILABLE')
    check('Ana Silva')
  }

  it.each([
    [0, 'Nenhuma aula publicada fica contra esta regra.'],
    [1, '1 aula publicada fica contra esta regra. Nada muda até atualizar o horário.'],
    [3, '3 aulas publicadas ficam contra esta regra. Nada muda até atualizar o horário.'],
  ])('says the effect of %i lessons', async (count, text) => {
    setupApi(() => HttpResponse.json({ ...PREVIEW, affected_lessons: count }))
    renderForm()
    fill()
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByText(PREVIEW.sentence)).toBeInTheDocument()
  })

  it('shows both sentences of a conflict', async () => {
    setupApi(() => HttpResponse.json({
      ...PREVIEW,
      conflicts: [{ rule_id: null, sentence: 'Frase nova', other_rule_id: 3, other_sentence: 'Frase antiga' }],
    }))
    renderForm()
    fill()
    expect(await screen.findByText('«Frase nova» e «Frase antiga»')).toBeInTheDocument()
  })

  it('ignores a late answer to an older version of the rule', async () => {
    let release
    const held = new Promise((resolve) => { release = resolve })
    const api = setupApi(async (body, call) => {
      if (call === 1) {
        await held
        return HttpResponse.json({ ...PREVIEW, affected_lessons: 9 })
      }
      return HttpResponse.json({ ...PREVIEW, affected_lessons: 2 })
    })
    renderForm()
    fill()
    await waitFor(() => expect(api.previews).toHaveLength(1))
    check('Rui Costa')
    expect(await screen.findByText(/^2 aulas publicadas/)).toBeInTheDocument()
    release()
    await new Promise((resolve) => setTimeout(resolve, 50))
    expect(screen.getByText(/^2 aulas publicadas/)).toBeInTheDocument()
    expect(screen.queryByText(/^9 aulas/)).not.toBeInTheDocument()
  })

  it('says it could not check after a server failure and still saves', async () => {
    const api = setupApi(() => HttpResponse.json({}, { status: 503 }))
    renderForm()
    fill()
    expect(await screen.findByText(/Não foi possível verificar o efeito da regra\. Pode guardar na mesma\./)).toBeInTheDocument()
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
  })

  it('shows only the message of the server when the rule is refused', async () => {
    setupApi(() => HttpResponse.json(
      { detail: { code: 'SCHOOL_RULE_NEVER_IN_FORCE', message: 'A regra nunca se aplica.' } },
      { status: 422 },
    ))
    renderForm()
    fill()
    expect(await screen.findByText('A regra nunca se aplica.')).toBeInTheDocument()
    expect(screen.queryByText(/Pode guardar na mesma/)).not.toBeInTheDocument()
  })
})

const teacher = (id = 1, over) => ({ kind: 'teacher', id, role: 'INCLUDE', name: 'Ana Silva', archived: false, ...over })
const target = (kind, id, over) => ({ kind, id, role: 'INCLUDE', name: `${kind} ${id}`, archived: false, ...over })
const stored = (over) => ({
  id: 7,
  kind: 'UNAVAILABLE',
  status: 'ACTIVE',
  effective_status: 'ACTIVE',
  state: 'IN_FORCE',
  starts_on: null,
  ends_on: null,
  weekdays: [],
  dates: [],
  repeat_weeks: 1,
  repeat_anchor: null,
  start_time: null,
  end_time: null,
  params: {},
  targets: [teacher()],
  target_count: 1,
  sentence: 'Frase original',
  ...over,
})
const submit = (name = 'Guardar alterações') => fireEvent.click(screen.getByRole('button', { name }))
const CONFIRM = 'Confirmo a quem se aplica'

describe('RuleForm never widens a rule in silence', () => {
  it.each([
    ['teacher A only in class B, B gone', stored({ target_count: 2 })],
    ['a subject rule without its teacher', stored({ kind: 'NO_LESSONS', targets: [target('subject', 20)], target_count: 2 })],
    ['a lost building', stored({ target_count: 2 })],
  ])('asks who it applies to before saving: %s', async (_, rule) => {
    const api = setupApi()
    renderForm({ rule })
    expect(screen.getByText(/«Frase original».*pode ter perdido esse limite/)).toBeInTheDocument()
    submit()
    expect(screen.getByText('Confirme a quem se aplica a regra.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
    check(CONFIRM)
    submit()
    await waitFor(() => expect(api.writes).toHaveLength(1))
  })

  it('leaves the teacher empty when the teacher was lost, never a rule for the whole class', async () => {
    const api = setupApi()
    renderForm({ rule: stored({ targets: [target('class', 11)], target_count: 2 }) })
    expect(screen.getByRole('radio', { name: 'Professor' })).toBeChecked()
    check(CONFIRM)
    submit()
    expect(screen.getByText('Escolha se a regra é de um professor ou de uma turma.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  it('asks before copying a rule that has an archived target', async () => {
    const api = setupApi()
    renderForm({ isCopy: true, rule: stored({ targets: [teacher(), target('building', 31, { archived: true })], target_count: 2 }) })
    submit('Criar regra')
    expect(api.writes).toHaveLength(0)
    expect(screen.getByText('Confirme a quem se aplica a regra.')).toBeInTheDocument()
  })

  it('requires the teacher when the copy drops an archived one', async () => {
    const api = setupApi()
    renderForm({ isCopy: true, rule: stored({ targets: [teacher(3, { archived: true }), target('class', 11)], target_count: 2 }) })
    expect(screen.getByRole('radio', { name: 'Professor' })).toBeChecked()
    check(CONFIRM)
    submit('Criar regra')
    expect(screen.getByText('Escolha pelo menos um professor.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  it('offers only active teachers, keeping those the edited rule already has', () => {
    setupApi()
    const { unmount } = renderForm({ rule: stored() })
    expect(screen.queryByRole('checkbox', { name: /Saiu da Escola/ })).not.toBeInTheDocument()
    unmount()
    renderForm({ rule: stored({ targets: [teacher(3, { name: 'Saiu da Escola' })] }) })
    expect(screen.getByRole('checkbox', { name: /Saiu da Escola/ })).toBeChecked()
  })

  it.each([
    ['the class limit', () => choose('Em que turmas', 'ALL')],
    ['a teacher', () => check('Rui Costa')],
    ['a class', () => check('10.º A')],
    ['a building', () => check('Sede')],
  ])('asks again when %s changes after the tick', (_, change) => {
    const api = setupApi()
    renderForm({ rule: stored({ targets: [teacher(), target('class', 11)], target_count: 3 }) })
    check(CONFIRM)
    change()
    expect(screen.getByRole('checkbox', { name: CONFIRM })).not.toBeChecked()
    submit()
    expect(screen.getByText('Confirme a quem se aplica a regra.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  it('does not take a class rule that lost a target for a teacher rule', async () => {
    const api = setupApi()
    renderForm({ rule: stored({ targets: [target('class', 11)], target_count: 2 }) })
    check(CONFIRM)
    submit()
    expect(screen.getByText('Escolha se a regra é de um professor ou de uma turma.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: 'Turma' }))
    expect(screen.getByRole('checkbox', { name: '10.º B' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: CONFIRM })).not.toBeChecked()
    submit()
    expect(api.writes).toHaveLength(0)
    check(CONFIRM)
    submit()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0].targets).toEqual([{ kind: 'class', id: 11, role: 'INCLUDE' }])
  })

  it.each(['UNAVAILABLE', 'SWAP_DAY'])('shows the building of a rule when the school has one left: %s', (kind) => {
    setupApi()
    renderForm({
      rule: stored({ kind, targets: [teacher(), target('building', 30)], target_count: 2, params: kind === 'SWAP_DAY' ? { from_date: '2030-01-07', to_date: '2030-01-08' } : {} }),
      buildings: { data: [{ id: 30, name: 'Sede', has_own_grid: true }] },
    })
    if (kind === 'SWAP_DAY') expect(screen.getByLabelText('Edifício')).toHaveValue('30')
    else expect(screen.getByRole('checkbox', { name: 'Sede' })).toBeChecked()
  })
})

describe('RuleForm editing and copying', () => {
  it('previews with the rule id, keeps an off rule off and the hours as typed', async () => {
    const api = setupApi()
    renderForm({ rule: stored({ status: 'OFF', effective_status: 'OFF', start_time: '09:00', end_time: '10:00' }) })
    // Earlier renders can still deliver their preview here: look for the one of this off rule.
    await waitFor(() => expect(api.previews).toContainEqual(expect.objectContaining({ rule_id: 7, status: 'OFF' })))
    submit()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toMatchObject({ status: 'OFF', start_time: '09:00', end_time: '10:00' })
  })

  it.each([
    ['a period', { starts_on: '2020-01-01', ends_on: '2020-01-31' }],
    ['weekdays in a period', { starts_on: '2020-01-01', ends_on: '2020-01-31', weekdays: [0] }],
    ['loose dates', { dates: ['2020-01-07'] }],
  ])('copies an ended rule without its dates, which become required: %s', (_, when) => {
    const api = setupApi()
    renderForm({ isCopy: true, rule: stored({ state: 'ENDED', ...when }) })
    expect(screen.queryByDisplayValue(/2020/)).not.toBeInTheDocument()
    submit('Criar regra')
    expect(screen.getByText(/Indique (a data de início ou a data de fim|pelo menos uma data)\./)).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  it('says a copy of an off rule is active and keeps "to confirm" in a copy', () => {
    setupApi()
    const { unmount } = renderForm({ isCopy: true, rule: stored({ status: 'OFF', effective_status: 'OFF' }) })
    expect(screen.getByText('A cópia fica ativa.')).toBeInTheDocument()
    unmount()
    renderForm({ isCopy: true, rule: stored({ status: 'TO_CONFIRM', effective_status: 'TO_CONFIRM' }) })
    expect(screen.getByRole('checkbox', { name: 'Por confirmar (não se aplica até ser confirmada)' })).toBeChecked()
  })

  it('opens "only A and B, except B" as only A', () => {
    setupApi()
    renderForm({ rule: stored({ targets: [teacher(), target('class', 10), target('class', 11), target('class', 11, { role: 'EXCEPT' })], target_count: 4 }) })
    expect(screen.getByRole('checkbox', { name: '10.º A' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: '10.º B' })).not.toBeChecked()
  })

  it('sends loose dates once each and in order', async () => {
    const api = setupApi()
    renderForm({ rule: stored({ dates: ['2030-09-11', '2030-09-09', '2030-09-11'] }) })
    submit()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0].dates).toEqual(['2030-09-09', '2030-09-11'])
  })
})

describe('RuleForm lists', () => {
  it('does not call targets archived while the lists load', () => {
    setupApi()
    renderForm({ rule: stored(), teachers: { isLoading: true } })
    expect(screen.queryByText(/arquivado/)).not.toBeInTheDocument()
    expect(screen.getByText('A carregar…')).toBeInTheDocument()
  })

  it('offers a retry when a list fails', () => {
    setupApi()
    const refetch = vi.fn()
    renderForm({ rule: stored(), teachers: { isError: true, refetch } })
    expect(screen.queryByText('Sem registos.')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
    expect(refetch).toHaveBeenCalled()
  })

  it('filters a long list by name', () => {
    setupApi()
    const many = Array.from({ length: 12 }, (_, index) => ({ id: index + 1, name: `Professor ${index + 1}` }))
    renderForm({ teachers: { data: [...many, { id: 99, name: 'Zélia' }] } })
    choose('Tipo de regra', 'UNAVAILABLE')
    fireEvent.change(screen.getByLabelText('Filtrar professores'), { target: { value: 'zelia' } })
    expect(screen.getAllByRole('checkbox', { name: /Professor|Zélia/ })).toHaveLength(1)
    // Enter in the filter must not submit the form.
    expect(fireEvent.keyDown(screen.getByLabelText('Filtrar professores'), { key: 'Enter' })).toBe(false)
  })
})

describe('RuleForm limit and exception types', () => {
  const TEACHER = { kind: 'teacher', id: 1, role: 'INCLUDE' }
  const CLASS = { kind: 'class', id: 10, role: 'INCLUDE' }
  const SUBJECT = { kind: 'subject', id: 20, role: 'INCLUDE' }
  const rule = (kind, params, targets = [TEACHER]) => ({ ...BASE, kind, params, targets })

  const hours = (mode, values) => () => {
    choose('Tipo de regra', 'TEACHER_HOURS')
    choose('Professor', '1')
    choose('Que limite', mode)
    Object.entries(values).forEach(([label, value]) => choose(label, value))
  }

  it.each([
    ['exactly 12 hours, proportional, in one class', () => {
      hours('exactly', { 'Horas por semana': '12' })()
      check('10.º A')
      check('Nas semanas com menos dias de aulas, pedir só a parte proporcional')
    }, rule('TEACHER_HOURS', { min_minutes: 720, max_minutes: 720, proportional: true }, [TEACHER, CLASS])],
    ['at least', hours('atLeast', { 'Horas por semana': '3' }),
      rule('TEACHER_HOURS', { min_minutes: 180, proportional: false })],
    ['at most', hours('atMost', { 'Horas por semana': '4' }),
      rule('TEACHER_HOURS', { max_minutes: 240, proportional: false })],
    ['between', hours('between', { 'Mínimo de horas por semana': '2', 'Máximo de horas por semana': '5' }),
      rule('TEACHER_HOURS', { min_minutes: 120, max_minutes: 300, proportional: false })],
    ['teaching days', () => {
      choose('Tipo de regra', 'TEACHER_DAYS')
      check('Ana Silva')
      check('Rui Costa')
      choose('No máximo quantos dias por semana', '3')
    }, rule('TEACHER_DAYS', { max_days: 3 }, [TEACHER, { kind: 'teacher', id: 2, role: 'INCLUDE' }])],
    ['role margin of zero', () => {
      choose('Tipo de regra', 'ROLE_MARGIN')
      check('Ana Silva')
      choose('Margem que pode ceder às aulas (%)', '0')
    }, rule('ROLE_MARGIN', { margin_percent: 0 })],
    ['block exception with every limit', () => {
      choose('Tipo de regra', 'BLOCK_EXCEPTION')
      check('10.º A')
      check('Matemática')
      choose('Mínimo de horas seguidas', '1')
      choose('Máximo de horas seguidas', '3')
      choose('Máximo de horas por dia', '6')
      check('Pode usar a manhã e a tarde')
    }, rule('BLOCK_EXCEPTION', { block_min: 1, block_max: 3, block_day_max: 6, block_single_shift: false }, [CLASS, SUBJECT])],
    ['block exception with only the two shifts', () => {
      choose('Tipo de regra', 'BLOCK_EXCEPTION')
      check('Ana Silva')
      check('Pode usar a manhã e a tarde')
    }, rule('BLOCK_EXCEPTION', { block_single_shift: false })],
  ])('sends exactly %s', async (_, prepare, expected) => {
    const api = setupApi()
    renderForm()
    prepare()
    expect(screen.queryByLabelText('Hora de início')).not.toBeInTheDocument()
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual(expected)
  })

  it.each([
    ['TEACHER_HOURS', () => {}, ['Escolha um professor.', 'Indique um número inteiro de horas, maior que 0.']],
    ['TEACHER_HOURS', () => {
      choose('Que limite', 'between')
      choose('Mínimo de horas por semana', '5')
      choose('Máximo de horas por semana', '2')
    }, ['O mínimo não pode passar o máximo.']],
    ['TEACHER_HOURS', () => choose('Horas por semana', '1.5'), ['Indique um número inteiro de horas, maior que 0.']],
    ['TEACHER_DAYS', () => {}, ['Escolha pelo menos um professor.', 'Escolha o número de dias.']],
    ['ROLE_MARGIN', () => choose('Margem que pode ceder às aulas (%)', '101'), ['A margem tem de estar entre 0 e 100.']],
    ['BLOCK_EXCEPTION', () => {}, [
      'Escolha pelo menos um professor ou uma turma.',
      'Indique pelo menos um limite ou marque "Pode usar a manhã e a tarde".',
    ]],
    ['BLOCK_EXCEPTION', () => choose('Máximo de horas por dia', '13'), ['As horas seguidas e por dia têm de estar entre 1 e 12.']],
  ])('blocks an incomplete %s rule', (kind, prepare, messages) => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', kind)
    prepare()
    save()
    for (const message of messages) expect(screen.getByText(message)).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  const STORED = [
    ['TEACHER_HOURS', { min_minutes: 720, max_minutes: 720, proportional: true }, [TEACHER, CLASS]],
    ['TEACHER_HOURS', { max_minutes: 240, proportional: false }, [TEACHER]],
    ['TEACHER_DAYS', { max_days: 2 }, [TEACHER, CLASS]],
    ['ROLE_MARGIN', { margin_percent: 100 }, [TEACHER]],
    ['BLOCK_EXCEPTION', { block_max: 3, block_single_shift: false }, [TEACHER, CLASS, SUBJECT]],
  ]
  const stored = (kind, params, targets) => ({
    ...rule(kind, params, targets.map((target) => ({ ...target, name: 'Nome', archived: false }))),
    id: 7,
    target_count: targets.length,
    sentence: 'Frase',
    state: 'IN_FORCE',
  })

  it.each(STORED)('edits a stored %s %j without changing it', async (kind, params, targets) => {
    const api = setupApi()
    renderForm({ rule: stored(kind, params, targets) })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual(rule(kind, params, targets))
  })

  it.each(STORED)('copies a stored %s %j', async (kind, params, targets) => {
    const api = setupApi()
    renderForm({ rule: stored(kind, params, targets), isCopy: true })
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual(rule(kind, params, targets))
  })

  it('explains what each type does', () => {
    setupApi()
    renderForm()
    choose('Tipo de regra', 'TEACHER_HOURS')
    expect(screen.getByText('O máximo nunca é ultrapassado. O mínimo é um pedido: se não der, a proposta diz o que falta.')).toBeInTheDocument()
    choose('Tipo de regra', 'ROLE_MARGIN')
    expect(screen.getByText(/Com 100%, pode ceder todas\./)).toBeInTheDocument()
    const link = screen.getByRole('link', { name: 'Ver a margem geral em Configuração, «Cargos e reuniões» (abre num novo separador)' })
    expect(link).toHaveAttribute('href', '/config')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener')
    choose('Tipo de regra', 'BLOCK_EXCEPTION')
    expect(screen.getByText('Só muda as disciplinas que já têm regras de blocos, e só nas datas desta regra.')).toBeInTheDocument()
  })

  it('shows each shorter week before saving, with the values the server computed', async () => {
    setupApi(() => HttpResponse.json({
      ...PREVIEW,
      weeks: [
        { week_start: '2026-12-07', school_days: 3, min_minutes: 420, max_minutes: 420 },
        { week_start: '2026-11-30', school_days: 1, min_minutes: null, max_minutes: 100 },
      ],
    }))
    renderForm()
    hours('exactly', { 'Horas por semana': '12' })()
    expect(await screen.findByText('Semana de 7 a 11 de dezembro: 3 dias de aulas, 7 horas')).toBeInTheDocument()
    expect(screen.getByText('Semana de 30 de novembro a 4 de dezembro: 1 dia de aulas, no máximo 1 hora e 40 minutos')).toBeInTheDocument()
  })

  it('counts published lessons for a limit and says nothing about them for an exception', async () => {
    setupApi(() => HttpResponse.json({ ...PREVIEW, affected_lessons: 2 }))
    renderForm()
    hours('atMost', { 'Horas por semana': '1' })()
    expect(await screen.findByText('2 aulas publicadas estão em semanas acima do limite. Nada muda até atualizar o horário.')).toBeInTheDocument()
    choose('Tipo de regra', 'ROLE_MARGIN')
    check('Ana Silva')
    choose('Margem que pode ceder às aulas (%)', '50')
    expect(await screen.findByText(PREVIEW.sentence)).toBeInTheDocument()
    expect(screen.queryByText(/contra esta regra/)).not.toBeInTheDocument()
  })

  it.each([
    ['TEACHER_HOURS', 1, '1 aula publicada está numa semana acima do limite. Nada muda até atualizar o horário.'],
    ['TEACHER_DAYS', 3, '3 aulas publicadas estão em semanas acima do limite. Nada muda até atualizar o horário.'],
  ])('says that the published lessons of a %s rule are in weeks above the limit', async (kind, count, text) => {
    setupApi(() => HttpResponse.json({ ...PREVIEW, affected_lessons: count }))
    renderForm()
    if (kind === 'TEACHER_HOURS') hours('atMost', { 'Horas por semana': '1' })()
    else {
      choose('Tipo de regra', kind)
      check('Ana Silva')
      choose('No máximo quantos dias por semana', '1')
    }
    expect(await screen.findByText(text)).toBeInTheDocument()
  })

  it('shows the teacher list loading and lets the user retry when it fails', () => {
    const refetch = vi.fn()
    renderForm({ teachers: { isLoading: true } })
    choose('Tipo de regra', 'TEACHER_HOURS')
    expect(screen.getByRole('status')).toHaveTextContent('A carregar')
    expect(screen.queryByLabelText('Professor')).not.toBeInTheDocument()
    cleanup()
    renderForm({ teachers: { isError: true, refetch } })
    choose('Tipo de regra', 'TEACHER_HOURS')
    expect(screen.queryByLabelText('Professor')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
    expect(refetch).toHaveBeenCalledOnce()
  })

  it('shows stored minutes that are not whole hours with a comma and asks for whole hours', () => {
    const api = setupApi()
    renderForm({ rule: stored('TEACHER_HOURS', { min_minutes: 100, max_minutes: 150 }, [TEACHER]) })
    expect(screen.getByLabelText('Mínimo de horas por semana')).toHaveValue('1,67')
    expect(screen.getByLabelText('Máximo de horas por semana')).toHaveValue('2,5')
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    expect(screen.getByText('Indique um número inteiro de horas, maior que 0.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })
})

describe('RuleForm subject rules (Phase 4 S15)', () => {
  it('asks a subject window for weekdays, required hours and optional dates with no "Quando"', () => {
    setupApi()
    renderForm()
    choose('Tipo de regra', 'SUBJECT_WINDOW')

    expect(screen.getByRole('group', { name: 'Disciplinas' })).toBeInTheDocument()
    expect(screen.getByLabelText('Em que turmas')).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Edifícios (nenhum marcado: todos)' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Dias da semana' })).toBeInTheDocument()
    expect(screen.getByLabelText('Hora de início')).toBeInTheDocument()
    expect(screen.getByLabelText('Hora de fim')).toBeInTheDocument()
    expect(screen.getByLabelText('Desde')).toBeInTheDocument()
    expect(screen.getByLabelText('Até')).toBeInTheDocument()
    expect(screen.queryByLabelText('Quando')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Módulo')).not.toBeInTheDocument()
    expect(screen.getByText('A disciplina só pode ser dada nestes dias e horas. Nos outros dias da semana não tem aulas. Várias regras para a mesma disciplina somam-se.')).toBeInTheDocument()
  })

  it('sends a subject window with classes, building, weekdays, hours and a date range', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'SUBJECT_WINDOW')
    check('Matemática')
    choose('Em que turmas', 'ONLY')
    check('10.º A')
    check('Sede')
    check('Segunda-feira')
    check('Quarta-feira')
    type('Hora de início', '09:00')
    type('Hora de fim', '10:00')
    type('Desde', '09/09/2030')
    type('Até', '18/09/2030')
    save()

    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual({
      ...BASE,
      kind: 'SUBJECT_WINDOW',
      starts_on: '2030-09-09',
      ends_on: '2030-09-18',
      weekdays: [0, 2],
      start_time: '09:00',
      end_time: '10:00',
      targets: [
        { kind: 'subject', id: 20, role: 'INCLUDE' },
        { kind: 'class', id: 10, role: 'INCLUDE' },
        { kind: 'building', id: 30, role: 'INCLUDE' },
      ],
    })
  })

  it('requires both hours in a subject window and counts the published lessons it affects', async () => {
    const api = setupApi(() => HttpResponse.json({ ...PREVIEW, affected_lessons: 2 }))
    renderForm()
    choose('Tipo de regra', 'SUBJECT_WINDOW')
    check('Matemática')
    save()
    expect(screen.getByText('Indique a hora de início e de fim, por esta ordem.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)

    type('Hora de início', '09:00')
    type('Hora de fim', '10:00')
    expect(await screen.findByText('2 aulas publicadas ficam contra esta regra. Nada muda até atualizar o horário.')).toBeInTheDocument()
    expect(api.previews.at(-1)).toMatchObject({ kind: 'SUBJECT_WINDOW', start_time: '09:00', end_time: '10:00' })
  })

  it('offers a module only with one subject and no hours, and clears it when the subject changes', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'NO_LESSONS')
    check('Matemática')
    expect(screen.getByLabelText('Módulo')).toHaveValue('')
    choose('Módulo', '200')

    check('Programação')
    expect(screen.queryByLabelText('Módulo')).not.toBeInTheDocument()
    check('Matemática')
    expect(screen.getByLabelText('Módulo')).toHaveValue('')
    choose('Módulo', '210')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0].targets).toEqual([
      { kind: 'subject', id: 21, role: 'INCLUDE' },
      { kind: 'module', id: 210, role: 'INCLUDE' },
    ])
  })

  it('keeps the module of the edited rule when the subject no longer lists it', async () => {
    const api = setupApi()
    const rule = stored({
      kind: 'NO_LESSONS',
      targets: [
        target('subject', 20),
        target('module', 202, { name: 'Módulo Retirado' }),
        target('class', 11),
      ],
      target_count: 3,
      sentence: 'Frase',
      state: 'IN_FORCE',
    })
    renderForm({ rule })
    expect(screen.getByLabelText('Módulo')).toHaveValue('202')
    expect(screen.getByRole('option', { name: 'Módulo Retirado' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0].targets).toContainEqual({ kind: 'module', id: 202, role: 'INCLUDE' })
  })

  it('hides and clears the module when hours are filled and sends a chosen module otherwise', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'NO_LESSONS')
    check('Matemática')
    choose('Módulo', '200')
    type('Hora de início', '09:00')
    expect(screen.queryByLabelText('Módulo')).not.toBeInTheDocument()
    type('Hora de início', '')
    expect(screen.getByLabelText('Módulo')).toHaveValue('')
    choose('Módulo', '200')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toMatchObject({
      kind: 'NO_LESSONS',
      targets: [
        { kind: 'subject', id: 20, role: 'INCLUDE' },
        { kind: 'module', id: 200, role: 'INCLUDE' },
      ],
    })
  })

  it('sends the maximum teachers at the same time and validates the range', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'MAX_SIMULTANEOUS')
    expect(screen.getByLabelText('Professores ao mesmo tempo, no máximo')).toHaveAttribute('min', '1')
    expect(screen.getByLabelText('Professores ao mesmo tempo, no máximo')).toHaveAttribute('max', '50')
    check('Matemática')
    check('Programação')
    type('Professores ao mesmo tempo, no máximo', '51')
    save()
    expect(screen.getByText('Indique um número inteiro de professores, entre 1 e 50.')).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)

    type('Professores ao mesmo tempo, no máximo', '2')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual({
      ...BASE,
      kind: 'MAX_SIMULTANEOUS',
      params: { max_teachers: 2 },
      targets: [
        { kind: 'subject', id: 20, role: 'INCLUDE' },
        { kind: 'subject', id: 21, role: 'INCLUDE' },
      ],
    })
  })
})

describe('RuleForm room kinds (Phase 4 S15)', () => {
  const ROOM_KINDS = [
    ['ROOM_REQUIRED', 'Sala obrigatória', 'A aula só pode ser dada nestas salas. Outras aulas podem usá-las quando estão livres.'],
    ['ROOM_PREFERRED', 'Sala preferida', 'A aula prefere estas salas, por esta ordem; se estiverem ocupadas, pode usar outra sala adequada.'],
    ['ROOM_RESERVED', 'Sala reservada', 'Só quem a regra indica pode usar estas salas, mesmo quando estão livres.'],
    ['ROOM_FORBIDDEN', 'Sala proibida', 'Estas salas não podem ser usadas por quem a regra indica.'],
  ]

  it.each(ROOM_KINDS)('%s asks rooms, who, technological subjects and dates', (kind, label, help) => {
    setupApi()
    renderForm()
    expect(screen.getByRole('option', { name: label })).toBeInTheDocument()
    choose('Tipo de regra', kind)

    expect(screen.getByRole('group', { name: 'Salas' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Professores' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Disciplinas' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Cursos' })).toBeInTheDocument()
    expect(screen.getByLabelText('Em que turmas')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Só para as disciplinas tecnológicas da turma' })).toBeInTheDocument()
    expect(screen.getByText(help)).toBeInTheDocument()
    expect(screen.getByLabelText('Quando')).toBeInTheDocument()
    expect(screen.queryByLabelText('Hora de início')).not.toBeInTheDocument()
  })

  it('sends a required room with audience, excepted class, technological flag and dates', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_REQUIRED')
    check('Sala 1')
    check('Ana Silva')
    check('Matemática')
    check('Curso A')
    choose('Em que turmas', 'EXCEPT')
    check('10.º A')
    check('Só para as disciplinas tecnológicas da turma')
    choose('Quando', 'range')
    type('Desde', '09/09/2030')
    type('Até', '18/09/2030')
    save()

    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual({
      ...BASE,
      kind: 'ROOM_REQUIRED',
      starts_on: '2030-09-09',
      ends_on: '2030-09-18',
      params: { technological_only: true },
      targets: [
        { kind: 'room', id: 40, role: 'INCLUDE' },
        { kind: 'teacher', id: 1, role: 'INCLUDE' },
        { kind: 'subject', id: 20, role: 'INCLUDE' },
        { kind: 'course', id: 50, role: 'INCLUDE' },
        { kind: 'class', id: 10, role: 'EXCEPT' },
      ],
    })
  })

  it('orders preferred rooms with named Subir and Descer buttons', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_PREFERRED')
    check('Rui Costa')
    check('Sala 2')
    check('Sala 1')
    expect(screen.getByRole('list', { name: 'Ordem de preferência' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Subir Sala 2' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Subir Sala 1' })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: 'Subir Sala 1' }))
    expect(screen.getByRole('button', { name: 'Subir Sala 1' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Descer Sala 1' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Descer Sala 1' })).toHaveFocus()
    save()

    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual({
      ...BASE,
      kind: 'ROOM_PREFERRED',
      strength: 'PREFERENCE',
      params: { room_order: [40, 41] },
      targets: [
        { kind: 'room', id: 40, role: 'INCLUDE' },
        { kind: 'room', id: 41, role: 'INCLUDE' },
        { kind: 'teacher', id: 2, role: 'INCLUDE' },
      ],
    })
  })

  it('keeps focus on the same room when a move lands at the first or the last position', () => {
    setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_PREFERRED')
    check('Sala 1')
    check('Sala 2')
    fireEvent.click(screen.getByRole('button', { name: 'Descer Sala 1' }))
    expect(screen.getByRole('button', { name: 'Descer Sala 1' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Subir Sala 1' })).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: 'Subir Sala 1' }))
    expect(screen.getByRole('button', { name: 'Subir Sala 1' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Descer Sala 1' })).toHaveFocus()
  })

  it.each(['ROOM_REQUIRED', 'ROOM_FORBIDDEN'])('says excluded classes alone do not say who a %s room rule is for', (kind) => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', kind)
    check('Sala 1')
    choose('Em que turmas', 'EXCEPT')
    check('10.º A')
    save()
    expect(screen.getByText('As turmas excluídas não bastam. Escolha também um professor, uma disciplina ou um curso.')).toBeInTheDocument()
    expect(screen.queryByText('Escolha pelo menos um professor, disciplina, turma ou curso.')).not.toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  it('says excluded classes alone do not say who a room exception is for', () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_EXCEPTION')
    choose('Em que turmas', 'EXCEPT')
    check('10.º A')
    save()
    expect(screen.getByText('As turmas excluídas não bastam. Escolha também um professor ou uma disciplina.')).toBeInTheDocument()
    expect(screen.queryByText('Escolha pelo menos um professor, disciplina ou turma.')).not.toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  it('lets a forbidden room apply to nobody else with only the rooms', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_FORBIDDEN')
    check('Sala 2')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual({
      ...BASE,
      kind: 'ROOM_FORBIDDEN',
      targets: [{ kind: 'room', id: 41, role: 'INCLUDE' }],
    })
  })

  it('explains missing rooms and missing audience for a required room', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_REQUIRED')
    save()
    expect(screen.getByText('Escolha pelo menos uma sala.')).toBeInTheDocument()
    check('Sala 1')
    save()
    expect(screen.getByText('Escolha pelo menos um professor, disciplina, turma ou curso.')).toBeInTheDocument()
    check('Ana Silva')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
  })

  it('asks for who and at least one choice in a room exception, then sends dates and flags', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_EXCEPTION')
    expect(screen.queryByRole('group', { name: 'Salas' })).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Cursos' })).not.toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Professores' })).toBeInTheDocument()
    expect(screen.getByRole('group', { name: 'Disciplinas' })).toBeInTheDocument()
    expect(screen.getByText('Quando esta regra se aplica, a aula pode usar outras salas, dispensar computadores, ou as duas coisas.')).toBeInTheDocument()

    save()
    expect(screen.getByText('Escolha pelo menos um professor, disciplina ou turma.')).toBeInTheDocument()
    check('Ana Silva')
    save()
    expect(screen.getByText('Marque "Pode usar outras salas" ou "Não precisa de computadores".')).toBeInTheDocument()
    check('Pode usar outras salas')
    choose('Quando', 'dates')
    type('Data 1', '09/09/2030')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0].params).toEqual({ other_rooms: true })
  })

  it('sends a room exception with flags and dates', async () => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', 'ROOM_EXCEPTION')
    check('Ana Silva')
    choose('Em que turmas', 'EXCEPT')
    check('10.º A')
    check('Pode usar outras salas')
    check('Não precisa de computadores')
    choose('Quando', 'dates')
    type('Data 1', '09/09/2030')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual({
      ...BASE,
      kind: 'ROOM_EXCEPTION',
      dates: ['2030-09-09'],
      params: { other_rooms: true, without_computers: true },
      targets: [
        { kind: 'teacher', id: 1, role: 'INCLUDE' },
        { kind: 'class', id: 10, role: 'EXCEPT' },
      ],
    })
  })
})

describe('RuleForm stored new kinds round trip (Phase 4 S15)', () => {
  const CASES = [
    {
      kind: 'SUBJECT_WINDOW',
      fields: { starts_on: '2030-09-09', ends_on: '2030-09-18', weekdays: [0, 2], start_time: '09:00', end_time: '10:00' },
      params: {},
      targets: [target('subject', 20), target('class', 10), target('building', 30)],
    },
    {
      kind: 'NO_LESSONS',
      fields: {},
      params: {},
      targets: [target('subject', 20), target('module', 200), target('class', 11)],
    },
    {
      kind: 'MAX_SIMULTANEOUS',
      fields: { dates: ['2030-09-09'] },
      params: { max_teachers: 3 },
      targets: [target('subject', 20), target('subject', 21)],
    },
    {
      kind: 'ROOM_REQUIRED',
      fields: {},
      params: { technological_only: true },
      targets: [
        target('room', 40), teacher(), target('subject', 20), target('course', 50), target('class', 10, { role: 'EXCEPT' }),
      ],
    },
    {
      kind: 'ROOM_PREFERRED',
      fields: {},
      params: { room_order: [41, 40] },
      targets: [target('room', 41), target('room', 40), teacher()],
    },
    {
      kind: 'ROOM_RESERVED',
      fields: { dates: ['2030-09-09'] },
      params: {},
      targets: [target('room', 40), target('class', 10)],
    },
    {
      kind: 'ROOM_FORBIDDEN',
      fields: {},
      params: {},
      targets: [target('room', 41)],
    },
    {
      kind: 'ROOM_EXCEPTION',
      fields: {},
      params: { other_rooms: true, without_computers: true },
      targets: [teacher(), target('class', 10, { role: 'EXCEPT' })],
    },
  ]

  const expected = ({ kind, fields, params, targets }) => ({
    ...BASE,
    kind,
    ...fields,
    params,
    targets: targets.map(({ kind: targetKind, id, role }) => ({ kind: targetKind, id, role })),
    ...(kind === 'ROOM_PREFERRED' ? { strength: 'PREFERENCE' } : {}),
  })
  const ruleFor = ({ kind, fields, params, targets }) => stored({
    kind,
    ...fields,
    params,
    targets,
    target_count: targets.length,
    sentence: 'Frase',
    state: 'IN_FORCE',
  })

  it.each(CASES.map((item) => [item.kind, item]))('edits a stored %s without changing it', async (_, item) => {
    const api = setupApi()
    renderForm({ rule: ruleFor(item) })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual(expected(item))
  })

  it.each(CASES.map((item) => [item.kind, item]))('copies a stored %s', async (_, item) => {
    const api = setupApi()
    renderForm({ rule: ruleFor(item), isCopy: true })
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual(expected(item))
  })
})

describe('RuleForm class order preferences (Phase 4 S17)', () => {
  const TEACHER = { kind: 'teacher', id: 1, role: 'INCLUDE' }
  const OTHER_TEACHER = { kind: 'teacher', id: 2, role: 'INCLUDE' }
  const CLASS_A = { kind: 'class', id: 10, role: 'INCLUDE' }
  const CLASS_B = { kind: 'class', id: 11, role: 'INCLUDE' }
  const HELP = 'Esta regra só muda a ordem das aulas. Não proíbe nenhuma aula.'
  const rule = (kind, params, targets) => ({ ...BASE, kind, strength: 'PREFERENCE', params, targets })
  const stored = (kind, params, targets) => ({
    ...rule(kind, params, targets.map((target) => ({ ...target, name: 'Nome', archived: false }))),
    id: 7,
    target_count: targets.length,
    sentence: 'Frase',
    state: 'IN_FORCE',
  })
  const balance = () => {
    choose('Tipo de regra', 'BALANCE_CLASSES')
    choose('Professor', '1')
    check('10.º A')
    check('10.º B')
  }

  it.each([
    ['a balance with the default difference of one hour', balance,
      rule('BALANCE_CLASSES', { max_difference_minutes: 60 }, [TEACHER, CLASS_A, CLASS_B])],
    ['a balance with no difference', () => {
      balance()
      choose('Diferença máxima por semana (horas)', '0')
    }, rule('BALANCE_CLASSES', { max_difference_minutes: 0 }, [TEACHER, CLASS_A, CLASS_B])],
    ['a priority of two teachers on a weekday', () => {
      choose('Tipo de regra', 'PRIORITY_CLASSES')
      check('Ana Silva')
      check('Rui Costa')
      check('10.º B')
      choose('Quando', 'weekdays')
      check('Segunda-feira')
    }, { ...rule('PRIORITY_CLASSES', {}, [TEACHER, OTHER_TEACHER, CLASS_B]), weekdays: [0] }],
  ])('sends exactly %s', async (_, prepare, expected) => {
    const api = setupApi()
    renderForm()
    prepare()
    expect(screen.getByText(HELP)).toBeInTheDocument()
    expect(screen.queryByLabelText('Hora de início')).not.toBeInTheDocument()
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual(expected)
  })

  it.each([
    ['BALANCE_CLASSES', () => check('10.º A'), ['Escolha um professor.']],
    ['BALANCE_CLASSES', () => {
      choose('Professor', '1')
      check('10.º A')
      choose('Diferença máxima por semana (horas)', '41')
    }, ['Escolha pelo menos duas turmas.', 'Indique um número inteiro de horas, entre 0 e 40.']],
    ['BALANCE_CLASSES', () => choose('Diferença máxima por semana (horas)', ''), ['Indique um número inteiro de horas, entre 0 e 40.']],
    ['PRIORITY_CLASSES', () => check('10.º A'), ['Escolha pelo menos um professor.']],
    ['PRIORITY_CLASSES', () => check('Ana Silva'), ['Escolha pelo menos uma turma.']],
  ])('blocks an incomplete %s rule', (kind, prepare, messages) => {
    const api = setupApi()
    renderForm()
    choose('Tipo de regra', kind)
    prepare()
    save()
    for (const message of messages) expect(screen.getByText(message)).toBeInTheDocument()
    expect(api.writes).toHaveLength(0)
  })

  it.each([
    ['BALANCE_CLASSES', { max_difference_minutes: 0 }, [TEACHER, CLASS_A, CLASS_B]],
    ['BALANCE_CLASSES', { max_difference_minutes: 120 }, [TEACHER, CLASS_A, CLASS_B]],
    ['PRIORITY_CLASSES', {}, [TEACHER, OTHER_TEACHER, CLASS_A]],
  ])('edits a stored %s %j without changing it', async (kind, params, targets) => {
    const api = setupApi()
    renderForm({ rule: stored(kind, params, targets) })
    fireEvent.click(screen.getByRole('button', { name: 'Guardar alterações' }))
    await waitFor(() => expect(api.writes).toHaveLength(1))
    expect(api.writes[0]).toEqual(rule(kind, params, targets))
  })
})

describe('RuleForm fixed lessons and outside activities', () => {
  const place = () => screen.getByLabelText('Local')
  const fill = () => {
    choose('Turma', '10')
    choose('Professor', '1')
    type('Hora de início', '14:00')
    type('Hora de fim', '16:00')
  }
  const targets = [
    { kind: 'teacher', id: 1, role: 'INCLUDE' },
    { kind: 'class', id: 10, role: 'INCLUDE' },
  ]
  const fixed = {
    ...BASE, kind: 'FIXED_LESSON', start_time: '14:00', end_time: '16:00', weekdays: [1], id: 7, target_count: 2,
    targets, effective_status: 'ACTIVE', state: 'IN_FORCE', sentence: 'A turma 10.º A tem aula',
  }

  it('asks for the class, the teacher and the hours before saving', async () => {
    const { writes } = setupApi()
    renderForm()
    choose('Tipo de regra', 'FIXED_LESSON')
    expect(screen.queryByLabelText('Local')).not.toBeInTheDocument()

    save()
    expect(screen.getByText('Escolha a turma.')).toBeInTheDocument()
    expect(screen.getByText('Indique a hora de início e de fim, por esta ordem.')).toBeInTheDocument()

    fill()
    choose('Disciplina (opcional)', '20')
    choose('Número de aulas', '13')
    save()
    expect(screen.getByText('O número de aulas é um número inteiro entre 1 e 12, ou fica vazio.')).toBeInTheDocument()

    choose('Número de aulas', '2')
    save()
    await waitFor(() => expect(writes).toHaveLength(1))
    expect(writes[0]).toMatchObject({
      kind: 'FIXED_LESSON',
      start_time: '14:00',
      end_time: '16:00',
      params: { lessons: 2 },
      targets: [...targets, { kind: 'subject', id: 20, role: 'INCLUDE' }],
    })
  })

  it('sends a place and never a number of lessons for an outside activity', async () => {
    const { writes } = setupApi()
    renderForm()
    choose('Tipo de regra', 'OUTSIDE_ACTIVITY')
    expect(screen.queryByLabelText('Número de aulas')).not.toBeInTheDocument()
    fill()
    save()
    expect(screen.getByText('Escolha o local.')).toBeInTheDocument()

    fireEvent.change(place(), { target: { value: '31' } })
    save()
    await waitFor(() => expect(writes).toHaveLength(1))
    expect(writes[0]).toMatchObject({
      kind: 'FIXED_LESSON',
      params: {},
      targets: [...targets, { kind: 'building', id: 31, role: 'INCLUDE' }],
    })
  })

  it('says how to create the place when there is no other building', () => {
    setupApi()
    renderForm({ buildings: { data: [{ id: 30, name: 'Sede' }] } })
    choose('Tipo de regra', 'OUTSIDE_ACTIVITY')

    expect(screen.queryByLabelText('Local')).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Grelha horária/ })).toHaveAttribute('href', '/config')
  })

  it.each([
    ['says that the place of a fixed lesson that lost a target may be gone', fixed, true],
    ['says nothing of a place for another kind of rule', { ...fixed, kind: 'UNAVAILABLE' }, false],
  ])('%s', (_, rule, said) => {
    setupApi()
    renderForm({ rule: { ...rule, target_count: 3 } })

    expect(screen.queryByText(/o local pode ter sido apagado.*apague a regra e crie-a de novo/) !== null).toBe(said)
  })

  it('opens a stored rule in the form that matches its place', () => {
    setupApi()
    renderForm({ rule: { ...fixed, params: { lessons: 2 } } })
    expect(screen.getByLabelText('Tipo de regra')).toHaveValue('FIXED_LESSON')
    expect(screen.getByLabelText('Número de aulas')).toHaveValue(2)
    cleanup()

    const outside = [...targets, { kind: 'building', id: 31, role: 'INCLUDE' }]
    renderForm({ rule: { ...fixed, targets: outside, target_count: 3 } })
    expect(screen.getByLabelText('Tipo de regra')).toHaveValue('OUTSIDE_ACTIVITY')
    expect(place()).toHaveValue('31')
  })

  it.each(['FIXED_LESSON', 'OUTSIDE_ACTIVITY'])('shows before saving the hours that close a %s', async (kind) => {
    setupApi(() => HttpResponse.json({
      ...PREVIEW,
      weeks: [],
      conflicts: [{ rule_id: null, sentence: 'A turma tem aula', other_rule_id: 3, other_sentence: 'Matemática só de manhã' }],
    }))
    renderForm()
    choose('Tipo de regra', kind)
    fill()
    if (kind === 'OUTSIDE_ACTIVITY') fireEvent.change(place(), { target: { value: '31' } })

    expect(await screen.findByText('«A turma tem aula» e «Matemática só de manhã»')).toBeInTheDocument()
  })
})
