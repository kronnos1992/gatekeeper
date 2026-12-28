import asyncio
import sys
from pathlib import Path

from app.Models.domain import RunState
from app.Services.pipeline.report import build_report, render_html, render_pdf


async def main(run_id: str) -> None:
    run_dir = (Path("runs") / run_id).resolve()
    state = RunState.model_validate_json((run_dir / "state.json").read_text(encoding="utf-8"))
    previous = state.report
    if previous is None:
        raise SystemExit("run sem relatorio")
    report = build_report(previous.run_id, previous.system, state.results)
    report.requirements_ref = previous.requirements_ref
    report.activities_ref = previous.activities_ref
    report.executed_at = previous.executed_at
    report.environment = previous.environment
    report.methodology = previous.methodology
    state.report = report
    (run_dir / "state.json").write_text(
        state.model_dump_json(indent=2), encoding="utf-8"
    )
    render_html(report, run_dir)
    await render_pdf(run_dir)
    print(f"re-renderizado {run_dir}/report.pdf — decisao {report.decision.value}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
