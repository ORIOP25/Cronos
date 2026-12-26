import { cleanup, fireEvent, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ContactQuestionnaire from '../features/contact/components/ContactQuestionnaire'
import { renderWithProviders } from './testUtils'

vi.mock('../features/contact/data', () => ({
  useSubmitContact: () => ({ mutateAsync: vi.fn(), reset: vi.fn() }),
}))

afterEach(() => cleanup())

function advanceToDetailsStep() {
  fireEvent.click(screen.getByRole('button', { name: 'Começar' }))
  fireEvent.click(screen.getByRole('button', { name: /Outro/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Entre 1 e 5' }))
  fireEvent.click(screen.getByRole('button', { name: 'Entre 1 e 15' }))
}

describe('ContactQuestionnaire UI', () => {
  it('clears field validation errors immediately when editing an invalid field', () => {
    renderWithProviders(<ContactQuestionnaire />)
    advanceToDetailsStep()

    fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    const nameInput = screen.getByLabelText(/Nome/)
    const emailInput = screen.getByLabelText(/Email/)
    expect(nameInput).toHaveAttribute('aria-invalid', 'true')
    expect(emailInput).toHaveAttribute('aria-invalid', 'true')
    expect(document.activeElement).toBe(nameInput)
    expect(screen.getByText('Indique o seu nome.')).toBeInTheDocument()
    expect(screen.getByText('Indique o seu email.')).toBeInTheDocument()

    fireEvent.change(nameInput, { target: { value: 'Ana' } })
    expect(nameInput).toHaveAttribute('aria-invalid', 'false')
    expect(document.activeElement).toBe(nameInput)
    expect(screen.queryByText('Indique o seu nome.')).not.toBeInTheDocument()
    expect(emailInput).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByText('Indique o seu email.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    expect(document.activeElement).toBe(emailInput)

    fireEvent.change(emailInput, { target: { value: 'ana@escola.pt' } })
    expect(emailInput).toHaveAttribute('aria-invalid', 'false')
    expect(document.activeElement).toBe(emailInput)
    expect(screen.queryByText('Indique o seu email.')).not.toBeInTheDocument()
  })

  it('opens privacy policy links in a new tab to preserve in-progress answers', () => {
    renderWithProviders(<ContactQuestionnaire />)
    const introPrivacyLink = screen.getByRole('link', { name: 'Política de Privacidade' })
    expect(introPrivacyLink).toHaveAttribute('href', '/privacidade')
    expect(introPrivacyLink).toHaveAttribute('target', '_blank')
    expect(introPrivacyLink).toHaveAttribute('rel', 'noopener noreferrer')

    advanceToDetailsStep()
    fireEvent.change(screen.getByLabelText(/Nome/), { target: { value: 'Ana' } })
    fireEvent.change(screen.getByLabelText(/Email/), { target: { value: 'ana@escola.pt' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))

    const privacyLinks = screen.getAllByRole('link', { name: 'Política de Privacidade' })
    expect(privacyLinks).toHaveLength(2)
    for (const link of privacyLinks) {
      expect(link).toHaveAttribute('href', '/privacidade')
      expect(link).toHaveAttribute('target', '_blank')
      expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    }
  })
})
