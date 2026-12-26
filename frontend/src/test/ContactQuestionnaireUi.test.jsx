import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import ContactQuestionnaire from '../features/contact/components/ContactQuestionnaire'
import QuestionnaireOptionStep from '../features/contact/components/QuestionnaireOptionStep'
import { renderWithProviders } from './testUtils'

vi.mock('../features/contact/data', () => ({
  useSubmitContact: () => ({ mutateAsync: vi.fn(), reset: vi.fn() }),
}))

afterEach(() => cleanup())

function advanceToDetailsStep() {
  fireEvent.click(screen.getByRole('button', { name: /Outro/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Entre 1 e 5' }))
  fireEvent.click(screen.getByRole('button', { name: 'Entre 1 e 15' }))
}

describe('ContactQuestionnaire UI', () => {
  it('opens directly on the first question without a welcome gate or decorative graphic', () => {
    renderWithProviders(<ContactQuestionnaire />)

    expect(screen.getByRole('heading', { name: 'Qual é o principal desafio da sua escola?' })).toBeInTheDocument()
    expect(screen.getByText('Passo 1 de 5')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Começar' })).not.toBeInTheDocument()
    expect(document.querySelector('.cronos-contact-page__graphic')).toBeNull()
  })

  it('marks the chosen option as pressed for assistive technology', () => {
    render(
      <QuestionnaireOptionStep
        title="Qual é o principal desafio da sua escola?"
        field="subject"
        options={['Outro', 'Criar horários do zero sem conflitos']}
        value="Outro"
        errors={{}}
        onSelect={vi.fn()}
      />,
    )

    expect(screen.getByRole('button', { name: 'Outro' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Criar horários do zero sem conflitos' })).toHaveAttribute('aria-pressed', 'false')
  })

  it('clears field validation errors immediately when editing an invalid field', () => {
    renderWithProviders(<ContactQuestionnaire />)
    advanceToDetailsStep()

    fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
    const nameInput = screen.getByLabelText(/Nome/)
    const emailInput = screen.getByLabelText(/Email/)
    expect(nameInput).toHaveAttribute('aria-invalid', 'true')
    expect(emailInput).toHaveAttribute('aria-invalid', 'true')
    expect(nameInput).toHaveAttribute('autocomplete', 'name')
    expect(emailInput).toHaveAttribute('autocomplete', 'email')
    expect(screen.getByLabelText(/Telefone/)).toHaveAttribute('autocomplete', 'tel')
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

  it('uses concise privacy copy without vendor names or redundant hints on the message step', () => {
    renderWithProviders(<ContactQuestionnaire />)
    advanceToDetailsStep()
    fireEvent.change(screen.getByLabelText(/Nome/), { target: { value: 'Ana' } })
    fireEvent.change(screen.getByLabelText(/Email/), { target: { value: 'ana@escola.pt' } })
    fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))

    expect(screen.queryByText(/Cloudflare Turnstile/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/Resend/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/A mensagem é opcional\. Deixe-a vazia/i)).not.toBeInTheDocument()
    expect(screen.getByText(/Os seus dados são usados apenas para responder a este pedido/i)).toBeInTheDocument()
    expect(screen.getByLabelText('Mensagem, opcional')).toBeInTheDocument()
  })
})
