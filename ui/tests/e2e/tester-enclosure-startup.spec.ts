import { expect, test, type Page } from '@playwright/test';
import { DEFAULT_TESTER, fulfillJson, mockSetupDone, useTester as selectTester } from './testerHelpers';

test.use({ hasTouch: true });

type State = Record<string, unknown>;

const idle = (): State => ({
  configured: true,
  active: false,
  phase: 'idle',
  phase_token: 'idle-token',
  can_load: true,
  can_reassemble: false,
  can_restore: false,
  setup_required: true,
  normal_boot_restore_needed: false,
  resources_released: true,
  message: 'Load while the switches are accessible.',
});

async function prepare(page: Page, state: { current: State }, posts: State[], refuse = false) {
  await selectTester(page);
  await mockSetupDone(page, { freePlay: { enabled: false } });
  await page.route('**/api/tester/enclosure-startup**', async (route) => {
    if (route.request().method() === 'GET') return fulfillJson(route, state.current);
    const body = route.request().postDataJSON();
    posts.push(body);
    if (refuse && posts.length === 1) {
      state.current = { ...idle(), can_load: false, phase: 'reset', phase_token: 'new-reset' };
      return fulfillJson(route, { error: 'The phase changed; check the current instruction.' }, 409);
    }
    const next: Record<string, State> = {
      load: { phase: 'switches', phase_token: 'switch-token', message: 'Set the RAM-boot switches. Do not RESET yet.' },
      switches_set: {
        phase: 'reset',
        phase_token: 'reset-token',
        message: 'Press RESET once and wait at least one second.',
      },
      reset_pressed: { phase: 'loading', phase_token: 'loading-token', message: 'Loading and checking the firmware.' },
      reassembled: {
        phase: 'setup',
        phase_token: 'setup-token',
        message: 'Check the unit in its final position.',
        setup_required: true,
      },
      restored: idle(),
    };
    state.current = { ...idle(), can_load: false, active: true, ...next[body.action] };
    return fulfillJson(route, state.current, 202);
  });
  await page.goto('/tester.html?screen=unit');
}

