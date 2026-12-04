"""FastAPI application: REST API + dashboard.

Run:  uvicorn app.main:app --reload
"""

from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, analysis, estimator, simulator
from .csv_import import parse_records
from .db import Database
from .image_import import register as register_images
from .telegram_integration import register as register_telegram
from .access import AccessSettings, BasicAuthMiddleware
from .telegram_integration.config import IntegrationSettings
from .models import (BacktestIn, CompareIn, CsvImportIn, EngineConfigIn, LiveRoundIn, MonteCarloIn, RoundsIn,
                     SettingsIn, SyntheticIn)

STATIC_DIR = Path(__file__).parent / "static"
DEFAULT_DB = os.environ.get("EPIC_ROCKET_DB", str(Path(__file__).resolve().parent.parent / "data" / "epic_rocket.db"))

SourceFilter = Optional[Literal["manual", "csv", "synthetic", "feed", "image"]]

_CSP_BASE = ("default-src 'self'; script-src 'self'{script}; frame-src {frame}; "
             "img-src 'self' data: https://t.me https://telegram.org https://*.telegram.org https://*.telesco.pe; "
             "style-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; base-uri 'none'; "
             "form-action 'self'; frame-ancestors 'none'")
# Log In with Telegram (OIDC) is a top-level redirect and needs no third-party script or frame.
CSP = _CSP_BASE.format(script="", frame="'none'")
# Only when the opt-in legacy widget is the active login method: its script and iframe come from Telegram.
CSP_LEGACY_WIDGET = _CSP_BASE.format(script=" https://telegram.org", frame="https://oauth.telegram.org")

DATA_SOURCE_NOTICE = ("No public or permitted data interface for Epic Gift Rocket (@epic_gift_bot) results was found, "
                      "and Telegram login does not provide game history. Rounds are entered manually, imported from "
                      "CSV, posted to /api/live/round, or synchronised from an operator-authorised feed "
                      "(EPIC_FEED_URL). Only feed rounds whose HMAC signature checks out are marked verified.")

SAFETY_NOTICE = ("EPIC ROCKET AI performs statistical analysis and virtual simulations only. It does not place "
                 "real bets, connect to wallets, or ask for Telegram passwords, OTPs or session credentials.")


