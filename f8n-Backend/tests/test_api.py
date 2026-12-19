def test_health(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.get_json()["status"] == "ok"


def test_list_blocks_returns_registry(client):
    resp = client.get("/api/blocks/")
    assert resp.status_code == 200
    types = {b["type"] for b in resp.get_json()}
    assert "source.exchange_ticker" in types
    assert "source.sentiment" in types
    assert "action.paper_buy" in types


def test_strategy_crud_happy_path(client):
    """No accounts, no auth - this is a free tool, so a strategy is usable by anyone
    who has its id, same as everything else in the API."""
    graph = {
        "nodes": [{"id": "a", "type": "source.exchange_ticker", "config": {"exchange": "binance", "symbol": "BTC/USDT"}}],
        "edges": [],
    }
    resp = client.post("/api/strategies", json={"name": "My Agent", "graph": graph})
    assert resp.status_code == 201
    strategy_id = resp.get_json()["id"]

    resp = client.get(f"/api/strategies/{strategy_id}")
    assert resp.status_code == 200
    assert resp.get_json()["graph"] == graph

    resp = client.get("/api/strategies")
    assert len(resp.get_json()) == 1

    resp = client.put(f"/api/strategies/{strategy_id}", json={"name": "Renamed Agent"})
    assert resp.status_code == 200
    assert resp.get_json()["name"] == "Renamed Agent"

    resp = client.delete(f"/api/strategies/{strategy_id}")
    assert resp.status_code == 204
    assert client.get(f"/api/strategies/{strategy_id}").status_code == 404


def test_get_missing_strategy_is_404(client):
    resp = client.get("/api/strategies/999")
    assert resp.status_code == 404


def test_strategy_rejects_cycle_and_incompatible_port_types(client):
    cyclic = {
        "nodes": [{"id": "a", "type": "logic.threshold", "config": {"operator": ">=", "threshold": 1}}],
        "edges": [{"source": "a", "sourceHandle": "triggered", "target": "a", "targetHandle": "value"}],
    }
    resp = client.post("/api/strategies", json={"name": "Cycle", "graph": cyclic})
    assert resp.status_code == 400

    mismatch = {
        "nodes": [
            {"id": "s", "type": "source.exchange_ticker", "config": {"exchange": "binance", "symbol": "BTC/USDT"}},
            {"id": "b", "type": "action.paper_buy", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.01}},
        ],
        "edges": [{"source": "s", "sourceHandle": "price", "target": "b", "targetHandle": "trigger"}],
    }
    resp2 = client.post("/api/strategies", json={"name": "BadEdge", "graph": mismatch})
    assert resp2.status_code == 400


def test_backtest_endpoint_validates_dates_and_capital(client):
    s = client.post("/api/strategies", json={"name": "Valid", "graph": {"nodes": [], "edges": []}}).get_json()

    r_bad_date = client.post(
        "/api/backtests",
        json={"strategy_id": s["id"], "start_date": "not-a-date", "end_date": "2026-12-20T00:00:00Z"},
    )
    assert r_bad_date.status_code == 400

    r_reversed = client.post(
        "/api/backtests",
        json={"strategy_id": s["id"], "start_date": "2026-12-20T00:00:00.000Z", "end_date": "2026-12-19T00:00:00.000Z"},
    )
    assert r_reversed.status_code == 400

    r_neg_cap = client.post(
        "/api/backtests",
        json={
            "strategy_id": s["id"],
            "start_date": "2026-12-19T00:00:00.000Z",
            "end_date": "2026-12-20T00:00:00.000Z",
            "starting_capital": -100,
        },
    )
    assert r_neg_cap.status_code == 400


def test_readiness_endpoint_reflects_backtest_and_safety_guard(client, app):
    graph = {
        "nodes": [
            {"id": "a", "type": "agent.llm_trader", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.01}},
            {"id": "g", "type": "safety.risk_guard", "config": {}},
        ],
        "edges": [{"source": "a", "sourceHandle": "signal", "target": "g", "targetHandle": "signal"}],
    }
    s = client.post("/api/strategies", json={"name": "Guarded", "graph": graph}).get_json()

    r_before = client.get(f"/api/paper-sessions/readiness/{s['id']}")
    assert r_before.status_code == 200
    assert r_before.get_json()["ready"] is False

    from datetime import datetime

    from app.extensions import db
    from app.models.backtest import BacktestRun

    run = BacktestRun(
        strategy_id=s["id"],
        start_date=datetime(2026, 12, 1),
        end_date=datetime(2026, 12, 2),
        starting_capital=10000.0,
        status="done",
        created_at=datetime(2099, 1, 1),
        summary_json={"max_drawdown_pct": 3.5, "agent_behavior": {"invalid_action_rate_pct": 0.0}},
    )
    db.session.add(run)
    db.session.commit()

    r_after = client.get(f"/api/paper-sessions/readiness/{s['id']}")
    assert r_after.status_code == 200
    assert r_after.get_json()["ready"] is True


def test_demo_blocks_schema_matches_backend_registry(client):
    """Schema-parity check: DEMO_BLOCKS in the frontend must stay identical to /api/blocks/."""
    import json
    from pathlib import Path

    blocks_ts_path = Path(__file__).resolve().parents[2] / "f8n" / "src" / "lib" / "demo" / "blocks.ts"
    text = blocks_ts_path.read_text(encoding="utf-8")
    backend_specs = client.get("/api/blocks/").get_json()
    for spec in backend_specs:
        assert f'type: "{spec["type"]}"' in text, f"Missing {spec['type']} in DEMO_BLOCKS"
        for port in spec["inputs"] + spec["outputs"]:
            assert f'name: "{port["name"]}"' in text, f"Missing port {port['name']} for {spec['type']} in DEMO_BLOCKS"
    assert len(backend_specs) >= 12
    assert json.dumps(backend_specs)  # serializable
