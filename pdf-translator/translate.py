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
import time
import re
import json
import uuid
import queue
import threading
from pathlib import Path

# ============================================================
ENGINE = "pdf2zh_next"
SCRIPT_DIR = Path(__file__).parent.resolve()
DEFAULT_CONFIG = SCRIPT_DIR / "config.toml"
DEFAULT_OUTPUT = SCRIPT_DIR / "translated"
UPLOAD_DIR = SCRIPT_DIR / "uploads"
FREE_SERVICES = {"siliconflowfree", "bing", "google"}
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


def build_command(pdf_path: str, service: str, lang_in: str, lang_out: str,
                  output: str, qps: int = 10) -> list:
    exe = find_executable(ENGINE)
    cmd = [str(exe), str(pdf_path), f"--{service}",
           "--qps", str(qps), "--output", str(output),
           "--lang-in", lang_in, "--lang-out", lang_out,
           "--report-interval", "5"]  # 每 5 秒上报进度
    if service not in FREE_SERVICES and DEFAULT_CONFIG.exists():
        cmd.extend(["--config-file", str(DEFAULT_CONFIG)])
    return cmd


def parse_progress(line: str) -> str | None:
    m = re.search(r'(\S.+\S)\s+[-━]+\s+(\d+)/(\S+)', line)
    if m: return f"{m.group(1).strip()}: {m.group(2)}/{m.group(3)}"
    m = re.search(r'(\d+)%\|.*?\|\s*(\d+)/(\d+)', line)
    if m: return f"{m.group(1)}% ({m.group(2)}/{m.group(3)} 页)"
    m = re.search(r'(\d+)%', line)
    pm = re.search(r'(\d+)\s*/\s*(\d+)', line)
    if m and pm: return f"{m.group(1)}% ({pm.group(1)}/{pm.group(2)})"
    if m: return f"{m.group(1)}%"
    return None


