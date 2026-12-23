import fs from 'node:fs';

export function loadEnv(path = '/opt/clasrum/.env.e2e') {
  return Object.fromEntries(
    fs.readFileSync(path, 'utf8').split(/\r?\n/).filter(Boolean).filter(l => !l.startsWith('#'))
      .map(l => { const i = l.indexOf('='); return [l.slice(0, i), l.slice(i + 1)]; }),
  );
}

export const CHROME = '/root/.cache/ms-playwright/chromium-1259/chrome-linux64/chrome';

export async function enableSemantics(page) {
  // The placeholder can be re-created by a Flutter rebuild, and the JS click
  // occasionally lands before the handler is wired: retry until the
  // semantics tree is actually populated.
  for (let attempt = 0; attempt < 12; attempt++) {
    const semCount = await page.evaluate(
      () => document.querySelectorAll('flt-semantics').length,
    ).catch(() => 0);
    if (semCount > 3) return;
    const placeholder = page.locator('flt-semantics-placeholder');
    const hasPlaceholder = await placeholder.count();
    console.log(`[semantics] attempt ${attempt}: nodes=${semCount} placeholder=${hasPlaceholder}`);
    if (hasPlaceholder) {
      await placeholder.first().evaluate(el => el.click()).catch(() => {});
    }
    await page.waitForTimeout(1200);
  }
  throw new Error('accessibility semantics did not turn on');
}

async function typeInto(page, selector, text, label) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const locator = page.locator(selector).last();
    await locator.click();
    await page.keyboard.type(text, { delay: 45 });
    await page.waitForTimeout(500);
    const ok = await page.evaluate(([lbl, val]) => {
      const fields = Array.from(document.querySelectorAll('input,textarea'));
      return fields.some(e => (e.getAttribute('aria-label') === lbl || e.type === 'password' || e.autocomplete === 'email') && e.value === val)
        || fields.some(e => e.value === val);
    }, [label === 'email' ? 'Email address' : 'Password', text]);
    if (ok) return;
    console.log(`[login] ${label} mismatch (attempt ${attempt + 1})`);
    for (let i = 0; i < text.length + 4; i++) await page.keyboard.press('Backspace');
  }
  throw new Error(`Could not type ${label} reliably`);
}

export async function login(page, email, password) {
  await enableSemantics(page);
  await typeInto(page, 'input[aria-label="Email address"]', email, 'email');
  await typeInto(page, 'input[aria-label="Password"]', password, 'password');
  await page.getByRole('button', { name: 'Continue', exact: true }).click();
  await page.waitForTimeout(8000);
}

export async function waitForHome(page) {
  await page.locator('textarea[aria-label="e.g. Introduction to Differentiation"]').last()
    .waitFor({ state: 'attached', timeout: 30000 });
}

export async function startLessonSetup(page, topic) {
  const topicInput = page.locator('textarea[aria-label="e.g. Introduction to Differentiation"]').last();
  await topicInput.click();
  await page.keyboard.type(topic, { delay: 25 });
  await page.waitForTimeout(400);
  await page.getByRole('button', { name: 'Start', exact: true }).click();
  await page.waitForTimeout(2500);
}
