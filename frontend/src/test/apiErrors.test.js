import { describe, expect, it } from 'vitest'
import { getApiErrorCode, getApiErrorMessage, getApiErrorPresentation, getClassModuleErrorMessage, getRoomTypeErrorMessage, getStudentGroupErrorMessage, isApiErrorTransient } from '../utils/apiErrors'

describe('api error contract', () => {
  it('names teachers with impossible presence using only validated business context', () => {
    const error = { response: { status: 422, data: { detail: { code: 'TEACHER_PRESENCE_IMPOSSIBLE', message: 'technical solver details', context: { teacher_issues: [{ teacher_id: 7, teacher_name: 'Íris', minimum_presence_hours: 12 }] } } } } }
    expect(getApiErrorPresentation(error).message).toContain('Íris: mínimo de 12 horas')
    expect(getApiErrorPresentation(error).message).not.toContain('technical solver')
    error.response.data.detail.context.teacher_issues[0].minimum_presence_hours = 13
    expect(getApiErrorPresentation(error).message).not.toContain('Íris')
  })
  it('uses the safe public message for a known code', () => {
    const error = {
      response: {
        data: {
          detail: {
            code: 'TIMED_OUT',
            message: 'technical solver details must not be shown',
            reference: 'ABC123DEF456',
          },
        },
      },
    }

    expect(getApiErrorCode(error)).toBe('TIMED_OUT')
    expect(getApiErrorMessage(error, 'fallback')).toContain('cinco minutos')
    expect(getApiErrorMessage(error)).not.toContain('technical solver')
    expect(getApiErrorPresentation(error).reference).toBe('ABC123DEF456')
  })

  it('uses the request header when the body has no reference', () => {
    const error = {
      response: {
        status: 503,
        headers: { 'x-request-id': 'REQ123ABC789' },
        data: { detail: { code: 'service_unavailable' } },
      },
    }

    const presentation = getApiErrorPresentation(error)
    expect(presentation.message).toContain('instantes')
    expect(presentation.reference).toBe('REQ123ABC789')
    expect(presentation.retryable).toBe(true)
  })

  it('presents invalid internship flow input as a validation error', () => {
    const presentation = getApiErrorPresentation({
      response: { status: 400, data: { detail: { code: 'INTERNSHIP_FLOW_INVALID' } } },
    })

    expect(presentation.code).toBe('INTERNSHIP_FLOW_INVALID')
    expect(presentation.title).toContain('fluxo')
    expect(presentation.message).toContain('turmas')
    expect(presentation.supportRequired).toBe(false)
  })

  it('explains the valid levels for schedule priorities', () => {
    const presentation = getApiErrorPresentation({
      response: { status: 422, data: { detail: { code: 'schedule_priorities_invalid' } } },
    })

    expect(presentation.code).toBe('schedule_priorities_invalid')
    expect(presentation.message).toBe('Escolha um nível de 0 a 4 em cada critério.')
  })

  it('maps status and context when the server cannot provide a code', () => {
    expect(getApiErrorPresentation({ response: { status: 401 } }, 'auth').code)
      .toBe('authentication_required')
    expect(getApiErrorPresentation({ response: { status: 403 } }, 'team.sync').code)
      .toBe('access_forbidden')
    expect(getApiErrorPresentation({}, 'team.invite').code)
      .toBe('invitation_delivery_failed')
  })

  it('does not expose arbitrary client or server error text', () => {
    const error = { message: 'database password and stack trace' }
    const message = getApiErrorMessage(error, 'Mensagem local')
    expect(message).toBe('Mensagem local')
    expect(message).not.toContain('password')

    const unknown = getApiErrorPresentation({
      response: { data: { detail: { code: 'internal_debug_code', message: 'secret' } } },
    })
    expect(unknown.message).toBe('Ocorreu um erro inesperado. Tente novamente.')
    expect(unknown.message).not.toContain('secret')
  })

  it('explains that a resource in use cannot be removed', () => {
    const presentation = getApiErrorPresentation({
      response: { status: 409, data: { detail: { code: 'resource_in_use' } } },
    })
    expect(presentation.code).toBe('resource_in_use')
    expect(presentation.title).toContain('utilização')
    expect(presentation.message).toContain('horário')
  })

  it('identifies network failures without leaking the original message', () => {
    const presentation = getApiErrorPresentation({ code: 'ERR_NETWORK', message: 'ECONNREFUSED 127.0.0.1' })
    expect(presentation.title).toBe('Ligação indisponível')
    expect(presentation.message).toContain('Verifique a ligação')
    expect(presentation.message).not.toContain('ECONNREFUSED')
  })

  it('explains an incompatible room with the public compatibility fields', () => {
    const presentation = getApiErrorPresentation({
      response: {
        status: 422,
        data: {
          detail: {
            code: 'NO_ELIGIBLE_ROOM',
            reference: 'ROOMREF12345',
            context: {
              room_issues: [{
                class_name: 'TDESP 10',
                subject_name: 'Treino Desportivo',
                required_room_type_name: 'Oficina',
                required_capacity: 27,
                max_available_capacity: 26,
                reason: 'INSUFFICIENT_CAPACITY',
              }],
            },
          },
        },
      },
    })

    expect(presentation.code).toBe('NO_ELIGIBLE_ROOM')
    expect(presentation.message).toContain('TDESP 10')
    expect(presentation.message).toContain('Treino Desportivo')
    expect(presentation.message).toContain('27 alunos')
    expect(presentation.message).toContain('26 lugares')
    expect(presentation.message).toContain('Oficina')
    expect(presentation.message).toContain('Salas')
    expect(presentation.reference).toBe('ROOMREF12345')
    expect(presentation.supportRequired).toBe(false)
  })

  it('uses a whitelisted public context reason for a known bad request', () => {
    const presentation = getApiErrorPresentation({
      response: {
        status: 400,
        data: { detail: { code: 'bad_request', context: { reason: 'no_grid_blocks' } } },
      },
    })

    expect(presentation.code).toBe('bad_request')
    expect(presentation.message).toBe('A escola ainda não configurou blocos.')
  })

  it('ignores inherited object keys used as public context reasons', () => {
    for (const reason of ['__proto__', 'toString', 'constructor', 'hasOwnProperty']) {
      const presentation = getApiErrorPresentation({
        response: { status: 400, data: { detail: { code: 'bad_request', context: { reason } } } },
      })

      expect(presentation.message).toBe('Não foi possível concluir o pedido. Tente novamente.')
    }
  })

  it('never echoes an arbitrary context message from the server', () => {
    const arbitrary = getApiErrorPresentation({
      response: {
        status: 400,
        data: {
          detail: { code: 'bad_request', context: { message: 'stack trace and secret' } },
        },
      },
    })
    expect(arbitrary.message).toBe('Não foi possível concluir o pedido. Tente novamente.')
    expect(arbitrary.message).not.toContain('secret')

    const unknownReason = getApiErrorPresentation({
      response: {
        status: 400,
        data: { detail: { code: 'bad_request', context: { reason: 'internal_reason' } } },
      },
    })
    expect(unknownReason.message).toBe('Não foi possível concluir o pedido. Tente novamente.')
  })

  it('falls back to a safe room message when the context is incomplete', () => {
    const presentation = getApiErrorPresentation({
      response: { status: 422, data: { detail: { code: 'NO_ELIGIBLE_ROOM', context: {} } } },
    })

    expect(presentation.code).toBe('NO_ELIGIBLE_ROOM')
    expect(presentation.message).toContain('sala compatível')
  })

  it('ignores technical room payloads that fail validation', () => {
    const presentation = getApiErrorPresentation({
      response: {
        status: 422,
        data: {
          detail: {
            code: 'NO_ELIGIBLE_ROOM',
            context: { room_issues: [{ class_name: 99, reason: 'UNKNOWN_CODE', required_capacity: 'x' }] },
          },
        },
      },
    })

    expect(presentation.message).toBe(
      'Existem turmas sem sala compatível com o tipo e a lotação. Ajuste as salas e tente novamente.'
    )
    expect(presentation.message).not.toContain('UNKNOWN_CODE')
  })

  it('falls back to the HTTP status for an unknown code', () => {
    const presentation = getApiErrorPresentation({
      response: { status: 422, data: { detail: { code: 'internal_debug_code' } } },
    })

    expect(presentation.code).toBe('validation_error')
    expect(presentation.message).toContain('Reveja os dados')

    const internal = getApiErrorPresentation({
      response: { status: 500, data: { detail: { code: 'internal_debug_code' } } },
    })
    expect(internal.message).toBe('Ocorreu um erro inesperado. Tente novamente.')
  })

  it('treats network, throttling and server failures as transient', () => {
    expect(isApiErrorTransient(new Error('Network Error'))).toBe(true)
    expect(isApiErrorTransient({ response: { status: 503 } })).toBe(true)
    expect(isApiErrorTransient({ response: { status: 429 } })).toBe(true)
  })

  it('keeps client-side blocks and validation in context', () => {
    expect(isApiErrorTransient({ response: { status: 400 } })).toBe(false)
    expect(isApiErrorTransient({ response: { status: 409 } })).toBe(false)
    expect(isApiErrorTransient({ response: { status: 422 } })).toBe(false)
    expect(isApiErrorTransient({ response: { status: 404 } })).toBe(false)
  })
})

