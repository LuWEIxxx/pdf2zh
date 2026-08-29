#!/usr/bin/env python3
"""
PDF 翻译工具 - 命令行 + Web 双模式
基于 PDFMathTranslate-next (pdf2zh_next)

用法:
    python translate.py input.pdf            命令行翻译
    python translate.py --serve              启动 Web 服务
    python translate.py --list-services      列出支持的服务
"""

import os
import sys
import subprocess
import shutil
import argparse
import atexit
import json
import time
import re
import uuid
import threading
from pathlib import Path

# ============================================================
ENGINE = "pdf2zh_next"
SCRIPT_DIR = Path(__file__).parent.resolve()
WORKER_SCRIPT = SCRIPT_DIR / "translation_worker.py"
EVENT_PREFIX = "@@PDF_TRANSLATOR_EVENT@@"
SERVICE_INSTANCE_ID = uuid.uuid4().hex
DEFAULT_CONFIG = SCRIPT_DIR / "config.toml"
DEFAULT_OUTPUT = SCRIPT_DIR / "translated"
UPLOAD_DIR = SCRIPT_DIR / "uploads"
FREE_SERVICES = {"siliconflowfree", "bing", "google"}
DEPRECATED_SERVICES = {"bing", "google"}
DEFAULT_SERVICE = "siliconflowfree"
MAX_UPLOAD_MB = max(1, int(os.environ.get("PDF_TRANSLATOR_MAX_UPLOAD_MB", "200")))
LANGUAGE_CODE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z]{2,8})?$")
SUPPORTED_SERVICES = [
    "siliconflowfree", "bing", "google",
    "deepseek", "openai", "openaicompatible", "zhipu",
    "gemini", "siliconflow", "ollama", "deepl",
    "azureopenai", "xinference", "grok", "groq",
    "modelscope", "qwenmt", "tencentmechinetranslation",
    "anythingllm", "dify", "aliyundashscope",
]

# ============================================================
# 核心翻译逻辑（CLI 和 Web 共用同一进程）
# ============================================================

def find_executable(name: str) -> Path | None:
    scripts_dir = Path(sys.executable).parent
    exe = scripts_dir / (f"{name}.exe" if sys.platform == "win32" else name)
    if exe.exists(): return exe
    result = shutil.which(name)
    return Path(result) if result else None


def _engine_env() -> dict:
    env = os.environ.copy()
    env.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    env["PYTHONUNBUFFERED"] = "1"
    return env


def service_state_path(port: int) -> Path:
    suffix = "" if port == 8890 else f"-{port}"
    return SCRIPT_DIR / f".pdf-translator-service{suffix}.json"


def write_service_state(host: str, port: int) -> Path:
    state_path = service_state_path(port)
    temp_path = state_path.with_suffix(state_path.suffix + ".tmp")
    state = {
        "instance_id": SERVICE_INSTANCE_ID,
        "pid": os.getpid(),
        "host": host,
        "port": port,
        "started_at": time.time(),
        "script": str(Path(__file__).resolve()),
    }
    temp_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    temp_path.replace(state_path)

    def cleanup_state():
        try:
            current = json.loads(state_path.read_text(encoding="utf-8"))
            if current.get("instance_id") == SERVICE_INSTANCE_ID:
                state_path.unlink(missing_ok=True)
        except (OSError, ValueError, TypeError):
            pass

    atexit.register(cleanup_state)
    return state_path


def build_command(pdf_path: str, service: str, lang_in: str, lang_out: str,
                  output: str, qps: int = 10, ocr: bool = False) -> list:
    if service not in SUPPORTED_SERVICES:
        raise ValueError(f"不支持的翻译服务: {service}")
    if not LANGUAGE_CODE_PATTERN.fullmatch(lang_in) or not LANGUAGE_CODE_PATTERN.fullmatch(lang_out):
        raise ValueError("不支持的语言代码")
    if not 1 <= qps <= 1000:
        raise ValueError("QPS 必须在 1 到 1000 之间")
    exe = find_executable(ENGINE)
    if not exe:
        raise RuntimeError(f"未找到 {ENGINE}，请重新运行“一键配置环境.cmd”")
    if not WORKER_SCRIPT.is_file():
        raise RuntimeError(f"进度 worker 不存在: {WORKER_SCRIPT}")
    cmd = [sys.executable, str(WORKER_SCRIPT), str(pdf_path), f"--{service}",
           "--qps", str(qps), "--output", str(output),
           "--lang-in", lang_in, "--lang-out", lang_out,
           "--report-interval", "0.5"]
    if ocr:
        cmd.append("--ocr-workaround")
    if service not in FREE_SERVICES and DEFAULT_CONFIG.exists():
        cmd.extend(["--config-file", str(DEFAULT_CONFIG)])
    return cmd


