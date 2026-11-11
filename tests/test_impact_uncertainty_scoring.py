"""Nominal agreement remains usable when a placement's uncertainty is unavailable."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def cli():
    script = Path(__file__).resolve().parents[1] / "scripts" / "analysis" / "impact_location.py"
    spec = importlib.util.spec_from_file_location("impact_uncertainty_scoring_cli", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "sigmas, expected_n, expected_coverage",
    [
        ([None, None], 0, None),
        ([None, 2.0], 1, 1.0),
        ([1.0, 2.0], 2, 1.0),
        ([float("nan"), -1.0], 0, None),
        ([0.0, float("inf")], 1, 1.0),
    ],
)
def test_nominal_agreement_and_sigma_coverage_use_their_own_evidence(
    cli, sigmas, expected_n, expected_coverage
):
    rows = [
        {
            "shot_id": str(i),
            "status": "ok",
            "impact_offset_mm": value,
            "impact_offset_sigma_mm": sigma,
        }
        for i, (value, sigma) in enumerate(zip([3.0, 5.0], sigmas))
    ]
    truth = {"0": {"impact_offset_mm": 3.0}, "1": {"impact_offset_mm": 4.0}}
    result = cli.score(rows, truth)["impact_offset_mm"]
    assert result["n"] == 2
    assert result["bias_mm"] == 0.5
    assert result["rmse_mm"] == pytest.approx(2**-0.5)
    assert result["uncertainty_n"] == expected_n
    assert result["within_1_sigma"] == expected_coverage
    assert result["within_2_sigma"] == expected_coverage


def test_cli_prints_unknown_coverage_without_losing_nominal_agreement(
    cli, monkeypatch, tmp_path, capsys
):
    report = {
        "rows": [
            {
                "shot_id": "0",
                "status": "ok",
                "impact_offset_mm": 3.0,
                "impact_offset_sigma_mm": None,
            }
        ]
    }
    monkeypatch.setattr(cli.session, "resolve_root", lambda *args: tmp_path)
    monkeypatch.setattr(cli.placement, "analyse_session", lambda *args, **kwargs: report)
    monkeypatch.setattr(
        cli.placement, "write_report", lambda *args: (tmp_path / "out.csv", tmp_path / "out.json")
    )
    monkeypatch.setattr(cli.session, "summary_lines", lambda *args: [])
    truth = tmp_path / "truth.csv"
    truth.write_text("shot_id,impact_offset_mm\n0,4.0\n", encoding="utf-8")
    assert (
        cli.main(
            [str(tmp_path), "--out", str(tmp_path / "out"), "--placement", "--truth", str(truth)]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "n=1 bias -1.0 mm RMSE 1.0 mm" in output
    assert "within 1/2 sigma unavailable (uncertainty n=0)" in output
