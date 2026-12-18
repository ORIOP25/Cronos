const UNIDENTIFIED_TEACHER = 'Professor por identificar'

function compareLessonTime(a, b) {
  return `${a.date} ${a.start_time}`.localeCompare(`${b.date} ${b.start_time}`)
}

/**
 * Groups the pending lessons by teacher. Teachers are ordered by name and
 * each teacher's lessons by date and start time.
 */
export function groupPendingLessonsByTeacher(items = []) {
  const byTeacher = new Map()
  for (const item of items) {
    if (!byTeacher.has(item.teacher_id)) {
      byTeacher.set(item.teacher_id, {
        teacherId: item.teacher_id,
        teacherName: item.teacher_name || UNIDENTIFIED_TEACHER,
        items: [],
      })
    }
    byTeacher.get(item.teacher_id).items.push(item)
  }

  return [...byTeacher.values()]
    .map((group) => ({ ...group, count: group.items.length, items: [...group.items].sort(compareLessonTime) }))
    .sort((a, b) => a.teacherName.localeCompare(b.teacherName, 'pt-PT'))
}

export function hasRejectionReason(reason) {
  return reason.trim().length > 0
}

/**
 * Builds the body of POST /lesson-approvals/decisions. A rejection sends one
 * trimmed reason for the whole batch; an approval sends no reason.
 */
export function buildLessonDecisionPayload({ decision, items, reason = null }) {
  return {
    decision,
    reason: decision === 'REJECT' ? (reason ?? '').trim() : null,
    items: items.map(({ kind, id }) => ({ kind, id })),
  }
}

/**
 * The school's two lesson switches, read from the current member. A member that
 * carries neither field (not loaded yet, or an older payload) means both on.
 */
export function lessonSwitchesOf(member) {
  return {
    lessonLogsEnabled: member?.lesson_logs_enabled !== false,
    lessonApprovalEnabled: member?.lesson_approval_enabled !== false,
  }
}

/** The lessons that waited when turning a switch off was refused (409 lesson_approvals_pending). */
export function waitingLessonsOf(error) {
  const detail = error?.response?.data?.detail
  return detail?.code === 'lesson_approvals_pending' ? (detail.context?.pending ?? []) : null
}

/** The past lessons that would count as given when the lesson logs are switched off (409 lesson_credit_confirmation_required). */
export function lessonCreditOf(error) {
  const detail = error?.response?.data?.detail
  if (detail?.code !== 'lesson_credit_confirmation_required') return null
  return { lessons: detail.context?.lessons ?? 0, minutes: detail.context?.minutes ?? 0 }
}
