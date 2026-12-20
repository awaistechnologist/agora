"""
Models API — /api/models (OpenRouter proxy)
"""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from backend.database import get_db
from backend.models.openrouter import ModelListResponse
from backend.services import settings_service, model_service

router = APIRouter(prefix="/api/models", tags=["models"])


@router.get("", response_model=ModelListResponse)
def list_models(db: Session = Depends(get_db)):
    """List tool-capable models with pricing (cached)."""
    api_key = settings_service.get_api_key(db)
    if not api_key:
        return ModelListResponse(models=[], total=0)
    return model_service.get_models(db, api_key)


@router.get("/refresh", response_model=ModelListResponse)
def refresh_models(db: Session = Depends(get_db)):
    """Force-refresh model list from OpenRouter."""
    api_key = settings_service.get_api_key(db)
    if not api_key:
        return ModelListResponse(models=[], total=0)
    return model_service.get_models(db, api_key, force_refresh=True)

@router.get("/test-free")
async def test_free_models(db: Session = Depends(get_db)):
    """Test every free OpenRouter model to see which ones answer right now.
    The catalogue and each tiny test call go through llm-sidecar."""
    import asyncio
    import json
    from fastapi.responses import StreamingResponse
    from llm_sidecar import catalogue
    from backend.services import model_picker
    from engine.llm import get_sidecar

    api_key = settings_service.get_api_key(db)

    async def event_stream():
        if not api_key:
            yield f"data: {json.dumps({'error': 'No API key set'})}\n\n"
            return

        yield f"data: {json.dumps({'status': 'fetching'})}\n\n"
        try:
            sc = get_sidecar(api_key)
            listed = await asyncio.to_thread(catalogue.openrouter_models, sc.config, True)
            free_models = [m.id for m in listed if m.is_free and not m.is_local]
        except Exception as e:
            yield f"data: {json.dumps({'error': f'Failed to fetch models: {str(e)}'})}\n\n"
            return

        yield f"data: {json.dumps({'status': 'testing', 'total': len(free_models)})}\n\n"
        for m in free_models:
            ok, _reason = await asyncio.to_thread(model_picker.pretest, db, m)
            yield f"data: {json.dumps({'model': m, 'result': 'success' if ok else 'failed'})}\n\n"

        yield f"data: {json.dumps({'status': 'done'})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")
