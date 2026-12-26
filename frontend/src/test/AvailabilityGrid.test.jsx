import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import AvailabilityGrid from '../components/AvailabilityGrid'
import AvailabilityToolbar from '../components/AvailabilityToolbar'

const TIMESLOTS = [
  { id: 1, day_of_week: 0, start_time: '09:00' },
  { id: 2, day_of_week: 0, start_time: '10:00' },
  { id: 3, day_of_week: 1, start_time: '09:00' },
  { id: 4, day_of_week: 1, start_time: '10:00' },
]

describe('AvailabilityGrid', () => {
  it('names each cell with the school mark it holds', () => {
    render(
      <AvailabilityGrid
        timeslots={TIMESLOTS}
        availabilityMap={{ 1: 2, 2: 0, 3: 3 }}
        onChange={vi.fn()}
        selectedMode={2}
      />,
    )
    expect(screen.getByRole('button', { name: /Segunda, 09:00, estado guardado: Aulas/ })).toHaveTextContent('Aulas')
    expect(screen.getByRole('button', { name: /Segunda, 10:00, estado guardado: Adicionais/ })).toHaveTextContent('Adicionais')
    expect(screen.getByRole('button', { name: /Terça, 09:00, estado guardado: Cargos/ })).toHaveTextContent('Cargos')
    expect(screen.getByRole('button', { name: /Terça, 10:00, estado guardado: Em branco/ })).toHaveTextContent('Em branco')
  })

  it('paints the active tool, including em branco', () => {
    const onChange = vi.fn()
    render(<AvailabilityGrid timeslots={TIMESLOTS} availabilityMap={{ 1: 2 }} onChange={onChange} selectedMode={null} />)
    fireEvent.pointerDown(screen.getByRole('button', { name: /Segunda, 09:00/ }))
    expect(onChange).toHaveBeenCalledWith(1, null)
  })

  it('offers one Dia completo button per day when a handler is given', () => {
    const onFillDay = vi.fn()
    render(
      <AvailabilityGrid timeslots={TIMESLOTS} availabilityMap={{}} onChange={vi.fn()} selectedMode={2} onFillDay={onFillDay} />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Dia completo Terça' }))
    expect(onFillDay).toHaveBeenCalledWith(1)
    expect(screen.getAllByRole('button', { name: /^Dia completo / })).toHaveLength(2)
  })

  it('disables Dia completo while the grid is frozen', () => {
    render(
      <AvailabilityGrid timeslots={TIMESLOTS} availabilityMap={{}} onChange={vi.fn()} selectedMode={2} onFillDay={vi.fn()} disabled />,
    )
    expect(screen.getByRole('button', { name: 'Dia completo Segunda' })).toBeDisabled()
  })
})

describe('AvailabilityToolbar', () => {
  const tools = (props) => {
    render(<AvailabilityToolbar selectedScore={2} onSelect={vi.fn()} changedCount={0} {...props} />)
    const toolbar = screen.getByRole('toolbar', { name: /ferramentas de disponibilidade/i })
    return within(toolbar).getAllByRole('button').map((button) => button.textContent.trim())
  }

  it('gives teachers Aulas, Adicionais, Cargos and Em branco', () => {
    expect(tools({ includeCargos: true })).toEqual(['Aulas', 'Adicionais', 'Cargos', 'Em branco'])
  })

  it('gives classes only Aulas, Adicionais and Em branco', () => {
    expect(tools({})).toEqual(['Aulas', 'Adicionais', 'Em branco'])
  })

  it('hides the changed-blocks counter when there are zero changes and shows it for positive counts', () => {
    const { rerender } = render(
      <AvailabilityToolbar selectedScore={2} onSelect={vi.fn()} changedCount={0} />,
    )
    expect(screen.queryByText(/blocos? alterados?/i)).not.toBeInTheDocument()

    rerender(<AvailabilityToolbar selectedScore={2} onSelect={vi.fn()} changedCount={1} />)
    expect(screen.getByText('1 bloco alterado')).toBeInTheDocument()

    rerender(<AvailabilityToolbar selectedScore={2} onSelect={vi.fn()} changedCount={3} />)
    expect(screen.getByText('3 blocos alterados')).toBeInTheDocument()
  })
})
