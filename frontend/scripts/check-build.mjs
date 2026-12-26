// Fails if the production build contains review pages, inline code, source maps or key material.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const FORBIDDEN = [
  ['review page', /Design review: everything|sample@example\.com/],
  ['Anthropic key', /sk-ant-[\w-]{8,}/],
  ['private key', /-----BEGIN [A-Z ]*PRIVATE KEY-----/],
  ['JWT', /eyJ[\w-]{10,}\.eyJ[\w-]{10,}\./],
];

const files = readdirSync('dist', { recursive: true, withFileTypes: true })
  .filter((f) => f.isFile())
  .map((f) => join(f.parentPath, f.name));
const problems = files.filter((f) => f.endsWith('.map')).map((f) => `${f}: source map`);
for (const file of files.filter((f) => /\.(js|css|html|svg)$/.test(f))) {
  const text = readFileSync(file, 'utf8');
  for (const [name, pattern] of FORBIDDEN)
    if (pattern.test(text)) problems.push(`${file}: ${name}`);
}
const html = readFileSync('dist/index.html', 'utf8');
if (/<script(?![^>]*\ssrc=)|<style|\sstyle=|\son\w+=/i.test(html)) {
  problems.push('dist/index.html: inline script or style');
}
if (!files.some((f) => f.endsWith('.js'))) problems.push('no build found');
if (problems.length) {
  console.error(problems.join('\n'));
  process.exit(1);
}
console.log(`Build checked: ${files.length} files`);
