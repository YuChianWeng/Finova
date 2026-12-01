import { createHash } from 'node:crypto';
import { readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';

// Generate the private worker's entire static allowlist at build time, never at runtime.
const root = 'dist-ios-pwa';
const manifestPath = join(root, 'manifest.webmanifest');
const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
Object.assign(manifest, { id: '/finance/', start_url: '/finance/?source=pwa' });
writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n');
const out = ['index.html', 'manifest.webmanifest', 'apple-touch-icon.png', 'favicon-64.png',
  ...manifest.icons.map(({ src }) => src.replace(/^\/finance\//, '')),
  ...readdirSync(join(root, 'assets')).sort().map((name) => {
    if (!/^[\w-]+\.(?:js|css|png)$/.test(name)) throw new Error('Unexpected shell asset');
    return `assets/${name}`;
  })];
const list = Object.fromEntries(out.map((file) => [`/finance/${file}`, `sha256-${createHash('sha256').update(readFileSync(join(root, file))).digest('base64')}`]));
const template = readFileSync('scripts/ios-static-worker.js', 'utf8');
const version = createHash('sha256').update(JSON.stringify(list)).update(template).digest('hex');
writeFileSync(join(root, 'sw.js'), `const SHELL_CACHE = "finova-ios-shell-${version}";\nconst FILES = ${JSON.stringify(list, null, 2)};\n${template}`);
