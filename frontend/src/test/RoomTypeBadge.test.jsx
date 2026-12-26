import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import RoomTypeBadge from '../components/RoomTypeBadge'

describe('RoomTypeBadge', () => {
  it('renders plain text without a badge when roomType is missing or empty', () => {
    const { container, rerender } = render(<RoomTypeBadge roomType={null} />)
    expect(screen.getByText('—')).toBeInTheDocument()
    expect(container.querySelector('.badge')).toBeNull()

    rerender(<RoomTypeBadge roomType={{ id: 1, name: '' }} />)
    expect(screen.getByText('—')).toBeInTheDocument()
    expect(container.querySelector('.badge')).toBeNull()
  })

  it('renders plain text without a badge for default or fixed room types', () => {
    const { container, rerender } = render(
      <RoomTypeBadge roomType={{ id: 1, name: 'Normal', is_normal: true }} />,
    )
    expect(screen.getByText('Normal').tagName).toBe('SPAN')
    expect(container.querySelector('.badge')).toBeNull()

    rerender(<RoomTypeBadge roomType={{ id: 2, name: ' normal ' }} />)
    expect(container.querySelector('.badge')).toBeNull()

    rerender(<RoomTypeBadge roomType={{ id: 3, name: 'Geral', is_fixed: true }} />)
    expect(screen.getByText('Geral').tagName).toBe('SPAN')
    expect(container.querySelector('.badge')).toBeNull()
  })

  it('renders a rounded-pill badge for specialty room types', () => {
    const { container } = render(
      <RoomTypeBadge roomType={{ id: 4, name: 'Laboratório', is_normal: false }} />,
    )
    const badge = container.querySelector('.badge')
    expect(badge).not.toBeNull()
    expect(badge).toHaveClass('rounded-pill')
    expect(badge).toHaveTextContent('Laboratório')
  })
})
