"""
프림(Prim) 알고리즘 기반 네비게이션 도로망 최소 비용 탐색 시각화 서버 (FastAPI / Cloud Run)
- 시작 거점(출발 교차로)으로부터 인접한 미방문 거점 중 최소 비용(거리/시간) 도로를
  탐욕적으로 선택하며 최소 신장 트리(MST)를 확장하는 과정을 단계별 스냅샷으로 반환합니다.
"""

import heapq
import math
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator, model_validator


# ============================================================================
# 1. FastAPI 애플리케이션 및 CORS 미들웨어 설정
# ============================================================================
app = FastAPI(
    title="AlgoNet Lab — Prim Navigation MST API",
    description="프림 알고리즘 기반 네비게이션 도로망 탐색 과정 및 단계별 히스토그램 스냅샷 API",
    version="1.0.0",
)

# Google Apps Script(GAS) 및 웹 클라이언트에서의 교차 출처 요청 허용
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================================
# 2. Pydantic 입력·출력 데이터 모델 정의 및 검증
# ============================================================================
class NodeInput(BaseModel):
    """네비게이션 거점(교차로/지점) 입력 모델"""

    id: str = Field(..., min_length=1, max_length=32, description="거점 고유 ID (예: V0, 서울역)")
    label: Optional[str] = Field(default=None, max_length=64, description="화면 표시용 거점 이름")
    x: Optional[float] = Field(default=None, description="시각화 캔버스 X 좌표 (선택)")
    y: Optional[float] = Field(default=None, description="시각화 캔버스 Y 좌표 (선택)")

    @field_validator("id")
    @classmethod
    def validate_id_strip(cls, value: str) -> str:
        """거점 ID 앞뒤 공백을 제거하고 빈 문자열 여부를 검사합니다."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("거점 ID는 공백일 수 없습니다.")
        return cleaned


class EdgeInput(BaseModel):
    """거점 간 도로(간선) 입력 모델"""

    u: str = Field(..., min_length=1, description="출발 거점 ID")
    v: str = Field(..., min_length=1, description="도착 거점 ID")
    weight: float = Field(..., gt=0, description="도로 가중치(거리 또는 소요 시간, 0보다 큰 값)")
    road_name: Optional[str] = Field(default=None, max_length=64, description="도로/구간 명칭 (선택)")

    @field_validator("u", "v")
    @classmethod
    def validate_endpoint(cls, value: str) -> str:
        """간선 양 끝 거점 ID 공백을 제거합니다."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("간선의 거점 ID는 공백일 수 없습니다.")
        return cleaned


class PrimRequest(BaseModel):
    """프림 알고리즘 실행 요청 모델"""

    nodes: List[NodeInput] = Field(..., min_length=2, description="네비게이션 거점 목록 (최소 2개)")
    edges: List[EdgeInput] = Field(..., min_length=1, description="도로 간선 목록 (최소 1개)")
    start_node: str = Field(..., min_length=1, description="탐색을 시작할 출발 거점 ID")

    @model_validator(mode="after")
    def validate_graph_integrity(self) -> "PrimRequest":
        """정점 중복, 간선 유효성(자기 루프·미등록 정점), 시작 정점 존재 여부를 검증합니다."""
        node_ids = [n.id for n in self.nodes]
        unique_ids = set(node_ids)

        if len(node_ids) != len(unique_ids):
            raise ValueError("중복된 거점 ID가 존재합니다.")

        start = self.start_node.strip()
        if start not in unique_ids:
            raise ValueError(f"시작 거점 '{start}'이(가) 거점 목록에 존재하지 않습니다.")
        self.start_node = start

        for idx, edge in enumerate(self.edges):
            if edge.u not in unique_ids:
                raise ValueError(f"{idx + 1}번째 간선의 출발 거점 '{edge.u}'이(가) 존재하지 않습니다.")
            if edge.v not in unique_ids:
                raise ValueError(f"{idx + 1}번째 간선의 도착 거점 '{edge.v}'이(가) 존재하지 않습니다.")
            if edge.u == edge.v:
                raise ValueError(f"자기 자신으로 연결되는 도로({edge.u} -> {edge.v})는 허용되지 않습니다.")

        return self


class EdgeSnapshot(BaseModel):
    """간선 스냅샷 모델"""

    u: str
    v: str
    weight: float
    road_name: Optional[str] = None


class ComplexityProgress(BaseModel):
    """시간 복잡도 진행 상태 메타데이터 모델"""

    big_o_heap: str = "O(E log V)"
    big_o_matrix: str = "O(V^2)"
    theoretical_heap_ops: float
    theoretical_matrix_ops: int
    current_ops: int
    progress_ratio: float


class PrimStepSnapshot(BaseModel):
    """프림 알고리즘 단일 단계(Step) 상태 스냅샷 모델"""

    step_index: int
    phase: str
    description: str
    selected_edge: Optional[EdgeSnapshot] = None
    active_node: Optional[str] = None
    visited: List[str]
    key: Dict[str, Optional[float]]
    parent: Dict[str, Optional[str]]
    mst_edges: List[EdgeSnapshot]
    candidate_edges: List[EdgeSnapshot]
    total_cost: float
    elapsed_ms: float
    operations: int
    complexity: ComplexityProgress


