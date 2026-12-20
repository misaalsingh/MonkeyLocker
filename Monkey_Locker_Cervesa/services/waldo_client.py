"""Waldo vector DB client.

Communicates with Waldo via its SQL-based gRPC API.
Used for semantic image search: insert embeddings, query by vector similarity.
"""

import logging
import os

import grpc

import vecdb_pb2
import vecdb_pb2_grpc

log = logging.getLogger(__name__)

WALDO_ADDR = os.getenv("WALDO_ADDR", "waldo.waldo.svc.cluster.local:50051")
WALDO_TABLE = os.getenv("WALDO_TABLE", "photos")
VECTOR_DIMS = 512  # CLIP ViT-B/32


def _format_vector(vec: list[float]) -> str:
    """Format a float vector as a Waldo SQL literal."""
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


class WaldoClient:
    def __init__(self, addr: str = None):
        self._addr = addr or WALDO_ADDR
        self._channel = None
        self._stub = None

    def _connect(self):
        if self._channel is None:
            self._channel = grpc.insecure_channel(self._addr)
            self._stub = vecdb_pb2_grpc.VecDBStub(self._channel)
            log.info("Connected to Waldo at %s", self._addr)

    def _execute(self, sql: str) -> str:
        self._connect()
        resp = self._stub.Execute(vecdb_pb2.QueryRequest(sql=sql), timeout=30)
        if resp.is_error:
            raise RuntimeError(f"Waldo error: {resp.result}")
        return resp.result

    def ensure_table(self):
        """Create the photos table if it doesn't exist."""
        sql = (
            f"CREATE TABLE IF NOT EXISTS {WALDO_TABLE} ("
            f"id INT PRIMARY KEY, "
            f"room_id VARCHAR(100), "
            f"file_path TEXT, "
            f"embedding VECTOR({VECTOR_DIMS})"
            f")"
        )
        try:
            self._execute(sql)
            log.info("Ensured Waldo table '%s' exists", WALDO_TABLE)
        except RuntimeError as e:
            if "already exists" in str(e).lower():
                log.info("Waldo table '%s' already exists", WALDO_TABLE)
            else:
                raise

    def search(self, query_vector: list[float], limit: int = 20, room_id: str = None) -> list[dict]:
        """Search for similar images by vector.

        Returns list of dicts with keys: id, room_id, file_path.
        """
        vec_literal = _format_vector(query_vector)

        if room_id:
            safe_room = room_id.replace("'", "''")
            sql = (
                f"SELECT * FROM {WALDO_TABLE} "
                f"WHERE embedding SIMILAR({vec_literal}) "
                f"AND room_id = '{safe_room}' "
                f"LIMIT {limit}"
            )
        else:
            sql = (
                f"SELECT * FROM {WALDO_TABLE} "
                f"WHERE embedding SIMILAR({vec_literal}) "
                f"LIMIT {limit}"
            )

        try:
            result = self._execute(sql)
            return _parse_waldo_result(result)
        except RuntimeError:
            log.exception("Waldo search failed")
            return []
        except grpc.RpcError:
            log.exception("Waldo gRPC error during search")
            return []

    @property
    def available(self) -> bool:
        """Check if Waldo is reachable."""
        try:
            self._connect()
            self._stub.Execute(
                vecdb_pb2.QueryRequest(sql="SELECT 1"),
                timeout=5,
            )
            return True
        except Exception:
            return False


def _parse_waldo_result(result: str) -> list[dict]:
    """Parse Waldo's pipe-delimited result string into a list of dicts.

    Waldo returns results formatted as:
      id | room_id | file_path | embedding
      1 | room-123 | path/to/img.jpg | [0.12,-0.45,...]
    """
    if not result or not result.strip():
        return []

    lines = result.strip().split("\n")
    if len(lines) < 2:
        return []

    # First line is the header
    headers = [h.strip() for h in lines[0].split("|")]
    rows = []
    for line in lines[1:]:
        if not line.strip():
            continue
        values = [v.strip() for v in line.split("|")]
        row = {}
        for i, header in enumerate(headers):
            if i < len(values) and header != "embedding":
                row[header] = values[i]
        rows.append(row)
    return rows
