import { expect } from '@playwright/test'
import { goTo } from './clerk-helpers.js'

export async function setPublicLink(page, { tab, toggleLabel, endpoint, enabled }) {
  await goTo(page, '/config')
  await page.getByRole('tab', { name: tab, exact: true }).click()
  const toggle = page.getByRole('checkbox', { name: toggleLabel })
  if ((await toggle.isChecked()) !== enabled) {
    const saved = page.waitForResponse((response) => (
      new URL(response.url()).pathname === endpoint
      && response.request().method() === 'PUT'
    ))
    await toggle.click()
    expect((await saved).status()).toBe(200)
  }
  await expect(toggle).toBeChecked({ checked: enabled })
}

export async function publicLinkFor(page, linkPath) {
  return (await page.locator('code').filter({ hasText: linkPath }).innerText()).trim()
}
