import { describe, expect, it } from 'vitest'
import * as authDesign from '../utils/authDesign'
import { CLERK_APPEARANCE_AUTH, CLERK_LOCALIZATION_PT } from '../utils/authDesign'

describe('Clerk Portuguese localization', () => {
  it('keeps the auth entry points in Portuguese and aligned with Cronos copy', () => {
    expect(CLERK_LOCALIZATION_PT.signIn.start.title).toBe('Entrar no Cronos')
    expect(CLERK_LOCALIZATION_PT.signIn.start.subtitle).toBe('Bem-vindo de volta. Entre para continuar.')
    expect(CLERK_LOCALIZATION_PT.signIn.start.actionLink).toBe('Registar')
    expect(CLERK_LOCALIZATION_PT.signUp.start.title).toBe('Criar conta no Cronos')
    expect(CLERK_LOCALIZATION_PT.formFieldLabel__emailAddress).toBe('Email')
    expect(CLERK_LOCALIZATION_PT.formButtonPrimary).toBe('Continuar')
  })

  it('uses the checkbox as the only legal-consent sentence', () => {
    expect(CLERK_LOCALIZATION_PT.signUp.legalConsent.continue.subtitle).toBe('')
    expect(CLERK_LOCALIZATION_PT.signUp.legalConsent.checkbox.label__termsOfServiceAndPrivacyPolicy).toContain('Ao criar uma escola')
  })

  it('does not publish invented brand statistics on auth pages', () => {
    expect(authDesign).not.toHaveProperty('BRAND_STATS_LOGIN')
    expect(authDesign).not.toHaveProperty('BRAND_STATS_REGISTER')
  })
})

describe('Clerk appearance tokens', () => {
  it('keeps Cronos ink and readable contrast tokens', () => {
    expect(CLERK_APPEARANCE_AUTH.variables.colorPrimary).toBe('#3d2b1f')
    expect(CLERK_APPEARANCE_AUTH.variables.colorTextSecondary).toBe('#67584c')
    expect(CLERK_APPEARANCE_AUTH.elements.formButtonPrimary.backgroundColor).toBe('#3d2b1f')
    expect(CLERK_APPEARANCE_AUTH.elements.headerSubtitle.color).toBe('#67584c')
    expect(CLERK_APPEARANCE_AUTH.elements.footerActionText.color).toBe('#67584c')
    expect(CLERK_APPEARANCE_AUTH.elements.footerActionLink.color).toBe('#805700')
    expect(CLERK_APPEARANCE_AUTH.elements.dividerText).toMatchObject({
      color: '#67584c',
      opacity: 1,
    })
  })

  it('removes uppercase labels and letter spacing from auth controls', () => {
    for (const element of ['formButtonPrimary', 'formFieldLabel', 'dividerText']) {
      expect(CLERK_APPEARANCE_AUTH.elements[element]).not.toHaveProperty('textTransform')
      expect(CLERK_APPEARANCE_AUTH.elements[element]).not.toHaveProperty('letterSpacing')
    }
  })
})
