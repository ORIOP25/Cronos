import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import Guide from '../pages/Guide'

const tutorialState = vi.hoisted(() => ({
  isHydrated: true,
  isOpen: false,
  status: 'NOT_STARTED',
  startTutorial: vi.fn(),
  openTutorial: vi.fn(),
  repeatTutorial: vi.fn(),
  exitTutorial: vi.fn(),
  skipTutorial: vi.fn(),
}))

vi.mock('../features/tutorial/tutorialHooks', () => ({
  useTutorialSimulation: () => tutorialState,
}))

vi.mock('../features/tutorial/TutorialWorkspace', () => ({
  TutorialWorkspace: () => <div data-testid="tutorial-workspace" />,
}))

function renderGuide() {
  return render(
    <MemoryRouter>
      <Guide />
    </MemoryRouter>,
  )
}

describe('Guide page', () => {
  beforeEach(() => {
    tutorialState.isHydrated = true
    tutorialState.isOpen = false
    tutorialState.status = 'NOT_STARTED'
  })

  it('announces the demo preparation state as a status', () => {
    tutorialState.isHydrated = false
    renderGuide()

    const loading = screen.getByTestId('tutorial-loading')
    expect(loading).toHaveAttribute('role', 'status')
    expect(loading).toHaveTextContent('A preparar o ambiente de demonstração…')
  })

  it('renders the guide landing inside the main landmark', () => {
    renderGuide()

    const landing = screen.getByTestId('guide-landing')
    expect(landing.tagName).toBe('MAIN')
    expect(screen.getByRole('heading', { level: 1, name: 'Conhecer o guia' })).toBeInTheDocument()
  })
})
