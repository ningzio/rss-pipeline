"""Run two content-free-metric translation samples against configured staging AI.

Run inside the rebuilt staging app container. The script uses only the
configured translation provider and a deterministic synthetic article. It
prints measurements and marker coverage, never source or translated text.
"""

import argparse
import asyncio
import hashlib
import json
import logging
import os
import sys
import time

from rss_pipeline.actions import ActionContext
from rss_pipeline.actions._translation import (
    TranslationValidationError,
    configured_max_chunk_chars,
    iter_translate_html,
)
from rss_pipeline.ai import AIClients, ResolvedAI
from rss_pipeline.ai_runtime.streaming import logger as provider_span_logger
from rss_pipeline.config import load_config

_CONCEPTS = {
    "temperature": ("温度", "气温"),
    "wind_speed": ("风速", "风力"),
    "rainfall": ("降雨", "雨量", "降水"),
    "local_file": ("本地文件", "本地文档", "本地档案"),
    "daily_report": ("日报", "每日报告", "每日简报", "每日报表", "每日总结"),
}
_UNTRANSLATED_SENTENCE = (
    "The weather station records temperature, wind speed, and rainfall."
)


class SpanCapture(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.events = []

    def emit(self, record):
        message = record.getMessage()
        prefix = "reader_ai_provider_span "
        if message.startswith(prefix):
            try:
                self.events.append(json.loads(message[len(prefix):]))
            except json.JSONDecodeError:
                return


def make_synthetic_article():
    paragraphs = []
    target_chars = 12_000
    index = 1
    while sum(map(len, paragraphs)) < target_chars:
        paragraphs.append(
            f"<p>CASE-{index:04d}. The weather station records temperature, wind speed, "
            "and rainfall. It stores each observation in a local file and displays a "
            "daily report for operators.</p>"
        )
        index += 1
    body = "".join(paragraphs)
    markers = [f"CASE-{number:04d}" for number in range(1, index)]
    return body, markers


def _provider_calls(events):
    grouped = {}
    for event in events:
        grouped.setdefault(event.get("span_id"), []).append(event)
    calls = []
    for span_events in grouped.values():
        by_name = {event.get("event"): event for event in span_events}
        if "provider_call_start" not in by_name:
            continue
        first_delta = by_name.get("first_delta", {})
        count = by_name.get("delta_count", {})
        done = by_name.get("done", {})
        calls.append({
            "provider_first_delta_ms": first_delta.get("elapsed_ms"),
            "delta_count": count.get("delta_count", 0),
            "provider_duration_ms": done.get("elapsed_ms"),
            "provider_status": done.get("status", "missing_done"),
        })
    return calls


async def _measure_one(model, clients, body, markers):
    action = ActionContext(fetcher=None, ai=clients, full_text=False, ai_config=model)
    started = time.perf_counter()
    first_validated_ms = None
    pieces = []
    translation_status = "completed"
    structural_validation = "passed"
    validation_reason = None
    try:
        async for piece in iter_translate_html(
            body, "简体中文", action, translate_fn=clients.translate_stream,
        ):
            pieces.append(piece)
            if first_validated_ms is None and piece.strip():
                first_validated_ms = round((time.perf_counter() - started) * 1000)
    except TranslationValidationError as exc:
        translation_status = "failed"
        structural_validation = "failed"
        validation_reason = exc.reason
    except Exception as exc:
        translation_status = "failed"
        structural_validation = "not_reached"
        validation_reason = type(exc).__name__

    elapsed_ms = round((time.perf_counter() - started) * 1000)
    translated = "".join(pieces)
    marker_counts = [translated.count(marker) for marker in markers]
    found = sum(count > 0 for count in marker_counts)
    markers_exactly_once = all(count == 1 for count in marker_counts)
    concept_coverage = {
        concept: any(term in translated for term in terms)
        for concept, terms in _CONCEPTS.items()
    }
    cjk_chars = sum("\u3400" <= char <= "\u9fff" for char in translated)
    untranslated_sentence_occurrences = translated.count(_UNTRANSLATED_SENTENCE)
    cjk_chars_per_case = cjk_chars / len(markers)
    quality_pass = (
        translation_status == "completed" and structural_validation == "passed"
        and markers_exactly_once
        and all(concept_coverage.values())
        and untranslated_sentence_occurrences == 0
        and cjk_chars_per_case >= 8
    )
    return {
        "body_chars": len(body),
        "first_validated_fragment_ms": first_validated_ms,
        "total_ms": elapsed_ms,
        "translation_status": translation_status,
        "structural_validation": structural_validation,
        "validation_reason": validation_reason,
        "synthetic_marker_coverage": {
            "found": found,
            "expected": len(markers),
            "complete": markers_exactly_once,
        },
        "concept_coverage": concept_coverage,
        "translated_cjk_chars": cjk_chars,
        "cjk_chars_per_case": round(cjk_chars_per_case, 2),
        "untranslated_source_sentence_occurrences": untranslated_sentence_occurrences,
        "quality_pass": quality_pass,
        "translated_chars": len(translated),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--confirm-staging", action="store_true")
    parser.add_argument("--expected-provider-id", required=True)
    parser.add_argument("--expected-model-id", required=True)
    parser.add_argument("--expected-chunk-chars", type=int, choices=(2000, 3000, 4000),
                        required=True)
    parser.add_argument("--runs", type=int, choices=(1, 2), default=2)
    args = parser.parse_args(argv)

    if not args.confirm_staging or os.getenv("RSS_PIPELINE_STAGE_NAME") != "staging":
        parser.error("run only inside staging with --confirm-staging and RSS_PIPELINE_STAGE_NAME=staging")

    chunk_chars = configured_max_chunk_chars()
    if chunk_chars != args.expected_chunk_chars:
        parser.error("configured chunk size does not match --expected-chunk-chars")

    capture = SpanCapture()
    previous_level = provider_span_logger.level
    previous_propagate = provider_span_logger.propagate
    litellm_logger = logging.getLogger("litellm")
    previous_litellm_level = litellm_logger.level
    previous_litellm_propagate = litellm_logger.propagate
    provider_span_logger.addHandler(capture)
    provider_span_logger.setLevel(logging.INFO)
    provider_span_logger.propagate = False
    litellm_logger.setLevel(logging.CRITICAL + 1)
    litellm_logger.propagate = False
    try:
        settings = load_config()
        reference = settings.ai.reader_defaults.translation
        if reference is None:
            parser.error("staging translation model is not configured")
        providers = {provider.id: provider for provider in settings.ai.providers}
        provider = providers[reference.provider]
        if (provider.id, reference.model) != (
            args.expected_provider_id, args.expected_model_id,
        ):
            parser.error("staging translation provider/model did not match the verified route")

        credentials = {
            name: value for name in provider.secret_names
            if (value := os.getenv(name))
        }
        if not credentials:
            parser.error("staging provider credentials are unavailable through the process environment")

        model = ResolvedAI(provider, reference.model)
        clients = AIClients(credentials)
        body, markers = make_synthetic_article()
        fingerprint = hashlib.sha256(body.encode()).hexdigest()
        for run_number in range(1, args.runs + 1):
            first_event = len(capture.events)
            result = asyncio.run(_measure_one(model, clients, body, markers))
            spans = _provider_calls(capture.events[first_event:])
            print(json.dumps({
                "schema": "reader-translation-ab-v1",
                "environment": "staging",
                "run": run_number,
                "runs_for_chunk_size": args.runs,
                "provider_id": provider.id,
                "model_id": reference.model,
                "chunk_chars": chunk_chars,
                "synthetic_body_sha256": fingerprint,
                "model_call_count": len(spans),
                "provider_calls": spans,
                **result,
            }, ensure_ascii=False, separators=(",", ":")))
    except SystemExit:
        raise
    except Exception as exc:
        # Do not include exception messages, which may contain upstream details.
        print(json.dumps({
            "schema": "reader-translation-ab-v1",
            "environment": "staging",
            "error": "harness_failed",
            "error_type": type(exc).__name__,
        }), file=sys.stderr)
        return 1
    finally:
        provider_span_logger.removeHandler(capture)
        provider_span_logger.setLevel(previous_level)
        provider_span_logger.propagate = previous_propagate
        litellm_logger.setLevel(previous_litellm_level)
        litellm_logger.propagate = previous_litellm_propagate
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
