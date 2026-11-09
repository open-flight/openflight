import { expect, test, type Page } from '@playwright/test';
import { gotoApp, KIOSK_VIEWPORTS } from './helpers';
const identity = { tester_id: 'checkpoint-tester', run_id: 'checkpoint-run', owner_id: 'retained-owner' };
const report = {
  ...identity,
  checkpoint_id: 'pilot',
  summary: 'Pilot replay: partial evidence; useful contact coverage unknown.',
  counts: { captures: 3, self_triggered: 1, accepted: 0 },
  sections: [
    {
      label: 'IWR slots and decisions',
      status: 'partial',
      detail: 'Slot clocks retained; sample association remains unknown.',
    },
    {
      label: 'OPS sample window and GPIO',
      status: 'partial',
      detail: 'PI command and GPIO host observations retained; device idle and ADC mapping remain unknown.',
    },
    {
      label: 'Camera frames and exposures',
      status: 'supported',
      detail: 'Timestamp, exposure and gap records retained. Structural evidence only.',
    },
    {
      label: 'Contact and head support',
      status: 'refused',
      detail: 'No independently bound contact interval; useful pre-contact head observations are not established.',
    },
    { label: 'Flight support', status: 'unknown', detail: 'No supported post-contact flight track.' },
  ],
  needed_actions: [
    'Inspect missing contact support before another swing.',
    'Keep original camera timestamps and exposure records.',
    'Independent geometry and impact truth remain required.',
  ],
};
type State = Record<string, unknown>;
async function fixture(
  page: Page,
  world: { status: State; outage: boolean; capturePosts: number; posts: { url: string; body: State }[] }
) {
  await page.route('**/api/free-play', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        phase: 'recording',
        native_sync_enabled: true,
        ...identity,
        paused: world.status.controls_locked ? { cause: 'checkpoint' } : null,
      },
    })
  );
  await page.route('**/api/native-sync', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        phase: 'next',
        phase_token: world.status.phase_token,
        manual_available: true,
        paused: world.status.controls_locked,
        message: 'Idle; choose a fresh capture.',
      },
    })
  );
  await page.route('**/api/native-sync/next', async (route) => {
    world.capturePosts++;
    world.status = { ...world.status, phase_token: 'after-attempt' };
    await route.fulfill({ json: { accepted: true } });
  });
  await page.route('**/api/free-play/checkpoint**', async (route) => {
    if (route.request().method() === 'POST') {
      const url = new URL(route.request().url()).pathname;
      world.posts.push({ url, body: route.request().postDataJSON() });
      world.status = {
        ...world.status,
        ...(url.endsWith('/resume')
          ? {
              phase: 'paused',
              paused: false,
              phase_token: 'resumed',
              checkpoint_available: true,
              resume_available: false,
              controls_locked: false,
            }
          : {
              phase: 'snapshotting',
              stop_available: false,
              phase_token: 'saving',
              checkpoint_available: false,
              controls_locked: true,
              paused: true,
              report: undefined,
              checkpoint_id:
                world.posts.filter((item) => !item.url.endsWith('/resume')).length === 1 ? 'pilot' : 'pilot-2',
            }),
      };
    }
    await route.fulfill({ status: world.outage ? 503 : 200, json: world.status });
  });
  await gotoApp(page, '/?from=tester');
}
for (const viewport of KIOSK_VIEWPORTS) {
  test.describe(`native checkpoint ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, hasTouch: true });
    test('checkpoint report supports tap and drag; same-owner resume requires a fresh Prepare', async ({ page }) => {
      const world = {
        status: {
          ...identity,
          phase: 'idle',
          phase_token: 'idle',
          checkpoint_id: 'pilot',
          checkpoint_available: true,
          controls_locked: false,
          resume_available: false,
        } as State,
        outage: false,
        capturePosts: 0,
        posts: [] as { url: string; body: State }[],
      };
      await fixture(page, world);
      let downloads = 0;
      page.on('download', () => {
        downloads += 1;
      });
      const start = page.getByRole('button', { name: 'Create session checkpoint' });
      await expect(start).toBeEnabled();
      const box = (await start.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
      await page.screenshot({ path: test.info().outputPath('checkpoint-kiosk.png') });
      await start.tap();
      const dialog = page.getByRole('dialog', { name: 'Native session checkpoint' });
      await expect(dialog).toContainText('Checkpoint: snapshotting');
      await expect(page.getByRole('button', { name: 'Stop & package', exact: true })).toBeDisabled();
      await expect(page.getByRole('button', { name: 'Area empty; prepare next attempt' })).toBeDisabled();
      await expect(dialog.getByRole('button', { name: 'Resume session' })).toBeDisabled();
      expect(world.posts).toHaveLength(1);
      expect(world.posts[0].body).toMatchObject({ ...identity, phase_token: 'idle', action: 'create' });
      expect(world.posts[0].body.request_id).toMatch(/^[\da-f-]{36}$/);
      world.status = {
        ...world.status,
        phase: 'replaying',
        phase_token: 'replaying',
        snapshot_sealed: true,
        stop_available: true,
      };
      await expect(dialog).toContainText('Checkpoint: replaying');
      await expect(dialog).toContainText('Immutable snapshot sealed');
      await dialog.getByRole('button', { name: 'Back to shots' }).tap();
      await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeDisabled();
      await page.getByRole('button', { name: 'View checkpoint report' }).tap();
      const scope = new URLSearchParams({ ...identity, checkpoint_id: 'pilot' });
      world.status = {
        ...world.status,
        phase: 'paused',
        phase_token: 'report',
        resume_available: true,
        report,
        artifacts: {
          snapshot: `/api/free-play/checkpoint/artifact/snapshot.zip?${scope}`,
          report: `/api/free-play/checkpoint/artifact/report.json?${scope}`,
        },
      };
      await expect(dialog).toContainText('Captures: 3 | Self-triggered: 1 | Accepted shots: 0');
      await expect(dialog).toContainText('Structural support is not physical synchronization');
      expect(downloads).toBe(0);
      const snapshotLink = dialog.getByRole('link', { name: 'Save snapshot' });
      await expect(snapshotLink).toHaveAttribute(
        'href',
        new RegExp(`/api/free-play/checkpoint/artifact/snapshot\\.zip\\?${scope.toString()}`)
      );
      expect((await snapshotLink.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      await expect(dialog.getByRole('link', { name: 'Save report' })).toBeVisible();
      const details = dialog.locator('details');
      await details.locator('summary').tap();
      await expect(details).toHaveAttribute('open', '');
      await expect(details).toContainText('OPS sample window and GPIO: partial');
      const scroller = dialog.locator('.native-checkpoint__body');
      const scrollBox = (await scroller.boundingBox())!;
      await page.mouse.move(scrollBox.x + scrollBox.width / 2, scrollBox.y + scrollBox.height - 20);
      await page.mouse.down();
      await page.mouse.move(scrollBox.x + scrollBox.width / 2, scrollBox.y + 20, { steps: 12 });
      await page.mouse.up();
      expect(await scroller.evaluate((node) => node.scrollTop)).toBeGreaterThan(0);
      await expect(details).toHaveAttribute('open', '');
      await page.screenshot({ path: test.info().outputPath('checkpoint-report.png') });
      const resume = dialog.getByRole('button', { name: 'Resume session' });
      const resumeBox = (await resume.boundingBox())!;
      expect(resumeBox.height).toBeGreaterThanOrEqual(44);
      expect(resumeBox.y + resumeBox.height).toBeLessThanOrEqual(viewport.height);
      await resume.tap();
      await expect(dialog).toContainText('Prepare a fresh capture');
      expect(world.posts).toHaveLength(2);
      expect(world.posts[1].body).toEqual({ ...identity, phase_token: 'report' });
      expect(world.capturePosts).toBe(0);
      await dialog.getByRole('button', { name: 'Back to shots' }).tap();
      const prepare = page.getByRole('button', { name: 'Area empty; prepare next attempt' });
      await expect(prepare).toBeEnabled();
      await prepare.tap();
      expect(world.capturePosts).toBe(1);
      await page.getByRole('button', { name: 'View checkpoint report' }).tap();
      await expect(dialog.getByRole('button', { name: 'Save new checkpoint' })).toBeEnabled();
      for (const button of [
        dialog.getByRole('button', { name: 'Save new checkpoint' }),
        dialog.getByRole('button', { name: 'Resume session' }),
      ]) {
        const bounds = (await button.boundingBox())!;
        expect(bounds.x).toBeGreaterThanOrEqual(0);
        expect(bounds.x + bounds.width).toBeLessThanOrEqual(viewport.width);
        expect(bounds.y + bounds.height).toBeLessThanOrEqual(viewport.height);
      }
      await dialog.getByRole('button', { name: 'Save new checkpoint' }).tap();
      await expect(dialog).toContainText('Checkpoint: snapshotting');
      expect(world.posts).toHaveLength(3);
      expect(world.posts[2].body).toMatchObject({ ...identity, phase_token: 'after-attempt' });
      expect(world.posts[2].body.request_id).not.toBe(world.posts[0].body.request_id);
      await expect(dialog).not.toContainText(report.summary);
      expect(world.capturePosts).toBe(1);
    });
    test('worker failure, wrong report and outage keep resume and capture disabled', async ({ page }) => {
      const world = {
        status: {
          ...identity,
          phase: 'failed',
          phase_token: 'failed',
          stop_available: true,
          checkpoint_id: 'pilot',
          controls_locked: true,
          resume_available: false,
          checkpoint_available: false,
          snapshot_sealed: true,
          error: 'Replay worker failed; snapshot retained for inspection.',
        } as State,
        outage: false,
        capturePosts: 0,
        posts: [] as { url: string; body: State }[],
      };
      await fixture(page, world);
      await page.getByRole('button', { name: 'View checkpoint report' }).tap();
      const dialog = page.getByRole('dialog');
      await expect(dialog).toContainText('Replay worker failed');
      await expect(page.getByRole('button', { name: 'Stop & package', exact: true })).toBeEnabled();
      const resume = dialog.getByRole('button', { name: 'Resume session' });
      await expect(resume).toBeDisabled();
      world.status = {
        ...world.status,
        phase: 'paused',
        phase_token: 'mismatch',
        resume_available: true,
        report: { ...report, run_id: 'other-run', summary: 'Wrong report must not be shown' },
      };
      await expect(dialog).toContainText('Report identity mismatch');
      await expect(dialog).not.toContainText('Wrong report must not be shown');
      await expect(resume).toBeDisabled();
      world.outage = true;
      await expect(dialog).toContainText('Checkpoint status unavailable');
      await expect(page.getByRole('button', { name: 'Stop & package', exact: true })).toBeDisabled();
      await expect(page.getByRole('button', { name: 'Area empty; prepare next attempt' })).toBeDisabled();
      expect(world.posts).toHaveLength(0);
      await page.screenshot({ path: test.info().outputPath('checkpoint-failure.png') });
      let stops = 0;
      await page.route('**/api/free-play', async (route) => {
        if (route.request().method() === 'POST') {
          expect(route.request().postDataJSON()).toEqual({ action: 'stop' });
          stops += 1;
          return route.fulfill({
            status: 409,
            json: { error: 'Stop request received by fixture; no device owner exists.' },
          });
        }
        await route.fulfill({
          json: {
            enabled: true,
            phase: 'recording',
            native_sync_enabled: true,
            ...identity,
            paused: { cause: 'checkpoint' },
          },
        });
      });
      world.outage = false;
      world.status = {
        ...world.status,
        report: undefined,
        phase_token: 'failed-stop',
        phase: 'failed',
        resume_available: false,
        stop_available: true,
      };
      const stop = page.getByRole('button', { name: 'Stop & package', exact: true });
      await expect(stop).toBeEnabled();
      expect(stops).toBe(0);
      await dialog.getByRole('button', { name: 'Back to shots' }).tap();
      await stop.tap();
      await expect.poll(() => stops).toBe(1);
      expect(world.posts).toHaveLength(0);
    });
  });
}