STAGE_NAMES = {
    "Parse PDF and Create Intermediate Representation": "解析 PDF",
    "DetectScannedFile": "检测扫描件",
    "Parse Page Layout": "分析页面布局",
    "Parse Table": "识别表格",
    "Parse Paragraphs": "识别段落",
    "Parse Formulas and Styles": "分析公式与样式",
    "Automatic Term Extraction": "提取术语",
    "Translate Paragraphs": "翻译段落",
    "Typesetting": "排版",
    "Add Fonts": "处理字体",
    "Generate drawing instructions": "生成页面",
    "Subset font": "嵌入字体",
    "Save PDF": "保存 PDF",
}


def parse_progress_event(line: str) -> dict | None:
    marker = line.find(EVENT_PREFIX)
    if marker < 0:
        return None
    try:
        event = json.loads(line[marker + len(EVENT_PREFIX):])
    except (TypeError, json.JSONDecodeError):
        return None
    return event if isinstance(event, dict) else None


def format_progress_event(event: dict) -> dict:
    percent = max(0.0, min(100.0, float(event.get("overall_progress") or 0)))
    stage = str(event.get("stage") or "处理文档")
    stage_name = STAGE_NAMES.get(stage, stage)
    current = event.get("stage_current")
    total = event.get("stage_total")
    part = event.get("part_index")
    parts = event.get("total_parts")
    details = []
    if isinstance(current, (int, float)) and isinstance(total, (int, float)) and total > 0:
        details.append(f"{int(current)}/{int(total)}")
    if isinstance(parts, (int, float)) and parts > 1:
        details.append(f"分片 {int(part or 1)}/{int(parts)}")
    step = stage_name if not details else f"{stage_name}（{'，'.join(details)}）"
    return {"percent": percent, "step": step}


def explain_translate_error(output: str) -> str:
    text = output.lower()
    if "asset coroutine failed" in text or ("babeldoc" in text and "retryerror" in text):
        return (
            "翻译引擎初始化 babeldoc 资源失败。"
            "当前环境下载/读取资源失败，常见于刚重建虚拟环境、网络不稳定或镜像站访问失败。\n"
            "处理办法：关闭服务后重新运行“一键配置环境.cmd”，或在项目目录手动执行：\n"
            ".venv\\Scripts\\activate.bat\n"
            ".venv\\Scripts\\python.exe -c \"from babeldoc.assets.assets import warmup; warmup()\""
        )
    if "readtimeout" in text or "read timed out" in text or "readerror" in text:
        return "网络读取超时或连接中断。请换稳定网络后重试，或更换翻译服务。"
    return ""


def run_translate(pdf_path: str, service: str, lang_in: str, lang_out: str,
                  output_dir: str, qps: int = 10, progress_callback=None,
                  ocr: bool = False, process_callback=None) -> tuple:
    """执行翻译，返回 (success, files_list, message)"""
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    cmd = build_command(pdf_path, service, lang_in, lang_out, output_dir, qps, ocr)

    env = _engine_env()
    start_time = time.time()
    output_lines = []
    process = None
    worker_error = ""

    try:
        process = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, env=env, encoding="utf-8", errors="replace"
        )
        if process_callback:
            process_callback(process)
        # The worker emits machine-readable BabelDOC progress events while
        # ordinary logs remain available for diagnostics.
        for line in process.stdout:
            event = parse_progress_event(line)
            if not event:
                output_lines.append(line)
                if len(output_lines) > 2000:
                    del output_lines[:500]
                continue
            event_type = event.get("type")
            if event_type in {"progress_start", "progress_update", "progress_end"}:
                progress = format_progress_event(event)
                if progress_callback:
                    progress_callback({
                        **progress,
                        "elapsed": time.time() - start_time,
                    })
            elif event_type == "finish" and progress_callback:
                progress_callback({
                    "percent": 99.0,
                    "step": "整理输出文件",
                    "elapsed": time.time() - start_time,
                })
            elif event_type == "error":
                worker_error = str(event.get("error") or "")
                details = str(event.get("details") or "")
                if details:
                    worker_error = f"{worker_error}\n{details}"
        process.wait()
    finally:
        if process and process.stdout:
            process.stdout.close()
        if process_callback:
            process_callback(None)

    output = "".join(output_lines)

    if process.returncode != 0:
        log_path = Path(output_dir) / "_debug.log"
        log_path.write_text(f"CMD: {' '.join(cmd)}\n\nOUTPUT:\n{output}", encoding="utf-8")
        tail = worker_error or output[-1200:]
        hint = explain_translate_error(output)
        prefix = f"{hint}\n\n" if hint else ""
        return False, [], (
            f"{prefix}翻译进程退出: {process.returncode}\n{tail}\n"
            f"详细日志: {log_path}"
        )

    files_info = []
    for f in sorted(Path(output_dir).glob("*.pdf")):
        if f.name == Path(pdf_path).name:
            continue
        size = f.stat().st_size
        label = "dual" if "dual" in f.name.lower() else "mono"
        label_cn = "双语对照" if label == "dual" else "单语译文"
        files_info.append({
            "name": f.name,
            "size_mb": size / (1024 * 1024),
            "size_label": label_cn,
            "label": label,
            "path": str(f)
        })

    if not files_info:
        all_files = ", ".join(f.name for f in Path(output_dir).iterdir())
        log_path = Path(output_dir) / "_debug.log"
        with open(log_path, "w", encoding="utf-8") as lf:
            lf.write(f"CMD: {' '.join(cmd)}\n\nOUTPUT:\n{output}")
        return False, [], f"未生成翻译文件。目录: {all_files}\n调试日志: {log_path}"

    return True, files_info, "翻译完成"


