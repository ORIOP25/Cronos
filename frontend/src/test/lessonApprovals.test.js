import { describe, expect, it } from 'vitest'
import {
  buildLessonDecisionPayload,
  groupPendingLessonsByTeacher,
  hasRejectionReason,
} from '../features/operations/lessonApprovals'

const lesson = (overrides = {}) => ({
  kind: 'lesson',
  id: 1,
  teacher_id: 7,
  teacher_name: 'Ana',
  date: '2026-10-20',
  start_time: '09:00',
  end_time: '10:00',
  subject_name: 'Programação',
  class_names: ['10.º TIS'],
  summary: 'Variáveis.',
  notes: '',
  submitted_at: '2026-10-20T10:05:00',
  ...overrides,
})

describe('groupPendingLessonsByTeacher', () => {
  it('groups pending lessons by teacher, ordered by name and then by lesson time', () => {
    const groups = groupPendingLessonsByTeacher([
      lesson({ id: 3, teacher_id: 8, teacher_name: 'Bruno', date: '2026-10-21' }),
      lesson({ id: 2, start_time: '11:00' }),
      lesson({ id: 1, start_time: '09:00' }),
    ])

    expect(groups.map((group) => [group.teacherName, group.count])).toEqual([['Ana', 2], ['Bruno', 1]])
    expect(groups[0]).toMatchObject({ teacherId: 7 })
    expect(groups[0].items.map((item) => item.id)).toEqual([1, 2])
  })

  it('returns no groups when nothing waits for approval', () => {
    expect(groupPendingLessonsByTeacher([])).toEqual([])
    expect(groupPendingLessonsByTeacher(undefined)).toEqual([])
  })

  it('names a teacher without a name explicitly', () => {
    const [group] = groupPendingLessonsByTeacher([lesson({ teacher_name: null })])

    expect(group.teacherName).toBe('Professor por identificar')
  })
})

describe('buildLessonDecisionPayload', () => {
  it('builds one approval for every selected item without a reason', () => {
    const payload = buildLessonDecisionPayload({
      decision: 'APPROVE',
      items: [lesson({ id: 1 }), lesson({ kind: 'operational_block', id: 9 })],
    })

    expect(payload).toEqual({
      decision: 'APPROVE',
      reason: null,
      items: [{ kind: 'lesson', id: 1 }, { kind: 'operational_block', id: 9 }],
    })
  })

  it('sends one trimmed rejection reason for the whole batch', () => {
    const payload = buildLessonDecisionPayload({
      decision: 'REJECT',
      reason: '  Falta o sumário completo.  ',
      items: [lesson({ id: 1 })],
    })

    expect(payload).toEqual({
      decision: 'REJECT',
      reason: 'Falta o sumário completo.',
      items: [{ kind: 'lesson', id: 1 }],
    })
  })
})

describe('hasRejectionReason', () => {
  it('requires a reason that is not only spaces', () => {
    expect(hasRejectionReason('')).toBe(false)
    expect(hasRejectionReason('   ')).toBe(false)
    expect(hasRejectionReason('Motivo')).toBe(true)
  })
})
