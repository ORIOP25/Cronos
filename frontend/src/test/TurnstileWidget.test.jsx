import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ContactQuestionnaire from '../features/contact/components/ContactQuestionnaire'
import TurnstileWidget from '../features/contact/components/TurnstileWidget'
import { publicIdentity } from '../features/marketing/content/publicIdentity'
import { renderWithProviders } from './testUtils'

const contactMutation = vi.hoisted(() => ({
  mutateAsync: vi.fn(),
  reset: vi.fn(),
}))

vi.mock('../features/contact/data', () => ({
  useSubmitContact: () => contactMutation,
}))

function advanceToMessageStep() {
  fireEvent.click(screen.getByRole('button', { name: /Outro/ }))
  fireEvent.click(screen.getByRole('button', { name: 'Entre 1 e 5' }))
  fireEvent.click(screen.getByRole('button', { name: 'Entre 1 e 15' }))
  fireEvent.change(screen.getByLabelText(/Nome/), { target: { value: 'Ana' } })
  fireEvent.change(screen.getByLabelText(/Email/), { target: { value: 'ana@example.com' } })
  fireEvent.click(screen.getByRole('button', { name: 'Continuar' }))
}

describe('Turnstile widget lifecycle', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_TURNSTILE_SITE_KEY', 'test-site-key')
    contactMutation.mutateAsync.mockReset()
    contactMutation.reset.mockReset()
    contactMutation.mutateAsync.mockResolvedValue(undefined)
    window.turnstile = {
      render: vi.fn(() => 'widget-id'),
      remove: vi.fn(),
      reset: vi.fn(),
    }
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllEnvs()
    delete window.turnstile
    document.querySelector('script[data-cronos-turnstile]')?.remove()
  })

  it('renders once and removes only on unmount when inputs change', async () => {
    const { unmount } = renderWithProviders(<ContactQuestionnaire />)
    advanceToMessageStep()

    await waitFor(() => expect(window.turnstile.render).toHaveBeenCalledTimes(1))
    const callbacks = window.turnstile.render.mock.calls[0][1]
    fireEvent.change(screen.getByLabelText('Mensagem, opcional'), { target: { value: 'Detalhes' } })

    await waitFor(() => expect(window.turnstile.render).toHaveBeenCalledTimes(1))
    act(() => callbacks.callback('token'))
    expect(window.turnstile.remove).not.toHaveBeenCalled()
    expect(window.turnstile.render).toHaveBeenCalledTimes(1)

    unmount()
    expect(window.turnstile.remove).toHaveBeenCalledTimes(1)
  })

  it('submits the token and ignores a double submit while pending', async () => {
    contactMutation.mutateAsync.mockImplementation(() => new Promise(() => {}))
    const { unmount } = renderWithProviders(<ContactQuestionnaire />)
    advanceToMessageStep()
    await waitFor(() => expect(window.turnstile.render).toHaveBeenCalledTimes(1))
    act(() => window.turnstile.render.mock.calls[0][1].callback('token'))

    const form = screen.getByRole('button', { name: 'Pedir demonstração' }).closest('form')
    fireEvent.submit(form)
    fireEvent.submit(form)

    await waitFor(() => expect(contactMutation.mutateAsync).toHaveBeenCalledTimes(1))
    expect(contactMutation.mutateAsync).toHaveBeenCalledWith(expect.objectContaining({ turnstile_token: 'token' }))
    expect(screen.getByRole('button', { name: /a enviar…/i })).toBeDisabled()
    unmount()
  })

  it('clears the token and resets the widget after an API failure', async () => {
    contactMutation.mutateAsync.mockRejectedValueOnce(new Error('API down'))
    renderWithProviders(<ContactQuestionnaire />)
    advanceToMessageStep()
    await waitFor(() => expect(window.turnstile.render).toHaveBeenCalledTimes(1))
    act(() => window.turnstile.render.mock.calls[0][1].callback('token'))
    fireEvent.click(screen.getByRole('button', { name: 'Pedir demonstração' }))

    await waitFor(() => expect(window.turnstile.reset).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('alert')).toBeInTheDocument()
  })

  it('shows a loading status and renders the widget once the script loads', async () => {
    delete window.turnstile
    render(<TurnstileWidget onSuccess={vi.fn()} onExpired={vi.fn()} onError={vi.fn()} resetVersion={0} />)

    expect(screen.getByRole('status')).toHaveTextContent('A carregar a verificação anti-spam…')
    const script = document.querySelector('script[data-cronos-turnstile]')
    expect(script).not.toBeNull()

    const renderWidget = vi.fn(() => 'widget-id')
    window.turnstile = { render: renderWidget, remove: vi.fn(), reset: vi.fn() }
    act(() => script.onload())

    await waitFor(() => expect(renderWidget).toHaveBeenCalledTimes(1))
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
  })

  it('offers the public contact email when the verification cannot load', () => {
    vi.stubEnv('VITE_TURNSTILE_SITE_KEY', '')
    render(<TurnstileWidget onSuccess={vi.fn()} onExpired={vi.fn()} onError={vi.fn()} resetVersion={0} />)

    const emailLink = screen.getByRole('link', { name: 'email' })
    expect(emailLink).toHaveAttribute('href', `mailto:${publicIdentity.email}`)
    expect(screen.getByRole('alert')).toHaveTextContent('Não foi possível carregar a verificação anti-spam.')
  })
})
