import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './testUtils'
import { resetClerkState, setClerkState } from './setup'
import { marketingMetadata } from '../features/marketing/content/metadata'
import App from '../App'

vi.mock('../features/members/data', async (importOriginal) => ({
  ...(await importOriginal()),
  useCurrentMember: () => ({
    data: {
      access_status: 'active',
      lifecycle_status: 'active',
      capabilities: ['admin'],
      default_mode: 'admin',
      foundation_status: 'COMPLETED',
    },
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  }),
}))

vi.mock('../features/legal/data', async (importOriginal) => ({
  ...(await importOriginal()),
  useLegalStatus: () => ({
    data: {
      accepted: true,
      requires_acceptance: false,
      terms_version: '2026-01',
      dpa_version: '2026-01',
      privacy_version: '2026-01',
    },
    isLoading: false,
    isError: false,
    refetch: vi.fn(),
  }),
}))

function renderAppAt(path) {
  window.history.replaceState({}, '', path)
  return renderWithProviders(<App />)
}

describe('App route polish', () => {
  const initialHeadHtml = `
    <title>Fixture title</title>
    <meta name="description" content="Fixture description" />
    <link rel="canonical" href="https://cronos.pt/" />
    <meta property="og:title" content="Fixture title" />
    <meta property="og:description" content="Fixture description" />
    <meta property="og:url" content="https://cronos.pt/" />
    <meta name="twitter:title" content="Fixture title" />
    <meta name="twitter:description" content="Fixture description" />
  `

  beforeEach(() => {
    resetClerkState()
    vi.clearAllMocks()
    setClerkState({ isSignedIn: false, isLoaded: true })
    document.head.innerHTML = initialHeadHtml
  })

  afterEach(() => {
    resetClerkState()
    vi.clearAllMocks()
    document.head.innerHTML = initialHeadHtml
  })

  it(
    'lazy-loads the signed-out marketing route through the shared fallback',
    async () => {
      const { container } = renderAppAt('/')
      expect(container.querySelector('.spinner-border')).toBeInTheDocument()
      expect(
        await screen.findByRole('heading', {
          name: /gestão de horários para o ensino profissional/i,
        }, { timeout: 10_000 }),
      ).toBeInTheDocument()
    },
    10_000,
  )

  it('redirects a signed-in member from marketing to their default route', async () => {
    setClerkState({ isSignedIn: true })
    renderAppAt('/vantagens')
    await waitFor(() => expect(window.location.pathname).toBe('/dashboard'))

    const baseMetadata = marketingMetadata['/']
    await waitFor(() => {
      expect(document.title).toBe(baseMetadata.title)
      expect(document.querySelector('meta[name="description"]')).toHaveAttribute('content', baseMetadata.description)
      expect(document.querySelector('link[rel="canonical"]')).toHaveAttribute('href', baseMetadata.canonicalUrl)
      expect(document.querySelector('meta[property="og:title"]')).toHaveAttribute('content', baseMetadata.title)
      expect(document.querySelector('meta[property="og:description"]')).toHaveAttribute('content', baseMetadata.description)
      expect(document.querySelector('meta[property="og:url"]')).toHaveAttribute('content', baseMetadata.canonicalUrl)
      expect(document.querySelector('meta[name="twitter:title"]')).toHaveAttribute('content', baseMetadata.title)
      expect(document.querySelector('meta[name="twitter:description"]')).toHaveAttribute('content', baseMetadata.description)
    })
  })

  it('opens the public class timetable link signed out and signed in', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('{}', { status: 404 }))))
    for (const isSignedIn of [false, true]) {
      setClerkState({ isSignedIn })
      const { unmount } = renderAppAt('/horario/publicTokenA0123456789')
      expect(
        await screen.findByRole('heading', { name: 'Esta ligação não está disponível.' }, { timeout: 10_000 }),
      ).toBeInTheDocument()
      expect(window.location.pathname).toBe('/horario/publicTokenA0123456789')
      unmount()
    }
    vi.unstubAllGlobals()
  }, 20_000)

  it('opens the public free rooms link signed out and signed in', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('{}', { status: 404 }))))
    for (const isSignedIn of [false, true]) {
      setClerkState({ isSignedIn })
      const { unmount } = renderAppAt('/salas-livres/publicTokenA0123456789')
      expect(
        await screen.findByRole('heading', { name: 'Esta ligação não está disponível.' }, { timeout: 10_000 }),
      ).toBeInTheDocument()
      expect(window.location.pathname).toBe('/salas-livres/publicTokenA0123456789')
      unmount()
    }
    vi.unstubAllGlobals()
  }, 20_000)

  it('redirects /sign-in to /login', async () => {
    renderAppAt('/sign-in')

    await waitFor(() => {
      expect(window.location.pathname).toBe('/login')
    })
  })

  it('redirects /sign-up to /register', async () => {
    renderAppAt('/sign-up')

    await waitFor(() => {
      expect(window.location.pathname).toBe('/register')
    })
  })

  it('renders the cookies document as a standalone legal page', async () => {
    renderAppAt('/cookies')

    expect(await screen.findByRole('heading', { name: /cookies e armazenamento local/i })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /cookies estritamente necessários/i })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /voltar ao cronos/i })).toHaveAttribute('href', '/')
  })

  it('renders every DPA annex referenced by the agreement', async () => {
    renderAppAt('/dpa')

    expect(await screen.findByRole('heading', { name: /acordo de tratamento de dados/i })).toBeInTheDocument()
    for (const annex of ['Anexo A — Subprocessadores', 'Anexo B — Medidas de segurança', 'Anexo C — Transferências internacionais', 'Anexo D — Instruções documentadas']) {
      expect(screen.getByRole('heading', { name: annex })).toBeInTheDocument()
    }
  })

  it('does not expose the removed create-org route', async () => {
    renderAppAt('/create-org')

    expect(await screen.findByRole('heading', { name: /página não encontrada/i })).toBeInTheDocument()
  })
})
