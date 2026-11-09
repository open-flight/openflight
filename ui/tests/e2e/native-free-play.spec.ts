import { expect, test } from '@playwright/test';
import { gotoApp, KIOSK_VIEWPORTS, simulateShot, withControlSocket } from './helpers';
import { fulfillJson, mockConfirmedPlacementBox, mockSetupDone, RECORDING, useTester } from './testerHelpers';

for (const viewport of KIOSK_VIEWPORTS) {
  test.describe(`native free play ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, hasTouch: true });
    test('normal kiosk prepares native capture and keeps live tiles visible', async ({ page }) => {
      let phase = 'next';
      const requests: object[] = [];
      await page.route('**/api/free-play', (route) =>
        route.fulfill({
          json: {
            enabled: true,
            phase: 'recording',
            native_sync_enabled: true,
          },
        })
      );
      await page.route('**/api/native-sync', (route) =>
        route.fulfill({
          json: {
            enabled: true,
            phase,
            phase_token: 'owned-attempt',
            trigger_policy: { label: 'Hybrid confirmation (OPS retention)' },
            message:
              phase === 'next'
                ? 'Remove the ball, leave the hitting area empty, then prepare the next attempt.'
                : 'Armed: make one swing.',
          },
        })
      );
      await page.route('**/api/native-sync/next', async (route) => {
        requests.push(route.request().postDataJSON());
        phase = 'armed';
        await route.fulfill({ json: { accepted: true } });
      });
      await withControlSocket(async (socket) => {
        await simulateShot(socket);
      });
      await gotoApp(page, '/?from=tester');
      await page.evaluate(async () => {
        const path = '/src/stores/useSystemStore.ts';
        const { useSystemStore } = await import(path);
        useSystemStore
          .getState()
          .setReadyLight({ state: 'green', cause: 'Ready for a swing', word: 'SWING', swing: null, time_left_s: null });
      });
      const prepare = page.getByRole('button', { name: 'Area empty; prepare next attempt' });
      await expect(prepare).toBeVisible();
      await expect
        .poll(() =>
          page
            .locator('.native-sync > span')
            .first()
            .evaluate((node) => node.scrollHeight <= node.clientHeight + 1)
        )
        .toBe(true);
      expect((await page.locator('.session-status').boundingBox())!.height).toBeLessThanOrEqual(
        viewport.height > 520 ? 96.5 : 60.5
      );
      for (const button of [prepare, page.getByRole('button', { name: 'Stop & package', exact: true })]) {
        const box = (await button.boundingBox())!;
        expect(box.height).toBeGreaterThanOrEqual(44);
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      }
      await page.screenshot({ path: test.info().outputPath('native-kiosk-next.png') });
      await prepare.tap();
      await expect(
        page.getByText('Hybrid confirmation (OPS retention): Armed: make one swing.', { exact: true })
      ).toBeVisible();
      expect(requests).toEqual([{ phase_token: 'owned-attempt' }]);
      await expect(prepare).toHaveCount(0);
      await expect(page.locator('.live-panel__grid .metric-card')).toHaveCount(10);
      for (const tile of await page.locator('.live-panel__grid .metric-card').all()) {
        const box = (await tile.boundingBox())!;
        expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
      }
      await page.screenshot({ path: test.info().outputPath('native-kiosk-armed.png') });
    });

    test('normal tester page shows phase-bound RAM confirmation', async ({ page }) => {
      await useTester(page);
      await mockConfirmedPlacementBox(page);
      const requests: object[] = [];
      let stopped = false;
      await page.route('**/api/tester/free-play/native-sync', (route) =>
        route.fulfill({
          json: {
            configured: true,
            trigger_policies: [
              {
                id: 'independent',
                label: 'Independent native detectors',
                available: true,
                reason: 'Each radar retains independently.',
              },
              {
                id: 'ops_led',
                label: 'OPS-led (IWR association only)',
                available: true,
                reason: 'OPS cannot initiate IWR capture.',
              },
              {
                id: 'hybrid',
                label: 'Hybrid confirmation (OPS retention)',
                available: true,
                reason: 'Retain promptly; confirm by clock/coverage.',
              },
              {
                id: 'iwr_led',
                label: 'IWR-led (recommended experiment)',
                available: false,
                reason: 'IWR notification exceeds OPS prehistory.',
              },
              {
                id: 'common_hardware',
                label: 'Common hardware trigger',
                available: false,
                reason: 'No verified common wiring.',
              },
            ],
            enabled: true,
            phase: stopped ? 'stopped' : 'reset',
            phase_token: stopped ? 'final-identity' : 'reset-identity',
            message: 'Press RESET once, wait at least one second, then confirm.',
            normal_boot_restore_needed: true,
            resources_released: stopped,
            restore_instructions: 'Restore normal IWR boot after stopping.',
          },
        })
      );
      await page.route('**/api/tester/free-play/native-sync/command', async (route) => {
        requests.push(route.request().postDataJSON());
        await route.fulfill({ json: { accepted: true } });
      });
      await page.goto('/tester.html');
      await expect(page.locator('#native-free-play-choice')).toBeVisible();
      await expect(page.locator('#native-free-play-message')).toContainText('Press RESET once');
      await expect(page.locator('#native-free-play-restored')).toBeHidden();
      await expect(page.locator('#native-free-play')).toHaveValue('');
      await expect(page.locator('#native-free-play option[value="sound"]')).toHaveCount(0);
      await expect(page.locator('#native-free-play option[value="iwr_led"]')).toBeDisabled();
      await expect(page.locator('#native-free-play option[value="common_hardware"]')).toBeDisabled();
      await page.locator('#native-free-play').selectOption('ops_led');
      await expect(page.locator('#trigger-policy-reason')).toContainText('OPS cannot initiate IWR capture.');
      await page.waitForTimeout(1100);
      await expect(page.locator('#native-free-play')).toHaveValue('ops_led');
      await page.locator('#native-free-play-confirm').tap();
      expect(requests).toEqual([{ command: 'reset_pressed', phase_token: 'reset-identity' }]);
      stopped = true;
      await expect(page.locator('#native-free-play-message')).toContainText('Restore normal IWR boot');
      await page.locator('#native-free-play-restored').tap();
      expect(requests[1]).toEqual({ command: 'restored', phase_token: 'final-identity' });
      await page.screenshot({ path: test.info().outputPath('native-tester-reset.png') });
    });

    test('selected policy reaches Start and stays locked during recording', async ({ page }) => {
      await useTester(page);
      const world: { freePlay: object } = { freePlay: { enabled: false } };
      await mockSetupDone(page, world);
      await page.route('**/api/tester/free-play/native-sync', (route) =>
        fulfillJson(route, {
          configured: true,
          enabled: false,
          trigger_policies: [
            {
              id: 'hybrid',
              label: 'Hybrid confirmation (OPS retention)',
              available: true,
              reason: 'Retain before confirmation.',
            },
          ],
        })
      );
      const starts: Record<string, unknown>[] = [];
      await page.route('**/api/tester/run', async (route) => {
        starts.push(route.request().postDataJSON());
        world.freePlay = RECORDING;
        await fulfillJson(route, { free_play: RECORDING, job: { state: 'running', action: 'free_play' } }, 202);
      });
      await page.goto('/tester.html');
      await page.locator('#free-play-resolution button[data-resolution="arm5"]').tap();
      await page.locator('#first-club button[data-club="7-iron"]').tap();
      await page.locator('#native-free-play').selectOption('hybrid');
      await page.locator('#step-free-play').tap();
      await expect.poll(() => starts.length).toBe(1);
      expect(starts[0]).toMatchObject({ action: 'free_play', trigger_policy: 'hybrid' });
      await expect(page.locator('#native-free-play')).toBeDisabled();
    });

    test('IWR master sends its chosen OPS split; other routes send none', async ({ page }) => {
      await useTester(page);
      const world: { freePlay: object } = { freePlay: { enabled: false } };
      await mockSetupDone(page, world);
      await page.route('**/api/tester/free-play/native-sync', (route) =>
        fulfillJson(route, {
          configured: true,
          enabled: false,
          trigger_policies: [
            { id: 'ops_led', label: 'OPS master (IWR self-detects)', available: true, reason: 'OPS first.' },
            { id: 'iwr_led', label: 'IWR master', available: true, reason: 'IWR notice requests OPS.' },
          ],
        })
      );
      const starts: Record<string, unknown>[] = [];
      await page.route('**/api/tester/run', async (route) => {
        starts.push(route.request().postDataJSON());
        world.freePlay = RECORDING;
        await fulfillJson(route, { free_play: RECORDING, job: { state: 'running', action: 'free_play' } }, 202);
      });
      await page.goto('/tester.html');
      await page.locator('#free-play-resolution button[data-resolution="arm5"]').tap();
      await page.locator('#first-club button[data-club="7-iron"]').tap();
      await page.locator('#native-free-play').selectOption('ops_led');
      await expect(page.locator('#ops-split')).toBeHidden();
      await page.locator('#native-free-play').selectOption('iwr_led');
      await expect(page.locator('#ops-split')).toBeVisible();
      await expect(page.locator('#ops-split')).toHaveValue('16');
      await page.locator('#ops-split').selectOption('12');
      await page.locator('#step-free-play').tap();
      await expect.poll(() => starts.length).toBe(1);
      expect(starts[0]).toMatchObject({ trigger_policy: 'iwr_led', ops_pre_trigger_segments: 12 });
      await expect(page.locator('#ops-split')).toBeDisabled();
    });

    test('Start without a chosen trigger architecture sends nothing', async ({ page }) => {
      await useTester(page);
      const world: { freePlay: object } = { freePlay: { enabled: false } };
      await mockSetupDone(page, world);
      await page.route('**/api/tester/free-play/native-sync', (route) =>
        fulfillJson(route, {
          configured: true,
          enabled: false,
          trigger_policies: [
            { id: 'ops_led', label: 'OPS master (IWR self-detects)', available: true, reason: 'OPS first.' },
          ],
        })
      );
      const starts: unknown[] = [];
      await page.route('**/api/tester/run', async (route) => {
        starts.push(route.request().postDataJSON());
        await fulfillJson(route, { free_play: RECORDING, job: { state: 'running', action: 'free_play' } }, 202);
      });
      await page.goto('/tester.html');
      await page.locator('#free-play-resolution button[data-resolution="arm5"]').tap();
      await page.locator('#first-club button[data-club="7-iron"]').tap();
      await expect(page.locator('#native-free-play')).toHaveValue('');
      await page.locator('#step-free-play').tap();
      await expect(page.locator('#free-play-status')).toContainText('Choose a trigger architecture');
      expect(starts).toEqual([]);
    });
  });
}

for (const viewport of KIOSK_VIEWPORTS) {
  test.describe(`manual diagnostic ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, hasTouch: true });
    test('normal shot screen sends a single diagnostic and revokes stale status authority', async ({ page }) => {
      let token = 'manual-1';
      let outage = false;
      const requests: object[] = [];
      await page.route('**/api/free-play', (route) =>
        route.fulfill({ json: { enabled: true, phase: 'recording', native_sync_enabled: true } })
      );
      await page.route('**/api/native-sync', (route) =>
        route.fulfill({
          status: outage ? 503 : 200,
          json: {
            enabled: true,
            phase: 'next',
            phase_token: token,
            manual_available: true,
            trigger_policy: { label: 'Hybrid confirmation (OPS retention)' },
            message: 'Remove the ball, leave the hitting area empty, then choose a capture.',
          },
        })
      );
      await page.route('**/api/native-sync/manual', async (route) => {
        requests.push(route.request().postDataJSON());
        await route.fulfill({ json: { accepted: true } });
      });
      await gotoApp(page, '/?from=tester');
      await page.evaluate(async () => {
        const path = '/src/stores/useSystemStore.ts';
        const { useSystemStore } = await import(path);
        useSystemStore
          .getState()
          .setReadyLight({ state: 'green', cause: 'Ready for a swing', word: 'SWING', swing: null, time_left_s: null });
      });
      const manual = page.getByRole('button', { name: 'No-swing diagnostic capture; self-trigger disabled' });
      const prepare = page.getByRole('button', { name: 'Area empty; prepare next attempt' });
      await expect(manual).toBeVisible();
      await expect(page.locator('.ready-light')).toBeHidden();
      await expect
        .poll(() =>
          page
            .locator('.native-sync > span')
            .first()
            .evaluate((node) => node.scrollHeight <= node.clientHeight + 1)
        )
        .toBe(true);
      for (const button of [manual, prepare]) {
        const box = (await button.boundingBox())!;
        expect(box.height).toBeGreaterThanOrEqual(44);
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
        expect(await button.evaluate((node) => node.scrollHeight <= node.clientHeight + 1)).toBe(true);
      }
      await page.screenshot({ path: test.info().outputPath('manual-idle.png') });
      await page.evaluate(async () => {
        const path = '/src/stores/useSystemStore.ts';
        const { useSystemStore } = await import(path);
        useSystemStore.getState().setReadyLight({
          state: 'red',
          cause: 'Camera unavailable; inspect the unit',
          word: 'NOT READY',
          swing: null,
          time_left_s: null,
        });
      });
      await expect(page.locator('.native-sync [role=alert]')).toContainText(
        'Not ready: Camera unavailable; inspect the unit'
      );
      expect(
        await page.locator('.native-sync [role=alert]').evaluate((node) => node.scrollHeight <= node.clientHeight + 1)
      ).toBe(true);
      await page.screenshot({ path: test.info().outputPath('manual-fault.png') });
      await page.evaluate(async () => {
        const path = '/src/stores/useSystemStore.ts';
        const { useSystemStore } = await import(path);
        useSystemStore.getState().setReadyLight(null);
      });
      await manual.tap();
      await expect(manual).toBeDisabled();
      await expect(prepare).toBeDisabled();
      await page.waitForTimeout(1200);
      expect(requests).toEqual([{ phase_token: 'manual-1' }]);
      token = 'manual-2';
      await expect(manual).toBeEnabled();
      outage = true;
      await expect(manual).toBeDisabled();
      await expect(page.getByText('Native status unavailable; waiting for fresh status.')).toBeVisible();
      await page.screenshot({ path: test.info().outputPath('manual-kiosk-outage.png') });
    });
    test('tester exposes phase-bound diagnostic and never retries a consumed token', async ({ page }) => {
      await useTester(page);
      await mockConfirmedPlacementBox(page);
      let token = 'tester-1';
      let paused = false;
      const requests: object[] = [];
      await page.route('**/api/tester/free-play/native-sync', (route) =>
        route.fulfill({
          json: {
            enabled: true,
            phase: 'next',
            phase_token: token,
            manual_available: true,
            paused,
            message: 'Idle; no swing required.',
          },
        })
      );
      await page.route('**/api/tester/free-play/native-sync/command', async (route) => {
        requests.push(route.request().postDataJSON());
        await route.fulfill({ json: { accepted: true } });
      });
      await page.goto('/tester.html');
      const manual = page.locator('#native-free-play-manual');
      await expect(manual).toBeVisible();
      await page.screenshot({ path: test.info().outputPath('manual-idle.png') });
      await manual.tap();
      await expect(manual).toBeDisabled();
      await expect(page.locator('#native-free-play-confirm')).toBeDisabled();
      await page.waitForTimeout(1100);
      expect(requests).toEqual([{ command: 'manual', phase_token: 'tester-1' }]);
      paused = true;
      token = 'tester-2';
      await expect(manual).toBeDisabled();
      paused = false;
      await expect(manual).toBeEnabled();
      expect(requests).toHaveLength(1);
      await page.screenshot({ path: test.info().outputPath('manual-tester-idle.png') });
    });
  });
}
