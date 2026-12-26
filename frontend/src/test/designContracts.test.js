import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

const readSource = (relativePath) => readFileSync(new URL(relativePath, import.meta.url), 'utf8')

describe('deslop UI contracts', () => {
  it('keeps the auth and tutorial styles free from ALL CAPS and left-border accents', () => {
    const indexCss = readSource('../index.css')
    const guidedFormCss = readSource('../styles/guided-form.css')
    const tutorialCss = readSource('../styles/tutorial.css')

    for (const css of [indexCss, guidedFormCss, tutorialCss]) {
      expect(css).not.toMatch(/text-transform:\s*uppercase/i)
    }
    expect(indexCss).not.toMatch(/border-left:\s*\d+px solid/i)
    expect(tutorialCss).not.toMatch(/border-left:/i)
    expect(indexCss).not.toMatch(/rgba\(29,\s*68,\s*58/i)
    expect(indexCss).not.toMatch(/\.zen-auth-(?:brand-geo|form-side-geo|divider|stats)|\.luxury-noise/)
    expect(guidedFormCss).not.toContain('guided-form-shell__visual')
  })

  it('keeps tutorial colors on the canonical Cronos tokens', () => {
    const tutorialCss = readSource('../styles/tutorial.css')

    expect(tutorialCss).not.toMatch(/#[0-9a-f]{3,8}\b/i)
    expect(tutorialCss).not.toMatch(/0 24px 70px/)
    expect(tutorialCss).toContain('scrollbar-width: thin')
    expect(tutorialCss).toContain('var(--cronos-accent-text)')
    expect(tutorialCss).toContain('var(--cronos-ink-muted)')
  })

  it('removes decorative contact effects without touching other marketing pages', () => {
    const componentsCss = readSource('../features/marketing/styles/marketing.components.css')
    const pagesCss = readSource('../features/marketing/styles/marketing.pages.css')

    expect(componentsCss).not.toContain('.cronos-questionnaire::before')
    expect(componentsCss).not.toContain('0 28px 70px')
    expect(componentsCss).not.toMatch(/cronos-questionnaire__options button:hover[^{]*\{[^}]*translateX/)
    expect(pagesCss).not.toContain('.cronos-contact-page::before')
    expect(pagesCss).not.toContain('.cronos-contact-page__graphic')
    expect(pagesCss).not.toContain('@keyframes cronos-bars')
  })
})