describe('external code error message', () => {
  it('explains a code that another class or room already uses', () => {
    const error = { response: { status: 409, data: { detail: { code: 'external_code_in_use' } } } }
    expect(getApiErrorMessage(error)).toBe('Este código do eSchooling já está a ser usado por outra turma ou sala.')
  })
})

describe('room type error messages', () => {
  it('maps room type failures to their own copy', () => {
    const roomTypeError = (status, detail) => ({ response: { status, data: { detail } } })

    expect(getRoomTypeErrorMessage(roomTypeError(422, { code: 'validation_error' }))).toBe('Escreva um nome de tipo com até 60 caracteres.')
    expect(getRoomTypeErrorMessage(roomTypeError(404, { code: 'resource_not_found' }))).toBe('Tipo de sala não encontrado.')
    expect(getRoomTypeErrorMessage(roomTypeError(409, { code: 'room_type_name_taken' }))).toBe('Já existe um tipo de sala com este nome.')
  })

  it('names the rooms and subjects in use and keeps the generic copy elsewhere', () => {
    const inUse = { response: { status: 409, data: { detail: { code: 'resource_in_use', context: { rooms: ['C4'], subjects: [] } } } } }

    expect(getRoomTypeErrorMessage(inUse)).toBe('Este tipo é usado por: salas C4. Mude-lhes o tipo primeiro.')
    expect(getApiErrorMessage(inUse)).toBe('Este item está a ser utilizado no horário atual. Remova ou republique o horário primeiro.')
    expect(getApiErrorMessage({ response: { status: 404, data: { detail: { code: 'resource_not_found' } } } }))
      .toBe('O item pedido já não existe ou não está disponível.')
  })
})

