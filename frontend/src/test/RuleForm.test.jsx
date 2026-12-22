import { fireEvent, screen, waitFor } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { resetClerkState, setClerkState } from './setup'
import { renderWithProviders } from './testUtils'
import { server } from './msw.setup'
import RuleForm from '../features/schoolRules/RuleForm'

const LISTS = {
  teachers: [{ id: 1, name: 'Ana Silva' }, { id: 2, name: 'Rui Costa' }],
  classes: [{ id: 10, name: '10.º A' }, { id: 11, name: '10.º B' }],
  subjects: [{ id: 20, name: 'Matemática' }],
  buildings: [
    { id: 30, name: 'Sede', has_own_grid: true },
    { id: 31, name: 'Polo', has_own_grid: false },
  ],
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
  )
  return { previews, writes }
}

const renderForm = (props = {}) => renderWithProviders(<RuleForm {...LISTS} onSaved={vi.fn()} onCancel={vi.fn()} {...props} />)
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

  it('says it could not check and still saves', async () => {
    const api = setupApi(() => HttpResponse.json(
      { detail: { code: 'SCHOOL_RULE_NEVER_IN_FORCE', message: 'A regra nunca se aplica.' } },
      { status: 422 },
    ))
    renderForm()
    fill()
    expect(await screen.findByText(/Não foi possível verificar o efeito da regra/)).toHaveTextContent('A regra nunca se aplica.')
    save()
    await waitFor(() => expect(api.writes).toHaveLength(1))
  })
})
