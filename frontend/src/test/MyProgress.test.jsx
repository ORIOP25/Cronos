import { fireEvent, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import MyProgress from '../pages/MyProgress'
import { renderWithRouter } from './testUtils'

const { progress } = vi.hoisted(() => ({ progress: vi.fn() }))

vi.mock('../features/members/data', () => ({
  useCurrentMember: () => ({ data: { teacher_id: 7 } }),
}))
vi.mock('../features/operations/data', () => ({
  useTeacherProgress: () => progress(),
}))

describe('MyProgress compact class overview', () => {
  beforeEach(() => {
    progress.mockReturnValue({ data: [{ class_id: 1, class_name: '10.º A', course_name: 'Informática', grade_level: 10,
      subjects: [{ subject_id: 11, subject_name: 'Programação', completed_hours: 20, total_hours: 40, overall_percentage: 50 },
        { subject_id: 12, subject_name: 'Português', completed_hours: 30, total_hours: 40, overall_percentage: 75 }],
    }], isLoading: false, isError: false })
  })

  it('starts with a class summary and reveals every discipline on request', () => {
    renderWithRouter(<MyProgress />)
    const title = screen.getByText('10.º A')
    const disclosure = title.closest('details')
    expect(disclosure).not.toBeNull()
    expect(disclosure).not.toHaveAttribute('open')
    expect(within(disclosure).getByText('Média: 63%')).toBeVisible()
    expect(within(disclosure).getByText('Programação')).not.toBeVisible()
    fireEvent.click(title.closest('summary'))
    expect(disclosure).toHaveAttribute('open')
    expect(within(disclosure).getByText('Programação')).toBeVisible()
    expect(within(disclosure).getByText('Português')).toBeVisible()
    expect(within(disclosure).getByText('20h / 40h')).toBeVisible()
    fireEvent.click(title.closest('summary'))
    expect(disclosure).not.toHaveAttribute('open')
  })

  it('makes the native class disclosure reachable by keyboard', async () => {
    renderWithRouter(<MyProgress />)
    await userEvent.tab()
    expect(screen.getByText('10.º A').closest('summary')).toHaveFocus()
  })

  it('weights class summary progress by subject hours rather than averaging percentages equally', () => {
    progress.mockReturnValue({
      data: [{
        class_id: 2,
        class_name: '11.º B',
        course_name: 'Gestão',
        grade_level: 11,
        subjects: [
          { subject_id: 21, subject_name: 'Módulo Curto', completed_hours: 10, total_hours: 10, overall_percentage: 100 },
          { subject_id: 22, subject_name: 'Módulo Longo', completed_hours: 0, total_hours: 90, overall_percentage: 0 },
        ],
      }],
      isLoading: false,
      isError: false,
    })

    renderWithRouter(<MyProgress />)
    expect(screen.getByText('Média: 10%')).toBeVisible()
    expect(screen.queryByText('Média: 50%')).not.toBeInTheDocument()
  })

  it('handles zero total hours as 0% and clamps overtime completed hours to 100%', () => {
    progress.mockReturnValue({
      data: [
        {
          class_id: 3,
          class_name: '10.º Zero',
          course_name: 'Gestão',
          grade_level: 10,
          subjects: [
            { subject_id: 31, subject_name: 'Sem Carga', completed_hours: 0, total_hours: 0, overall_percentage: 0 },
          ],
        },
        {
          class_id: 4,
          class_name: '12.º Extra',
          course_name: 'Gestão',
          grade_level: 12,
          subjects: [
            { subject_id: 41, subject_name: 'Horas Extra', completed_hours: 60, total_hours: 50, overall_percentage: 120 },
          ],
        },
      ],
      isLoading: false,
      isError: false,
    })

    renderWithRouter(<MyProgress />)
    const zeroCard = screen.getByText('10.º Zero').closest('details')
    const extraCard = screen.getByText('12.º Extra').closest('details')
    expect(within(zeroCard).getByText('Média: 0%')).toBeVisible()
    expect(within(extraCard).getByText('Média: 100%')).toBeVisible()
    expect(within(extraCard).queryByText('Média: 120%')).not.toBeInTheDocument()
  })
})