# ============================================================
# 命令行模式
# ============================================================

def list_services():
    print("\n支持的翻译服务：")
    print("-" * 55)
    for svc in SUPPORTED_SERVICES:
        if svc in DEPRECATED_SERVICES:
            tag = " [已弃用]"
        elif svc in FREE_SERVICES:
            tag = " [免费]"
        else:
            tag = ""
        print(f"  {svc:<28}{tag}")
    print("-" * 55)


def cli_main(args):
    pdf_path = Path(args.pdf).resolve()
    if not pdf_path.exists():
        print(f"文件不存在: {pdf_path}"); return
    if pdf_path.suffix.lower() != ".pdf":
        print(f"仅支持 PDF: {pdf_path}"); return

    exe = find_executable(ENGINE)
    if not exe:
        print(f"未找到 {ENGINE}，请执行: pip install pdf2zh-next"); return

    output_dir = args.output or str(DEFAULT_OUTPUT)
    print(f"\n{'='*50}")
    print(f"  文件: {pdf_path.name}")
    print(f"  服务: {args.service}  语言: {args.lang_in} -> {args.lang_out}")
    print(f"  输出: {output_dir}")
    print(f"{'='*50}\n翻译中...")

    def cb(info):
        elapsed = info["elapsed"]
        step = info["step"]
        bar = "|/-\\"[int(elapsed * 4) % 4]
        print(f"\r  {bar} [{elapsed:.0f}s] {step}", end="", flush=True)

    start = time.time()
    ok, files, msg = run_translate(
        str(pdf_path), args.service, args.lang_in, args.lang_out,
        output_dir, args.qps, cb, args.ocr)
    print()
    if ok:
        print(f"完成! 耗时 {time.time()-start:.1f}s")
        for f in files:
            print(f"  {f['name']} ({f['size_mb']:.1f}MB - {f['size_label']})")
        if not args.no_copy:
            for f in files:
                shutil.copy2(f["path"], pdf_path.parent / f["name"])
            print(f"已复制到: {pdf_path.parent}")
    else:
        print(f"翻译失败: {msg}")


# ============================================================
# Web 模式
# ============================================================

