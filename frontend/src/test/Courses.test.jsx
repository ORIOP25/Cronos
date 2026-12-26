import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import Courses from '../pages/Courses'
import { renderWithRouter } from './testUtils'

vi.mock('../features/catalog/data', () => ({
  useCourses: () => ({
    data: [
      { id: 1, name: 'Curso A', abbreviation: 'CA', classes: [{ id: 11 }, { id: 12 }] },
    ],
    isLoading: false,
    isError: false,
    error: null,
    refetch: vi.fn(),
  }),
  useCreateCourse: () => ({ mutate: vi.fn(), isPending: false, reset: vi.fn() }),
  useDeleteCourse: () => ({ mutateAsync: vi.fn(), mutate: vi.fn(), isPending: false }),
}))

describe('Courses table', () => {
  it('shows the class count as plain numeric text', () => {
    renderWithRouter(<Courses />)

    const count = screen.getByText('2')
    expect(count).toBeInTheDocument()
    expect(count.closest('.badge')).toBeNull()
  })
})
