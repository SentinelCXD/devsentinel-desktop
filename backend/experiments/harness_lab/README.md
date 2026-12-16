# DeepSeek Harness · 环境预装

已安装并锁定发布包 `@deepseek-ai/dsh@0.3.0-rc.2`，使用 Node 24.24.0、pnpm 12.11.2。
本目录独立于后端Python与前端依赖；`pnpm-lock.yaml` 固定完整依赖图。
当前验证范围是CLI、Web启动、浏览器资源及默认工作区位置，没有运行模型或自定义插件。
预装验收已完成，账号已登录，界面选中 `DeepSeek-V4.1-Flash · High`。
最新复核见 [预装验收记录](evidence/preflight-accepted.json)；12/18可从本目录继续实验。

## 安装与启动

在具备Node 24.24.0的终端中，从本目录执行：

```bash
nvm use 24.24.0
PNPM_HOME="$PWD/.runtime/pnpm" pnpm install --frozen-lockfile --store-dir .pnpm-store --config.cacheDir=.pnpm-cache
PNPM_HOME="$PWD/.runtime/pnpm" pnpm web
```

首次安装需要访问官方npm registry；本目录 `.npmrc` 固定registry，不修改用户全局配置。
已缓存依赖时可在安装命令添加 `--offline`。本轮离线、冻结lockfile的安装已成功。
`pnpm-workspace.yaml` 只允许锁定版本的node-pty、koffi和官方spawn-helper初始化脚本，
明确不执行protobufjs的postinstall；没有整体关闭依赖构建检查。

`launch.mjs` 使用当前Node进程启动发布包，默认命令为：

```text
dsh --patch <实验生成的工作区配置> --profile web --no-open --host 127.0.0.1 --port 13080
```

控制台会打印含本地Host登录令牌的启动链接，请在本机浏览器使用该链接；不要把完整链接放进
版本库或公开报告。额外参数可传给启动器，例如：

```bash
node launch.mjs --version
node launch.mjs web --help
```

当前服务保持运行在 `http://127.0.0.1:13080/`，账号已登录；服务停止后，按上面的
`PNPM_HOME` 配置重新运行 `pnpm web`。已有服务运行时无需重复启动。
界面选中的模型尚未通过实际请求验证；账号与模型凭据保存在忽略的运行目录，不进入版本库。

## 12/18开工

1. 在浏览器打开当前Host；若服务已停止，按上面的启动命令运行，并使用新打印的本地登录链接。
2. 核对默认工作区为本实验目录下的 `workspace/deepseek-harness/default-workspace/`，其中已有共享的
   `readonly_tools_v1.json`；不要将DevSentinel主仓库切换为本次合成任务的工作区。
3. 在界面核对实际使用的模型与推理等级，先完成一条合成只读任务，保存模型和工具调用轨迹。
4. 再按专项计划实现最小只读插件，验证加载、参数、返回结果，以及非法参数未执行。

后两项是12/18的正式实验；本次预装完成到环境、Web及登录状态。

## 实际目录边界

| 内容 | 位置 |
|---|---|
| Harness数据、配置、会话与本地Host凭据 | `.runtime/home/` |
| Harness共享Agent配置根 | `.runtime/agents/` |
| UI默认工作区及启动cwd | `workspace/deepseek-harness/default-workspace/` |
| 共享合成fixture | 默认工作区内的 `readonly_tools_v1.json`，首次从项目共享fixture复制 |
| pnpm缓存与安装文件 | `.pnpm-store/`、`.pnpm-cache/`、`node_modules/` |

上述运行目录均被本目录 `.gitignore` 排除。启动器设置官方支持的 `DSH_HOME` 与
`DSH_AGENTS_HOME`，并使用 `--patch` 对 `workspace-controller.documentsDirectory` 进行覆盖。
只改变cwd不足以控制这一版Web的默认工作区：它会调用 `workspace.initializeDefault()`，
默认去系统Documents下建立 `deepseek-harness/default-workspace`。

首轮探测出现了该默认行为，系统Documents中的空目录已保留；初始探测的数据目录改名为
`.runtime/home-first-probe/` 保留。随后用新实验home及配置覆盖重新验证，实际持久化工作区
已核对为上表路径，并确认共享fixture内容一致。已有默认工作区不会因修改配置自动迁移，
后续复用数据时须核对实际登记路径。

## 验证与限制

[初次启动记录](evidence/environment.json)、[初次页面截图](evidence/web-ready.png)、
[页面快照](evidence/web-ready.txt)、[网络记录](evidence/network.json)和
[控制台记录](evidence/console.json)保留登录前的启动验证；
[最新预装记录](evidence/preflight-accepted.json)补充后续登录及服务复核状态：

- CLI及安装包均报告 `0.3.0-rc.2`；启动器语法检查、版本与Web帮助命令通过。
- 最终隔离工作区的Web主界面已渲染，记录的53条资源/API请求均为200；最终控制台无error/warn。
- 预装过程没有发送模型任务。后续账号登录已完成，界面显示模型选择；自动创建的空白会话
  不代表执行了模型任务，也不能证明真实模型请求已成功。
- 首次界面出现可选账号登录，取消时曾有跨域导航警告；重载后的控制台记录为空。登录流程未验收，
  初次测试页面和外部登录页面均已关闭。后续通过本机Chrome完成登录，账号菜单显示“退出登录”；
  保留的初次截图仍可能带等待登录提示，最新状态以补充记录为准。
- 最新不带登录Cookie的HTTP探针返回401，Host仍要求登录；这与已登录浏览器能显示主界面是
  两种不同请求状态，不能将匿名探针的401误判为服务未启动。
- 发布依赖树存在OpenTelemetry peer范围警告：安装的 `@opentelemetry/api@1.10.0` 超出数个
  OTel 2.11.0包声明的 `<1.10.0` 范围。未用override掩盖或宣称修复；Web启动已验证，
  tracing、真实模型与全部工具能力仍需后续单独核对。
- 预览说明文案仍提及0.2，版本判定使用已安装package.json、CLI输出及lockfile。

后续插件实验复用 `../fixtures/readonly_tools_v1.json` 的两项只读工具，分别验证成功、非法
参数未执行和无匹配证据；本次没有预先实现这些核心插件行为。

## 官方依据

- [发布包启动方式](https://github.com/deepseek-ai/deepseek-harness/blob/master/README.md)
- [CLI包元数据](https://registry.npmjs.org/@deepseek-ai%2Fdsh/0.3.0-rc.2)
- [默认工作区配置](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/api/workspace-controller/README.md)
- [Harness home路径](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/util/home-paths/README.md)
- [pnpm构建脚本策略](https://pnpm.io/settings/build)

核对日期：2026-12-16。当前文档与发布包快速迭代，插件实验应以该锁定版本的源码和实际轨迹为准。
