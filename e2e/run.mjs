// Recorded end-to-end run against the production Clasrum web app.
//
//   node run.mjs desktop
//   node run.mjs mobile
//
// Captures:
//   - Playwright video (page-only, full flow)
//   - tutor audio from the PulseAudio null sink (mixed into the final MP4)
//   - console/page errors and failed HTTP requests
//   - screenshots at every milestone + the accessibility semantics on failure
//
// The microphone is a synthetic speech WAV fed through Chromium's fake audio
// capture, so the tutor hears a real utterance without a physical device.

import { chromium } from 'playwright';
import fs from 'node:fs';
import path from 'node:path';
import { spawn, execFileSync } from 'node:child_process';
import { loadEnv, CHROME, enableSemantics, waitForHome } from './lib.mjs';

const MODE = process.argv[2] === 'mobile' ? 'mobile' : 'desktop';
const env = loadEnv();
const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
const RUN_DIR = path.join('artifacts', `${stamp}-${MODE}`);
const VIDEO_DIR = path.join(RUN_DIR, 'video');
const SHOTS_DIR = path.join(RUN_DIR, 'shots');
const FRAMES_DIR = path.join(RUN_DIR, 'frames');
for (const dir of [VIDEO_DIR, SHOTS_DIR, FRAMES_DIR]) fs.mkdirSync(dir, { recursive: true });

const SPEECH_WAV = MODE === 'mobile'
  ? '/tmp/opencode/student_speech_mobile.wav'
  : '/tmp/opencode/student_speech.wav';

const isMobile = MODE === 'mobile';
const VIEWPORT = isMobile ? { width: 844, height: 390 } : { width: 1440, height: 900 };
const TOPIC = isMobile ? 'What is 1/2 + 1/3?' : 'Adding fractions: one half plus one third';
const CATEGORY_SUBJECT = 'Mathematics';

const logLines = [];
const consoleErrors = [];
const pageErrors = [];
const httpErrors = [];
const requestFailures = [];
const timeline = [];

function log(...args) {
  const line = args.map(a => (typeof a === 'string' ? a : JSON.stringify(a))).join(' ');
  console.log(line);
  logLines.push(line);
}

function mark(name) {
  timeline.push({ name, t: Date.now() });
  log(`[timeline] ${name}`);
}

async function shot(page, name) {
  mark(`shot:${name}`);
  await page.screenshot({ path: path.join(SHOTS_DIR, `${name}.png`) }).catch(() => {});
}

async function dumpSemantics(page, name) {
  const text = await page.evaluate(
    () => `${document.querySelector('flt-semantics-host')?.innerText ?? ''}\n---\n${
      Array.from(document.querySelectorAll('[role],[aria-label]'))
        .map(e => `${e.getAttribute('role') ?? e.tagName}:${e.getAttribute('aria-label') ?? ''}:${(e.textContent ?? '').slice(0, 40)}`)
        .join('\n')}`,
  ).catch(() => '');
  fs.writeFileSync(path.join(RUN_DIR, `semantics-${name}.txt`), text);
  return text;
}

// Tap/click the exact semantics node. Flutter keeps the semantics tree in sync
// with the visible viewport, so scroll the canvas when the node is not around.
async function tap(page, locator, { label = 'target', tries = 8 } = {}) {
  for (let i = 0; i < tries; i++) {
    if (await locator.count()) {
      const el = locator.first();
      const box = await el.boundingBox().catch(() => null);
      if (box && box.y >= 0 && box.y + box.height <= VIEWPORT.height + 2) {
        try {
          await el.click({ timeout: 5000 });
          return true;
        } catch (e) {
          // Flutter can tear the semantics node down while the click is being
          // dispatched (e.g. starting a lesson), so Playwright times out even
          // though the tap landed. The next state wait decides what happened.
          log(`[tap] click timed out (${label}); continuing: ${String(e).split('\n')[0]}`);
          return true;
        }
      }
    }
    await page.mouse.move(VIEWPORT.width / 2, VIEWPORT.height / 2);
    await page.mouse.wheel(0, 350);
    await page.waitForTimeout(600);
  }
  return false;
}

