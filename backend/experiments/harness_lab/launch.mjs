// 官方发布包；隔离数据目录并仅从合成工作区启动。
import { spawn } from 'node:child_process'
import { constants } from 'node:fs'
import { copyFile, mkdir, writeFile } from 'node:fs/promises'
import { dirname, delimiter, join } from 'node:path'
import { fileURLToPath } from 'node:url'

if (process.versions.node !== '24.24.0') {
  throw new Error('本实验锁定 Node 24.24.0；请先切换到 .node-version 指定的版本。')
}

const root = dirname(fileURLToPath(import.meta.url))
const runtime = join(root, '.runtime')
const documentsDirectory = join(root, 'workspace')
const workspace = join(documentsDirectory, 'deepseek-harness', 'default-workspace')
for (const path of [workspace, join(runtime, 'home'), join(runtime, 'agents')]) {
  await mkdir(path, { recursive: true })
}

// Web首次初始化工作区按Documents配置解析，不能只依赖进程cwd。
// https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/api/workspace-controller/README.md
const overlay = join(runtime, 'workspace.patch.yml')
await writeFile(overlay, [
  '- id: workspace-controller',
  '  name: "@deepseek-ai/dsh-api-workspace-controller"',
  '  config:',
  `    documentsDirectory: ${JSON.stringify(documentsDirectory)}`,
  '',
].join('\n'))
try {
  await copyFile(join(root, '../fixtures/readonly_tools_v1.json'),
    join(workspace, 'readonly_tools_v1.json'), constants.COPYFILE_EXCL)
} catch (error) {
  if (error.code !== 'EEXIST') throw error
}

const supplied = process.argv.slice(2)
const args = supplied.length
  ? (supplied[0] === 'web' ? ['--profile', 'web', ...supplied.slice(1)] : supplied)
  : ['--profile', 'web', '--no-open', '--host', '127.0.0.1', '--port', '13080']
const child = spawn(process.execPath, [join(root, 'node_modules/@deepseek-ai/dsh/lib/bin.js'), '--patch', overlay, ...args], {
  cwd: workspace,
  env: {
    ...process.env,
    PATH: dirname(process.execPath) + delimiter + (process.env.PATH ?? ''),
    DSH_HOME: join(runtime, 'home'),
    DSH_AGENTS_HOME: join(runtime, 'agents'),
  },
  stdio: 'inherit',
})
for (const signal of ['SIGINT', 'SIGTERM']) {
  process.on(signal, () => child.kill(signal))
}
child.on('error', error => {
  console.error(error.message)
  process.exitCode = 1
})
child.on('exit', code => {
  process.exitCode = code ?? 1
})
