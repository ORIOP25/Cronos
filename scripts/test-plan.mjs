import { execFileSync } from 'node:child_process'
import { appendFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// Which CI jobs and browser journeys a change needs. The rule is safe by
// default: a path that no rule below knows (a shared file, CI, scripts,
// Docker, dependencies, migrations) runs everything. The nightly run on
// `main` runs everything anyway, so a selection only moves a test in time.

export const SMOKE_SPEC = 'e2e/smoke/real-stack.spec.js'
// Cross-area and load journeys: the nightly run owns them.
export const NIGHTLY_ONLY_SPECS = ['e2e/capacity/capacity.spec.js', 'e2e/uiux/qa-regressions.spec.js']

const FRONTEND = 'frontend/src/'
const PAGES = `${FRONTEND}pages/`
const COMPONENTS = `${FRONTEND}components/`
const FEATURES = `${FRONTEND}features/`
const SERVICES = 'backend/app/services/'
const ENDPOINTS = 'backend/app/api/v1/endpoints/'

// `code` entries are path prefixes. `runtime` areas also run the native
// worker and 48-class proof of the `e2e-runtime` job.
export const AREAS = {
  publico: {
    code: [
      `${PAGES}marketing/`, `${PAGES}MarketingSite.css`, `${PAGES}NotFoundPage.jsx`, `${FEATURES}marketing/`,
      `${FEATURES}contact/`, `${FEATURES}legal/`,
      'backend/app/contact/', 'backend/app/legal.py', `${ENDPOINTS}contact.py`, `${ENDPOINTS}legal.py`,
      'frontend/public/_worker.js',
    ],
    specs: ['e2e/marketing-public.spec.js'],
  },
  autenticacao: {
    code: [
      `${PAGES}SignInPage.jsx`, `${PAGES}SignUpPage.jsx`, `${PAGES}ForgotPasswordPage.jsx`, `${COMPONENTS}auth/`,
      `${FEATURES}onboarding/`, `${FEATURES}organization/`,
      `${SERVICES}clerk_access_service.py`, `${SERVICES}clerk_sync.py`, `${SERVICES}session_bootstrap_service.py`,
      `${SERVICES}legal_acceptance_service.py`, `${SERVICES}school_year_reset_service.py`, `${ENDPOINTS}session.py`,
    ],
    specs: [
      'e2e/auth/local-auth-redirects.spec.js', 'e2e/auth/login-layout.spec.js',
      'e2e/auth/onboarding-create-organization.spec.js', 'e2e/auth/password-recovery.spec.js',
      'e2e/auth/session.spec.js', 'e2e/year-reset/no-onboarding.spec.js',
    ],
  },
  membros: {
    code: [
      `${PAGES}Members.jsx`, `${FEATURES}members/`, `${SERVICES}member_`, `${ENDPOINTS}members.py`,
      `${ENDPOINTS}webhooks.py`, 'backend/app/member_reconciliation_worker.py',
    ],
    specs: ['e2e/auth/rbac.spec.js', 'e2e/members/invitations.spec.js'],
  },
  fundacao: {
    code: [
      `${PAGES}Foundation.jsx`, `${PAGES}FoundationWaiting.jsx`, `${FEATURES}foundation/`,
      `${SERVICES}foundation_service.py`, `${SERVICES}internship_flow_service.py`, `${SERVICES}preflight_service.py`,
      `${ENDPOINTS}foundation.py`,
    ],
    specs: [
      'e2e/foundation/foundation.spec.js', 'e2e/foundation/foundation-24h-time.spec.js',
      'e2e/foundation/foundation-conflict-recovery.spec.js', 'e2e/foundation/internship-flow.spec.js',
      'e2e/foundation/onboarding-foundation-10steps.spec.js', 'e2e/foundation/operational-gate-409.spec.js',
    ],
  },
  catalogo: {
    code: [
      `${PAGES}Courses.jsx`, `${PAGES}CourseDetails.jsx`, `${PAGES}ClassDetails.jsx`, `${PAGES}ClassSubjects.jsx`,
      `${PAGES}Subjects.jsx`, `${PAGES}Rooms.jsx`, `${PAGES}SchoolConfig.jsx`, `${PAGES}BulkImport.jsx`,
      `${PAGES}MyAvailability.jsx`, `${FEATURES}catalog/`, `${FEATURES}schoolConfig/`, `${FEATURES}imports/`,
      `${COMPONENTS}Forms/`, `${COMPONENTS}ClassAvailability`, `${COMPONENTS}Availability`,
      `${COMPONENTS}TeacherAvailabilityModal.jsx`, `${COMPONENTS}TeacherPresenceSection.jsx`,
      `${COMPONENTS}RoomType`, `${COMPONENTS}BulkRemoval.jsx`, `${FRONTEND}hooks/useBulkRemoval.js`,
      `${FRONTEND}hooks/useAvailabilityDraft.js`, `${FRONTEND}styles/availability-`,
      ...['class', 'course', 'subject', 'room', 'room_type', 'teacher', 'timeslot', 'settings',
        'availability_matrix', 'class_availability', 'joint_lesson', 'bulk_import']
        .map((name) => `${SERVICES}${name}_`),
      `${SERVICES}resource_removal.py`,
      ...['classes', 'courses', 'subjects', 'rooms', 'room_types', 'teachers', 'timeslots', 'org_settings',
        'imports', 'joint_lesson_groups'].map((name) => `${ENDPOINTS}${name}.py`),
    ],
    specs: [
      'e2e/foundation/teacher-self-service-availability.spec.js', 'e2e/readiness/class-availability.spec.js',
      'e2e/readiness/class-module-selection.spec.js', 'e2e/readiness/joint-lessons.spec.js',
      'e2e/smoke/bulk-removal.spec.js',
    ],
  },
  horarios: {
    runtime: true,
    code: [
      `${PAGES}Schedules.jsx`, `${PAGES}MySchedules.jsx`, `${FEATURES}scheduling/`, `${FEATURES}timetable/`,
      `${FEATURES}readiness/`, `${COMPONENTS}schedules/`,
      `${SERVICES}schedule_service.py`, `${SERVICES}grid_`, `${SERVICES}scheduler_`, `${SERVICES}school_readiness_service.py`,
      `${ENDPOINTS}schedule.py`, `${ENDPOINTS}scheduler.py`, `${ENDPOINTS}readiness.py`,
      'backend/app/scheduler_v1_worker.py', 'backend/app/scheduler_recovery_worker.py',
    ],
    specs: [
      'e2e/foundation/first-schedule-approval-dashboard.spec.js', 'e2e/readiness/first-schedule.spec.js',
      'e2e/scheduler/generation.spec.js', 'e2e/scheduler/priorities.spec.js',
    ],
  },
  operacoes: {
    code: [
      `${PAGES}Occurrences.jsx`, `${PAGES}Timesheets.jsx`, `${PAGES}MyProgress.jsx`, `${FEATURES}operations/`,
      `${COMPONENTS}timesheets/`, `${COMPONENTS}LessonLogModal.jsx`,
      `${SERVICES}timesheet_service.py`, `${ENDPOINTS}occurrences.py`, `${ENDPOINTS}timesheets.py`,
    ],
    specs: ['e2e/operations/weekly-operations.spec.js'],
  },
  dashboard: {
    code: [
      `${PAGES}Dashboard.jsx`, `${FEATURES}dashboard/`, `${COMPONENTS}dashboard/`, `${COMPONENTS}AnalyticsHeatmap.jsx`,
      `${SERVICES}dashboard_service.py`, `${ENDPOINTS}dashboard.py`, `${ENDPOINTS}analytics.py`, `${FRONTEND}styles/dashboard.css`,
    ],
    specs: ['e2e/dashboard/dashboard-modes.spec.js', 'e2e/dashboard/dashboard.spec.js'],
  },
  tutorial: {
    code: [`${PAGES}Guide.jsx`, `${FEATURES}tutorial/`, `${FRONTEND}styles/tutorial.css`],
    specs: [
      'e2e/foundation/tutorial-13steps-navigation.spec.js', 'e2e/tutorial/tutorial-local.spec.js',
      'e2e/tutorial/tutorial-network-boundary.spec.js',
    ],
  },
}

export const FULL_PLAN = Object.freeze({
  backend: true, frontend: true, runtime: true, browser: true, browserSpecs: 'all', reason: '',
})

const isDocumentation = (path) => /^(documentation|\.agents|\.claude)\//.test(path) || path.endsWith('.md')
// The CP-SAT engine and its tests have the native 48-class proof; the browser
// journeys only reach the engine through the scheduler services.
const isEngine = (path) => path.startsWith('backend/app/scheduler/')
  || /^backend\/tests\/.*(scheduler|worker)/.test(path)

// Shared styles change how pages look, not what they do: the smoke journey
// opens every admin and teacher route, and the nightly run covers the rest.
const isSharedStyle = (path) => path.startsWith(`${FRONTEND}styles/`) || path === `${FRONTEND}index.css`
// The browser job also proves the privacy maintenance task in the production image.
const isPrivacyTask = (path) => /^backend\/(scripts\/privacy|app\/privacy_maintenance_|app\/services\/privacy_maintenance_)/.test(path)
// Script tests run in the frontend job (`test:scripts`); the scripts themselves change how CI runs.
const isScriptTest = (path) => /^(frontend\/)?scripts\/[^/]+\.test\.mjs$/.test(path)

function areaOf(path) {
  return Object.entries(AREAS).find(([, area]) => area.code.some((prefix) => path.startsWith(prefix)))
}

function full(reason) {
  return { ...FULL_PLAN, reason: `tudo: ${reason}` }
}

export function planFor({ changedPaths, nightlyGreen = true }) {
  if (!nightlyGreen) return full('a última execução noturna em main falhou')
  if (!changedPaths.length) return full('não foi possível ler os ficheiros alterados')
  const plan = { backend: false, frontend: false, runtime: false, browser: false }
  const specs = new Set()
  const areas = new Set()
  for (const path of changedPaths) {
    if (isDocumentation(path)) continue
    if (isEngine(path)) {
      plan.backend = plan.runtime = true
      areas.add('motor')
      continue
    }
    if (path.startsWith('backend/tests/')) {
      plan.backend = true
      areas.add('testes')
      continue
    }
    if (path.startsWith(`${FRONTEND}test/`) || isScriptTest(path)) {
      plan.frontend = true
      areas.add('testes')
      continue
    }
    if (/^frontend\/e2e\/.+\.spec\.js$/.test(path)) {
      specs.add(path.slice('frontend/'.length))
      areas.add('specs de browser')
      continue
    }
    const match = areaOf(path)
    if (!match && isSharedStyle(path)) {
      plan.frontend = true
      specs.add(SMOKE_SPEC)
      areas.add('estilos partilhados')
      continue
    }
    if (!match && isPrivacyTask(path)) {
      plan.backend = true
      specs.add(SMOKE_SPEC)
      areas.add('privacidade')
      continue
    }
    if (!match) return full(`ficheiro partilhado ou sem área: ${path}`)
    const [name, area] = match
    areas.add(name)
    area.specs.forEach((spec) => specs.add(spec))
    if (path.startsWith('frontend/')) plan.frontend = true
    if (path.startsWith('backend/')) plan.backend = true
    if (area.runtime && path.startsWith('backend/')) plan.runtime = true
  }
  if (specs.size) {
    specs.add(SMOKE_SPEC)
    plan.browser = true
  }
  const jobs = Object.entries(plan).filter(([, value]) => value).map(([job]) => job)
  const scope = [...areas].join(', ') || 'só documentação'
  return {
    ...plan,
    browserSpecs: [...specs].sort(),
    reason: `${jobs.join(' + ') || 'nenhum job'}: ${scope}`,
  }
}

const git = (args) => execFileSync('git', args, { encoding: 'utf8' }).split(/\r?\n/).filter(Boolean)

// Committed changes since `base`, plus the working tree and untracked files.
export function localChangedPaths(base = 'origin/main') {
  const mergeBase = git(['merge-base', base, 'HEAD'])[0]
  return [...new Set([...git(['diff', '--name-only', mergeBase]), ...git(['ls-files', '--others', '--exclude-standard'])])]
}

function parseFlags(argv) {
  const flags = {}
  for (let index = 0; index < argv.length; index += 2) flags[argv[index].replace(/^--/, '')] = argv[index + 1]
  return flags
}

// CI: `--base <sha> --head <sha> --nightly-green true|false` compares two
// commits of a shallow checkout. Locally, `--base origin/main` alone also
// counts uncommitted and untracked files since the branch point. A missing
// base or an unreadable diff gives the complete plan.
function main(argv) {
  const flags = parseFlags(argv)
  let changedPaths = []
  try {
    if (flags.base && !/^0+$/.test(flags.base)) {
      changedPaths = flags.head ? git(['diff', '--name-only', flags.base, flags.head]) : localChangedPaths(flags.base)
    }
  } catch (error) {
    console.error(`::warning::diff unavailable: ${error.message}`)
  }
  const plan = planFor({ changedPaths, nightlyGreen: flags['nightly-green'] !== 'false' })
  const specs = plan.browserSpecs === 'all' ? 'all' : plan.browserSpecs.join(' ')
  const lines = [
    `backend=${plan.backend}`, `frontend=${plan.frontend}`, `runtime=${plan.runtime}`,
    `browser=${plan.browser}`, `browser_specs=${specs}`, `reason=${plan.reason}`,
  ]
  console.log(lines.join('\n'))
  if (process.env.GITHUB_OUTPUT) appendFileSync(process.env.GITHUB_OUTPUT, `${lines.join('\n')}\n`)
  if (process.env.GITHUB_STEP_SUMMARY) {
    appendFileSync(process.env.GITHUB_STEP_SUMMARY, `### Plano de testes\n\n${plan.reason}\n\nBrowser: ${specs || 'nenhum'}\n`)
  }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main(process.argv.slice(2))