def run_translate(pdf_path: str, service: str, lang_in: str, lang_out: str,
                  output_dir: str, qps: int = 10, progress_callback=None) -> tuple:
    """执行翻译，返回 (success, files_list, message)"""
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    cmd = build_command(pdf_path, service, lang_in, lang_out, output_dir, qps)

    env = _engine_env()
    process = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, env=env, encoding="utf-8", errors="replace"
    )

    start_time = time.time()
    output_lines = []
    stop_timer = threading.Event()

    # 独立计时器线程：每秒更新进度（不依赖子进程输出缓冲）
    def timer_thread():
        last_size = 0
        output_dir_path = Path(output_dir)
        while not stop_timer.is_set():
            elapsed = time.time() - start_time
            # 检查输出文件大小变化
            size = 0
            for f in output_dir_path.glob("*.pdf"):
                if "dual" in f.name.lower() or "mono" in f.name.lower():
                    size = max(size, f.stat().st_size)
            if size > last_size:
                last_size = size
                if progress_callback:
                    progress_callback({
                        "step": f"生成中... {size/1024/1024:.1f}MB",
                        "elapsed": elapsed
                    })
            elif progress_callback and int(elapsed * 2) % 2 == 0:  # 每秒更新
                progress_callback({"step": "翻译进行中", "elapsed": elapsed})
            stop_timer.wait(0.5)  # 每 0.5 秒检查一次

    timer = threading.Thread(target=timer_thread, daemon=True)
    timer.start()

    # 主线程：读取子进程输出（用于捕获步骤名）
    for line in process.stdout:
        output_lines.append(line)
        p = parse_progress(line)
        if p and progress_callback:
            progress_callback({"step": p, "elapsed": time.time() - start_time})

    process.wait()
    stop_timer.set()
    timer.join(timeout=2)

    output = "".join(output_lines)

    if process.returncode != 0:
        return False, [], f"翻译进程退出: {process.returncode}\n{output[-500:]}"

    base = Path(pdf_path).stem
    files_info = []
    for f in sorted(Path(output_dir).glob("*.pdf")):
        if f.name == Path(pdf_path).name:
            continue
        size = f.stat().st_size
        label = "dual" if "dual" in f.name.lower() else "mono"
        label_cn = "双语对照" if label == "dual" else "单语译文"
        files_info.append({
            "name": f"{base}-{label}.pdf",
            "size_mb": size / (1024 * 1024),
            "size_label": label_cn,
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
        tag = " [免费]" if svc in FREE_SERVICES else ""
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
        bar = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(elapsed * 4) % 10]
        print(f"\r  {bar} [{elapsed:.0f}s] {step}", end="", flush=True)

    start = time.time()
    ok, files, msg = run_translate(str(pdf_path), args.service, args.lang_in,
                                    args.lang_out, output_dir, args.qps, cb)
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
# Web 模式（直接调用 run_translate，无子进程）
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
.dz{border:2px dashed rgba(255,255,255,.2);border-radius:14px;padding:44px 20px;text-align:center;cursor:pointer;transition:.3s}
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
.file-input{position:absolute;left:-9999px;width:1px;height:1px;opacity:0}
</style>
</head>
<body>
<div class="c">
<h1>PDF 翻译工具</h1>
<p class="sub">基于 PDFMathTranslate-next | Bing 免费翻译</p>

<div class="card">
<div class="ct">上传 PDF</div>
<label class="dz" id="dz" for="fi"><i>+</i><p>拖拽 PDF 到这里或点击选择</p></label>
<input type="file" id="fi" accept=".pdf,application/pdf" class="file-input">
<div class="fi" id="finfo"><span>+</span><span class="n" id="fname"></span><span class="z" id="fsize"></span></div>
</div>

<div class="card">
<div class="ct">翻译设置</div>
<div class="r">
<div class="cl"><label class="lb">翻译服务</label><select class="sel" id="svc"><option value="bing">Bing 免费</option><option value="google">Google 免费</option><option value="siliconflowfree">硅基免费</option><option value="deepseek">DeepSeek</option><option value="openai">OpenAI</option></select></div>
<div class="cl"><label class="lb">源语言</label><select class="sel" id="li"><option value="en">English</option><option value="zh">中文</option><option value="ja">日本語</option></select></div>
<div class="cl"><label class="lb">目标语言</label><select class="sel" id="lo"><option value="zh">中文</option><option value="en">English</option><option value="ja">日本語</option></select></div>
</div>
</div>

<button class="btn" id="go" disabled>+ 开始翻译</button>

<div class="card" style="margin-top:18px">
<div class="ct" style="cursor:pointer" onclick="var e=document.getElementById('ac');e.classList.toggle('h')">🔑 API 配置 (付费服务) ▾</div>
<div id="ac" class="h" style="margin-top:12px">
<div class="r"><div class="cl"><label class="lb">DeepSeek Key</label><input class="sel" id="ak_ds" placeholder="sk-xxx"></div><div class="cl"><label class="lb">模型</label><input class="sel" id="ak_dsm" value="deepseek-chat"></div></div>
<div class="r" style="margin-top:8px"><div class="cl"><label class="lb">OpenAI Key</label><input class="sel" id="ak_oai" placeholder="sk-xxx"></div><div class="cl"><label class="lb">模型</label><input class="sel" id="ak_oaim" value="gpt-4o"></div><div class="cl"><label class="lb">API地址</label><input class="sel" id="ak_oaiu" value="https://api.openai.com/v1"></div></div>
<div class="r" style="margin-top:8px"><div class="cl"><label class="lb">SiliconFlow Key</label><input class="sel" id="ak_sf" placeholder="sk-xxx"></div><div class="cl"><label class="lb">模型</label><input class="sel" id="ak_sfm" value="Qwen/Qwen2.5-7B-Instruct"></div></div>
<button class="btn" style="margin-top:10px;width:auto;padding:8px 16px;font-size:.85rem" onclick="saveCfg()">💾 保存</button><span id="cfgok" style="margin-left:8px;font-size:.8rem;color:#66bb6a"></span>
</div>
</div>

<div class="pc" id="pc">
<div class="ct">翻译进度</div>
<div class="pb"><div class="pf" id="pb"></div></div>
<div class="ps" id="ps"></div>
</div>
<div class="err" id="err"></div>
<div class="res" id="res"><div class="ct">翻译完成</div><div id="rf"></div></div>
</div>

<script>
const dz=document.getElementById('dz'),fi=document.getElementById('fi'),finfo=document.getElementById('finfo');
const fname=document.getElementById('fname'),fsize=document.getElementById('fsize');
const go=document.getElementById('go'),pc=document.getElementById('pc'),pb=document.getElementById('pb');
const ps=document.getElementById('ps'),err=document.getElementById('err'),res=document.getElementById('res'),rf=document.getElementById('rf');
let file=null,tid=null;

['dragenter','dragover','dragleave','drop'].forEach(name=>{
document.addEventListener(name,e=>{e.preventDefault();e.stopPropagation()});
});
dz.ondragover=()=>dz.classList.add('drag');
dz.ondragleave=()=>dz.classList.remove('drag');
dz.ondrop=e=>{dz.classList.remove('drag');setFile(e.dataTransfer.files[0])};
fi.onchange=()=>setFile(fi.files[0]);

function setFile(f){
if(!f||!f.name.toLowerCase().endsWith('.pdf')){showErr('请选择 PDF 文件');return}
file=f;fname.textContent=f.name;fsize.textContent=(f.size/1e6).toFixed(1)+' MB';finfo.classList.add('s');go.disabled=false;resetUI()
}
function resetUI(){pc.classList.remove('s');err.classList.remove('s');res.classList.remove('s');pb.style.width='0%';ps.textContent=''}

go.onclick=async()=>{
if(!file)return;go.disabled=true;go.innerHTML='<span class="sp"></span>翻译中...';resetUI();pc.classList.add('s');
const fd=new FormData();fd.append('f',file);
fd.append('s',document.getElementById('svc').value);
fd.append('li',document.getElementById('li').value);
fd.append('lo',document.getElementById('lo').value);
try{
const r=await fetch('/t',{method:'POST',body:fd});const d=await r.json();
if(!r.ok)throw new Error(d.e||'失败');tid=d.id;listen(tid)}catch(e){showErr(e.message);go.disabled=false;go.innerHTML='+ 开始翻译'}
};

function listen(id){
const es=new EventSource('/p/'+id);
es.onmessage=function(e){
const d=JSON.parse(e.data);
if(d.t==='p'){pb.style.width=d.p+'%';ps.textContent=d.s||''}
else if(d.t==='d'){es.close();pb.style.width='100%';go.disabled=false;go.innerHTML='+ 开始翻译';showResult(d.f)}
else if(d.t==='e'){es.close();showErr(d.m);go.disabled=false;go.innerHTML='+ 开始翻译'}
};
es.onerror=()=>es.close();
}

function esc(s){return String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))}
function showResult(files){
res.classList.add('s');
rf.innerHTML=files.map(f=>`<div class="ri"><span>+</span><span class="dn">${esc(f.n)}</span><span class="ds">${esc(f.s)}</span><a href="/d/${tid}/${encodeURIComponent(f.n)}" download>下载</a><a href="/v/${tid}/${encodeURIComponent(f.n)}" target="_blank">打开</a></div>`).join('')+
`<div style="margin-top:12px"><a href="/o/${tid}" class="btn" style="display:inline-flex;width:auto;padding:10px 20px;font-size:.9rem">打开文件夹</a></div>`
}
function showErr(m){err.textContent='+ '+m;err.classList.add('s')}

