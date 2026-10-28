// TS/TSX 주석 제거 (typescript 프린터, removeComments). 사용: node scripts/strip-comments.mjs <src 디렉터리>
import fs from 'node:fs'; import path from 'node:path'; import ts from 'typescript'
const root = path.resolve(process.argv[2]); let n = 0
const walk = (d) => { for (const e of fs.readdirSync(d, { withFileTypes: true })) { const p = path.join(d, e.name); if (e.isDirectory()) { if (!['node_modules', 'dist', '.git', 'public'].includes(e.name)) walk(p) } else if (/\.(ts|tsx|mjs)$/.test(e.name)) { const src = fs.readFileSync(p, 'utf8'); const kind = e.name.endsWith('x') ? ts.ScriptKind.TSX : e.name.endsWith('.mjs') ? ts.ScriptKind.JS : ts.ScriptKind.TS; const sf = ts.createSourceFile(p, src, ts.ScriptTarget.Latest, true, kind); const out = ts.createPrinter({ removeComments: true, newLine: ts.NewLineKind.LineFeed }).printFile(sf); if (out !== src) { fs.writeFileSync(p, out); n++ } } } }
walk(root); console.log(`stripped ${n} files`)
