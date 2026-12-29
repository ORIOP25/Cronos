import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it } from 'vitest'
import ProgressiveDetails from '../components/ProgressiveDetails'

describe('ProgressiveDetails', () => {
  afterEach(cleanup)

  it('mounts the body only when the summary is opened and keeps it mounted after closing', () => {
    render(
      <ProgressiveDetails className="compact-disclosure" summary={<span>Detalhes</span>}>
        <p>Conteúdo escondido</p>
      </ProgressiveDetails>,
    )

    const summary = screen.getByText('Detalhes').closest('summary')
    const details = summary.closest('details')
    expect(details).toHaveClass('compact-disclosure')
    expect(details).not.toHaveAttribute('open')
    expect(screen.queryByText('Conteúdo escondido')).not.toBeInTheDocument()

    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    expect(screen.getByText('Conteúdo escondido')).toBeInTheDocument()

    fireEvent.click(summary)
    expect(details).not.toHaveAttribute('open')
    expect(screen.getByText('Conteúdo escondido')).toBeInTheDocument()
    expect(screen.getByText('Conteúdo escondido')).not.toBeVisible()
  })

  it('renders the body while forced open and ignores summary clicks', () => {
    const { rerender } = render(
      <ProgressiveDetails open summary={<span>Detalhes</span>}>
        <p>Conteúdo forçado</p>
      </ProgressiveDetails>,
    )

    const summary = screen.getByText('Detalhes').closest('summary')
    const details = summary.closest('details')
    expect(details).toHaveAttribute('open')
    expect(screen.getByText('Conteúdo forçado')).toBeInTheDocument()

    fireEvent.click(summary)
    expect(details).toHaveAttribute('open')
    expect(screen.getByText('Conteúdo forçado')).toBeInTheDocument()

    rerender(
      <ProgressiveDetails open={false} summary={<span>Detalhes</span>}>
        <p>Conteúdo forçado</p>
      </ProgressiveDetails>,
    )
    expect(details).not.toHaveAttribute('open')
    expect(screen.queryByText('Conteúdo forçado')).not.toBeInTheDocument()
  })

  it('keeps the body mounted when a forced open ends after the body was revealed', () => {
    const { rerender } = render(
      <ProgressiveDetails summary={<span>Detalhes</span>}>
        <p>Conteúdo revelado</p>
      </ProgressiveDetails>,
    )
    const summary = screen.getByText('Detalhes').closest('summary')
    const details = summary.closest('details')
    fireEvent.click(summary)
    fireEvent.click(summary)
    expect(screen.getByText('Conteúdo revelado')).toBeInTheDocument()

    rerender(
      <ProgressiveDetails open summary={<span>Detalhes</span>}>
        <p>Conteúdo revelado</p>
      </ProgressiveDetails>,
    )
    expect(details).toHaveAttribute('open')

    rerender(
      <ProgressiveDetails open={false} summary={<span>Detalhes</span>}>
        <p>Conteúdo revelado</p>
      </ProgressiveDetails>,
    )
    expect(details).not.toHaveAttribute('open')
    expect(screen.getByText('Conteúdo revelado')).toBeInTheDocument()
  })

  it('keeps the summary focusable by keyboard', async () => {
    const user = userEvent.setup()
    render(
      <ProgressiveDetails summary={<span>Detalhes</span>}>
        <p>Conteúdo escondido</p>
      </ProgressiveDetails>,
    )

    await user.tab()
    const summary = screen.getByText('Detalhes').closest('summary')
    expect(summary).toHaveFocus()
    expect(summary.closest('details')).not.toHaveAttribute('open')
    await user.click(summary)
    expect(summary.closest('details')).toHaveAttribute('open')
    expect(screen.getByText('Conteúdo escondido')).toBeInTheDocument()
  })
})
