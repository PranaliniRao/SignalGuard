// Zero-dependency frontend test runner.
// Bundles every tests/**/*.test.ts(x) with esbuild (already installed as a Vite dependency),
// then runs the output with Node's built-in test runner. Components are rendered to static
// HTML with react-dom/server, so no DOM / extra packages are required.
import { build } from 'esbuild'
import { spawnSync } from 'node:child_process'
import { mkdirSync, readdirSync, rmSync, statSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const testsDir = join(root, 'tests')
// Inside node_modules so Node resolves react, framer-motion, ... from frontend/node_modules.
const outDir = join(root, 'node_modules', '.cache', 'frontend-tests')

function collect(dir) {
  return readdirSync(dir).flatMap(name => {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) return collect(path)
    return /\.test\.tsx?$/.test(name) ? [path] : []
  })
}

rmSync(outDir, { recursive: true, force: true })
mkdirSync(outDir, { recursive: true })

const entries = collect(testsDir)
if (!entries.length) {
  console.error('No test files found in', testsDir)
  process.exit(1)
}

await build({
  entryPoints: entries,
  outdir: outDir,
  outExtension: { '.js': '.mjs' },
  bundle: true,
  packages: 'external',
  platform: 'node',
  format: 'esm',
  jsx: 'automatic',
  logLevel: 'warning',
})

const files = readdirSync(outDir).filter(f => f.endsWith('.mjs')).map(f => join(outDir, f))
const result = spawnSync(process.execPath, ['--test', ...files], { stdio: 'inherit', cwd: root })
process.exit(result.status ?? 1)
