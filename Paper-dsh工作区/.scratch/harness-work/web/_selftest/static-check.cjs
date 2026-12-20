/* 静态自检：语法/ESM 解析、DOM id 闭合、label for、外部资源、CSS/HTML 结构。
 * 运行：node _selftest/static-check.cjs
 */
const fs = require('fs')
const path = require('path')
const { execFileSync } = require('child_process')
const os = require('os')

const WEB = path.resolve(__dirname, '..')
const html = fs.readFileSync(path.join(WEB, 'index.html'), 'utf8')
const css = fs.readFileSync(path.join(WEB, 'styles.css'), 'utf8')
const js = fs.readFileSync(path.join(WEB, 'harness.js'), 'utf8')
let failed = 0
const check = (cond, label, extra) => {
  console.log((cond ? 'PASS ' : 'FAIL ') + label + (extra !== undefined && !cond ? ' | ' + JSON.stringify(extra) : ''))
  if (!cond) failed++
}

/* 1) ESM 语法：复制为 .mjs 后 node --check */
const tmp = path.join(os.tmpdir(), `harness-static-check-${process.pid}.mjs`)
fs.writeFileSync(tmp, js)
try { execFileSync(process.execPath, ['--check', tmp], { stdio: 'pipe' }); check(true, 'node --check（ESM）通过') }
catch (e) { check(false, 'node --check（ESM）失败', String(e.stderr || e.message)) }
finally { try { fs.unlinkSync(tmp) } catch {} }

/* 2) DOM id 检查 */
const htmlIds = [...html.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1])
const idSet = new Set(htmlIds)
const dup = [...new Set(htmlIds.filter((x, i) => htmlIds.indexOf(x) !== i))]
check(dup.length === 0, `index.html 无重复 id（共 ${htmlIds.length} 个）`, dup)
const used = new Set()
for (const m of js.matchAll(/\$id\((?:'|")([A-Za-z0-9_]+)(?:'|")\)/g)) used.add(m[1])
for (const m of js.matchAll(/getElementById\((?:'|")([A-Za-z0-9_]+)(?:'|")\)/g)) used.add(m[1])
for (const m of js.matchAll(/['"](h[A-Z][A-Za-z0-9_]*)['"]/g)) used.add(m[1])
for (let i = 0; i < 6; i++) { used.add('hJoint' + i); used.add('hJointVal' + i) }
used.delete('hJoint'); used.delete('hJointVal') // 动态前缀
const missing = [...used].filter((id) => !idSet.has(id)).sort()
check(missing.length === 0, `harness.js 引用的 ${used.size} 个 h* id 均存在于 index.html`, missing)
// 仅通过 data-harness-msg 选择器使用的两个消息容器
for (const id of ['hMsg', 'hUrdfMsg']) check(idSet.has(id) && new RegExp(`id="${id}"[^>]*data-harness-msg`).test(html), `${id} 存在且带 data-harness-msg`)

/* 3) label for 目标与页面其他 id 引用 */
const fors = [...html.matchAll(/<label[^>]*\bfor="([^"]+)"/g)].map((m) => m[1])
const badFor = fors.filter((f) => !idSet.has(f))
check(badFor.length === 0, 'label for 均指向存在的 id', badFor)

/* 4) 无外部网络资源引用 */
for (const [name, text] of [['index.html', html], ['styles.css', css], ['harness.js', js]]) {
  const ext = [...text.matchAll(/https?:\/\/[^\s"'<>)]+|\/\/cdn[^\s"'<>)]+|url\(\s*["']?https?:/g)].map((m) => m[0])
  check(ext.length === 0, `${name} 无外部资源引用`, ext)
}
// harness.js 只使用同源 /api 相对路径
const fetchPaths = [...js.matchAll(/['"`](\/api\/[^'"`?]*)/g)].map((m) => m[1])
check(fetchPaths.every((p) => p.startsWith('/api/')), 'harness.js 的 API 均为同源 /api/ 相对路径', fetchPaths)

/* 5) 追加 CSS 不影响原有 CSS（前缀保留） */
const refCss = fs.readFileSync('/home/nepenthe/zmf/Paper/paper_ws/src/robonine-local-ui/web/styles.css', 'utf8')
check(css.startsWith(refCss), 'styles.css 为原文件完整副本 + 追加 harness 样式')
const refHtml = fs.readFileSync('/home/nepenthe/zmf/Paper/paper_ws/src/robonine-local-ui/web/index.html', 'utf8')
let restored = html.replace('  <button data-view="harness">机械臂 Harness</button>\n', '')
const a = restored.indexOf('  <!-- 机械臂 Harness -->')
const b = restored.indexOf('  <!-- 日志 -->')
restored = restored.slice(0, a) + restored.slice(b)
restored = restored.replace('<script type="module" src="/app.js"></script>\n<script type="module" src="/harness.js"></script>', '<script type="module" src="/app.js"></script>')
check(restored === refHtml, 'index.html 为原文件完整副本 + 新增标签/视图/脚本（其余逐字节一致）')

/* 6) CSS 括号配平 & HTML 标签嵌套 */
const c = css.replace(/\/\*[\s\S]*?\*\//g, '')
let depth = 0, neg = 0
for (const ch of c) { if (ch === '{') depth++; else if (ch === '}') { depth--; if (depth < 0) neg++ } }
check(depth === 0 && neg === 0, 'styles.css 括号配平', { depth, neg })
const VOID = new Set(['area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'])
const stack = []
const nestingErr = []
const re = /<\/?([a-zA-Z][a-zA-Z0-9-]*)(?:\s[^>]*)?>/g
let m, inScript = false
while ((m = re.exec(html))) {
  const raw = m[0], tag = m[1].toLowerCase()
  if (tag === 'script') { if (raw.startsWith('</')) inScript = false; else inScript = true; continue }
  if (inScript || VOID.has(tag) || raw.endsWith('/>')) continue
  if (raw.startsWith('</')) {
    if (stack.length && stack[stack.length - 1] === tag) stack.pop()
    else nestingErr.push(`unexpected </${tag}> at ${m.index}`)
  } else stack.push(tag)
}
check(stack.length === 0 && nestingErr.length === 0, 'index.html 标签嵌套闭合', { unclosed: stack, errors: nestingErr.slice(0, 5) })

/* 7) 关键内容存在性 */
for (const needle of ['id="view-harness"', 'data-view="harness"', '<script type="module" src="/harness.js"></script>', 'id="hCamGrid"', 'id="hChatMessages"']) {
  check(html.includes(needle), `index.html 包含 ${needle}`)
}
for (const fn of ['showHarness', 'hideHarness', 'onTabsClick', 'ensureViewer', 'syncTargetFromActual', 'doMove', 'doCommand', 'sendChat', 'addCamera', 'removeCamera']) {
  check(new RegExp(`(?:async )?function ${fn}\\(`).test(js), `harness.js 包含函数 ${fn}()`)
}
check(!/import\s+.*from\s+['"](?!\.\/viewer\.js)/.test(js), 'harness.js 仅 import ./viewer.js（无第三方模块）')

console.log(`\n静态自检：${failed === 0 ? '全部通过' : failed + ' 项失败'}`)
process.exit(failed ? 1 : 0)
