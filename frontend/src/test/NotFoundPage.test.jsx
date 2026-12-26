import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import NotFoundPage, { StaticNotFoundPage } from '../pages/NotFoundPage'
import { resetClerkState, setClerkState } from './setup'
import { renderWithRouter } from './testUtils'

afterEach(() => resetClerkState())

describe('NotFoundPage', () => {
  it('uses the shared button classes for the signed-out page', () => {
    setClerkState({ isSignedIn: false })
    renderWithRouter(<NotFoundPage />, { initialEntries: ['/missing'] })

    expect(screen.getByRole('heading', { level: 1, name: 'Página não encontrada' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Voltar ao início' })).toHaveClass('btn', 'btn-primary')
    expect(screen.getByRole('link', { name: 'Entrar' })).toHaveClass('btn', 'btn-outline-secondary')
    expect(document.querySelector('.btn-zen')).toBeNull()
  })

  it('uses the shared button classes for a signed-in page', () => {
    setClerkState({ isSignedIn: true })
    renderWithRouter(<NotFoundPage />, { initialEntries: ['/missing'] })

    expect(screen.getByRole('link', { name: 'Ir para o painel' })).toHaveClass('btn', 'btn-primary')
    expect(screen.queryByRole('link', { name: 'Entrar' })).not.toBeInTheDocument()
  })

  it('renders the static 404 with a help link instead of the raw sitemap', () => {
    const { container } = render(<StaticNotFoundPage />)

    expect(screen.getByRole('heading', { level: 1, name: 'Página não encontrada' })).toBeInTheDocument()
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    expect(screen.getByRole('link', { name: 'Voltar ao início' })).toHaveClass('btn', 'btn-primary')
    const helpLink = screen.getByRole('link', { name: /ajuda/i })
    expect(helpLink).toHaveAttribute('href', '/ajuda')
    expect(helpLink).toHaveClass('btn', 'btn-outline-secondary')
    expect(container.querySelector('.btn-zen')).toBeNull()
    expect(screen.queryByRole('link', { name: /mapa do site|sitemap/i })).not.toBeInTheDocument()
  })
})
