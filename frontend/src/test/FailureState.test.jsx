import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import FailureState from '../components/FailureState'

describe('FailureState', () => {
  it('omits the decorative exclamation icon and uses shared button classes', () => {
    const onRetry = vi.fn()
    const { container } = render(
      <FailureState
        presentation={{
          title: 'Serviço indisponível',
          message: 'Tente novamente dentro de instantes.',
          reference: 'REF-123',
        }}
        onRetry={onRetry}
        navigationTo="/dashboard"
      />,
    )

    expect(container.querySelector('.failure-state__icon')).toBeNull()

    const retryButton = screen.getByRole('button', { name: 'Tentar novamente' })
    expect(retryButton).toHaveClass('btn', 'btn-primary')
    expect(retryButton).not.toHaveClass('btn-zen', 'btn-zen-primary')

    const navLink = screen.getByRole('link', { name: 'Ir para o painel' })
    expect(navLink).toHaveClass('btn', 'btn-outline-secondary')
    expect(navLink).not.toHaveClass('btn-zen', 'btn-zen-outline')

    const copyButton = screen.getByRole('button', { name: 'Copiar referência' })
    expect(copyButton).toHaveClass('btn', 'btn-link')
    expect(copyButton).not.toHaveClass('btn-zen-ghost')

    fireEvent.click(retryButton)
    expect(onRetry).toHaveBeenCalledTimes(1)
  })
})