async function loadCfg(){
try{const r=await fetch('/cfg');const d=await r.json();
if(d.deepseek){document.getElementById('ak_ds').value=d.deepseek.key||'';document.getElementById('ak_dsm').value=d.deepseek.model||'deepseek-chat'}
if(d.openai){document.getElementById('ak_oai').value=d.openai.key||'';document.getElementById('ak_oaim').value=d.openai.model||'gpt-4o';document.getElementById('ak_oaiu').value=d.openai.url||'https://api.openai.com/v1'}
if(d.siliconflow){document.getElementById('ak_sf').value=d.siliconflow.key||'';document.getElementById('ak_sfm').value=d.siliconflow.model||'Qwen/Qwen2.5-7B-Instruct'}
}catch(e){}
}
async function saveCfg(){
const cfg={deepseek:{key:document.getElementById('ak_ds').value,model:document.getElementById('ak_dsm').value},openai:{key:document.getElementById('ak_oai').value,model:document.getElementById('ak_oaim').value,url:document.getElementById('ak_oaiu').value},siliconflow:{key:document.getElementById('ak_sf').value,model:document.getElementById('ak_sfm').value}};
try{await fetch('/cfg',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(cfg)});document.getElementById('cfgok').textContent='已保存!'}catch(e){document.getElementById('cfgok').textContent='保存失败'}
}
loadCfg();
</script>
</body>
</html>'''


def start_web_server(port=8890):
    from flask import Flask, request, jsonify, Response, send_file
    from werkzeug.utils import secure_filename

    app = Flask(__name__)
    DEFAULT_OUTPUT.mkdir(exist_ok=True)
    UPLOAD_DIR.mkdir(exist_ok=True)
    sse_queues = {}

    @app.route('/')
    def index():
        return WEB_HTML

    @app.route('/t', methods=['POST'])
    def api_translate():
        f = request.files.get('f')
        filename = secure_filename(f.filename or "") if f else ""
        if not filename or not filename.lower().endswith('.pdf'):
            return jsonify({"e": "请上传 PDF 文件"}), 400

        task_id = str(uuid.uuid4())[:8]
        task_dir = DEFAULT_OUTPUT / task_id
        task_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = task_dir / filename
        f.save(str(pdf_path))

        service = request.form.get('s', 'bing')
        lang_in = request.form.get('li', 'en')
        lang_out = request.form.get('lo', 'zh')

        q = queue.Queue()
        sse_queues[task_id] = q

        def do_translate():
            try:
                q.put({"t": "p", "p": 5, "s": "[0s] 启动翻译引擎..."})
                print(f"\n📄 开始翻译: {filename} ({service})")
                def cb(info):
                    elapsed = info["elapsed"]
                    # 终端显示
                    bar = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(elapsed * 4) % 10]
                    print(f"\r  {bar} [{elapsed:.0f}s] {info['step']}", end="", flush=True)
                    # Web SSE
                    pct = min(90, 5 + int(elapsed / 90 * 85))
                    if "MB" in info.get("step", ""):
                        pct = min(95, 80 + int(elapsed / 10))
                    q.put({"t": "p", "p": pct, "s": f"[{elapsed:.0f}s] {info['step']}"})

                ok, files, msg = run_translate(
                    str(pdf_path), service, lang_in, lang_out, str(task_dir), 10, cb)
                if not ok:
                    print(f"\n❌ 翻译失败: {msg}")
                    raise RuntimeError(msg)

                print(f"\n✅ 翻译完成: {', '.join(x['name'] for x in files)}")
                result_files = [{"n": x["name"], "s": f"{x['size_mb']:.1f} MB ({x['size_label']})"} for x in files]
                q.put({"t": "d", "p": 100, "f": result_files})
            except Exception as e:
                print(f"\n❌ 错误: {e}")
                q.put({"t": "e", "m": str(e)[:500]})

        threading.Thread(target=do_translate, daemon=True).start()
        return jsonify({"id": task_id})

    @app.route('/p/<task_id>')
    def api_progress(task_id):
        def stream():
            if task_id not in sse_queues:
                yield f"data: {json.dumps({'t':'e','m':'任务不存在'})}\n\n"
                return
            q = sse_queues[task_id]
            while True:
                try:
                    msg = q.get(timeout=30)
                    yield f"data: {json.dumps(msg)}\n\n"
                    if msg["t"] in ("d", "e"):
                        sse_queues.pop(task_id, None); break
                except queue.Empty:
                    yield f"data: {json.dumps({'t':'ping'})}\n\n"
        return Response(stream(), mimetype="text/event-stream")

    @app.route('/d/<task_id>/<filename>')
    def api_download(task_id, filename):
        task_dir = DEFAULT_OUTPUT / task_id
        keyword = "dual" if "dual" in filename.lower() else "mono"
        candidates = list(task_dir.glob(f"*{keyword}*.pdf"))
        if candidates:
            return send_file(candidates[0], as_attachment=True, download_name=filename)
        for pdf in task_dir.glob("*.pdf"):
            return send_file(pdf, as_attachment=True, download_name=filename)
        return "文件未找到", 404

    @app.route('/v/<task_id>/<filename>')
    def api_view(task_id, filename):
        """在浏览器中直接打开 PDF"""
        task_dir = DEFAULT_OUTPUT / task_id
        keyword = "dual" if "dual" in filename.lower() else "mono"
        candidates = list(task_dir.glob(f"*{keyword}*.pdf"))
        if candidates:
            return send_file(candidates[0], mimetype='application/pdf')
        for pdf in task_dir.glob("*.pdf"):
            return send_file(pdf, mimetype='application/pdf')
        return "文件未找到", 404

    @app.route('/o/<task_id>')
    def api_open_folder(task_id):
        """在文件管理器中打开翻译输出目录"""
        task_dir = DEFAULT_OUTPUT / task_id
        if task_dir.exists():
            if sys.platform == "win32":
                os.startfile(str(task_dir))
            elif sys.platform == "darwin":
                subprocess.run(["open", str(task_dir)])
            else:
                subprocess.run(["xdg-open", str(task_dir)])
            return jsonify({"ok": True})
        return jsonify({"ok": False}), 404

    @app.route('/cfg', methods=['GET', 'POST'])
    def api_config():
        """读取/保存 API 配置到 config.toml"""
        import tomli_w
        if request.method == 'GET':
            cfg = {}
            if DEFAULT_CONFIG.exists():
                try:
                    import tomllib
                    data = tomllib.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
                    for svc in ["deepseek", "openai", "siliconflow"]:
                        sec = data.get(f"{svc}_detail", {})
                        cfg[svc] = {
                            "key": sec.get(f"{svc}_api_key", ""),
                            "model": sec.get(f"{svc}_model", ""),
                        }
                        if svc == "openai":
                            cfg[svc]["url"] = sec.get("openai_base_url", "")
                except Exception:
                    pass
            return jsonify(cfg)
        else:
            data = request.get_json()
            toml = {}
            svc_map = {
                "deepseek": "deepseek",
                "openai": "openai",
                "siliconflow": "siliconflow",
            }
            for svc, prefix in svc_map.items():
                if svc in data and data[svc].get("key"):
                    toml[f"{prefix}_detail"] = {
                        f"{prefix}_api_key": data[svc]["key"],
                        f"{prefix}_model": data[svc].get("model", ""),
                    }
                    if svc == "openai" and data[svc].get("url"):
                        toml[f"{prefix}_detail"]["openai_base_url"] = data[svc]["url"]
            DEFAULT_CONFIG.write_text(tomli_w.dumps(toml), encoding="utf-8")
            return jsonify({"ok": True})

    print(f"\n{'='*50}")
    print(f"  PDF 翻译 Web 服务")
    print(f"  地址: http://127.0.0.1:{port}")
    print(f"  引擎: {ENGINE}")
    print(f"{'='*50}\n")
    app.run(host="0.0.0.0", port=port, debug=False)


# ============================================================
# 入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(description="PDF 翻译工具 - 命令行 + Web 双模式")
    parser.add_argument("pdf", nargs="?", help="PDF 文件路径")
    parser.add_argument("-s", "--service", default="bing", help="翻译服务")
    parser.add_argument("--lang-in", default="en", help="源语言")
    parser.add_argument("--lang-out", default="zh", help="目标语言")
    parser.add_argument("-o", "--output", default=None, help="输出目录")
    parser.add_argument("--qps", type=int, default=10, help="每秒请求数")
    parser.add_argument("--ocr", action="store_true", help="OCR 模式（扫描件）")
    parser.add_argument("--list-services", action="store_true", help="列出服务")
    parser.add_argument("--serve", action="store_true", help="启动 Web 服务")
    parser.add_argument("--port", type=int, default=8890, help="Web 端口")

    args = parser.parse_args()

    if args.list_services:
        list_services()
    elif args.serve:
        start_web_server(args.port)
    elif args.pdf:
        cli_main(args)
    else:
        parser.print_help()
        print("\n用法: python translate.py <文件.pdf>  或  python translate.py --serve")


if __name__ == "__main__":
    main()
