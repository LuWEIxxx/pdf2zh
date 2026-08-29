#!/usr/bin/env python3
"""Run pdf2zh-next and emit BabelDOC progress events as JSON Lines."""

import asyncio
import json
import logging
import sys
import traceback
from pathlib import Path

from pdf2zh_next.config import ConfigManager
from pdf2zh_next.high_level import do_translate_async_stream


EVENT_PREFIX = "@@PDF_TRANSLATOR_EVENT@@"


def emit(event: dict) -> None:
    print(EVENT_PREFIX + json.dumps(event, ensure_ascii=False), flush=True)


def progress_payload(event: dict) -> dict:
    keys = (
        "type", "stage", "stage_progress", "stage_current", "stage_total",
        "overall_progress", "part_index", "total_parts",
    )
    return {key: event.get(key) for key in keys}


async def run() -> int:
    settings = ConfigManager().initialize_config()
    input_files = list(settings.basic.input_files)
    if len(input_files) != 1:
        raise ValueError("The progress worker requires exactly one input PDF")

    input_file = Path(input_files[0])
    settings.basic.input_files = set()
    # Keep BabelDOC in this worker process. The web service can then cancel the
    # complete translation cleanly by terminating this process.
    settings.basic.debug = True

    error_emitted = False
    try:
        async for event in do_translate_async_stream(settings, input_file):
            event_type = event.get("type")
            if event_type in {"progress_start", "progress_update", "progress_end"}:
                emit(progress_payload(event))
            elif event_type == "finish":
                emit({"type": "finish"})
                return 0
            elif event_type == "error":
                error_emitted = True
                emit({
                    "type": "error",
                    "error": str(event.get("error", "Unknown translation error")),
                    "details": str(event.get("details", "")),
                })
    except BaseException as exc:
        if not error_emitted:
            emit({
                "type": "error",
                "error": str(exc),
                "details": traceback.format_exc(),
            })
        traceback.print_exc(file=sys.stderr)
        return 1
    return 1


def main() -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    return asyncio.run(run())


if __name__ == "__main__":
    raise SystemExit(main())