async function typeIntoField(page, selector, text) {
  const field = page.locator(selector).last();
  await field.click();
  await page.keyboard.type(text, { delay: 30 });
  await page.waitForTimeout(400);
}

async function selectDropdown(page, currentLabel, wantedLabel) {
  await page.getByText(currentLabel, { exact: true }).first().click();
  await page.waitForTimeout(900);
  const items = page.getByRole('menuitem');
  const labels = await items.evaluateAll(els => els.map(e => e.getAttribute('aria-label')));
  log(`[dropdown] "${currentLabel}" options:`, labels.join(' | '));
  const target = wantedLabel && labels.includes(wantedLabel) ? wantedLabel : labels[0];
  await page.getByRole('menuitem', { name: target, exact: true }).first().click();
  await page.waitForTimeout(900);
  return target;
}

async function drawStroke(page, points) {
  if (isMobile) {
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Input.dispatchTouchEvent', {
      type: 'touchStart',
      touchPoints: [{ x: points[0].x, y: points[0].y }],
    });
    for (const p of points.slice(1)) {
      await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: p.x, y: p.y }] });
      await page.waitForTimeout(16);
    }
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  } else {
    await page.mouse.move(points[0].x, points[0].y);
    await page.mouse.down();
    for (const p of points.slice(1)) {
      await page.mouse.move(p.x, p.y);
      await page.waitForTimeout(16);
    }
    await page.mouse.up();
  }
}

const browser = await chromium.launch({
  headless: true,
  executablePath: CHROME,
  ignoreDefaultArgs: ['--mute-audio'],
  args: [
    '--no-sandbox',
    '--autoplay-policy=no-user-gesture-required',
    '--use-fake-ui-for-media-stream',
    '--use-fake-device-for-media-stream',
    `--use-file-for-fake-audio-capture=${SPEECH_WAV}`,
  ],
});

// Audio capture of everything the browser plays (the tutor's voice).
const audioPath = path.join(RUN_DIR, 'tutor_audio.wav');
const recorder = spawn('parec', ['-d', 'clasrum_sink.monitor', '--file-format=wav', audioPath], {
  env: { ...process.env, PULSE_SERVER: 'unix:/run/pulse/native' },
  stdio: 'ignore',
});
const audioStart = Date.now();

const context = await browser.newContext({
  viewport: VIEWPORT,
  isMobile,
  hasTouch: isMobile,
  deviceScaleFactor: isMobile ? 2 : 1,
  permissions: ['microphone'],
  storageState: path.resolve('.auth/state.json'),
  recordVideo: { dir: VIDEO_DIR, size: VIEWPORT },
});
const page = await context.newPage();
const videoStart = Date.now();
mark('video start');

const consoleLog = [];
page.on('console', m => {
  consoleLog.push({ type: m.type(), text: m.text() });
  if (m.type() === 'error') {
    consoleErrors.push(m.text());
    log('[console.error]', m.text().slice(0, 240));
  }
});
const wsFrames = [];
page.on('websocket', ws => {
  const push = (dir, frame) => {
    const payload = typeof frame.payload === 'string' ? frame.payload : frame.payload.toString('utf8');
    if (!payload.includes('board.')) return;
    wsFrames.push({ dir, payload: payload.slice(0, 4000) });
  };
  ws.on('framesent', f => {
    if (typeof f.payload !== 'string') {
      binaryFramesSent++;
      binaryBytesSent += f.payload.length ?? 0;
      return;
    }
    push('sent', f);
  });
  ws.on('framereceived', f => push('recv', f));
});
let binaryFramesSent = 0;
let binaryBytesSent = 0;
page.on('pageerror', e => {
  const stack = (e?.stack ?? String(e)).slice(0, 1200);
  pageErrors.push({ t: Date.now() - videoStart, stack });
  if (pageErrors.length <= 3 || pageErrors.length % 250 === 0) {
    log('[pageerror]', stack.split('\n').slice(0, 3).join(' | '));
  }
});
page.on('response', r => {
  if (r.status() >= 400 && !r.url().includes('pollinations')) {
    httpErrors.push({ status: r.status(), url: r.url() });
    log('[http]', r.status(), r.url().slice(0, 180));
  }
});
page.on('requestfailed', r => {
  const u = r.url();
  if (u.includes('pollinations')) return;
  requestFailures.push({ url: u, error: r.failure()?.errorText });
  log('[requestfailed]', u.slice(0, 180), r.failure()?.errorText);
});

