// Deterministic frame renderer for docs/marketing/motion-preview.html.
// Renders any frame from t (like an AE comp), captures 25fps x 30s stills,
// then encodes mingbai-30s-motion-preview.mp4 with the synthesized beat.
// Usage: node render_marketing_preview.mjs [out.mp4]
import { chromium } from 'playwright';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { CHROME } from './lib.mjs';

const ROOT = '/opt/clasrum';
const HTML = path.join(ROOT, 'docs/marketing/motion-preview.html');
const WAV = path.join(ROOT, 'docs/marketing/mingbai-30s-beat.wav');
const OUT = process.argv[2] || path.join(ROOT, 'docs/marketing/mingbai-30s-motion-preview.mp4');
const FRAMES = '/tmp/opencode/marketing-frames';
const FPS = 25, DUR = 30;
fs.mkdirSync(FRAMES, { recursive: true });

const browser = await chromium.launch({ headless: true, executablePath: CHROME, args: ['--no-sandbox'] });
const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
await page.goto('file://' + HTML, { waitUntil: 'networkidle', timeout: 60000 }).catch(() => {});
await page.waitForTimeout(1800); // fonts
const total = FPS * DUR;
for (let i = 0; i < total; i++) {
  const t = i / FPS;
  await page.evaluate((tt) => window.__setTime(tt), t);
  await page.screenshot({ path: path.join(FRAMES, `f${String(i).padStart(4, '0')}.png`) });
  if (i % 100 === 0) console.log(`frame ${i}/${total}`);
}
await browser.close();
console.log('frames done');

if (!fs.existsSync(WAV)) {
  const b = spawnSync('python3', [path.join(ROOT, 'docs/marketing/make_beat.py'), WAV], { encoding: 'utf8' });
  if (b.status !== 0) { console.error(b.stdout, b.stderr); process.exit(1); }
}
const r = spawnSync('ffmpeg', ['-y', '-loglevel', 'error',
  '-framerate', String(FPS), '-i', path.join(FRAMES, 'f%04d.png'),
  '-i', WAV,
  '-c:v', 'libx264', '-preset', 'medium', '-crf', '19', '-pix_fmt', 'yuv420p',
  '-c:a', 'aac', '-b:a', '160k', '-shortest', '-movflags', '+faststart', OUT], { encoding: 'utf8' });
if (r.status !== 0) { console.error(r.stderr); process.exit(1); }
console.log('FINAL:', OUT);
