import { execFileSync } from 'node:child_process'
import { appendFileSync, readdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

// Which CI jobs and browser journeys a change needs. The rule is safe by
// default: a path that no rule below knows (a shared file, CI, scripts,
// Docker, dependencies, migrations) runs everything. The weekly run on
// `main` runs everything anyway, so a selection only moves a test in time.

const FRONTEND_DIR = fileURLToPath(new URL('../frontend/', import.meta.url))

// Auto-discover specs inside single-owner directories so adding a new spec there
// does not require editing this shared file (which triggers a full CI run).
// Uses readdirSync (not fs.globSync) so the plan step of CI works on any Node version
// without `actions/setup-node` and fails fast if a directory is renamed.
export const specsIn = (dir) => readdirSync(join(FRONTEND_DIR, dir), { withFileTypes: true })
  .filter((entry) => entry.isFile() && entry.name.endsWith('.spec.js'))
  .map((entry) => `${dir}/${entry.name}`)
  .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0))

export const SMOKE_SPEC = 'e2e/smoke/real-stack.spec.js'
// Cross-area and load journeys: the weekly run owns them.
export const WEEKLY_ONLY_SPECS = ['e2e/capacity/capacity.spec.js', 'e2e/uiux/qa-regressions.spec.js']

const LOCAL_TOOLS = ['scripts/delegate-opencode.mjs', 'scripts/deliver-pr.mjs']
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
      'e2e/auth/session.spec.js', ...specsIn('e2e/year-reset'),
    ],
  },
  membros: {
    code: [
      `${PAGES}Members.jsx`, `${FEATURES}members/`, `${SERVICES}member_`, `${ENDPOINTS}members.py`,
      `${ENDPOINTS}webhooks.py`, 'backend/app/member_reconciliation_worker.py',
    ],
    specs: ['e2e/auth/rbac.spec.js', ...specsIn('e2e/members')],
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
      `${PAGES}MyAvailability.jsx`, `${PAGES}SchoolRules.jsx`, `${FEATURES}catalog/`, `${FEATURES}schoolConfig/`, `${FEATURES}studentGroups/`, `${FEATURES}roles/`,
      `${FEATURES}schoolRules/`, `${FEATURES}imports/`,
      `${COMPONENTS}Forms/`, `${COMPONENTS}ClassAvailability`, `${COMPONENTS}Availability`,
      `${COMPONENTS}TeacherAvailabilityModal.jsx`, `${COMPONENTS}TeacherPresenceSection.jsx`,
      `${COMPONENTS}RoomType`, `${COMPONENTS}BulkRemoval.jsx`, `${FRONTEND}hooks/useBulkRemoval.js`,
      `${FRONTEND}hooks/useAvailabilityDraft.js`, `${FRONTEND}styles/availability-`,
      ...['building', 'class', 'course', 'subject', 'room', 'room_type', 'teacher', 'timeslot', 'settings',
        'availability_matrix', 'availability_proposal', 'class_availability', 'joint_lesson', 'bulk_import', 'school_plan', 'opening_hours',
        'role', 'meeting', 'school_rule', 'student_group']
        .map((name) => `${SERVICES}${name}_`),
      `${SERVICES}availability_grid_marks.py`,
      `${SERVICES}resource_removal.py`, `${SERVICES}workbook_reader.py`, 'backend/app/core/subject_blocks.py', 'backend/app/core/text.py',
      ...['buildings', 'classes', 'courses', 'subjects', 'rooms', 'room_types', 'teachers', 'timeslots', 'org_settings',
        'imports', 'joint_lesson_groups', 'roles', 'meetings', 'school_rules', 'student_groups'].map((name) => `${ENDPOINTS}${name}.py`),
      'frontend/e2e/fixtures/school-plan-',
    ],
    specs: [
      'e2e/foundation/teacher-self-service-availability.spec.js', ...specsIn('e2e/availability'),
      ...specsIn('e2e/config'), ...specsIn('e2e/roles'),
      'e2e/readiness/class-availability.spec.js', 'e2e/readiness/class-module-selection.spec.js',
      'e2e/readiness/joint-lessons.spec.js', 'e2e/readiness/school-plan-import.spec.js',
      'e2e/readiness/opening-hours-import.spec.js', 'e2e/smoke/bulk-removal.spec.js',
    ],
  },
  horarios: {
    runtime: true,
    code: [
      `${PAGES}Schedules.jsx`, `${PAGES}MySchedules.jsx`, `${PAGES}Progression.jsx`,
      `${FEATURES}scheduling/`, `${FEATURES}progression/`, `${FEATURES}timetable/`,
      `${FEATURES}readiness/`, `${COMPONENTS}schedules/`, `${COMPONENTS}WeekGrid.jsx`, `${FRONTEND}utils/weekGridModel.js`, `${PAGES}PublicTimetable.jsx`, `${FEATURES}publicTimetable/`,
      `${SERVICES}schedule_service.py`, `${SERVICES}grid_`, `${SERVICES}scheduler_`, `${SERVICES}school_readiness_service.py`,
      `${SERVICES}public_timetable_service.py`, `${SERVICES}free_rooms_service.py`, `${SERVICES}progression_service.py`,
      `${SERVICES}export_service.py`, `${SERVICES}eschooling_service.py`,
      'backend/app/exports/timetable_pdf.py', 'backend/app/exports/eschooling.py',
      `${ENDPOINTS}schedule.py`, `${ENDPOINTS}scheduler.py`, `${ENDPOINTS}readiness.py`, `${ENDPOINTS}public_timetable.py`, `${ENDPOINTS}free_rooms.py`, `${ENDPOINTS}lesson_edits.py`,
      `${ENDPOINTS}progression.py`, `${ENDPOINTS}exports.py`,
      'backend/app/celery_worker.py', 'backend/app/scheduler_v1_worker.py', 'backend/app/scheduler_recovery_worker.py',
    ],
    specs: [
      'e2e/foundation/first-schedule-approval-dashboard.spec.js', 'e2e/readiness/first-schedule.spec.js',
      ...specsIn('e2e/scheduler'), ...specsIn('e2e/public-timetable'), ...specsIn('e2e/progression'),
    ],
  },
  operacoes: {
    code: [
      `${PAGES}Occurrences.jsx`, `${PAGES}Timesheets.jsx`, `${PAGES}MyProgress.jsx`, `${FEATURES}operations/`,
      `${COMPONENTS}timesheets/`, `${COMPONENTS}LessonLogModal.jsx`,
      `${SERVICES}timesheet_service.py`, `${ENDPOINTS}occurrences.py`, `${ENDPOINTS}timesheets.py`,
    ],
    specs: specsIn('e2e/operations'),
  },
  dashboard: {
    code: [
      `${PAGES}Dashboard.jsx`, `${FEATURES}dashboard/`, `${COMPONENTS}dashboard/`, `${COMPONENTS}AnalyticsHeatmap.jsx`,
      `${SERVICES}dashboard_service.py`, `${ENDPOINTS}dashboard.py`, `${ENDPOINTS}analytics.py`, `${FRONTEND}styles/dashboard.css`,
    ],
    specs: specsIn('e2e/dashboard'),
  },
  tutorial: {
    code: [`${PAGES}Guide.jsx`, `${FEATURES}tutorial/`, `${FRONTEND}styles/tutorial.css`],
    specs: [
      'e2e/foundation/tutorial-13steps-navigation.spec.js', ...specsIn('e2e/tutorial'),
    ],
  },
}

