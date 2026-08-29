import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import translate


MINIMAL_PDF = b"%PDF-1.4\n%%EOF\n"


class TranslateHelpersTest(unittest.TestCase):
    def test_safe_display_stem_preserves_chinese_and_replaces_reserved_chars(self):
        self.assertEqual(translate.safe_display_stem("中文:论文.pdf"), "中文_论文")

    def test_build_command_validates_and_forwards_ocr(self):
        with mock.patch.object(
            translate, "find_executable", return_value=Path("pdf2zh_next.exe")
        ):
            command = translate.build_command(
                "input.pdf", "siliconflowfree", "en", "zh-CN",
                "output", qps=10, ocr=True
            )
        self.assertIn("--siliconflowfree", command)
        self.assertIn("--ocr-workaround", command)
        self.assertIn("zh-CN", command)
        self.assertEqual(command[0], translate.sys.executable)
        self.assertIn(str(translate.WORKER_SCRIPT), command)

    def test_structured_progress_event_uses_upstream_overall_progress(self):
        line = (
            "log prefix " + translate.EVENT_PREFIX
            + '{"type":"progress_update","stage":"Translate Paragraphs",'
              '"stage_current":12,"stage_total":40,"overall_progress":63.25,'
              '"part_index":1,"total_parts":1}'
        )
        event = translate.parse_progress_event(line)
        progress = translate.format_progress_event(event)
        self.assertEqual(progress["percent"], 63.25)
        self.assertEqual(progress["step"], "翻译段落（12/40）")

    def test_progress_is_clamped_to_valid_range(self):
        progress = translate.format_progress_event({
            "stage": "Save PDF", "overall_progress": 120,
            "stage_current": 1, "stage_total": 1,
        })
        self.assertEqual(progress["percent"], 100.0)
        self.assertEqual(progress["step"], "保存 PDF（1/1）")

    def test_run_translate_consumes_worker_json_progress(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            worker = root / "fake_worker.py"
            output = root / "output"
            source = root / "input.pdf"
            source.write_bytes(MINIMAL_PDF)
            worker.write_text(
                "import json, pathlib, sys\n"
                "prefix='@@PDF_TRANSLATOR_EVENT@@'\n"
                "out=pathlib.Path(sys.argv[sys.argv.index('--output')+1])\n"
                "out.mkdir(parents=True, exist_ok=True)\n"
                "event={'type':'progress_update','stage':'Save PDF',"
                "'stage_current':3,'stage_total':4,'overall_progress':91.5,"
                "'part_index':1,'total_parts':1}\n"
                "print(prefix+json.dumps(event), flush=True)\n"
                "(out/'input-mono.pdf').write_bytes(b'%PDF-1.4\\n%%EOF\\n')\n"
                "print(prefix+json.dumps({'type':'finish'}), flush=True)\n",
                encoding="utf-8",
            )
            updates = []
            with mock.patch.object(translate, "WORKER_SCRIPT", worker), mock.patch.object(
                translate, "find_executable", return_value=Path("pdf2zh_next.exe")
            ):
                ok, files, _message = translate.run_translate(
                    str(source), "siliconflowfree", "en", "zh-CN",
                    str(output), progress_callback=updates.append,
                )
            self.assertTrue(ok)
            self.assertEqual(files[0]["label"], "mono")
            self.assertEqual(updates[0]["percent"], 91.5)
            self.assertEqual(updates[0]["step"], "保存 PDF（3/4）")
            self.assertEqual(updates[-1]["percent"], 99.0)

    def test_service_state_records_process_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir, mock.patch.object(
            translate, "SCRIPT_DIR", Path(temp_dir)
        ), mock.patch.object(translate.atexit, "register"):
            state_path = translate.write_service_state("127.0.0.1", 8892)
            state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["pid"], os.getpid())
        self.assertEqual(state["instance_id"], translate.SERVICE_INSTANCE_ID)
        self.assertEqual(state["port"], 8892)
        self.assertEqual(state_path.name, ".pdf-translator-service-8892.json")


class WebApiTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        root = Path(self.temp_dir.name)
        self.output_dir = root / "translated"
        self.upload_dir = root / "uploads"
        self.config_path = root / "config.toml"
        self.patches = [
            mock.patch.object(translate, "DEFAULT_OUTPUT", self.output_dir),
            mock.patch.object(translate, "UPLOAD_DIR", self.upload_dir),
            mock.patch.object(translate, "DEFAULT_CONFIG", self.config_path),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = translate.create_app()
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    @staticmethod
    def fake_translate(pdf_path, _service, _lang_in, _lang_out, output_dir,
                       _qps, _callback, _ocr, process_callback):
        process_callback(None)
        result = Path(output_dir) / "input-mono.pdf"
        result.write_bytes(MINIMAL_PDF)
        return True, [{
            "name": result.name,
            "size_mb": result.stat().st_size / 1024 / 1024,
            "size_label": "单语译文",
            "label": "mono",
            "path": str(result),
        }], "翻译完成"

    def test_chinese_filename_upload_and_exact_download(self):
        with mock.patch.object(translate, "run_translate", self.fake_translate):
            response = self.client.post(
                "/t",
                data={
                    "f": (io.BytesIO(MINIMAL_PDF), "中文论文.pdf"),
                    "s": "siliconflowfree",
                    "li": "en",
                    "lo": "zh-CN",
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(response.status_code, 200)
            task_id = response.get_json()["id"]

            state = {}
            for _ in range(50):
                state = self.client.get(f"/p/{task_id}").get_json()
                if state.get("t") != "p":
                    break
                time.sleep(0.02)

        self.assertEqual(state["t"], "d")
        filename = state["files"][0]["n"]
        self.assertEqual(filename, "中文论文-mono.pdf")
        download = self.client.get(f"/d/{task_id}/{filename}")
        self.assertEqual(download.status_code, 200)
        self.assertEqual(download.data, MINIMAL_PDF)
        download.close()

    def test_rejects_non_pdf_content_and_unknown_service(self):
        invalid_pdf = self.client.post(
            "/t",
            data={"f": (io.BytesIO(b"not a pdf"), "fake.pdf")},
            content_type="multipart/form-data",
        )
        self.assertEqual(invalid_pdf.status_code, 400)

        unknown_service = self.client.post(
            "/t",
            data={
                "f": (io.BytesIO(MINIMAL_PDF), "paper.pdf"),
                "s": "unknown",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(unknown_service.status_code, 400)

    def test_config_preserves_existing_content_and_does_not_return_key(self):
        self.config_path.write_text(
            "# keep this comment\n"
            "[ollama_detail]\n"
            'ollama_model = "qwen2.5"\n\n'
            "[deepseek_detail]\n"
            'translate_engine_type = "DeepSeek"\n'
            'support_llm = "yes"\n'
            'deepseek_api_key = "secret-key"\n'
            'deepseek_model = "deepseek-chat"\n',
            encoding="utf-8",
        )

        loaded = self.client.get("/cfg")
        self.assertEqual(loaded.status_code, 200)
        deepseek = loaded.get_json()["deepseek"]
        self.assertTrue(deepseek["configured"])
        self.assertNotIn("key", deepseek)

        saved = self.client.post(
            "/cfg",
            json={"deepseek": {"key": "", "model": "deepseek-reasoner"}},
        )
        self.assertEqual(saved.status_code, 200)
        content = self.config_path.read_text(encoding="utf-8")
        self.assertIn("# keep this comment", content)
        self.assertIn("[ollama_detail]", content)
        self.assertIn('deepseek_api_key = "secret-key"', content)
        self.assertIn('deepseek_model = "deepseek-reasoner"', content)

    def test_health_exposes_service_identity(self):
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        payload = health.get_json()
        self.assertEqual(payload["pid"], os.getpid())
        self.assertEqual(payload["instance_id"], translate.SERVICE_INSTANCE_ID)


if __name__ == "__main__":
    unittest.main()
