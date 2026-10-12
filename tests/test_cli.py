import json

import pytest
from typer.testing import CliRunner

from actjobs.cli import app

runner = CliRunner()


@pytest.fixture
def cli_project(project):
    # Only the fake jobs.ch is mocked here, so drop company career sites from the registry.
    (project / "config" / "companies.yaml").write_text(
        "companies:\n  - {key: valucor, name: Valucor, sector: consulting, aliases: ['Valucor*']}\n"
    )
    return project


def invoke(project, *args):
    return runner.invoke(app, [*args, "--config", str(project / "config" / "settings.toml")])


def test_run_list_show_stats_export(cli_project, jobsch) -> None:
    res = invoke(cli_project, "run", "--quiet")
    assert res.exit_code == 0, res.output

    res = invoke(cli_project, "list", "--json")
    assert res.exit_code == 0, res.output
    jobs = json.loads(res.output)
    titles = [j["title"] for j in jobs]
    assert "Junior Aktuar (Actuarial Consultant)" in titles
    assert all(j["seniority"] != "senior" for j in jobs)

    res = invoke(cli_project, "list", "--json", "--all-levels")
    assert any(j["seniority"] == "senior" for j in json.loads(res.output))

    res = invoke(cli_project, "list", "--json", "--seniority", "working_student")
    assert [j["title"] for j in json.loads(res.output)] == ["Werkstudent Aktuariat"]

    job_id = jobs[0]["id"]
    res = invoke(cli_project, "show", str(job_id))
    assert res.exit_code == 0 and "relevance_score" in res.output

    res = invoke(cli_project, "stats", "--json")
    assert json.loads(res.output)["active_relevant"] >= 4

    out = cli_project / "out.csv"
    res = runner.invoke(
        app,
        [
            "export",
            "-f",
            "csv",
            "-o",
            str(out),
            "--config",
            str(cli_project / "config" / "settings.toml"),
        ],
    )
    assert res.exit_code == 0, res.output
    assert out.read_text().startswith("id,title,company")

    res = invoke(cli_project, "db", "runs")
    assert "Run #1 ok" in res.output


def test_unknown_source_is_rejected(cli_project, jobsch) -> None:
    res = invoke(cli_project, "run", "--source", "nope", "--quiet")
    assert res.exit_code == 2
    assert "unknown or disabled source" in res.output


def test_missing_config(tmp_path) -> None:
    res = runner.invoke(app, ["stats", "--config", str(tmp_path / "missing.toml")])
    assert res.exit_code == 2