for (const viewport of [
  { width: 1024, height: 600 },
  { width: 800, height: 480 },
  { width: 800, height: 400 },
]) {
  test(`load before assembly requires each explicit confirmation at ${viewport.width}x${viewport.height}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    const state = { current: idle() },
      posts: State[] = [];
    await prepare(page, state, posts);
    const panel = page.locator('#enclosure-startup');
    await expect(panel).toBeVisible();
    const load = page.getByRole('button', { name: 'Load firmware', exact: true });
    await load.scrollIntoViewIfNeeded();
    expect((await load.boundingBox())!.height).toBeGreaterThanOrEqual(44);
    await load.tap();
    await page.getByRole('button', { name: 'Switches set; RESET not pressed', exact: true }).tap();
    await page.getByRole('button', { name: 'RESET pressed; waited at least one second', exact: true }).tap();
    await expect(page.locator('#enclosure-startup-phase')).toHaveText('Loading firmware');
    await expect(page.locator('#enclosure-reassembled')).toBeHidden();
    expect(posts.map((body) => body.action)).toEqual(['load', 'switches_set', 'reset_pressed']);
    state.current = {
      ...state.current,
      phase: 'reassemble',
      phase_token: 'mount-token',
      can_reassemble: true,
      normal_boot_restore_needed: true,
      message: 'Reassemble and position the unit, with every cable connected.',
    };
    const mounted = page.getByRole('button', { name: 'Reassembled and positioned', exact: true });
    await expect(mounted).toBeVisible();
    await expect(page.locator('#enclosure-restored')).toBeHidden();
    await mounted.scrollIntoViewIfNeeded();
    await expect(page.locator('#enclosure-startup-message')).toBeInViewport({ ratio: 1 });
    expect(await panel.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true);
    await page.screenshot({ path: test.info().outputPath(`reassemble-${viewport.width}x${viewport.height}.png`) });
    await mounted.tap();
    await expect(page.locator('#enclosure-startup-phase')).toHaveText('Fresh setup required');
    await expect(page.locator('#enclosure-startup-setup')).toContainText('Check the unit');
    expect(posts).toEqual([
      { tester_id: DEFAULT_TESTER, action: 'load', phase_token: 'idle-token' },
      { tester_id: DEFAULT_TESTER, action: 'switches_set', phase_token: 'switch-token' },
      { tester_id: DEFAULT_TESTER, action: 'reset_pressed', phase_token: 'reset-token' },
      { tester_id: DEFAULT_TESTER, action: 'reassembled', phase_token: 'mount-token' },
    ]);
  });
}

test('failed loads require released resources and explicit normal-boot restoration before retry', async ({ page }) => {
  const state = {
    current: {
      ...idle(),
      phase: 'failed',
      phase_token: 'failed-token',
      can_load: false,
      normal_boot_restore_needed: true,
      resources_released: false,
      can_restore: false,
      restore_instructions: 'Restore normal switches and reconnect the IWR USB before acknowledging.',
      error: 'Startup health check failed.',
    },
  };
  const posts: State[] = [];
  await prepare(page, state, posts);
  const restored = page.locator('#enclosure-restored');
  await expect(page.locator('#enclosure-startup-error')).toContainText('Startup health check failed');
  await expect(restored).toBeHidden();
  await expect(page.locator('#enclosure-load')).toBeHidden();
  state.current.resources_released = true;
  state.current.can_restore = true;
  await expect(restored).toBeEnabled();
  await restored.scrollIntoViewIfNeeded();
  await restored.tap();
  await expect(page.locator('#enclosure-load')).toBeEnabled();
  expect(posts).toEqual([{ tester_id: DEFAULT_TESTER, action: 'restored', phase_token: 'failed-token' }]);
});

test('a stale confirmation displays refusal and follows the new server token without retrying', async ({ page }) => {
  const state = { current: idle() },
    posts: State[] = [];
  await prepare(page, state, posts, true);
  await page.locator('#enclosure-load').scrollIntoViewIfNeeded();
  await page.locator('#enclosure-load').tap();
  await expect(page.locator('#enclosure-startup-error')).toContainText('The phase changed');
  const confirm = page.getByRole('button', { name: 'RESET pressed; waited at least one second', exact: true });
  await expect(confirm).toBeVisible();
  expect(posts).toHaveLength(1);
  await confirm.tap();
  expect(posts[1]).toEqual({ tester_id: DEFAULT_TESTER, action: 'reset_pressed', phase_token: 'new-reset' });
});

test('an unconfigured sound setup does not show firmware controls', async ({ page }) => {
  const state = { current: { configured: false } },
    posts: State[] = [];
  await prepare(page, state, posts);
  await expect(page.locator('#enclosure-startup')).toBeHidden();
  await expect(page.locator('#step-check')).toBeEnabled();
  expect(posts).toHaveLength(0);
});

test('status loss removes stale permissions and recovery clears the status error', async ({ page }) => {
  const state = { current: idle() },
    posts: State[] = [];
  await prepare(page, state, posts);
  await expect(page.locator('#enclosure-load')).toBeEnabled();
  let unavailable = true;
  await page.route('**/api/tester/enclosure-startup**', (route) =>
    unavailable
      ? fulfillJson(route, { error: 'Status temporarily unavailable.' }, 503)
      : fulfillJson(route, state.current)
  );
  await expect(page.locator('#enclosure-startup-phase')).toHaveText('Firmware status unavailable');
  await expect(page.locator('#enclosure-load')).toBeHidden();
  unavailable = false;
  await expect(page.locator('#enclosure-load')).toBeEnabled();
  await expect(page.locator('#enclosure-startup-error')).toBeHidden();
  expect(posts).toHaveLength(0);
});

test('unit-screen drag scrolls past Load without activating it, and a fresh tap still works', async ({ page }) => {
  await page.setViewportSize({ width: 800, height: 400 });
  const state = { current: idle() },
    posts: State[] = [];
  await prepare(page, state, posts);
  const load = page.locator('#enclosure-load');
  await load.scrollIntoViewIfNeeded();
  const box = (await load.boundingBox())!;
  const before = await page.evaluate(() => window.scrollY);
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2 - 100, { steps: 12 });
  await page.mouse.up();
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(before + 30);
  expect(posts).toHaveLength(0);
  await load.scrollIntoViewIfNeeded();
  await load.tap();
  await expect.poll(() => posts.length).toBe(1);
});