let failure = null;
let lessonStarted = false;
try {
  await page.goto(env.E2E_BASE_URL, { waitUntil: 'load', timeout: 60000 });
  await page.waitForTimeout(4000);
  await enableSemantics(page);
  await waitForHome(page);
  mark('home ready');
  await shot(page, '01-home');

  // --- topic -------------------------------------------------------------
  await typeIntoField(page, 'textarea[aria-label="e.g. Introduction to Differentiation"]', TOPIC);
  await shot(page, '02-topic-typed');
  await page.getByRole('button', { name: 'Start', exact: true }).click();
  await page.waitForTimeout(2500);
  mark('setup sheet');
  await page.getByText(CATEGORY_SUBJECT, { exact: true }).first()
    .waitFor({ timeout: 30000 }).catch(() => {});
  await shot(page, '03-setup');

  // --- categories (subject / methodology / objective) --------------------
  await selectDropdown(page, CATEGORY_SUBJECT, CATEGORY_SUBJECT);
  const methodologyField = page.locator('flt-semantics').filter({ hasText: /^Step-by-step calculations$/ }).first();
  const methodologyLabel = await methodologyField.innerText().catch(() => 'Step-by-step calculations');
  await selectDropdown(page, methodologyLabel.trim(), null);
  if (isMobile) {
    // Exercise the objective + solution mode path on the rotated run.
    await selectDropdown(page, 'Learn a topic', 'Solve a particular question');
  } else {
    await selectDropdown(page, 'Learn a topic', 'Learn a topic');
  }
  await shot(page, '04-categories-selected');
  await dumpSemantics(page, 'categories');

  // --- into the board ----------------------------------------------------
  const startLearning = page.getByRole('button', { name: 'Start Learning', exact: true });
  if (!(await tap(page, startLearning, { label: 'Start Learning' }))) {
    throw new Error('Start Learning button not reachable');
  }
  lessonStarted = true;
  mark('lesson start requested');

  const enableMic = page.getByRole('button', { name: 'Enable microphone' });
  await enableMic.first().waitFor({ timeout: 120000 });
  mark('connected');
  await shot(page, '05-connected');
  await enableMic.first().click();
  mark('microphone enabled');
  await page.waitForTimeout(2500);
  await shot(page, '06-mic-enabled');

  // --- draw on the board -------------------------------------------------
  await page.getByRole('button', { name: 'Pen', exact: true }).first().click();
  await page.waitForTimeout(400);
  const y = Math.round(VIEWPORT.height * 0.42);
  const xs = isMobile ? 180 : 420;
  await drawStroke(page, Array.from({ length: 26 }, (_, i) => ({
    x: xs + i * 8,
    y: y + Math.round(Math.sin(i / 4) * 26),
  })));
  mark('pen stroke');
  await page.waitForTimeout(1500);
  await shot(page, '07-pen-stroke');
  await page.waitForTimeout(2000);
  await shot(page, '07b-pen-stroke-plus-3s');
  await page.waitForTimeout(8000);
  await shot(page, '07c-pen-stroke-plus-11s');

  // write a short note with the text tool
  await page.getByRole('button', { name: 'Text', exact: true }).first().click();
  await page.waitForTimeout(400);
  // A single tap now places the text (the screen handles onTapUp for the
  // text tool; a drag never needed to be interpreted as handwriting).
  const textAt = {
    x: Math.round(VIEWPORT.width * 0.45),
    y: Math.round(VIEWPORT.height * 0.55),
  };
  if (isMobile) {
    await page.touchscreen.tap(textAt.x, textAt.y);
  } else {
    await page.mouse.click(textAt.x, textAt.y);
  }
  await page.waitForTimeout(1200);
  if (await page.getByText('Add text').count()) {
    // The dialog's TextField is autofocused; type straight into it.
    await page.keyboard.type('1/2 + 1/3 = 2/5?', { delay: 30 });
    await shot(page, '08-text-dialog');
    await page.getByRole('button', { name: 'Add', exact: true }).click();
    mark('text annotation');
  } else {
    log('[warn] text dialog did not appear');
    await dumpSemantics(page, 'text-dialog-missing');
  }
  await page.waitForTimeout(2500);
  await shot(page, '09-after-annotations');
  const afterAnnotations = await dumpSemantics(page, 'after-annotations');
  if (afterAnnotations.includes('invalid student operation')) {
    log('[ISSUE] student operation was rejected by the backend');
  }

  // --- let the tutor speak, then react to our utterance -------------------
  mark('waiting for speech window');
  await page.waitForTimeout(16000);
  await shot(page, '10-tutor-teaching');
  await page.waitForTimeout(22000);
  await shot(page, '11-after-speech');

  // --- exit --------------------------------------------------------------
  const exit = page.getByRole('button', { name: /Exit classroom|Close/i }).first();
  if (await tap(page, exit, { label: 'Exit classroom' })) {
    await page.waitForTimeout(1200);
    await dumpSemantics(page, 'exit-dialog');
    const confirm = page.getByRole('button', { name: /^(End|Exit|Leave|Yes|OK|End lesson)/i }).first();
    if (await confirm.count()) await confirm.click().catch(() => {});
    else await page.keyboard.press('Escape');
    mark('lesson exit');
  }
  await page.waitForTimeout(2500);
  await shot(page, '12-final');
} catch (e) {
  failure = String(e?.stack ?? e);
  log('[FAILURE]', failure.slice(0, 600));
  await dumpSemantics(page, 'failure');
  await shot(page, 'failure');
} finally {
  await context.close();
  await browser.close();
  recorder.kill('SIGTERM');
  await new Promise(r => setTimeout(r, 1200));

  // find the recorded webm (context.close flushes it)
  const webm = fs.readdirSync(VIDEO_DIR).find(f => f.endsWith('.webm'));
  const finalMp4 = path.join(RUN_DIR, 'session.mp4');
  let muxed = false;
  if (webm) {
    const audioOffset = Math.max(0, (videoStart - audioStart) / 1000);
    try {
      execFileSync('ffmpeg', [
        '-y', '-loglevel', 'error',
        '-i', path.join(VIDEO_DIR, webm),
        '-ss', String(audioOffset.toFixed(2)), '-i', audioPath,
        '-map', '0:v:0', '-map', '1:a:0',
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '23',
        '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k',
        '-shortest', finalMp4,
      ], { stdio: 'inherit' });
      muxed = true;
    } catch (e) {
      log('[mux] ffmpeg failed:', String(e).slice(0, 300));
    }
  }

  const summary = {
    mode: MODE,
    viewport: VIEWPORT,
    topic: TOPIC,
    startedAt: new Date(Number(timeline[0]?.t ?? Date.now())).toISOString(),
    durationSec: Math.round((Date.now() - Number(timeline[0]?.t ?? Date.now())) / 1000),
    failure,
    lessonStarted,
    video: webm ? path.join(VIDEO_DIR, webm) : null,
    muxedVideo: muxed ? finalMp4 : null,
    audio: audioPath,
    consoleErrors,
    pageErrors: pageErrors.slice(0, 200),
    pageErrorCount: pageErrors.length,
    binaryFramesSent,
    binaryBytesSent,
    httpErrors,
    requestFailures,
    consoleLog,
    timeline: timeline.map(t => ({ name: t.name, sec: +((t.t - timeline[0].t) / 1000).toFixed(1) })),
    log: logLines,
  };
  fs.writeFileSync(path.join(RUN_DIR, 'summary.json'), JSON.stringify(summary, null, 2));
  fs.writeFileSync(path.join(RUN_DIR, 'ws-frames.log'), wsFrames.map(f => `--- ${f.dir} ---\n${f.payload}`).join('\n'));
  log(`DONE ${RUN_DIR}${failure ? ' (with failure)' : ''}`);
}