export const FULL_PLAN = Object.freeze({
  backend: true, frontend: true, runtime: true, browser: true, browserSpecs: 'all', reason: '',
})

// Each rule turns one changed path into the jobs and specs it needs. The
// first matching rule wins; `null` means the path runs everything.
const BROWSER_SPEC = /^frontend\/e2e\/.+\.spec\.js$/
const RULES = [
  { label: null, matches: (path) => /^(documentation|\.agents|\.claude)\//.test(path) || path.endsWith('.md') },
  // The CP-SAT engine and its tests have the native 48-class proof; the browser
  // journeys only reach the engine through the scheduler services.
  {
    label: 'motor',
    matches: (path) => path.startsWith('backend/app/scheduler/') || /^backend\/tests\/.*(scheduler|worker)/.test(path),
    jobs: ['backend', 'runtime'],
  },
  { label: 'testes', matches: (path) => path.startsWith('backend/tests/'), jobs: ['backend'] },
  // Script tests run in the frontend job (`test:scripts`); the scripts themselves change how CI runs.
  {
    label: 'testes',
    matches: (path) => path.startsWith(`${FRONTEND}test/`) || /^(frontend\/)?scripts\/[^/]+\.test\.mjs$/.test(path),
    jobs: ['frontend'],
  },
  // Local agent tools: CI never runs them, and their tests run in the frontend job.
  { label: 'ferramentas locais', matches: (path) => LOCAL_TOOLS.includes(path), jobs: ['frontend'] },
  { label: 'specs de browser', matches: (path) => BROWSER_SPEC.test(path), specs: (path) => [path.slice('frontend/'.length)] },
  ...Object.entries(AREAS).map(([name, area]) => ({
    label: name,
    matches: (path) => area.code.some((prefix) => path.startsWith(prefix)),
    jobs: (path) => {
      if (path.startsWith('frontend/')) return ['frontend']
      return area.runtime ? ['backend', 'runtime'] : ['backend']
    },
    specs: () => area.specs,
  })),
  // Shared styles change how pages look, not what they do: the smoke journey
  // opens every admin and teacher route, and the weekly run covers the rest.
  {
    label: 'estilos partilhados',
    matches: (path) => path.startsWith(`${FRONTEND}styles/`) || path === `${FRONTEND}index.css`,
    jobs: ['frontend'],
    specs: () => [SMOKE_SPEC],
  },
  // The browser job also proves the privacy maintenance task in the production image.
  {
    label: 'privacidade',
    matches: (path) => /^backend\/(scripts\/privacy|app\/privacy_maintenance_|app\/services\/privacy_maintenance_)/.test(path),
    jobs: ['backend'],
    specs: () => [SMOKE_SPEC],
  },
  {
    label: 'catalogo de erros',
    matches: (path) => path === 'backend/app/core/error_catalog.py',
    jobs: ['backend'],
  },
  {
    label: 'aceitacao local',
    matches: (path) => path === 'backend/scripts/school_acceptance.py',
    jobs: ['backend'],
  },
]

const valueOf = (field, path) => (typeof field === 'function' ? field(path) : field) ?? []
const byText = (a, b) => a.localeCompare(b)

function full(reason) {
  return { ...FULL_PLAN, reason: `tudo: ${reason}` }
}

export function planFor({ changedPaths, weeklyGreen = true }) {
  if (!weeklyGreen) return full('a última execução semanal em main falhou')
  if (!changedPaths.length) return full('não foi possível ler os ficheiros alterados')
  const jobs = new Set()
  const specs = new Set()
  const labels = new Set()
  for (const path of changedPaths) {
    const rule = RULES.find((candidate) => candidate.matches(path))
    if (!rule) return full(`ficheiro partilhado ou sem área: ${path}`)
    if (rule.label) labels.add(rule.label)
    valueOf(rule.jobs, path).forEach((job) => jobs.add(job))
    valueOf(rule.specs, path).forEach((spec) => specs.add(spec))
  }
  if (specs.size) {
    specs.add(SMOKE_SPEC)
    jobs.add('browser')
  }
  const plan = Object.fromEntries(['backend', 'frontend', 'runtime', 'browser'].map((job) => [job, jobs.has(job)]))
  const selected = Object.keys(plan).filter((job) => plan[job])
  return {
    ...plan,
    browserSpecs: [...specs].sort(byText),
    reason: `${selected.join(' + ') || 'nenhum job'}: ${[...labels].join(', ') || 'só documentação'}`,
  }
}

// A path with any other character keeps its place but matches no rule, so it runs everything.
const safePath = (path) => path.replace(/[^\w./@+-]/g, '_')
const git = (args) => execFileSync('git', args, { encoding: 'utf8' }) // NOSONAR - git from PATH, as in the runner
  .split(/\r?\n/).filter(Boolean).map(safePath)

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

// CI: `--base <sha> --head <sha> --weekly-green true|false` compares two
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
  const plan = planFor({ changedPaths, weeklyGreen: flags['weekly-green'] !== 'false' })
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
