import asyncio
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools/translation_ab_staging.py"


def test_staging_harness_builds_stable_synthetic_article_and_reports_quality_only():
    harness = runpy.run_path(str(SCRIPT))
    body, markers = harness["make_synthetic_article"]()

    class SyntheticTranslator:
        async def translate_stream(self, model, source, language):
            return source.replace(
                "The weather station records temperature, wind speed, and rainfall.",
                "气象站记录温度、风速和降雨。",
            ).replace(
                "It stores each observation in a local file and displays a daily report "
                "for operators.",
                "它将每次观测保存在本地文件中，并向操作员展示每日报告。",
            )

    result = asyncio.run(harness["_measure_one"](
        SimpleNamespace(), SyntheticTranslator(), body, markers,
    ))

    assert 12_000 <= result["body_chars"] < 12_200
    assert result["first_validated_fragment_ms"] is not None
    assert result["total_ms"] >= result["first_validated_fragment_ms"]
    assert result["translation_status"] == "completed"
    assert result["structural_validation"] == "passed"
    assert result["synthetic_marker_coverage"] == {
        "found": len(markers), "expected": len(markers), "complete": True,
    }
    assert all(result["concept_coverage"].values())
    assert result["quality_pass"]
    report = json.dumps(result, ensure_ascii=False)
    assert "CASE-0001" not in report and "气象站" not in report


def test_staging_harness_requires_explicit_staging_marker(monkeypatch, capsys):
    harness = runpy.run_path(str(SCRIPT))
    monkeypatch.delenv("RSS_PIPELINE_STAGE_NAME", raising=False)

    with pytest.raises(SystemExit) as error:
        harness["main"]([
            "--confirm-staging", "--expected-provider-id", "staging-provider",
            "--expected-model-id", "staging-model", "--expected-chunk-chars", "2000",
        ])

    assert error.value.code == 2
    assert "RSS_PIPELINE_STAGE_NAME=staging" in capsys.readouterr().err
