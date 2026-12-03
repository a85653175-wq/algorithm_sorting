"""
main.py FastAPI 서버 및 프림(Prim) 알고리즘 스냅샷 생성 검증 테스트
"""

from fastapi.testclient import TestClient
from main import app

client = TestClient(app)


def test_health_check():
    """헬스체크 엔드포인트가 HTTP 200과 정상 상태를 반환하는지 확인"""
    res = client.get("/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"


def test_prim_mst_connected_graph():
    """6개 거점 도로망에서 프림 MST 총 비용 및 단계별 스냅샷/메타데이터 검증"""
    payload = {
        "nodes": [{"id": f"V{i}"} for i in range(6)],
        "edges": [
            {"u": "V0", "v": "V1", "weight": 4},
            {"u": "V0", "v": "V2", "weight": 2},
            {"u": "V1", "v": "V2", "weight": 1},
            {"u": "V1", "v": "V3", "weight": 5},
            {"u": "V2", "v": "V3", "weight": 8},
            {"u": "V2", "v": "V4", "weight": 10},
            {"u": "V3", "v": "V4", "weight": 2},
            {"u": "V3", "v": "V5", "weight": 6},
            {"u": "V4", "v": "V5", "weight": 3},
        ],
        "start_node": "V0",
    }

    res = client.post("/api/prim/run", json=payload)
    assert res.status_code == 200
    data = res.json()

    assert data["summary"]["is_connected"] is True
    assert data["summary"]["total_cost"] == 13.0
    assert len(data["steps"]) == 7  # Step 0(INIT) + 6개 정점 편입

    # Step 0 검증
    step0 = data["steps"][0]
    assert step0["phase"] == "INIT"
    assert step0["visited"] == []
    assert step0["key"]["V0"] == 0.0
    assert step0["key"]["V1"] is None
    assert step0["total_cost"] == 0.0

    # 마지막 Step 검증
    last_step = data["steps"][-1]
    assert len(last_step["visited"]) == 6
    assert len(last_step["mst_edges"]) == 5
    assert last_step["total_cost"] == 13.0
    assert last_step["elapsed_ms"] >= 0.0
    assert last_step["operations"] > 0
    assert last_step["complexity"]["big_o_heap"] == "O(E log V)"
    assert last_step["complexity"]["big_o_matrix"] == "O(V^2)"


def test_prim_disconnected_graph():
    """비연결 거점이 포함된 경우 unreachable_nodes 및 is_connected=False 반환 확인"""
    payload = {
        "nodes": [{"id": "A"}, {"id": "B"}, {"id": "C"}],
        "edges": [{"u": "A", "v": "B", "weight": 5}],
        "start_node": "A",
    }
    res = client.post("/api/prim/run", json=payload)
    assert res.status_code == 200
    data = res.json()
    assert data["summary"]["is_connected"] is False
    assert data["summary"]["unreachable_nodes"] == ["C"]
    assert data["summary"]["total_cost"] == 5.0


def test_prim_validation_errors():
    """Pydantic 입력값 검증(음수 가중치, 자기 루프, 없는 시작 정점) 실패 시 422 반환"""
    # 1) 가중치 0 이하
    res1 = client.post(
        "/api/prim/run",
        json={
            "nodes": [{"id": "A"}, {"id": "B"}],
            "edges": [{"u": "A", "v": "B", "weight": 0}],
            "start_node": "A",
        },
    )
    assert res1.status_code == 422

    # 2) 자기 루프
    res2 = client.post(
        "/api/prim/run",
        json={
            "nodes": [{"id": "A"}, {"id": "B"}],
            "edges": [{"u": "A", "v": "A", "weight": 3}],
            "start_node": "A",
        },
    )
    assert res2.status_code == 422

    # 3) 존재하지 않는 시작 거점
    res3 = client.post(
        "/api/prim/run",
        json={
            "nodes": [{"id": "A"}, {"id": "B"}],
            "edges": [{"u": "A", "v": "B", "weight": 3}],
            "start_node": "Z",
        },
    )
    assert res3.status_code == 422
