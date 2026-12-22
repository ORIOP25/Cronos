import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import SchoolConfig from '../pages/SchoolConfig'
import { createTestQueryClient, renderWithProviders } from './testUtils'

vi.mock('../apiClient', () => ({
  default: {
    get: vi.fn(),
    put: vi.fn(),
    post: vi.fn(),
    delete: vi.fn(),
    interceptors: { request: { use: vi.fn() }, response: { use: vi.fn() } },
    defaults: { withCredentials: true },
  },
  setClerkTokenGetter: vi.fn(),
}))

import apiClient from '../apiClient'

const ENDPOINT = '/school/settings/class-hours'
const DAY = 'Máximo de horas por dia'
const WEEK = 'Máximo de horas por semana'
const SHORT = 'Evitar dias curtos'
const SINGLE = 'Mínimo num dia só de manhã ou só de tarde (horas)'
const EACH = 'Mínimo em cada parte, com manhã e tarde (horas)'
const GROUP = 'Mínimo de outras aulas num dia com aula de grupo de 2 horas (horas)'

const EMPTY = {
  class_max_day_minutes: null,
  class_max_week_minutes: null,
  short_day_enabled: false,
  short_day_single_minutes: 180,
  short_day_each_minutes: 120,
  short_day_with_group_minutes: 180,
  lunch_turns: [],
}

