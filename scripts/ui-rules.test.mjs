import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

// The part of .agents/skills/cronos-frontend/ui-rules.md that a machine can see.
// The reviewer blocks the rest.

const SOURCE = fileURLToPath(new URL('../frontend/src/', import.meta.url))
// Marketing pages keep their own style, and the legal text is a versioned contract.
const OUT_OF_SCOPE = /^(test|features\/(marketing|legal))\/|^pages\/(marketing\/|MarketingSite\.css)/
// The timetable card is the one place that joins facts with a dot.
const DOT_ALLOWED = /^(components\/WeekGrid\.jsx|utils\/weekGridModel\.js)$/

const RULES = {
  'forced capitals': /text-transform:\s*(uppercase|capitalize)|textTransform:|\btext-(uppercase|capitalize)\b/g,
  'colored side bar': /border-(left|right|inline-start|inline-end)(-width)?:[^;}]*?(?<![\w.])((?:[2-9]|\d\d)(?:\.\d+)?px|\d*\.\d+r?em|\dr?em|var\([^)]*\)\s+(?:solid|dashed|double))|border-width:\s*0(?:px)?\s+(?:0(?:px)?\s+0(?:px)?\s+(?:[2-9]|\d\d|\d*\.\d+r?em|\dr?em)|(?:[2-9]|\d\d|\d*\.\d+r?em|\dr?em)\w*\s+0(?:px)?\s+0\b)|\bborder(Left|Right|InlineStart|InlineEnd)(Width)?:|\bborder-(start|end)-[2-5]\b|box-shadow:\s*inset\s+-?[2-9]px\s+0/g,
  emoji: /\p{Extended_Pictographic}(?<![©®™↔↕↩↪])/gu,
  'dot between facts': /·|&middot;|\\u00b7/gi,
}

// Old screens, from before the rules. A number only goes down: correct the screen when
// you touch it, and lower or delete its line. Never add a line or raise a number.
const OLD_DOTS = {
  'components/Forms/CourseForm.jsx': 2,
  'components/Forms/SubjectForm.jsx': 2,
  'components/dashboard/AlertBar.jsx': 1,
  'components/dashboard/ClassProgressOverview.jsx': 1,
  'components/dashboard/DebtSummaryCard.jsx': 1,
  'components/schedules/DraftPanel.jsx': 8,
  'components/schedules/GenerationStatusPanel.jsx': 2,
  'features/catalog/ModuleValuesEditor.jsx': 1,
  'features/foundation/components/SummaryStep.jsx': 1,
  'features/imports/SchoolPlanImport.jsx': 1,
  'features/roles/MeetingForm.jsx': 3,
  'features/roles/MeetingsSection.jsx': 3,
  'features/roles/TeacherRolesSection.jsx': 5,
  'features/schoolConfig/LessonSwitchesSection.jsx': 3,
  'features/schoolConfig/SchoolConfigSections.jsx': 4,
  'features/studentGroups/StudentGroups.jsx': 2,
  'pages/BulkImport.jsx': 1,
  'pages/ClassDetails.jsx': 7,
  'pages/ClassSubjects.jsx': 7,
  'pages/CourseDetails.jsx': 3,
  'pages/LessonApprovals.jsx': 1,
  'pages/Members.jsx': 1,
  'pages/Occurrences.jsx': 3,
  'pages/Progression.jsx': 3,
  'routeGuards.jsx': 2,
}