class PrimResponse(BaseModel):
    """프림 알고리즘 실행 전체 응답 모델"""

    start_node: str
    nodes: List[NodeInput]
    edges: List[EdgeInput]
    steps: List[PrimStepSnapshot]
    summary: Dict[str, Any]


# ============================================================================
# 3. 유틸리티 및 프림(Prim) 알고리즘 핵심 로직
# ============================================================================
def _serialize_keys(key_map: Dict[str, float]) -> Dict[str, Optional[float]]:
    """
    내부 계산용 무한대(math.inf) 값을 JSON 직렬화가 가능한 None으로 변환합니다.
    클라이언트 히스토그램에서는 None을 무한대(∞) 상태로 렌더링합니다.
    """
    return {
        node_id: (None if math.isinf(val) else round(val, 4))
        for node_id, val in key_map.items()
    }


def _collect_candidate_edges(
    visited_set: set,
    adjacency: Dict[str, List[Tuple[str, float, Optional[str]]]],
) -> List[EdgeSnapshot]:
    """
    현재 MST 집합(visited_set)과 미방문 거점 사이에 걸쳐 있는 후보 간선 목록을 수집합니다.
    시각화 캔버스에서 현재 탐색 가능한 경계(Cut) 도로를 하이라이트하는 데 사용됩니다.
    """
    candidates: List[EdgeSnapshot] = []
    seen_pairs = set()

    for u in sorted(visited_set):
        for v, w, road_name in adjacency.get(u, []):
            if v not in visited_set:
                pair_key = tuple(sorted((u, v)))
                if pair_key not in seen_pairs:
                    seen_pairs.add(pair_key)
                    candidates.append(
                        EdgeSnapshot(u=u, v=v, weight=w, road_name=road_name)
                    )
    return candidates


