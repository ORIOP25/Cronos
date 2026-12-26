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

  it('aligns the desktop page header and organization selector with the sidebar brand row', () => {
    const appShellCss = readSource('../styles/app-shell.css')
    const appComponentsCss = readSource('../styles/app-components.css')

    expect(appShellCss).toMatch(/\.app-main\s*\{[^}]*padding:\s*24px 32px 32px;/)
    expect(appShellCss).toMatch(/@media \(min-width: 992px\)\s*\{[\s\S]*?\.app-main__org\s*\{[^}]*top:\s*24px;/)
    expect(appComponentsCss).toMatch(/@media \(min-width: 992px\)\s*\{[\s\S]*?\.page-header__copy\s*\{[^}]*min-height:\s*44px;/)
  })

  it('tints planned and future week-grid cards by subject without a left-border accent', () => {
    const indexCss = readSource('../index.css')
    const weekGridCss = readSource('../styles/week-grid.css')

    expect(indexCss).toMatch(/\.zen-state-planned\s*\{[^}]*--state-bg:\s*color-mix\(in srgb, var\(--slot-color/)
    expect(weekGridCss).not.toMatch(/border-left/)
    expect(weekGridCss).toMatch(/\.week-grid__card\s*\{[^}]*background:\s*var\(--state-bg,\s*color-mix\(in srgb, var\(--slot-color/)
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
