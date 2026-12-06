"""复盘全景接口。见 services/review_panorama.py。"""
from __future__ import annotations
from typing import Optional, Union

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from services import review_panorama as rp

router = APIRouter(prefix="/api/panorama", tags=["panorama"])


class StepIn(BaseModel):
    label: Union[str, list, None] = None
    note: Optional[str] = ""


class PickIn(BaseModel):
    lane: Optional[str] = None
    note: Optional[str] = ""
    name: Optional[str] = ""


class RulesIn(BaseModel):
    rules: list


@router.get("")
async def get_panorama(date: str = "", refresh: int = 0):
    """某个复盘日的全景(默认最近一个有归类的交易日)。refresh=1 重算自动部分。"""
    return await rp.build(date or None, refresh=bool(refresh))


@router.get("/dates")
async def panorama_dates():
    return {"dates": await rp.saved_dates()}


@router.put("/{date}/step/{key}")
async def put_step(date: str, key: str, body: StepIn):
    try:
        return await rp.set_step(date, key, body.label, body.note or "")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.put("/{date}/pick/{code}")
async def put_pick(date: str, code: str, body: PickIn):
    try:
        return await rp.set_pick(date, code, body.lane or None, body.note or "", body.name or "")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/rules")
async def get_rules():
    return {"rules": await rp.get_rules(), "lanes": rp.LANES,
            "env_options": rp.STEPS[0]["options"], "mood_options": rp.STEPS[1]["options"]}


@router.put("/rules")
async def put_rules(body: RulesIn):
    return {"rules": await rp.set_rules(body.rules)}