describe('class module error messages', () => {
  const moduleError = (detail) => ({ response: { status: 409, data: { detail } } })

  it('names both values when the hours fall below the hours given', () => {
    const error = moduleError({ code: 'module_hours_below_given', context: { module_id: 4, given_minutes: 750, required_minutes: 600 } })

    expect(getClassModuleErrorMessage(error)).toBe('O módulo já tem 12,5 h dadas e não pode ficar com 10 h.')
  })

  it('names the hours given, in debt and asked when the hours leave no room for the debt', () => {
    const error = moduleError({ code: 'module_hours_below_debt', context: { module_id: 4, given_minutes: 600, debt_minutes: 90, required_minutes: 630 } })

    expect(getClassModuleErrorMessage(error)).toBe('O módulo já tem 10 h dadas e 1,5 h em dívida e não pode ficar com 10,5 h.')
  })

  it('explains joint, inactive and order refusals', () => {
    expect(getClassModuleErrorMessage(moduleError({ code: 'joint_module_values_differ' }))).toContain('iguais em todas as turmas')
    expect(getClassModuleErrorMessage(moduleError({ code: 'teacher_inactive' }))).toBe('O professor já não leciona na escola.')
    expect(getClassModuleErrorMessage(moduleError({ code: 'module_order_invalid' }))).toContain('sem repetir posições')
  })

  it('falls back to the generic message', () => {
    expect(getClassModuleErrorMessage(moduleError({ code: 'resource_not_found' }))).toBe(getApiErrorMessage(moduleError({ code: 'resource_not_found' })))
  })
})

describe('student group errors', () => {
  const refusal = (code, context) => ({ response: { status: 409, data: { detail: { code, context } } } })

  it('words each refusal with its context', () => {
    const classes = [{ id: 1, name: '10.º A' }, { id: 2, name: '10.º B' }]
    expect(getStudentGroupErrorMessage(refusal('group_room_too_small', { room_capacity: 20, student_total: 22 })))
      .toBe('A sala tem 20 lugares e o grupo tem 22 alunos.')
    expect(getStudentGroupErrorMessage(refusal('group_too_many_students', { classes })))
      .toBe('Há mais alunos no grupo do que na turma: 10.º A e 10.º B.')
    expect(getStudentGroupErrorMessage(refusal('group_subject_missing', { classes })))
      .toBe('Estas turmas não têm a disciplina ligada: 10.º A e 10.º B. Tire-as da ligação ou escolha outra disciplina.')
    expect(getStudentGroupErrorMessage(refusal('group_name_exists'))).toBe('Já existe um grupo com este nome.')
    expect(getStudentGroupErrorMessage(refusal('group_impossible', { teachers: [{ id: 1, name: 'Ana Silva', classes }] })))
      .toBe('Grupo impossível: Ana Silva teria de estar em dois sítios ao mesmo tempo (10.º A e 10.º B).')
  })

  it('gives the way out when a group already has lessons', () => {
    expect(getStudentGroupErrorMessage(refusal('resource_in_use', { resource: 'student_group' })))
      .toBe('Este grupo tem aulas no horário e não pode ser removido. Para acabar com o grupo, escreva a data de fim e atualize o horário.')
  })

  it('names the groups that use a resource', () => {
    expect(getApiErrorMessage(refusal('resource_in_use', { resource: 'room', groups: ['Alemão', 'Francês'] })))
      .toBe('Este item é usado pelos grupos Alemão e Francês. Mude ou remova esses grupos primeiro.')
    expect(getApiErrorMessage(refusal('resource_in_use', { resource: 'room', groups: ['Alemão'] })))
      .toBe('Este item é usado pelo grupo Alemão. Mude ou remova o grupo primeiro.')
    expect(getApiErrorMessage(refusal('resource_in_use', { resource: 'student_group' })))
      .toBe('Este grupo tem aulas no horário e não pode ser removido.')
  })
})
