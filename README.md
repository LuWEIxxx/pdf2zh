# PDF 翻译工具

基于 [PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next)，支持 CLI + Web 双模式。

## 🚀 快速开始

### 1. 双击 `一键配置环境.cmd`（仅首次）
自动检测并安装 Python、创建虚拟环境、装依赖。

### 2. 双击 `启动服务(自动打开浏览器).cmd`
浏览器打开 http://127.0.0.1:8890，拖 PDF 即可翻译。

### 命令行翻译

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt

# 翻译文件
python translate.py paper.pdf -s bing
```

## 🌐 免费服务

| 服务 | 说明 |
|------|------|
| Bing | 免费，无需配置（默认） |
| Google | 免费，无需配置 |
| SiliconFlow Free | 免费，无需配置 |

## 🔑 付费配置

Web 界面点击「API 配置」填入 DeepSeek/OpenAI/SiliconFlow 的 Key。

## 📁 文件

| 文件 | 说明 |
|------|------|
| `translate.py` | 核心程序 |
| `config.toml` | API 配置 |
| `requirements.txt` | 依赖列表 |
| `启动服务.cmd` | 一键启动 |