def run_prim_with_snapshots(request: PrimRequest) -> PrimResponse:
    """
    우선순위 큐(최소 힙) 기반 프림 알고리즘을 실행하고,
    초기화·정점 선택·인접 간선 완화(key 갱신) 과정을 단계별 스냅샷으로 기록합니다.
    """
    total_start_time = time.perf_counter()

    node_ids = [n.id for n in request.nodes]
    v_count = len(node_ids)
    e_count = len(request.edges)

    # 무방향 가중치 인접 리스트 구축 (중복 간선이 들어오면 더 작은 가중치도 모두 탐색 가능하도록 유지)
    adjacency: Dict[str, List[Tuple[str, float, Optional[str]]]] = {
        nid: [] for nid in node_ids
    }
    for edge in request.edges:
        adjacency[edge.u].append((edge.v, edge.weight, edge.road_name))
        adjacency[edge.v].append((edge.u, edge.weight, edge.road_name))

    # 이론적 시간 복잡도 기준치 계산: O(E log2 V) 및 O(V^2)
    log_v = math.log2(v_count) if v_count > 1 else 1.0
    theoretical_heap_ops = round(max(1.0, e_count * log_v), 2)
    theoretical_matrix_ops = max(1, v_count * v_count)

    # 알고리즘 상태 변수 초기화
    key_map: Dict[str, float] = {nid: math.inf for nid in node_ids}
    parent_map: Dict[str, Optional[str]] = {nid: None for nid in node_ids}
    visited_set: set = set()
    visited_order: List[str] = []
    mst_edges: List[EdgeSnapshot] = []
    total_cost: float = 0.0
    operations: int = 0
    steps: List[PrimStepSnapshot] = []

    def make_complexity(ops: int) -> ComplexityProgress:
        """현재 누적 연산 횟수를 바탕으로 시간 복잡도 진행 비율을 계산합니다."""
        ratio = min(1.0, round(ops / theoretical_heap_ops, 4))
        return ComplexityProgress(
            theoretical_heap_ops=theoretical_heap_ops,
            theoretical_matrix_ops=theoretical_matrix_ops,
            current_ops=ops,
            progress_ratio=ratio,
        )

    # ------------------------------------------------------------------------
    # Step 0: 시작 거점 초기화 스냅샷 기록
    # ------------------------------------------------------------------------
    step_start = time.perf_counter()
    key_map[request.start_node] = 0.0
    operations += 1  # 시작 정점 key=0 초기화 연산

    # 최소 힙 원소 형식: (key_가중치, 현재_거점_ID, 직전_연결_거점_ID, 도로명)
    min_heap: List[Tuple[float, str, Optional[str], Optional[str]]] = [
        (0.0, request.start_node, None, None)
    ]

    step_elapsed = round((time.perf_counter() - step_start) * 1000.0, 4)
    steps.append(
        PrimStepSnapshot(
            step_index=0,
            phase="INIT",
            description=f"출발 거점 '{request.start_node}'의 최소 연결 비용(key)을 0으로 초기화하고 탐색을 준비합니다.",
            selected_edge=None,
            active_node=request.start_node,
            visited=[],
            key=_serialize_keys(key_map),
            parent=dict(parent_map),
            mst_edges=[],
            candidate_edges=[],
            total_cost=0.0,
            elapsed_ms=step_elapsed,
            operations=operations,
            complexity=make_complexity(operations),
        )
    )

    # ------------------------------------------------------------------------
    # 메인 루프: 힙에서 최소 비용 미방문 거점을 꺼내 MST 확장
    # ------------------------------------------------------------------------
    while min_heap and len(visited_set) < v_count:
        step_start = time.perf_counter()

        weight, u, p_node, road_name = heapq.heappop(min_heap)
        operations += 1  # 힙 pop 연산

        # 이미 MST에 포함된 거점(오래된 힙 항목)은 건너뜀
        if u in visited_set:
            continue

        # 1) 현재 거점 u를 MST에 편입
        visited_set.add(u)
        visited_order.append(u)

        selected_edge: Optional[EdgeSnapshot] = None
        if p_node is not None:
            selected_edge = EdgeSnapshot(
                u=p_node,
                v=u,
                weight=round(weight, 4),
                road_name=road_name,
            )
            mst_edges.append(selected_edge)
            total_cost = round(total_cost + weight, 4)

        # 2) u와 인접한 미방문 거점들의 최소 연결 비용(key) 갱신
        updated_neighbors: List[str] = []
        for neighbor, edge_w, edge_road in adjacency[u]:
            operations += 1  # 인접 간선 확인 및 비교 연산
            if neighbor not in visited_set and edge_w < key_map[neighbor]:
                key_map[neighbor] = edge_w
                parent_map[neighbor] = u
                heapq.heappush(min_heap, (edge_w, neighbor, u, edge_road))
                operations += 1  # key 갱신 및 힙 push 연산
                updated_neighbors.append(f"{neighbor}({edge_w})")

        # 단계 설명 문구 구성
        if selected_edge is None:
            desc = f"출발 거점 '{u}'을(를) MST에 포함하고 인접 도로 후보를 탐색합니다."
        else:
            desc = (
                f"최소 비용 도로 '{selected_edge.u} → {selected_edge.v}' "
                f"(비용 {selected_edge.weight})를 선택해 '{u}'을(를) 연결했습니다."
            )
        if updated_neighbors:
            desc += f" 갱신된 후보 거점: {', '.join(updated_neighbors)}."

        step_elapsed = round((time.perf_counter() - step_start) * 1000.0, 4)
        steps.append(
            PrimStepSnapshot(
                step_index=len(steps),
                phase="EXPAND_MST",
                description=desc,
                selected_edge=selected_edge,
                active_node=u,
                visited=list(visited_order),
                key=_serialize_keys(key_map),
                parent=dict(parent_map),
                mst_edges=list(mst_edges),
                candidate_edges=_collect_candidate_edges(visited_set, adjacency),
                total_cost=total_cost,
                elapsed_ms=step_elapsed,
                operations=operations,
                complexity=make_complexity(operations),
            )
        )

    # ------------------------------------------------------------------------
    # 탐색 종료 및 연결성 검사 결과 요약
    # ------------------------------------------------------------------------
    unreachable_nodes = [nid for nid in node_ids if nid not in visited_set]
    is_connected = len(unreachable_nodes) == 0
    total_elapsed_ms = round((time.perf_counter() - total_start_time) * 1000.0, 4)

    summary = {
        "vertex_count": v_count,
        "edge_count": e_count,
        "total_steps": len(steps),
        "total_cost": total_cost,
        "total_operations": operations,
        "total_elapsed_ms": total_elapsed_ms,
        "is_connected": is_connected,
        "unreachable_nodes": unreachable_nodes,
        "complexity_heap": f"O(E log V) ≈ {theoretical_heap_ops} ops",
        "complexity_matrix": f"O(V^2) = {theoretical_matrix_ops} ops",
    }

    return PrimResponse(
        start_node=request.start_node,
        nodes=request.nodes,
        edges=request.edges,
        steps=steps,
        summary=summary,
    )


# ============================================================================
# 4. API 엔드포인트 정의
# ============================================================================
@app.get("/", tags=["Health"])
@app.get("/health", tags=["Health"])
def health_check() -> Dict[str, Any]:
    """Cloud Run 배포 검증 및 서비스 상태 확인용 헬스체크 엔드포인트"""
    return {
        "status": "ok",
        "service": "prim-navigation-mst",
        "message": "AlgoNet Lab Prim MST API is running.",
    }


@app.post("/api/prim/run", response_model=PrimResponse, tags=["Prim Algorithm"])
def execute_prim(request: PrimRequest) -> PrimResponse:
    """
    네비게이션 거점 및 도로 간선 데이터를 받아 프림(Prim) 알고리즘을 실행하고,
    단계별 히스토그램 및 MST 상태 스냅샷 배열을 반환합니다.
    """
    try:
        return run_prim_with_snapshots(request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ============================================================================
# 5. 로컬 실행 및 Cloud Run 컨테이너 진입점
# ============================================================================
if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