describe('SchoolConfig class hours', () => {
  let settings
  let buildings

  beforeEach(() => {
    vi.clearAllMocks()
    settings = EMPTY
    buildings = [{ id: 1, name: 'Sede' }]
    apiClient.get.mockImplementation((url) => {
      if (url === ENDPOINT) return Promise.resolve(settings)
      if (url === '/buildings/') return Promise.resolve(buildings)
      if (url === '/school/settings/') return Promise.resolve({})
      return Promise.resolve([])
    })
    apiClient.put.mockImplementation((url, payload) => {
      settings = payload
      return Promise.resolve(payload)
    })
  })

  async function openTab() {
    renderWithProviders(<SchoolConfig />)
    fireEvent.click(screen.getByRole('tab', { name: 'Horas das turmas' }))
    await screen.findByLabelText(DAY)
  }

  const type = (element, value) => fireEvent.change(element, { target: { value } })
  const saveButton = () => screen.getByRole('button', { name: 'Guardar' })
  const addTurn = (scope = screen) => fireEvent.click(scope.getByRole('button', { name: 'Adicionar turno de almoço' }))

  it('loads the saved values in hours', async () => {
    settings = {
      ...EMPTY,
      class_max_day_minutes: 450,
      lunch_turns: [{ building_id: 1, turns: [{ start_time: '12:30:00', end_time: '13:30:00' }] }],
    }
    await openTab()

    expect(screen.getByLabelText(DAY)).toHaveValue(7.5)
    expect(screen.getByLabelText(WEEK)).toHaveValue(null)
    expect(screen.getByLabelText('Início do turno 1')).toHaveValue('12:30')
    expect(screen.getByLabelText('Fim do turno 1')).toHaveValue('13:30')
    expect(saveButton()).toBeDisabled()
  })

  it('saves the whole configuration in minutes, with two lunch turns', async () => {
    await openTab()
    type(screen.getByLabelText(DAY), '7')
    type(screen.getByLabelText(WEEK), '35')
    addTurn()
    type(screen.getByLabelText('Início do turno 1'), '12:30')
    type(screen.getByLabelText('Fim do turno 1'), '13:30')
    addTurn()
    type(screen.getByLabelText('Início do turno 2'), '13:30')
    type(screen.getByLabelText('Fim do turno 2'), '14:30')
    expect(screen.queryByRole('button', { name: 'Adicionar turno de almoço' })).not.toBeInTheDocument()
    fireEvent.click(saveButton())

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(ENDPOINT, {
      ...EMPTY,
      class_max_day_minutes: 420,
      class_max_week_minutes: 2100,
      lunch_turns: [{
        building_id: 1,
        turns: [
          { start_time: '12:30:00', end_time: '13:30:00' },
          { start_time: '13:30:00', end_time: '14:30:00' },
        ],
      }],
    }))
    expect(await screen.findByRole('status')).toHaveTextContent('Horas das turmas guardadas.')
    expect(saveButton()).toBeDisabled()
  })

  it('saves an emptied limit as null and leaves a building without turns out', async () => {
    settings = {
      ...EMPTY,
      class_max_day_minutes: 420,
      lunch_turns: [{ building_id: 1, turns: [{ start_time: '12:30:00', end_time: '13:30:00' }] }],
    }
    await openTab()
    type(screen.getByLabelText(DAY), '')
    fireEvent.click(screen.getByRole('button', { name: 'Remover turno 1' }))
    fireEvent.click(saveButton())

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(ENDPOINT, EMPTY))
  })

  it('shows the short day fields only when the switch is on', async () => {
    await openTab()
    expect(screen.queryByLabelText(SINGLE)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox', { name: SHORT }))

    expect(screen.getByLabelText(SINGLE)).toHaveValue(3)
    expect(screen.getByLabelText(EACH)).toHaveValue(2)
    expect(screen.getByLabelText(GROUP)).toHaveValue(3)
  })

  it('blocks saving values that are zero or above the daily limit', async () => {
    await openTab()
    type(screen.getByLabelText(WEEK), '0')
    expect(screen.getByRole('alert')).toHaveTextContent('Indique um número de horas maior do que zero.')
    expect(saveButton()).toBeDisabled()

    type(screen.getByLabelText(WEEK), '')
    type(screen.getByLabelText(DAY), '2.5')
    fireEvent.click(screen.getByRole('checkbox', { name: SHORT }))
    expect(screen.getByLabelText(SINGLE)).toHaveAccessibleDescription('Não pode ser superior ao máximo de horas por dia.')
    expect(screen.getByLabelText(EACH)).toHaveAttribute('aria-invalid', 'true')
    expect(saveButton()).toBeDisabled()
  })

  it('refuses a minimum for each part when both parts together are above the daily limit', async () => {
    await openTab()
    type(screen.getByLabelText(DAY), '3.5')
    fireEvent.click(screen.getByRole('checkbox', { name: SHORT }))

    expect(screen.getByLabelText(EACH)).toHaveAccessibleDescription('Não pode ser superior ao máximo de horas por dia.')
    expect(screen.getByLabelText(SINGLE)).not.toHaveAttribute('aria-invalid', 'true')
    expect(saveButton()).toBeDisabled()
  })

  it('says when the group minimum counts', async () => {
    await openTab()
    fireEvent.click(screen.getByRole('checkbox', { name: SHORT }))

    expect(screen.getByLabelText(GROUP)).toHaveAccessibleDescription('Só conta quando houver aulas de grupo.')
  })

  it('blocks saving turns that overlap or end before they start', async () => {
    await openTab()
    addTurn()
    type(screen.getByLabelText('Início do turno 1'), '13:30')
    type(screen.getByLabelText('Fim do turno 1'), '12:30')
    expect(screen.getByRole('alert')).toHaveTextContent('A hora de fim tem de ser depois da hora de início.')
    expect(saveButton()).toBeDisabled()

    type(screen.getByLabelText('Início do turno 1'), '12:00')
    type(screen.getByLabelText('Fim do turno 1'), '13:00')
    addTurn()
    type(screen.getByLabelText('Início do turno 2'), '12:45')
    type(screen.getByLabelText('Fim do turno 2'), '13:45')
    expect(screen.getByRole('alert')).toHaveTextContent('Os turnos de almoço não se podem sobrepor.')
    expect(saveButton()).toBeDisabled()
  })

  it('shows the API error when saving fails', async () => {
    apiClient.put.mockRejectedValue({ response: { status: 422, data: { detail: 'Valor recusado.' } } })
    await openTab()
    type(screen.getByLabelText(DAY), '7')
    fireEvent.click(saveButton())

    expect(await screen.findByRole('alert')).toHaveTextContent('Reveja os dados indicados e tente novamente.')
  })

  it('names the buildings only when the school has more than one', async () => {
    await openTab()
    expect(screen.queryByText('Sede')).not.toBeInTheDocument()
  })

  it('keeps lunch turns per building', async () => {
    buildings = [{ id: 1, name: 'Sede' }, { id: 2, name: 'Polo Norte' }]
    await openTab()
    const north = within(screen.getByRole('group', { name: 'Polo Norte' }))
    addTurn(north)
    type(north.getByLabelText('Início do turno 1'), '12:00')
    type(north.getByLabelText('Fim do turno 1'), '13:00')
    fireEvent.click(saveButton())

    await waitFor(() => expect(apiClient.put).toHaveBeenCalledWith(ENDPOINT, {
      ...EMPTY,
      lunch_turns: [{ building_id: 2, turns: [{ start_time: '12:00:00', end_time: '13:00:00' }] }],
    }))
  })

  it('refreshes the progression report after saving', async () => {
    const queryClient = createTestQueryClient()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    renderWithProviders(<SchoolConfig />, { queryClient })
    fireEvent.click(screen.getByRole('tab', { name: 'Horas das turmas' }))
    type(await screen.findByLabelText(DAY), '7')
    fireEvent.click(saveButton())

    await waitFor(() => expect(JSON.stringify(invalidate.mock.calls)).toContain('progression'))
  })

  it('treats text that is not a number as an error, not as no limit', async () => {
    settings = { ...EMPTY, class_max_day_minutes: 420 }
    await openTab()
    const day = screen.getByLabelText(DAY)
    type(day, '')
    Object.defineProperty(day, 'validity', { configurable: true, value: { badInput: true } })
    fireEvent.input(day)

    expect(day).toHaveAccessibleDescription(/Indique um número válido de horas\./)
    expect(saveButton()).toBeDisabled()
  })

  it('sends the lunch turns in time order and has nothing left to save', async () => {
    await openTab()
    addTurn()
    type(screen.getByLabelText('Início do turno 1'), '13:30')
    type(screen.getByLabelText('Fim do turno 1'), '14:30')
    addTurn()
    type(screen.getByLabelText('Início do turno 2'), '12:30')
    type(screen.getByLabelText('Fim do turno 2'), '13:30')
    fireEvent.click(saveButton())

    expect(await screen.findByRole('status')).toHaveTextContent('Horas das turmas guardadas.')
    expect(apiClient.put.mock.calls[0][1].lunch_turns[0].turns.map((turn) => turn.start_time))
      .toEqual(['12:30:00', '13:30:00'])
    expect(saveButton()).toBeDisabled()
  })

  it('moves the focus to the start of a turn that was added', async () => {
    await openTab()
    addTurn()
    expect(screen.getByLabelText('Início do turno 1')).toHaveFocus()
    addTurn()
    expect(screen.getByLabelText('Início do turno 2')).toHaveFocus()
  })

  it('moves the focus to the add button after a turn is removed', async () => {
    await openTab()
    addTurn()
    fireEvent.click(screen.getByRole('button', { name: 'Remover turno 1' }))

    expect(screen.getByRole('button', { name: 'Adicionar turno de almoço' })).toHaveFocus()
  })
})