WEB_HTML = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>PDF 翻译</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:system-ui,sans-serif;background:linear-gradient(135deg,#1a1a2e,#16213e,#0f3460);min-height:100vh;color:#e0e0e0}
.c{max-width:720px;margin:0 auto;padding:40px 20px}
h1{text-align:center;font-size:1.8rem;background:linear-gradient(90deg,#64b5f6,#42a5f5);-webkit-background-clip:text;-webkit-text-fill-color:transparent;margin-bottom:8px}
.sub{text-align:center;color:#78909c;margin-bottom:28px}
.card{background:rgba(255,255,255,.05);border:1px solid rgba(255,255,255,.08);border-radius:14px;padding:22px;margin-bottom:18px}
.ct{font-size:1rem;font-weight:600;margin-bottom:14px;color:#64b5f6}
.r{display:flex;gap:12px;flex-wrap:wrap}
.cl{flex:1;min-width:130px}
.lb{display:block;font-size:.8rem;color:#78909c;margin-bottom:5px}
.sel{width:100%;padding:10px 12px;border-radius:10px;border:1px solid rgba(255,255,255,.12);background:rgba(255,255,255,.06);color:#e0e0e0;font-size:.9rem;outline:none}
.sel:focus{border-color:#42a5f5}
.dz{position:relative;display:block;border:2px dashed rgba(255,255,255,.2);border-radius:14px;padding:44px 20px;text-align:center;cursor:pointer;transition:.3s;overflow:hidden}
.dz:hover,.dz.drag{border-color:#42a5f5;background:rgba(66,165,245,.06)}
.dz i{font-size:2.5rem;display:block;margin-bottom:10px}
.dz p{color:#78909c}
.fi{display:none;align-items:center;gap:12px;padding:12px 16px;background:rgba(66,165,245,.1);border-radius:10px;margin-top:12px}
.fi.s{display:flex}
.fi .n{flex:1;font-weight:500}
.fi .z{color:#78909c;font-size:.8rem}
.btn{display:flex;align-items:center;justify-content:center;gap:6px;width:100%;padding:13px;border-radius:12px;font-size:1rem;font-weight:600;cursor:pointer;border:none;background:linear-gradient(135deg,#42a5f5,#1e88e5);color:#fff;transition:.2s}
.btn:hover:not(:disabled){transform:translateY(-1px);box-shadow:0 8px 25px rgba(66,165,245,.3)}
.btn:disabled{opacity:.5;cursor:not-allowed}
.pc{display:none;margin-top:18px}
.pc.s{display:block}
.pt{display:flex;align-items:center;justify-content:space-between}
.pt strong{font-size:.9rem;color:#66bb6a;font-variant-numeric:tabular-nums}
.pb{background:rgba(255,255,255,.08);border-radius:10px;height:10px;overflow:hidden;margin-bottom:10px}
.pf{height:100%;background:linear-gradient(90deg,#42a5f5,#66bb6a);border-radius:10px;width:0;transition:width .3s}
.ps{font-size:.8rem;color:#78909c}
.res{display:none;margin-top:18px}
.res.s{display:block}
.ri{display:flex;align-items:center;gap:12px;padding:14px 16px;background:rgba(102,187,106,.1);border-radius:12px;margin-bottom:8px}
.ri .dn{color:#66bb6a;font-weight:600;flex:1}
.ri .ds{font-size:.8rem;color:#78909c}
.ri a{color:#42a5f5;text-decoration:none;font-weight:600;padding:8px 14px;border-radius:8px;background:rgba(66,165,245,.1)}
.err{display:none;padding:14px;background:rgba(239,83,80,.1);border:1px solid rgba(239,83,80,.2);border-radius:12px;color:#ef5350;margin-top:12px;white-space:pre-wrap;font-size:.85rem}
.err.s{display:block}
.sp{display:inline-block;width:18px;height:18px;border:2px solid rgba(255,255,255,.2);border-top-color:#fff;border-radius:50%;animation:spin .6s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.h{display:none!important}
.file-input{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer}
.warn{display:none;margin-top:8px;color:#ffca80;font-size:.8rem}
.warn.s{display:block}
.dev{text-align:center;margin-top:24px;color:#607d8b;font-size:.78rem}
.actions{display:flex;gap:10px}
.actions .btn{flex:1}
.btn.secondary{background:#37474f}
.check{display:flex;align-items:center;gap:8px;margin-top:12px;color:#b0bec5;font-size:.85rem}
@media(max-width:520px){.c{padding:26px 16px}.card{padding:18px}.ri{flex-wrap:wrap}.ri .dn{min-width:70%}.ri a{flex:1;text-align:center}}
</style>
</head>
<body>
<div class="c">
<h1>PDF 翻译工具</h1>
<p class="sub">基于 PDFMathTranslate-next | 默认使用 SiliconFlowFree</p>

<div class="card">
<div class="ct">上传 PDF</div>
<label class="dz" id="dz"><i>+</i><p>拖拽 PDF 到这里或点击选择</p><input type="file" id="fi" accept=".pdf,application/pdf" class="file-input"></label>
<div class="fi" id="finfo"><span>+</span><span class="n" id="fname"></span><span class="z" id="fsize"></span></div>
</div>

<div class="card">
<div class="ct">翻译设置</div>
<div class="r">
<div class="cl"><label class="lb">翻译服务</label><select class="sel" id="svc"><option value="siliconflowfree">SiliconFlowFree</option><option value="deepseek">DeepSeek</option><option value="openai">OpenAI</option><option value="bing">Bing（已弃用）</option><option value="google">Google（已弃用）</option></select><div class="warn" id="svcwarn">该服务已被上游弃用，可能随时失效。</div></div>
<div class="cl"><label class="lb">源语言</label><select class="sel" id="li"><option value="en">English</option><option value="zh-CN">简体中文</option><option value="zh-TW">繁體中文</option><option value="ja">日本語</option></select></div>
<div class="cl"><label class="lb">目标语言</label><select class="sel" id="lo"><option value="zh-CN">简体中文</option><option value="en">English</option><option value="zh-TW">繁體中文</option><option value="ja">日本語</option></select></div>
</div>
<label class="check"><input type="checkbox" id="ocr"> 扫描件兼容模式</label>
</div>

<div class="actions"><button class="btn" id="go" disabled>开始翻译</button><button class="btn secondary h" id="cancel">取消</button></div>

<div class="card" style="margin-top:18px">
<div class="ct" style="cursor:pointer" onclick="var e=document.getElementById('ac');e.classList.toggle('h')">🔑 API 配置 (付费服务) ▾</div>
<div id="ac" class="h" style="margin-top:12px">
<div class="r"><div class="cl"><label class="lb">DeepSeek Key</label><input class="sel" type="password" id="ak_ds" placeholder="sk-xxx"></div><div class="cl"><label class="lb">模型</label><input class="sel" id="ak_dsm" value="deepseek-chat"></div></div>
<div class="r" style="margin-top:8px"><div class="cl"><label class="lb">OpenAI Key</label><input class="sel" type="password" id="ak_oai" placeholder="sk-xxx"></div><div class="cl"><label class="lb">模型</label><input class="sel" id="ak_oaim" value="gpt-4o"></div><div class="cl"><label class="lb">API地址</label><input class="sel" id="ak_oaiu" value="https://api.openai.com/v1"></div></div>
<div class="r" style="margin-top:8px"><div class="cl"><label class="lb">SiliconFlow Key</label><input class="sel" type="password" id="ak_sf" placeholder="sk-xxx"></div><div class="cl"><label class="lb">模型</label><input class="sel" id="ak_sfm" value="Qwen/Qwen2.5-7B-Instruct"></div></div>
<button class="btn" style="margin-top:10px;width:auto;padding:8px 16px;font-size:.85rem" onclick="saveCfg()">💾 保存</button><span id="cfgok" style="margin-left:8px;font-size:.8rem;color:#66bb6a"></span>
</div>
</div>

<div class="pc" id="pc">
<div class="ct pt"><span>翻译进度</span><strong id="pp">0%</strong></div>
<div class="pb" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0"><div class="pf" id="pb"></div></div>
<div class="ps" id="ps"></div>
</div>
<div class="err" id="err"></div>
<div class="res" id="res"><div class="ct">翻译完成</div><div id="rf"></div></div>
<footer class="dev">个人开发者 · Linw</footer>
</div>

<script>
const dz=document.getElementById('dz'),fi=document.getElementById('fi'),finfo=document.getElementById('finfo');
const fname=document.getElementById('fname'),fsize=document.getElementById('fsize');
const go=document.getElementById('go'),pc=document.getElementById('pc'),pb=document.getElementById('pb');
const pp=document.getElementById('pp'),progressbar=pb.parentElement;
const ps=document.getElementById('ps'),err=document.getElementById('err'),res=document.getElementById('res'),rf=document.getElementById('rf');
const cancel=document.getElementById('cancel'),svc=document.getElementById('svc'),svcwarn=document.getElementById('svcwarn');
let file=null,tid=null,maxUploadMb=200,pollToken=0;

['dragenter','dragover','dragleave','drop'].forEach(name=>{
document.addEventListener(name,e=>e.preventDefault());
});
dz.addEventListener('dragover',()=>dz.classList.add('drag'));
dz.addEventListener('dragleave',()=>dz.classList.remove('drag'));
dz.addEventListener('drop',e=>{dz.classList.remove('drag');setFile(e.dataTransfer.files[0])});
fi.onchange=()=>setFile(fi.files[0]);
svc.onchange=()=>svcwarn.classList.toggle('s',['bing','google'].includes(svc.value));

function setFile(f){
if(!f||!f.name.toLowerCase().endsWith('.pdf')){clearFile();showErr('请选择 PDF 文件');return}
if(f.size>maxUploadMb*1024*1024){clearFile();showErr(`PDF 不能超过 ${maxUploadMb} MB`);return}
file=f;fname.textContent=f.name;fsize.textContent=(f.size/1024/1024).toFixed(1)+' MB';
finfo.classList.add('s');go.disabled=false;fi.value='';resetUI()
}
function clearFile(){file=null;finfo.classList.remove('s');fname.textContent='';fsize.textContent='';go.disabled=true}
function setProgress(value,status){const p=Math.max(0,Math.min(100,Number(value)||0));pb.style.width=p+'%';pp.textContent=(p<10?p.toFixed(1):Math.round(p))+'%';progressbar.setAttribute('aria-valuenow',String(p));if(status!==undefined)ps.textContent=status}
function resetUI(){pc.classList.remove('s');err.classList.remove('s');res.classList.remove('s');setProgress(0,'')}
function setRunning(running){
go.disabled=running||!file;go.innerHTML=running?'<span class="sp"></span>翻译中...':'开始翻译';
cancel.classList.toggle('h',!running);cancel.disabled=false
}
async function readJson(r){
const text=await r.text();let data={};try{data=text?JSON.parse(text):{}}catch(_e){}
if(!r.ok)throw new Error(data.e||`请求失败 (${r.status})`);return data
}
const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));

go.onclick=async()=>{
if(!file)return;setRunning(true);resetUI();pc.classList.add('s');
const fd=new FormData();fd.append('f',file);
fd.append('s',svc.value);
fd.append('li',document.getElementById('li').value);
fd.append('lo',document.getElementById('lo').value);
fd.append('ocr',document.getElementById('ocr').checked);
try{
const d=await readJson(await fetch('/t',{method:'POST',body:fd}));tid=d.id;listen(tid)
}catch(e){showErr(e.message);setRunning(false)}
};

async function listen(id){
const token=++pollToken;let failures=0;
while(token===pollToken){
try{
const d=await readJson(await fetch('/p/'+id,{cache:'no-store'}));failures=0;
if(d.t==='p'){setProgress(d.p,d.s||'')}
else if(d.t==='d'){setProgress(100,'翻译完成');setRunning(false);showResult(d.files||[]);return}
else if(d.t==='e'){showErr(d.m||'翻译失败');setRunning(false);return}
}catch(e){
failures++;if(failures>=5){showErr('与服务连接中断，请确认服务窗口仍在运行。');setRunning(false);return}
}
await delay(failures?1500:800)
}
}

cancel.onclick=async()=>{
if(!tid)return;cancel.disabled=true;
try{await readJson(await fetch('/cancel/'+tid,{method:'POST'}));ps.textContent='正在取消...'}
catch(e){showErr(e.message);cancel.disabled=false}
};

function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function showResult(files){
res.classList.add('s');
rf.innerHTML=files.map(f=>`<div class="ri"><span>+</span><span class="dn">${esc(f.n)}</span><span class="ds">${esc(f.s)}</span><a href="/d/${tid}/${encodeURIComponent(f.n)}" download>下载</a><a href="/v/${tid}/${encodeURIComponent(f.n)}" target="_blank" rel="noopener">打开</a></div>`).join('')+
`<div style="margin-top:12px"><button class="btn secondary" style="width:auto;padding:10px 20px;font-size:.9rem" onclick="openFolder()">打开文件夹</button></div>`
}
function showErr(m){err.textContent='+ '+m;err.classList.add('s')}
async function openFolder(){
try{await readJson(await fetch('/o/'+tid));}catch(e){showErr(e.message)}
}

async function loadCfg(){
try{const d=await readJson(await fetch('/cfg'));
if(d.deepseek){document.getElementById('ak_ds').placeholder=d.deepseek.configured?'已配置，留空则保留':'sk-xxx';document.getElementById('ak_dsm').value=d.deepseek.model||'deepseek-chat'}
if(d.openai){document.getElementById('ak_oai').placeholder=d.openai.configured?'已配置，留空则保留':'sk-xxx';document.getElementById('ak_oaim').value=d.openai.model||'gpt-4o';document.getElementById('ak_oaiu').value=d.openai.url||'https://api.openai.com/v1'}
if(d.siliconflow){document.getElementById('ak_sf').placeholder=d.siliconflow.configured?'已配置，留空则保留':'sk-xxx';document.getElementById('ak_sfm').value=d.siliconflow.model||'Qwen/Qwen2.5-7B-Instruct'}
}catch(e){showErr(e.message)}
}
async function saveCfg(){
const cfg={deepseek:{key:document.getElementById('ak_ds').value,model:document.getElementById('ak_dsm').value},openai:{key:document.getElementById('ak_oai').value,model:document.getElementById('ak_oaim').value,url:document.getElementById('ak_oaiu').value},siliconflow:{key:document.getElementById('ak_sf').value,model:document.getElementById('ak_sfm').value}};
try{await readJson(await fetch('/cfg',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(cfg)}));['ak_ds','ak_oai','ak_sf'].forEach(id=>document.getElementById(id).value='');document.getElementById('cfgok').textContent='已保存';loadCfg()}
catch(e){document.getElementById('cfgok').textContent=e.message}
}
async function loadHealth(){try{const d=await readJson(await fetch('/health'));maxUploadMb=d.max_upload_mb||200}catch(_e){}}
loadHealth();loadCfg();
</script>
</body>
</html>'''


def safe_display_stem(filename: str) -> str:
    stem = Path(filename).stem.strip()
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .")
    return stem[:120] or "translated"


def create_app():
    from flask import Flask, request, jsonify, send_from_directory
    import tomlkit

    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024
    DEFAULT_OUTPUT.mkdir(exist_ok=True)
    UPLOAD_DIR.mkdir(exist_ok=True)
    tasks = {}
    task_processes = {}
    task_lock = threading.Lock()

    def update_task(task_id, **values):
        with task_lock:
            task = tasks.get(task_id)
            if task is not None:
                task.update(values)
                task["updated_at"] = time.time()

    def public_task(task_id):
        with task_lock:
            task = tasks.get(task_id)
            return dict(task) if task else None

    def cleanup_task_memory():
        cutoff = time.time() - 6 * 3600
        with task_lock:
            expired = [
                task_id for task_id, task in tasks.items()
                if task.get("t") in {"d", "e", "c"} and task.get("updated_at", 0) < cutoff
            ]
            for task_id in expired:
                tasks.pop(task_id, None)
                task_processes.pop(task_id, None)

    @app.route('/')
    def index():
        return WEB_HTML

    @app.route('/t', methods=['POST'])
    def api_translate():
        cleanup_task_memory()
        f = request.files.get('f')
        original_name = re.split(r"[/\\]", f.filename or "")[-1] if f else ""
        if not original_name or not original_name.lower().endswith('.pdf'):
            return jsonify({"e": "请上传 PDF 文件"}), 400

        service = request.form.get('s', DEFAULT_SERVICE)
        lang_in = request.form.get('li', 'en')
        lang_out = request.form.get('lo', 'zh-CN')
        ocr = request.form.get('ocr', 'false').lower() == 'true'
        if service not in SUPPORTED_SERVICES:
            return jsonify({"e": "不支持的翻译服务"}), 400
        if not LANGUAGE_CODE_PATTERN.fullmatch(lang_in) or not LANGUAGE_CODE_PATTERN.fullmatch(lang_out):
            return jsonify({"e": "不支持的语言代码"}), 400

        task_id = uuid.uuid4().hex[:12]
        task_dir = DEFAULT_OUTPUT / task_id
        upload_dir = UPLOAD_DIR / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        upload_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = upload_dir / "input.pdf"

        try:
            f.save(str(pdf_path))
            with pdf_path.open("rb") as uploaded:
                if b"%PDF-" not in uploaded.read(1024):
                    raise ValueError("文件内容不是有效的 PDF")
        except Exception as exc:
            shutil.rmtree(upload_dir, ignore_errors=True)
            shutil.rmtree(task_dir, ignore_errors=True)
            return jsonify({"e": str(exc)}), 400

        with task_lock:
            tasks[task_id] = {
                "t": "p", "p": 0, "s": "等待翻译引擎...",
                "updated_at": time.time(), "files": [],
                "original_name": original_name,
            }

        def do_translate():
            try:
                update_task(task_id, t="p", p=0, s="启动翻译引擎...")
                print(f"\n[START] 开始翻译: {original_name} ({service})")
                if (public_task(task_id) or {}).get("cancel_requested"):
                    raise RuntimeError("翻译已取消")

                def cb(info):
                    elapsed = info["elapsed"]
                    bar = "|/-\\"[int(elapsed * 4) % 4]
                    pct = max(0.0, min(99.0, float(info.get("percent", 0))))
                    print(
                        f"\r  {bar} [{elapsed:.0f}s] {pct:.1f}% {info['step']}",
                        end="", flush=True,
                    )
                    update_task(
                        task_id, t="p", p=pct,
                        s=f"[{elapsed:.0f}s] {info['step']}")

                def process_cb(process):
                    with task_lock:
                        if process is None:
                            task_processes.pop(task_id, None)
                        else:
                            task_processes[task_id] = process

                ok, files, msg = run_translate(
                    str(pdf_path), service, lang_in, lang_out, str(task_dir),
                    10, cb, ocr, process_cb)
                if not ok:
                    current = public_task(task_id) or {}
                    if current.get("cancel_requested"):
                        raise RuntimeError("翻译已取消")
                    raise RuntimeError(msg)

                display_stem = safe_display_stem(original_name)
                result_files = []
                for item in files:
                    source = Path(item["path"])
                    destination = task_dir / f"{display_stem}-{item['label']}.pdf"
                    if source != destination:
                        source.replace(destination)
                    result_files.append({
                        "n": destination.name,
                        "s": f"{destination.stat().st_size / 1024 / 1024:.1f} MB ({item['size_label']})",
                    })

                print(f"\n[OK] 翻译完成: {', '.join(x['n'] for x in result_files)}")
                update_task(task_id, t="d", p=100, s="翻译完成", files=result_files)
            except Exception as e:
                print(f"\n[ERROR] 错误: {e}")
                message = str(e)
                if len(message) > 4000:
                    message = f"{message[:1000]}\n...\n{message[-2800:]}"
                update_task(task_id, t="e", p=0, s="", m=message)
            finally:
                shutil.rmtree(upload_dir, ignore_errors=True)

        threading.Thread(target=do_translate, daemon=True).start()
        return jsonify({"id": task_id})

    @app.route('/p/<task_id>', methods=['GET'])
    def api_progress(task_id):
        task = public_task(task_id)
        if not task:
            return jsonify({"t": "e", "m": "任务不存在或状态已过期"}), 404
        task.pop("updated_at", None)
        task.pop("cancel_requested", None)
        task.pop("original_name", None)
        return jsonify(task)

    @app.route('/cancel/<task_id>', methods=['POST'])
    def api_cancel(task_id):
        with task_lock:
            task = tasks.get(task_id)
            process = task_processes.get(task_id)
            if not task:
                return jsonify({"e": "任务不存在"}), 404
            if task.get("t") != "p":
                return jsonify({"e": "任务已经结束"}), 409
            task["cancel_requested"] = True
            task["s"] = "正在取消..."
        if process and process.poll() is None:
            process.terminate()
        return jsonify({"ok": True})

    @app.route('/d/<task_id>/<filename>')
    def api_download(task_id, filename):
        task_dir = DEFAULT_OUTPUT / task_id
        if re.fullmatch(r"[0-9a-f]{12}", task_id) and (task_dir / filename).is_file():
            return send_from_directory(task_dir, filename, as_attachment=True)
        return "文件未找到", 404

    @app.route('/v/<task_id>/<filename>')
    def api_view(task_id, filename):
        """在浏览器中直接打开 PDF"""
        task_dir = DEFAULT_OUTPUT / task_id
        if re.fullmatch(r"[0-9a-f]{12}", task_id) and (task_dir / filename).is_file():
            return send_from_directory(task_dir, filename, mimetype="application/pdf")
        return "文件未找到", 404

    @app.route('/o/<task_id>')
    def api_open_folder(task_id):
        """在文件管理器中打开翻译输出目录"""
        task_dir = DEFAULT_OUTPUT / task_id
        if re.fullmatch(r"[0-9a-f]{12}", task_id) and task_dir.is_dir():
            if sys.platform == "win32":
                os.startfile(str(task_dir))
            elif sys.platform == "darwin":
                subprocess.run(["open", str(task_dir)])
            else:
                return jsonify({"ok": False, "e": "当前部署模式不支持打开服务器文件夹"}), 409
            return jsonify({"ok": True})
        return jsonify({"ok": False}), 404

    @app.route('/cfg', methods=['GET', 'POST'])
    def api_config():
        """读取/保存 API 配置到 config.toml"""
        if request.method == 'GET':
            cfg = {}
            if DEFAULT_CONFIG.exists():
                try:
                    data = tomlkit.parse(DEFAULT_CONFIG.read_text(encoding="utf-8"))
                    for svc in ["deepseek", "openai", "siliconflow"]:
                        sec = data.get(f"{svc}_detail", {})
                        cfg[svc] = {
                            "configured": bool(sec.get(f"{svc}_api_key", "")),
                            "model": sec.get(f"{svc}_model", ""),
                        }
                        if svc == "openai":
                            cfg[svc]["url"] = sec.get("openai_base_url", "")
                except Exception as exc:
                    return jsonify({"e": f"配置文件读取失败: {exc}"}), 500
            return jsonify(cfg)

        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"e": "配置数据格式错误"}), 400

        try:
            if DEFAULT_CONFIG.exists():
                document = tomlkit.parse(DEFAULT_CONFIG.read_text(encoding="utf-8"))
            else:
                document = tomlkit.document()

            service_meta = {
                "deepseek": ("DeepSeek", "deepseek_api_key", "deepseek_model"),
                "openai": ("OpenAI", "openai_api_key", "openai_model"),
                "siliconflow": ("SiliconFlow", "siliconflow_api_key", "siliconflow_model"),
            }
            for svc, (engine_type, key_field, model_field) in service_meta.items():
                submitted = data.get(svc)
                if not isinstance(submitted, dict):
                    continue

                section_name = f"{svc}_detail"
                if section_name not in document:
                    document[section_name] = tomlkit.table()
                section = document[section_name]
                section["translate_engine_type"] = engine_type
                section["support_llm"] = "yes"

                key = str(submitted.get("key", "")).strip()
                if key:
                    section[key_field] = key
                model = str(submitted.get("model", "")).strip()
                if model:
                    section[model_field] = model
                if svc == "openai":
                    url = str(submitted.get("url", "")).strip()
                    if url:
                        section["openai_base_url"] = url

            temp_config = DEFAULT_CONFIG.with_suffix(".toml.tmp")
            temp_config.write_text(tomlkit.dumps(document), encoding="utf-8")
            try:
                temp_config.replace(DEFAULT_CONFIG)
            except OSError:
                # Docker 单文件绑定挂载不能原子替换，只能回退为原位写入。
                DEFAULT_CONFIG.write_text(
                    temp_config.read_text(encoding="utf-8"), encoding="utf-8")
                temp_config.unlink(missing_ok=True)
            return jsonify({"ok": True})
        except Exception as exc:
            return jsonify({"e": f"配置保存失败: {exc}"}), 500

    @app.errorhandler(413)
    def upload_too_large(_error):
        return jsonify({"e": f"PDF 不能超过 {MAX_UPLOAD_MB} MB"}), 413

    @app.route('/health')
    def health():
        return jsonify({
            "ok": True,
            "engine": str(find_executable(ENGINE) or ""),
            "max_upload_mb": MAX_UPLOAD_MB,
            "instance_id": SERVICE_INSTANCE_ID,
            "pid": os.getpid(),
        })

    return app


def start_web_server(port=8890, host="127.0.0.1"):
    exe = find_executable(ENGINE)
    if not exe:
        raise RuntimeError(
            f"未找到 {ENGINE}。请先运行“一键配置环境.cmd”，"
            "并确认环境自检和资源初始化成功。"
        )

    app = create_app()

    print(f"\n{'='*50}")
    print(f"  PDF 翻译 Web 服务")
    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    print(f"  地址: http://{display_host}:{port}")
    print(f"  引擎: {ENGINE}")
    print(f"{'='*50}\n")
    from waitress import serve
    write_service_state(host, port)
    serve(app, host=host, port=port, threads=6)


# ============================================================
# 入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="PDF 翻译工具 - 命令行 + Web 双模式")
    parser.add_argument("pdf", nargs="?", help="PDF 文件路径")
    parser.add_argument(
        "-s", "--service", default=DEFAULT_SERVICE,
        choices=SUPPORTED_SERVICES, help="翻译服务")
    parser.add_argument("--lang-in", default="en", help="源语言")
    parser.add_argument("--lang-out", default="zh-CN", help="目标语言")
    parser.add_argument("-o", "--output", default=None, help="输出目录")
    parser.add_argument("--qps", type=int, default=10, help="每秒请求数")
    parser.add_argument("--ocr", action="store_true", help="启用扫描件兼容模式")
    parser.add_argument("--no-copy", action="store_true", help="不把结果复制到原文件目录")
    parser.add_argument("--list-services", action="store_true", help="列出服务")
    parser.add_argument("--serve", action="store_true", help="启动 Web 服务")
    parser.add_argument("--host", default="127.0.0.1", help="Web 监听地址")
    parser.add_argument("--port", type=int, default=8890, help="Web 端口")

    args = parser.parse_args()

    if args.list_services:
        list_services()
    elif args.serve:
        try:
            start_web_server(args.port, args.host)
        except (RuntimeError, ImportError, OSError) as exc:
            print(f"\n[ERROR] 服务启动失败: {exc}")
            return 1
    elif args.pdf:
        cli_main(args)
    else:
        parser.print_help()
        print("\n用法: python translate.py <文件.pdf>  或  python translate.py --serve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
