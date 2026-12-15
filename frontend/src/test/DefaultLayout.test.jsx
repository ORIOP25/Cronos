import { describe, it, expect, vi } from 'vitest'
import { fireEvent, within } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { renderWithProviders } from './testUtils'
import { setClerkState } from './setup'
import DefaultLayout from '../components/DefaultLayout'
import { publicAsset } from '../utils/publicAsset'

const roleState = vi.hoisted(() => ({ isAdmin: true, isTeacher: false, member: undefined }))

vi.mock('../hooks/useRole', () => ({ useRole: () => roleState }))

describe('DefaultLayout', () => {
  it('renders navigation, account actions, and nested route content', () => {
    roleState.isAdmin = true
    setClerkState({ role: 'org:admin', orgId: 1, orgName: 'Escola Teste', isSignedIn: true })
    const { getByRole, getByText, getByTestId } = renderWithProviders(
      <MemoryRouter initialEntries={['/dashboard']}>
        <Routes>
          <Route element={<DefaultLayout />}>
            <Route path="/dashboard" element={<span data-testid="child">Content</span>} />
          </Route>
        </Routes>
      </MemoryRouter>
    )
    expect(getByRole('navigation')).toBeInTheDocument()
    expect(getByText('Painel')).toBeInTheDocument()
    expect(getByText('Equipa')).toBeInTheDocument()
    expect(getByRole('button', { name: /terminar sessão/i })).toBeInTheDocument()
    expect(getByTestId('child')).toHaveTextContent('Content')
    expect(within(getByRole('group', { name: 'Selecionar escola' })).getByTestId('organization-switcher')).toBeInTheDocument()
  })

  it.each([
    ['approval', { lesson_approval_enabled: false }],
    ['lesson logs', { lesson_logs_enabled: false, lesson_approval_enabled: false }],
  ])('leaves Aprovação de aulas out of the administrator menu when %s is off', (_name, member) => {
    roleState.isAdmin = true
    roleState.member = member
    const { getByRole } = renderWithProviders(
      <MemoryRouter initialEntries={['/dashboard']}>
        <Routes>
          <Route element={<DefaultLayout />}>
            <Route path="/dashboard" element={<span>Content</span>} />
          </Route>
        </Routes>
      </MemoryRouter>
    )
    roleState.member = undefined

    const menu = within(getByRole('navigation'))
    expect(menu.getByRole('link', { name: 'Faltas' })).toBeInTheDocument()
    expect(menu.queryByRole('link', { name: 'Aprovação de aulas' })).not.toBeInTheDocument()
  })

  it('keeps Aprovação de aulas in the menu while the school has not changed the switches', () => {
    roleState.isAdmin = true
    const { getByRole } = renderWithProviders(
      <MemoryRouter initialEntries={['/dashboard']}>
        <Routes>
          <Route element={<DefaultLayout />}>
            <Route path="/dashboard" element={<span>Content</span>} />
          </Route>
        </Routes>
      </MemoryRouter>
    )

    expect(within(getByRole('navigation')).getByRole('link', { name: 'Aprovação de aulas' })).toBeInTheDocument()
  })

  it('renders the requested demo navigation before the member role is available', () => {
    roleState.isAdmin = false
    const { getByText } = renderWithProviders(
      <MemoryRouter>
        <DefaultLayout navigationRole="admin"><span>Demo</span></DefaultLayout>
      </MemoryRouter>
    )
    expect(getByText('Painel')).toBeInTheDocument()
    expect(getByText('Disciplinas')).toBeInTheDocument()
  })

  it('stacks the logo and toggle when the desktop sidebar is collapsed', () => {
    roleState.isAdmin = true
    localStorage.removeItem('hz-sidebar-collapsed')
    const { getByRole } = renderWithProviders(
      <MemoryRouter initialEntries={['/dashboard']}>
        <Routes>
          <Route element={<DefaultLayout />}>
            <Route path="/dashboard" element={<span>Content</span>} />
          </Route>
        </Routes>
      </MemoryRouter>
    )

    const sidebar = getByRole('complementary', { name: 'Navegação principal' })
    const appSidebar = sidebar.querySelector('.app-sidebar')
    const brandRow = appSidebar.querySelector('.app-sidebar__brand-row')
    fireEvent.click(within(sidebar).getByRole('button', { name: 'Colapsar menu' }))

    expect(within(sidebar).getByRole('button', { name: 'Expandir menu' })).toBeVisible()
    expect(appSidebar).toHaveClass('is-collapsed')
    const logo = within(sidebar).getByRole('img', { name: 'Cronos' })
    expect(logo).toBeVisible()
    expect(logo).toHaveAttribute('src', publicAsset('/logo-white.png'))
    expect(brandRow.children[0]).toContainElement(logo)
    expect(brandRow.children[1]).toContainElement(within(sidebar).getByRole('button', { name: 'Expandir menu' }))
  })

  it('does not expose real organization changes inside the demonstration layout', () => {
    const { queryByRole, queryByTestId } = renderWithProviders(
      <MemoryRouter><DefaultLayout navigationDisabled navigationRole="admin"><span>Demo</span></DefaultLayout></MemoryRouter>
    )
    expect(queryByRole('group', { name: 'Selecionar escola' })).not.toBeInTheDocument()
    expect(queryByTestId('organization-switcher')).not.toBeInTheDocument()
  })

  it('shows the teacher availability link as Minha disponibilidade', () => {
    roleState.isAdmin = false
    roleState.isTeacher = true
    setClerkState({ role: 'org:member', orgId: 1, orgName: 'Escola Teste', isSignedIn: true })
    const { getByRole } = renderWithProviders(
      <MemoryRouter initialEntries={['/my-availability']}>
        <Routes>
          <Route element={<DefaultLayout />}>
            <Route path="/my-availability" element={<span>Content</span>} />
          </Route>
        </Routes>
      </MemoryRouter>
    )

    const link = within(getByRole('navigation')).getByRole('link', { name: 'Minha disponibilidade' })
    expect(link).toHaveAttribute('href', '/my-availability')
  })
})
