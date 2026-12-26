import { cleanup, fireEvent, screen } from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it } from 'vitest'
import { publicIdentity } from '../features/marketing/content/publicIdentity'
import LegalDocumentLayout from '../features/legal/LegalDocumentLayout'
import { renderWithRouter } from './testUtils'

afterEach(() => cleanup())

describe('privacy legal document', () => {
  it('publishes a substantial responsible-party trust anchor', () => {
    renderWithRouter(<LegalDocumentLayout kind="privacy" />, { initialEntries: ['/privacidade'] })
    const text = document.body.textContent.replace(/\s+/g, ' ').trim()
    expect(text.length).toBeGreaterThan(500)
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    expect(screen.getByRole('heading', { name: 'Política de Privacidade' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: publicIdentity.email })).toHaveAttribute('href', `mailto:${publicIdentity.email}`)
    expect(screen.getByText(new RegExp(publicIdentity.address.street))).toBeInTheDocument()
    const headingLevels = [...document.querySelectorAll('h1, h2, h3, h4, h5, h6')].map((heading) => Number(heading.tagName.slice(1)))
    expect(headingLevels.every((level, index) => index === 0 || level - headingLevels[index - 1] <= 1)).toBe(true)
  })

  it('renders the table of contents as an unordered list to avoid double numbering', () => {
    renderWithRouter(<LegalDocumentLayout kind="dpa" />, { initialEntries: ['/dpa'] })
    const toc = screen.getByRole('navigation', { name: 'Índice' })
    expect(toc.querySelector('ol')).toBeNull()
    expect(toc.querySelector('ul')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: '1. Partes e objeto' })).toHaveAttribute('href', '#1-partes-e-objeto')
    expect(screen.getByRole('link', { name: 'Anexo A — Subprocessadores' })).toHaveAttribute('href', '#anexo-a-subprocessadores')
  })

  it('navigates internal legal links with React Router while preserving mailto links', () => {
    renderWithRouter(
      <Routes>
        <Route path="/privacidade" element={<LegalDocumentLayout kind="privacy" />} />
        <Route path="/cookies" element={<LegalDocumentLayout kind="cookies" />} />
      </Routes>,
      { initialEntries: ['/privacidade'] },
    )

    expect(screen.getByRole('link', { name: publicIdentity.email })).toHaveAttribute('href', `mailto:${publicIdentity.email}`)
    const cookiesLink = screen.getByRole('link', { name: 'página de cookies' })
    expect(cookiesLink).toHaveAttribute('href', '/cookies')
    fireEvent.click(cookiesLink)
    expect(screen.getByRole('heading', { level: 1, name: 'Cookies e armazenamento local' })).toBeInTheDocument()
  })
})
