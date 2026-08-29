# PDF 翻译工具

个人开发者：**Linw**

本项目基于
[PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next)，
提供适合本地使用的 PDF 上传、翻译进度、结果预览和下载界面。

Web 进度条直接读取 BabelDOC 的结构化阶段事件，显示引擎计算的总体百分比、
当前阶段和处理项数量，不再根据耗时或输出文件大小估算。

## Windows 部署

系统需要 Python 3.10 至 3.13，推荐 Python 3.12。当前
`pdf2zh-next 2.9.0` 不支持 Python 3.14。

1. 双击 `一键配置环境.cmd`。
2. 等待依赖安装、环境自检和资源预热全部成功。
3. 双击 `启动服务(自动打开浏览器).cmd`。
4. 浏览器将打开 <http://127.0.0.1:8890>。

## 服务管理

Windows 启动脚本会把 Web 服务作为隐藏后台进程运行，不需要一直保留命令窗口。

| 操作 | 文件 | 说明 |
|---|---|---|
| 启动 | `启动服务.cmd` | 后台启动，不自动打开浏览器 |
| 启动并打开 | `启动服务(自动打开浏览器).cmd` | 后台启动并打开控制界面 |
| 重启 | `重启服务.cmd` | 结束当前实例，再启动新实例并打开浏览器 |
| 关闭 | `关闭服务.cmd` | 关闭服务及其正在运行的翻译子进程 |

服务管理器会记录 PID 和随机实例 ID，并在终止前核对进程命令和 `/health`
返回的身份，避免仅按端口误杀其他程序。后台输出保存在 `logs` 目录。

安装脚本会优先使用 Python 3.12，并在镜像站失败后自动尝试官方源。
已有虚拟环境也会重新检查版本并同步依赖。
`.cmd` 只是纯 ASCII 启动器，实际安装逻辑位于 `setup-env.ps1`，从而避免
Windows CMD 在 UTF-8 中文批处理中的跳转和乱码问题。
项目已锁定与 `pdf2zh-next 2.9.0`、`gradio 5.35.0` 兼容的
`fastapi 0.115.12` 和 `tomlkit 0.13.3`，不要单独升级这两个包。

## 翻译服务

| 服务 | 状态 | 说明 |
|---|---|---|
| SiliconFlowFree | 默认 | 上游仍维护，无需 API Key |
| DeepSeek | 推荐 | 需要 API Key |
| OpenAI | 可用 | 需要 API Key |
| Bing | 已弃用 | 可能暂时可用，但不保证稳定 |
| Google | 已弃用 | 可能暂时可用，但不保证稳定 |

Bing 和 Google 是被 PDFMathTranslate-next 上游弃用，而不是由本项目主动禁用。
界面仍保留兼容选项，但选择后会显示风险提示。

## API 配置

在 Web 页面展开“API 配置”即可填写 DeepSeek、OpenAI 或 SiliconFlow。
已有 Key 不会回传到浏览器；输入框留空并保存时会保留原 Key。
保存操作会合并到 `config.toml`，不会删除其他服务配置或文件注释。

## 命令行

```powershell
.venv\Scripts\python.exe translate.py paper.pdf
.venv\Scripts\python.exe translate.py paper.pdf -s deepseek
.venv\Scripts\python.exe translate.py scan.pdf --ocr
```

默认结果会复制到原 PDF 所在目录。加 `--no-copy` 可只保留在
`translated` 目录。

## Docker

```powershell
docker compose build
docker compose up -d
```

Docker 构建会执行资源预热；如果字体或模型下载失败，构建会直接失败并显示错误，
不会生成一个首次翻译才报错的镜像。

## 常见问题

### 资源初始化失败

重新运行 `一键配置环境.cmd`。脚本会先尝试 HuggingFace 镜像，再尝试官方地址。
受限网络环境可改用上游发布的 `with-assets` 离线资源包。
安装脚本会直接调用 BabelDOC 预热函数；不要使用 `pdf2zh_next --warmup`
判断结果，因为 `pdf2zh-next 2.9.0` 完成预热后仍可能错误地报告缺少输入 PDF。

### 出现 ResolutionImpossible

确认项目中的 `requirements.txt` 是最新版本，然后直接重新运行
`一键配置环境.cmd`，无需手动删除虚拟环境。旧版本曾将 `tomlkit` 锁定到
与 Gradio 不兼容的版本，更新后的安装脚本会自动修正现有环境。

### 页面能打开但不能翻译

访问 <http://127.0.0.1:8890/health> 检查服务状态，并查看 `logs` 目录中的
`service.log` 和 `service-error.log`。不要直接使用系统 Python 启动，应使用启动脚本。

### 中文文件名

中文 PDF 文件名受支持。上传文件会使用独立内部名称处理，译文仍使用原中文文件名。

## 测试

安装依赖后执行：

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

服务默认只监听 `127.0.0.1`。只有 Docker 启动命令会显式监听
`0.0.0.0`，对外部署时应额外配置认证、反向代理和访问控制。