def create_app(db_path: str = DEFAULT_DB, settings: IntegrationSettings | None = None,
               access: AccessSettings | None = None) -> FastAPI:
    settings = settings or IntegrationSettings.from_env()
    access = access or AccessSettings.from_env()
    access.validate()   # fail fast: never start publicly reachable without the configured protection
    db = Database(db_path)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        _app.state.sync.start()
        try:
            yield
        finally:
            _app.state.sync.stop()

    app = FastAPI(title="EPIC ROCKET AI", version=__version__, lifespan=lifespan,
                  description="Statistical analysis & virtual simulation for rocket multiplier games. " + SAFETY_NOTICE)
    app.state.db = db
    app.state.settings = settings
    csp = CSP_LEGACY_WIDGET if settings.auth_method == "legacy_widget" else CSP

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        path = request.url.path
        if resp.headers.get("content-type", "").startswith("text/html") and not path.startswith(("/docs", "/redoc")):
            resp.headers["Content-Security-Policy"] = csp
            resp.headers["X-Frame-Options"] = "DENY"
        if path.startswith(("/api/telegram", "/api/game-data")):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.exception_handler(ValueError)
    async def _value_error(_: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        msgs = []
        for e in exc.errors()[:5]:
            loc = ".".join(str(p) for p in e.get("loc", []) if p not in ("body",))
            msgs.append(f"{loc}: {e.get('msg')}" if loc else e.get("msg"))
        errors = [{"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")} for e in exc.errors()[:20]]
        return JSONResponse(status_code=422, content={"detail": "; ".join(msgs), "errors": errors})

    def _history(source: str | None = None) -> list[float]:
        return db.get_multipliers(source)

    # ------------------------------------------------- estimation helpers
    engine_lock = threading.RLock()

    def _engine_cfg() -> estimator.EngineConfig:
        saved = db.get_kv("engine_config") or {}
        return estimator.EngineConfig(**EngineConfigIn(**saved).model_dump())

    def _round_brief(r: dict | None) -> dict | None:
        if not r:
            return None
        return {k: r.get(k) for k in ("id", "multiplier", "round_id", "played_at", "source", "created_at")}

    def _new_estimate(cfg: estimator.EngineConfig) -> dict | None:
        """Build and store a pending estimate from all current history (None if too little data)."""
        rows = db.get_round_rows(cfg.include_synthetic)
        if len(rows) < estimator.MIN_ROUNDS:
            return None
        payload = estimator.build([m for _, m in rows], cfg)
        payload["includes_synthetic"] = db.count_rounds()["synthetic"] if cfg.include_synthetic else 0
        payload["based_on_round"] = _round_brief(db.get_round(rows[-1][0]))
        est_id = db.create_estimate(rows[-1][0], len(rows), payload)
        return db.pending_estimate() if est_id else None

    def _refresh_estimate(reason: str) -> None:
        """History changed outside live entry: the pending estimate is no longer about 'the next round'."""
        with engine_lock:
            db.void_pending(reason)
            _new_estimate(_engine_cfg())

    def _estimate_out(e: dict | None) -> dict | None:
        if not e:
            return None
        return {"estimate_id": e["id"], "created_at": e["created_at"], "status": e["status"], **e["payload"]}

    # ------------------------------------------------------------- meta
    @app.get("/healthz", include_in_schema=False)
    def healthz():
        """Liveness probe for hosting platforms. Always open; reveals nothing about the data."""
        return {"status": "ok"}

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__, "rounds": db.count_rounds(), "notice": SAFETY_NOTICE,
                "data_source": DATA_SOURCE_NOTICE}

    # ----------------------------------------------------------- rounds
    @app.get("/api/rounds")
    def list_rounds(limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
                    source: SourceFilter = None):
        return {"counts": db.count_rounds(), "rounds": db.list_rounds(limit, offset, source)}

    @app.post("/api/rounds", status_code=201)
    def add_rounds(body: RoundsIn):
        n = db.add_rounds(body.multipliers, body.source)
        _refresh_estimate("History changed (bulk rounds added) before the next round was entered.")
        return {"added": n, "counts": db.count_rounds()}

    @app.post("/api/rounds/import-csv", status_code=201)
    def import_csv(body: CsvImportIn):
        records = parse_records(body.text)
        n = len(db.add_records(records, "csv"))
        _refresh_estimate("History changed (CSV import) before the next round was entered.")
        return {"added": n, "counts": db.count_rounds(),
                "with_round_id": sum(1 for r in records if r["round_id"]),
                "with_timestamp": sum(1 for r in records if r["played_at"])}

    @app.post("/api/rounds/synthetic", status_code=201)
    def add_synthetic(body: SyntheticIn):
        values = simulator.synthetic_rounds(body.count, body.house_edge, body.seed)
        n = db.add_rounds(values, "synthetic")
        _refresh_estimate("History changed (synthetic rounds added) before the next round was entered.")
        return {"added": n, "counts": db.count_rounds(),
                "warning": "These rounds are generated by a theoretical model and are NOT real game results. "
                           "They are stored with source='synthetic'."}

    @app.delete("/api/rounds/{round_id}")
    def delete_round(round_id: int):
        if not db.delete_round(round_id):
            raise HTTPException(404, "Round not found")
        _refresh_estimate("History changed (a round was deleted) before the next round was entered.")
        return {"deleted": 1, "counts": db.count_rounds()}

    @app.delete("/api/rounds")
    def clear_rounds(source: SourceFilter = None, confirm: bool = False):
        if not confirm:
            raise HTTPException(400, "Pass confirm=true to delete rounds.")
        n = db.clear_rounds(source)
        _refresh_estimate("History changed (rounds deleted) before the next round was entered.")
        return {"deleted": n, "counts": db.count_rounds()}

    # ------------------------------------------------- next-round estimation
    @app.get("/api/data-source")
    def data_source():
        gd = app.state.sync.status()
        return {"live_feed_available": gd["game_data_connected"], "game_data_state": gd["state"],
                "notice": DATA_SOURCE_NOTICE,
                "ingest_endpoint": "POST /api/live/round",
                "ingest_example": {"multiplier": 2.37, "round_id": "123456", "played_at": "2026-12-04T18:30:00Z"}}

    def _ingest(rec: dict, source: str = "manual") -> dict:
        """Store one completed round, score the pending estimate against it, estimate the next round."""
        with engine_lock:
            cfg = _engine_cfg()
            last_ts = db.latest_played_at()
            if rec.get("played_at") and last_ts and rec["played_at"] < last_ts:
                raise ValueError(f"Rounds must be entered in chronological order: played_at {rec['played_at']} "
                                 f"is earlier than the latest stored round ({last_ts}).")
            prev = db.last_round(cfg.include_synthetic)
            pending = db.pending_estimate()
            pk = db.add_records([{"multiplier": rec["multiplier"], "round_id": rec.get("round_id"),
                                  "played_at": rec.get("played_at"), "verified": rec.get("verified", False)}],
                                source)[0]
            new_round = db.get_round(pk)
            resolved = None
            voided = None
            if pending:
                if prev and pending["based_on_pk"] == prev["id"]:
                    ev = estimator.evaluate_estimate(pending["payload"], rec["multiplier"])
                    pl = pending["payload"]
                    ev["estimate"] = {"median": pl["median"], "intervals": pl["intervals"],
                                      "p_at_least_2": pl["p_at_least"]["2"], "primary_model": pl["primary_model"]}
                    ev["round"] = _round_brief(new_round)
                    ev["based_on_round"] = pl.get("based_on_round")
                    db.resolve_estimate(pending["id"], pk, rec["multiplier"], ev)
                    resolved = {"estimate_id": pending["id"], **ev}
                else:
                    voided = "History changed after the estimate was made; it was not scored."
                    db.void_pending(voided)
            new = _new_estimate(cfg)
        return {"round": _round_brief(new_round), "resolved_estimate": resolved, "voided_estimate": voided,
                "estimate": _estimate_out(new),
                "message": None if new else f"At least {estimator.MIN_ROUNDS} rounds are needed for an estimate."}

    def _bulk_feed(records: list[dict]) -> None:
        db.add_records(records, "feed")
        _refresh_estimate("History changed (feed backlog synchronised) before the next round was entered.")

    @app.post("/api/live/round", status_code=201)
    def live_round(body: LiveRoundIn):
        """Record a completed round, score the pending estimate against it, and estimate the next round."""
        try:
            return _ingest(body.model_dump(), "manual")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    @app.get("/api/estimate/current")
    def current_estimate():
        with engine_lock:
            e = db.pending_estimate()
            if e is None:
                e = _new_estimate(_engine_cfg())
        if e is None:
            cfg = _engine_cfg()
            return {"available": False, "rounds_needed": estimator.MIN_ROUNDS,
                    "rounds_available": len(db.get_round_rows(cfg.include_synthetic)),
                    "message": f"Not enough data: at least {estimator.MIN_ROUNDS} historical rounds are needed for an "
                               "estimate" + ("" if cfg.include_synthetic else " (synthetic rounds are excluded)") + "."}
        out = {"available": True, **_estimate_out(e)}
        out["latest_round"] = _round_brief(db.last_round())
        return out

    @app.post("/api/estimate/refresh")
    def refresh_estimate():
        _refresh_estimate("Superseded by a manual refresh.")
        return current_estimate()

    @app.get("/api/estimate/history")
    def estimate_history(limit: int = Query(100, ge=1, le=1000)):
        rows = []
        for e in db.resolved_estimates(limit):
            ev = e["evaluation"]
            p = ev["primary"]
            rows.append({
                "estimate_id": e["id"], "created_at": e["created_at"], "resolved_at": e["resolved_at"],
                "n_history": e["n_history"], "round": ev.get("round"), "based_on_round": ev.get("based_on_round"),
                "actual": e["actual"], "primary_model": ev["primary_model"], "estimate": ev.get("estimate"),
                "inside_50": p["inside_50"], "inside_80": p["inside_80"], "inside_90": p["inside_90"],
                "pit": p["pit"], "log_loss": p["log_loss"],
                "baseline_log_loss": ev["models"][estimator.BASELINE]["log_loss"],
                "log_loss_vs_baseline": p["log_loss_vs_baseline"],
            })
        return {"history": rows, "counts": db.estimate_counts()}

    @app.get("/api/estimate/evaluation")
    def estimate_evaluation():
        evals = [e["evaluation"] for e in db.resolved_estimates()]
        return {"live": estimator.live_summary(evals), "counts": db.estimate_counts(),
                "note": "Live record: each estimate was stored before the result it is scored against was entered. "
                        "This is the cleanest out-of-sample test of the engine."}

    @app.get("/api/estimate/backtest")
    def estimate_backtest():
        cfg = _engine_cfg()
        rows = db.get_round_rows(cfg.include_synthetic)
        if len(rows) < estimator.MIN_ROUNDS:
            raise HTTPException(404, f"At least {estimator.MIN_ROUNDS} historical rounds are needed.")
        return estimator.backtest_report([m for _, m in rows], cfg)

    @app.get("/api/estimate/config")
    def get_engine_config():
        return EngineConfigIn(**(db.get_kv("engine_config") or {})).model_dump()

    @app.put("/api/estimate/config")
    def put_engine_config(body: EngineConfigIn):
        db.set_kv("engine_config", body.model_dump())
        _refresh_estimate("Engine configuration changed.")
        return body.model_dump()

    @app.delete("/api/estimate/records")
    def clear_estimate_records(confirm: bool = False):
        if not confirm:
            raise HTTPException(400, "Pass confirm=true to delete the estimate record.")
        with engine_lock:
            n = db.clear_estimates()
        return {"deleted": n}

    # --------------------------------------------------------- analysis
    @app.get("/api/analysis")
    def get_analysis(threshold: float = Query(2.0, gt=1.0, le=1000), window: int = Query(50, ge=2, le=5000),
                     source: SourceFilter = None):
        values = _history(source)
        if not values:
            raise HTTPException(404, "No historical rounds yet. Add, import, or generate (synthetic) rounds first.")
        result = analysis.full_analysis(values, threshold=threshold, window=window)
        counts = db.count_rounds()
        result["data_sources"] = counts if source is None else {source: len(values)}
        result["contains_synthetic"] = (source in (None, "synthetic")) and counts["synthetic"] > 0
        return result

    @app.get("/api/report.md", response_class=PlainTextResponse)
    def report(threshold: float = Query(2.0, gt=1.0, le=1000), source: SourceFilter = None):
        values = _history(source)
        if not values:
            raise HTTPException(404, "No historical rounds yet.")
        counts = db.count_rounds()
        syn = counts["synthetic"] if source in (None, "synthetic") else 0
        md = analysis.markdown_report(values, threshold, source or "all sources", syn)
        return PlainTextResponse(md, media_type="text/markdown",
                                 headers={"Content-Disposition": 'attachment; filename="epic_rocket_report.md"'})

    # -------------------------------------------------------- settings
    @app.get("/api/settings")
    def get_settings():
        saved = db.get_settings()
        return SettingsIn(**saved).model_dump() if saved else SettingsIn().model_dump()

    @app.put("/api/settings")
    def put_settings(body: SettingsIn):
        db.save_settings(body.model_dump())
        return body.model_dump()

    # ------------------------------------------------------ simulation
    @app.post("/api/simulate/backtest")
    def run_backtest(body: BacktestIn):
        res = simulator.backtest(body.strategy.to_config(), _history())
        if body.save:
            r = res["result"]
            res["run_id"] = db.save_run("backtest", res["strategy"], res["config"], {
                k: r[k] for k in ("final_balance", "profit", "return_pct", "max_drawdown_pct",
                                  "rounds_played", "wins", "losses", "win_rate", "stop_reason")})
        return res

    @app.post("/api/simulate/monte-carlo")
    def run_monte_carlo(body: MonteCarloIn):
        res = simulator.monte_carlo(body.strategy.to_config(), body.simulations, body.source,
                                    _history() if body.source == "bootstrap" else [],
                                    body.house_edge, body.seed)
        if body.save:
            cfg = dict(res["config"], simulations=body.simulations, source=body.source,
                       house_edge=body.house_edge, seed=res["seed"])
            res["run_id"] = db.save_run("monte_carlo", res["strategy"], cfg, res["summary"])
        return res

    @app.post("/api/simulate/compare")
    def run_compare(body: CompareIn):
        res = simulator.compare_strategies([s.to_config() for s in body.strategies], body.simulations,
                                           body.source, _history() if body.source == "bootstrap" else [],
                                           body.house_edge, body.seed)
        if body.save:
            res["run_id"] = db.save_run(
                "compare", f"{len(body.strategies)} strategies",
                {"simulations": body.simulations, "source": body.source, "house_edge": body.house_edge,
                 "seed": res["seed"], "strategies": [s["config"] for s in res["strategies"]]},
                {"rows": [{"strategy": s["strategy"], **{k: s["summary"][k] for k in (
                    "median_final_balance", "mean_return_pct", "prob_profit", "prob_bankrupt",
                    "mean_max_drawdown_pct")}} for s in res["strategies"]]})
        return res

    # ------------------------------------------------------------ runs
    @app.get("/api/runs")
    def list_runs(limit: int = Query(50, ge=1, le=500)):
        return {"runs": db.list_runs(limit)}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: int):
        r = db.get_run(run_id)
        if not r:
            raise HTTPException(404, "Run not found")
        return r

    @app.delete("/api/runs/{run_id}")
    def delete_run(run_id: int):
        if not db.delete_run(run_id):
            raise HTTPException(404, "Run not found")
        return {"deleted": 1}

    # ------------------------------------------------------- dashboard
    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/ar", include_in_schema=False)
    def index_ar():
        """Arabic (RTL) screenshot-analysis dashboard."""
        return FileResponse(STATIC_DIR / "ar.html")

    app.state.ocr = register_images(app, db, _ingest, _refresh_estimate)
    app.state.sync = register_telegram(app, db, settings, lambda rec: _ingest(rec, "feed"), _bulk_feed)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    if access.enabled:
        app.add_middleware(BasicAuthMiddleware, settings=access)   # outermost: guards every route
    app.state.access_protected = access.enabled
    return app


app = create_app()
