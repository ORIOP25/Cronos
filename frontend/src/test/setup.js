import '@testing-library/jest-dom'
import { createElement } from 'react'
import { afterEach, beforeEach, vi } from 'vitest'
import { toast } from 'react-hot-toast'

let originalConsoleError
let unexpectedConsoleErrors

beforeEach(() => {
  originalConsoleError = console.error
  unexpectedConsoleErrors = []
  console.error = (...args) => {
    unexpectedConsoleErrors.push(args)
    originalConsoleError(...args)
  }
})

afterEach(() => {
  console.error = originalConsoleError
  if (unexpectedConsoleErrors.length > 0) {
    throw new Error(`Unexpected console.error: ${JSON.stringify(unexpectedConsoleErrors)}`)
  }
})

if (typeof window !== 'undefined') {
  Object.defineProperty(window, 'scrollTo', { value: vi.fn(), writable: true, configurable: true })
  // Tests set the width through innerWidth and copy the matchMedia result, and the pointer
  // capture of jsdom rejects synthetic events. So these replace the versions of jsdom.
  Element.prototype.setPointerCapture = () => {}
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: (query) => {
      const minWidth = /\(min-width:\s*(\d+)px\)/.exec(query)
      const maxWidth = /\(max-width:\s*(\d+)px\)/.exec(query)
      const width = window.innerWidth || 1024
      const matches = minWidth
        ? width >= Number(minWidth[1])
        : maxWidth
          ? width <= Number(maxWidth[1])
          : false
      return {
        matches,
        media: query,
        onchange: null,
        addEventListener: () => {},
        removeEventListener: () => {},
        addListener: () => {},
        removeListener: () => {},
        dispatchEvent: () => false,
      }
    },
  })
  afterEach(() => {
    toast.removeAll()
  })
}

export const DEFAULT_LEGAL_VERSIONS = {
  terms_version: '2026-01',
  dpa_version: '2026-01',
  privacy_version: '2026-01',
}

const DEFAULT_STATE = {
  isSignedIn: true,
  isLoaded: true,
  userId: 'user_test_123',
  sessionStatus: 'active',
  currentTask: undefined,
  role: 'org:admin',
  orgId: 1,
  orgName: 'Test Org',
  teacherId: null,
  legalAcceptedAt: '2026-01-01T00:00:00.000Z',
  unsafeMetadata: {
    cronos_legal_versions: DEFAULT_LEGAL_VERSIONS,
  },
}

let _clerkState = { ...DEFAULT_STATE }
let _signInState = {
  signIn: null,
  errors: { fields: {} },
  fetchStatus: 'idle',
}

export function setClerkState(overrides = {}) {
  Object.assign(_clerkState, overrides)
}

export function resetClerkState() {
  _clerkState = { ...DEFAULT_STATE }
  _signInState = {
    signIn: null,
    errors: { fields: {} },
    fetchStatus: 'idle',
  }
}

export function setClerkSignInState(overrides = {}) {
  _signInState = { ..._signInState, ...overrides }
}

vi.mock('@clerk/react', () => ({
  useAuth: (options = {}) => {
    const pendingAsSignedOut = options.treatPendingAsSignedOut ?? true
    const isPending = _clerkState.sessionStatus === 'pending'
    const isSignedIn = _clerkState.isSignedIn && !(isPending && pendingAsSignedOut)
    return {
      isSignedIn,
      isLoaded: _clerkState.isLoaded,
      // Clerk reports undefined until it loads, then null for a visitor.
      userId: isSignedIn ? _clerkState.userId : (_clerkState.isLoaded ? null : undefined),
      getToken: async () => isSignedIn ? 'test_token_123' : null,
    }
  },
  useSession: () => ({
    isLoaded: _clerkState.isLoaded,
    isSignedIn: _clerkState.isSignedIn,
    session: _clerkState.isSignedIn ? {
      currentTask: _clerkState.currentTask,
    } : null,
  }),
  useUser: () => ({
    user: _clerkState.isSignedIn ? {
      id: _clerkState.userId,
      primaryEmailAddress: { emailAddress: 'test@cronos.pt' },
      fullName: 'Test User',
      legalAcceptedAt: _clerkState.legalAcceptedAt,
      unsafeMetadata: _clerkState.unsafeMetadata,
    } : null,
    isLoaded: _clerkState.isLoaded,
  }),
  useOrganization: () => ({
    organization: _clerkState.orgId
      ? { id: _clerkState.orgId, name: _clerkState.orgName, slug: 'test-org' }
      : null,
    membership: _clerkState.role ? {
      role: _clerkState.role,
      publicMetadata: { teacher_id: _clerkState.teacherId },
    } : null,
    isLoaded: _clerkState.isLoaded,
  }),
  useOrganizationList: () => ({
    isLoaded: _clerkState.isLoaded,
    createOrganization: vi.fn().mockResolvedValue({ id: 'org_created' }),
    setActive: _clerkState.setActive || vi.fn().mockResolvedValue(undefined),
    userMemberships: {
      data: _clerkState.memberships || (_clerkState.orgId ? [{
        organization: {
          id: _clerkState.orgId,
          name: _clerkState.orgName,
        },
      }] : []),
    },
  }),
  useClerk: () => ({
    openUserProfile: vi.fn(),
    openOrganizationProfile: vi.fn(),
    redirectToTasks: vi.fn(),
    signOut: vi.fn(),
  }),
  useSignIn: () => _signInState,
  ClerkProvider: ({ children }) => children,
  SignIn: (props) => createElement('div', {
    'data-testid': 'clerk-sign-in',
    'data-fallback-redirect-url': props.fallbackRedirectUrl || '',
  }),
  TaskChooseOrganization: (props) => createElement('div', {
    'data-testid': 'clerk-task-choose-organization',
    'data-redirect-url-complete': props.redirectUrlComplete || '',
    'data-appearance': JSON.stringify(props.appearance || null),
  }),
  SignUp: (props) => createElement('div', {
    'data-testid': 'clerk-sign-up',
    'data-fallback-redirect-url': props.fallbackRedirectUrl || '',
    'data-unsafe-metadata': JSON.stringify(props.unsafeMetadata || null),
  }),
  Show: ({ children, when, fallback }) => {
    if (when === 'signed-out') return _clerkState.isSignedIn ? (fallback || null) : children
    return children
  },
  RedirectToSignIn: ({ redirectUrl }) => createElement('div', {
    'data-testid': 'redirect-to-sign-in',
    'data-redirect-url': redirectUrl,
  }),
  RedirectToTasks: () => createElement('div', { 'data-testid': 'redirect-to-tasks' }),
  UserButton: () => null,
  OrganizationSwitcher: () => createElement('div', { 'data-testid': 'organization-switcher' }),
  Protect: ({ children, role, condition, fallback }) => {
    if (role && _clerkState.role !== role) return fallback || null
    if (condition && !condition({ role: _clerkState.role })) return fallback || null
    return children
  },
}))
