import { expect, test } from '@playwright/test';
import { gotoApp, KIOSK_VIEWPORTS } from './helpers';

for (const viewport of [{ width: 640, height: 400 }, ...KIOSK_VIEWPORTS]) {
  test.describe(`Prepare retry ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, hasTouch: true });
    for (const outcome of ['refused', 'accepted', 'timeout', 'server-error', 'http-timeout', 'pending'] as const) {
      test(`Prepare ${outcome} preserves phase authority`, async ({ page }) => {
        let token = 'attempt-1';
        let pending = outcome === 'pending';
        let polls = 0;
        let requests = 0;
        let acceptedSetup = false;
        let releaseCommand!: () => void;
        const commandResponse = new Promise<void>((resolve) => {
          releaseCommand = resolve;
        });
        await page.route('**/api/normal-native/startup', (route) => {
          if (route.request().method() === 'POST') {
            expect(route.request().postDataJSON()).toEqual({ action: 'accept_setup', phase_token: 'setup-1' });
            acceptedSetup = true;
          }
          return route.fulfill({
            json: {
              enabled: outcome === 'refused' && requests > 0 && !acceptedSetup,
              phase: acceptedSetup ? 'ready' : 'setup',
              phase_token: 'setup-1',
              can_accept_setup: true,
            },
          });
        });
        await page.route('**/api/tester-page', (route) => route.fulfill({ json: { enabled: false } }));
        await page.route('**/api/free-play', (route) =>
          route.fulfill({ json: { enabled: true, phase: 'recording', native_sync_enabled: true } })
        );
        await page.route('**/api/native-sync', (route) => {
          polls++;
          return route.fulfill({
            json: {
              enabled: true,
              phase: 'next',
              phase_token: token,
              command_pending: pending,
              message: acceptedSetup ? 'Setup accepted; area empty.' : 'Area empty.',
            },
          });
        });
        await page.route('**/api/native-sync/next', async (route) => {
          requests++;
          if (outcome === 'timeout') return route.abort('timedout');
          if (outcome === 'server-error')
            return route.fulfill({ status: 500, json: { error: 'Unknown queue result' } });
          if (outcome === 'http-timeout')
            return route.fulfill({ status: 408, json: { error: 'Request timeout' } });
          if (outcome === 'refused' && !acceptedSetup)
            return route.fulfill({ status: 409, json: { error: 'Fresh setup acceptance required' } });
          if (outcome === 'accepted') await commandResponse;
          return route.fulfill({ status: 202, json: { accepted: true } });
        });
        await gotoApp(page, '/?from=tester');
        const prepare = page.getByRole('button', { name: 'Area empty; prepare next attempt' });
        await expect(prepare).toBeVisible();
        if (outcome === 'pending') {
          await expect(prepare).toBeDisabled();
          const before = polls;
          await expect.poll(() => polls).toBeGreaterThan(before);
          await expect(prepare).toBeDisabled();
          expect(requests).toBe(0);
          pending = false;
          token = 'attempt-2';
          await expect(prepare).toBeEnabled();
          await prepare.tap();
          await expect.poll(() => requests).toBe(1);
          return;
        }
        await prepare.tap();
        await expect.poll(() => requests).toBe(1);
        if (outcome === 'accepted') {
          const before = polls;
          await expect.poll(() => polls).toBeGreaterThan(before);
          const box = (await prepare.boundingBox())!;
          await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
          expect(requests).toBe(1);
          releaseCommand();
        }
        if (outcome === 'refused') {
          await expect(page.getByRole('alert')).toContainText('Fresh setup acceptance required');
          await page.getByRole('button', { name: 'Use measured setup and start session' }).tap();
          await expect(page.getByText('Setup accepted; area empty.', { exact: true })).toBeVisible();
          await expect(prepare).toBeEnabled();
          await prepare.tap();
          await expect.poll(() => requests).toBe(2);
        }
        await expect(prepare).toBeDisabled();
        await prepare.evaluate((button: HTMLButtonElement) => button.click());
        const before = polls;
        await expect.poll(() => polls).toBeGreaterThan(before + 1);
        await expect(prepare).toBeDisabled();
        expect(requests).toBe(outcome === 'refused' ? 2 : 1);
        token = 'attempt-2';
        await expect(prepare).toBeEnabled();
      });
    }
  });
}

test('a status request started before refusal cannot restore authority', async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 400 });
  let polls = 0;
  let requests = 0;
  let holdPoll = false;
  let staleStarted = false;
  let releaseStale!: () => void;
  let releaseFresh!: () => void;
  const stale = new Promise<void>((resolve) => {
    releaseStale = resolve;
  });
  const fresh = new Promise<void>((resolve) => {
    releaseFresh = resolve;
  });
  await page.route('**/api/normal-native/startup', (route) => route.fulfill({ json: { enabled: false } }));
  await page.route('**/api/tester-page', (route) => route.fulfill({ json: { enabled: false } }));
  await page.route('**/api/free-play', (route) =>
    route.fulfill({ json: { enabled: true, phase: 'recording', native_sync_enabled: true } })
  );
  await page.route('**/api/native-sync', async (route) => {
    polls++;
    const stalePoll = holdPoll && !staleStarted;
    const pending = holdPoll && staleStarted;
    if (stalePoll) {
      staleStarted = true;
      await stale;
    }
    if (pending) await fresh;
    await route.fulfill({
      json: {
        enabled: true,
        phase: 'next',
        phase_token: 'same',
        command_pending: pending,
        message: pending ? 'Already queued.' : 'Area empty.',
      },
    });
  });
  await page.route('**/api/native-sync/next', (route) => {
    requests++;
    return route.fulfill({ status: 409, json: { error: 'Refresh setup first' } });
  });
  await gotoApp(page, '/?from=tester');
  const prepare = page.getByRole('button', { name: 'Area empty; prepare next attempt' });
  await expect(prepare).toBeEnabled();
  holdPoll = true;
  await expect.poll(() => staleStarted).toBe(true);
  await prepare.click();
  await expect(page.getByRole('alert')).toContainText('Refresh setup first');
  releaseStale();
  const before = polls;
  await expect.poll(() => polls).toBeGreaterThan(before);
  await expect(page.getByText('Native status unavailable; waiting for fresh status.')).toBeVisible();
  await expect(prepare).toBeDisabled();
  releaseFresh();
  await expect(page.getByText('Already queued.', { exact: true })).toBeVisible();
  await expect(prepare).toBeDisabled();
  expect(requests).toBe(1);
});
