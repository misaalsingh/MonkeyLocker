"""Semantic search endpoint.

Accepts a text query, encodes it with CLIP, queries Waldo for nearest
image embeddings, and returns matching images from Postgres.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session
from typing import List, Optional

from dependencies.auth import get_current_user
from models.images import Image
from models.rooms import RoomMember
from models.users import User
from services.db_connection import get_db
from services.storage import StorageService
from services.waldo_client import WaldoClient

log = logging.getLogger(__name__)

router = APIRouter()
storage = StorageService()
waldo = WaldoClient()

# CLIP text encoder — loaded lazily on first search request
_clip_model = None
_clip_tokenizer = None


def _get_clip():
    """Lazy-load CLIP model for text encoding."""
    global _clip_model, _clip_tokenizer
    if _clip_model is None:
        import open_clip
        import torch

        log.info("Loading CLIP text encoder (ViT-B-32)...")
        model, _, _ = open_clip.create_model_and_transforms(
            "ViT-B-32", pretrained="openai"
        )
        model.eval()
        _clip_model = model
        _clip_tokenizer = open_clip.get_tokenizer("ViT-B-32")
        log.info("CLIP text encoder loaded")
    return _clip_model, _clip_tokenizer


def _encode_text(query: str) -> list[float]:
    """Encode a text query into a CLIP embedding vector."""
    import torch

    model, tokenizer = _get_clip()
    tokens = tokenizer([query])
    with torch.no_grad():
        embedding = model.encode_text(tokens)
        embedding = embedding / embedding.norm(dim=-1, keepdim=True)
    return embedding.squeeze().tolist()


# --- Request/Response schemas ---

class SearchRequest(BaseModel):
    query: str
    room_id: Optional[int] = None
    limit: int = 20


class SearchResult(BaseModel):
    id: int
    room_id: int
    uploaded_by: Optional[int]
    image_url: str
    caption: Optional[str]

    class Config:
        from_attributes = True


class SearchResponse(BaseModel):
    query: str
    results: List[SearchResult]
    count: int


# --- Endpoint ---

@router.post("/semantic", response_model=SearchResponse)
def semantic_search(
    body: SearchRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Search images by natural language query using CLIP + Waldo."""
    if not body.query.strip():
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    if body.limit < 1 or body.limit > 100:
        raise HTTPException(status_code=400, detail="Limit must be between 1 and 100")

    # If room_id specified, verify membership
    if body.room_id:
        member = db.query(RoomMember).filter(
            RoomMember.room_id == body.room_id,
            RoomMember.user_id == current_user.id,
        ).first()
        if not member:
            raise HTTPException(status_code=403, detail="You are not a member of this room")

    # Check Waldo availability
    if not waldo.available:
        raise HTTPException(status_code=503, detail="Search is temporarily unavailable")

    # Encode query text with CLIP
    try:
        query_vector = _encode_text(body.query)
    except Exception:
        log.exception("CLIP text encoding failed")
        raise HTTPException(status_code=500, detail="Failed to process search query")

    # Query Waldo for nearest embeddings
    room_id_str = str(body.room_id) if body.room_id else None
    waldo_results = waldo.search(
        query_vector=query_vector,
        limit=body.limit,
        room_id=room_id_str,
    )

    if not waldo_results:
        return SearchResponse(query=body.query, results=[], count=0)

    # Get image IDs from Waldo results
    image_ids = []
    for row in waldo_results:
        try:
            image_ids.append(int(row["id"]))
        except (KeyError, ValueError):
            continue

    if not image_ids:
        return SearchResponse(query=body.query, results=[], count=0)

    # Fetch image metadata from Postgres
    images = db.query(Image).filter(Image.id.in_(image_ids)).all()
    images_by_id = {img.id: img for img in images}

    # Build results in Waldo's ranked order, filtering by room membership
    user_rooms = {
        rm.room_id
        for rm in db.query(RoomMember).filter(
            RoomMember.user_id == current_user.id
        ).all()
    }

    results = []
    for img_id in image_ids:
        img = images_by_id.get(img_id)
        if img and img.room_id in user_rooms:
            results.append(SearchResult(
                id=img.id,
                room_id=img.room_id,
                uploaded_by=img.uploaded_by,
                image_url=storage.get_file_url(img.filename),
                caption=img.caption,
            ))

    return SearchResponse(
        query=body.query,
        results=results,
        count=len(results),
    )
