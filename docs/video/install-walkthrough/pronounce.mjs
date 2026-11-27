// 发音桥：复用 demo-video-agent 插件的多音字词典（纯文本函数，不需要 ffmpeg）。
// 用法：node pronounce.mjs apply   <acts.json>   在 acts.json 每条 act 上补 spoken/ranges 字段
//       node pronounce.mjs restore <acts.json>   按 ranges 把 audio/<id>.vtt 里的替换字还原
import { readFileSync, writeFileSync, readdirSync, existsSync } from 'node:fs';
import { homedir, tmpdir } from 'node:os';
import { join, dirname, resolve } from 'node:path';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

function findPluginRoot() {
  const bases = [];
  if (process.env.DV_HOME) bases.push(process.env.DV_HOME);
  const home = homedir();
  for (const dir of ['.qoder', '.qoder-cn']) {
    const cache = join(home, dir, 'plugins', 'cache');
    if (!existsSync(cache)) continue;
    for (const mk of readdirSync(cache)) {
      const p = join(cache, mk, 'demo-video-agent');
      if (existsSync(p)) bases.push(p);
    }
  }
  const out = [];
  for (const b of bases) {
    if (existsSync(join(b, 'engine', 'lib', 'pronunciation.mjs'))) out.push(b);
    else if (existsSync(b)) {
      try {
        for (const v of readdirSync(b)) {
          const c = join(b, v);
          if (existsSync(join(c, 'engine', 'lib', 'pronunciation.mjs'))) out.push(c);
        }
      } catch {}
    }
  }
  out.sort();
  if (!out.length) throw new Error('找不到 demo-video-agent 插件的 pronunciation.mjs');
  return out[out.length - 1];
}

const root = findPluginRoot();
const mod = await import(pathToFileURL(join(root, 'engine', 'lib', 'pronunciation.mjs')).href);

const [cmd, file] = process.argv.slice(2);
const data = JSON.parse(readFileSync(resolve(file), 'utf8'));
const voice = data.voice || 'zh-CN-YunxiNeural';
const fixes = mod.compileFixes({ voice, defaultFixes: true });

if (cmd === 'apply') {
  for (const a of data.acts) {
    const r = mod.applyPronunciation(a.text, fixes);
    a.spoken = r.text;
    a.ranges = r.ranges;
  }
  writeFileSync(resolve(file), JSON.stringify(data, null, 2), 'utf8');
  console.log(`applied ${data.acts.length} acts via ${root}`);
} else if (cmd === 'restore') {
  const audioDir = join(dirname(resolve(file)), '..', 'audio');
  let n = 0;
  for (const a of data.acts) {
    if (!a.ranges || !a.ranges.length) continue;
    const p = join(audioDir, `${a.id}.vtt`);
    if (!existsSync(p)) { console.error(`缺 ${p}`); continue; }
    const raw = readFileSync(p, 'utf8').replace(/\r\n/g, '\n');
    const out = mod.restoreVtt(raw, a.spoken, a.ranges);
    if (out !== raw) { writeFileSync(p, out, 'utf8'); n++; }
  }
  console.log(`vtt restored: ${n} 幕`);
} else {
  console.error('usage: node pronounce.mjs apply|restore <acts.json>');
  process.exit(2);
}