// A quoted text such as "image/*" opens no comment.
const withoutComments = (text) => text.replace(/("[^"\n]*"|'[^'\n]*')|\/\*[\s\S]*?\*\//g, '$1').replace(/(^|\s)\/\/.*$/gm, '$1')

export function uiProblems(path, text, oldDots = OLD_DOTS) {
  if (OUT_OF_SCOPE.test(path)) return []
  return Object.entries(RULES).flatMap(([rule, pattern]) => {
    if (rule === 'dot between facts' && DOT_ALLOWED.test(path)) return []
    const found = withoutComments(text).match(pattern)?.length ?? 0
    const accepted = rule === 'dot between facts' ? oldDots[path] ?? 0 : 0
    if (found > accepted) return [`${path}: ${rule}, ${found} found and ${accepted} accepted`]
    return found < accepted ? [`${path}: ${rule} went down to ${found}, lower its number in OLD_DOTS`] : []
  })
}

test('no screen gains forced capitals, a colored side bar, an emoji or a dot between facts', () => {
  const files = readdirSync(SOURCE, { recursive: true, withFileTypes: true })
    .filter((entry) => entry.isFile() && /\.(css|jsx?)$/.test(entry.name))
    .map((entry) => join(entry.parentPath, entry.name).slice(resolve(SOURCE).length + 1).replaceAll('\\', '/'))
  assert.ok(files.length > 100)
  assert.deepEqual(files.flatMap((path) => uiProblems(path, readFileSync(join(SOURCE, path), 'utf8'))), [])
  assert.deepEqual(Object.keys(OLD_DOTS).filter((path) => !files.includes(path)), [])
})

test('each visible violation is found, and ordinary code is not', () => {
  for (const [text, rule] of [
    ['.a { text-transform: uppercase; }', 'forced capitals'],
    ['<p style={{ textTransform: "uppercase" }}>', 'forced capitals'],
    ['<p className="small text-uppercase">', 'forced capitals'],
    ['.a { border-left: 4px solid var(--accent); }', 'colored side bar'],
    ['.a { border-left: 0.25rem solid red; }', 'colored side bar'],
    ['.a { border-left: solid 4px red; }', 'colored side bar'],
    ['.a { border-left: var(--w) solid red; }', 'colored side bar'],
    ['.a {\n  border-left:\n    4px solid red;\n}', 'colored side bar'],
    ['.a { border-left: 1rem solid red; }', 'colored side bar'],
    ['.a { border-width: 0 0 0 4px; }', 'colored side bar'],
    ['.a { border-width: 0 0 0 10px; }', 'colored side bar'],
    ['.a { border-width: 0 0 0 0.25rem; }', 'colored side bar'],
    ['.a { border-width: 0 4px 0 0; }', 'colored side bar'],
    ["<input accept='image/*' /><p>a · b</p>{/* x */}", 'dot between facts'],
    ['<input accept="image/*" /><p>a · b</p>{/* x */}', 'dot between facts'],
    ['<div style={{ borderLeft: `4px solid ${color}` }}>', 'colored side bar'],
    ['<div className="border-start border-start-4">', 'colored side bar'],
    ['.a { box-shadow: inset 3px 0 0 red; }', 'colored side bar'],
    ['<p>Tudo pronto 🎉</p>', 'emoji'],
    ['<p>⚠️ Atenção</p>', 'emoji'],
    ['<p>Sala 4 · Sede</p>', 'dot between facts'],
    ['<p>Sala 4 &middot; Sede</p>', 'dot between facts'],
  ]) {
    assert.match(uiProblems('pages/New.jsx', text).join(), new RegExp(rule), text)
    assert.deepEqual(uiProblems('features/marketing/Hero.jsx', text), [], text)
  }
  for (const text of ['.a { border-left: 1px solid var(--line); }', '.a { border-left: 0; }', '.a { border-width: 0 0 0 1px; }', '.a {\n  border-left: 0;\n  padding: 4px;\n}', '.a { border-left: solid 1px red; }', '/* a · b */', '// Sala · Sede', 'name.toUpperCase()', '<p>Março, 3.º ano © 2026</p>']) {
    assert.deepEqual(uiProblems('pages/New.jsx', text), [], text)
  }
  assert.deepEqual(uiProblems('pages/Old.jsx', '<p>a · b</p>', { 'pages/Old.jsx': 1 }), [])
  assert.match(uiProblems('pages/Old.jsx', '<p>a · b · c</p>', { 'pages/Old.jsx': 1 }).join(), /2 found and 1 accepted/)
  assert.match(uiProblems('pages/Old.jsx', '<p>a</p>', { 'pages/Old.jsx': 1 }).join(), /lower its number/)
})
