"""监测仪离线读数导入 / 仪器匹配回执 / 逐瓶签收 / 时间依据补证 API。

路由统一挂在 /api 下；为兼容不同调用习惯，同一领域动作提供若干直观路径别名。
注意：本路由器在 routers 汇总中先于通用 resource 路由器注册，
使 /api/instrument/... 这类三段路径不会被 /api/{module}/{entry_id} 抢先匹配。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.services.instrument_import import InstrumentImportService

router = APIRouter(prefix="/api", tags=["仪器导入与匹配回执"])

svc = InstrumentImportService()


def _body(payload: dict[str, Any] | None) -> dict[str, Any]:
    return payload if isinstance(payload, dict) else {}


def _header_text(value: str | None) -> str | None:
    """HTTP 头按 latin-1 解码；若实际是 UTF-8 字节（如 curl 直送中文操作人）则修复。"""
    if not value:
        return value
    try:
        repaired = value.encode("latin-1").decode("utf-8")
        return repaired
    except (UnicodeEncodeError, UnicodeDecodeError):
        return value


def _with_phone_context(request: Request, payload: dict[str, Any] | None) -> dict[str, Any]:
    """两部手机调用时可用 X-Client-Id / X-Operator 头标识终端与操作人；body 显式值优先。"""
    body = dict(_body(payload))
    if not body.get("client"):
        body["client"] = (request.headers.get("x-client-id")
                          or request.headers.get("x-phone-id")
                          or request.headers.get("x-device-client"))
    if not body.get("operator"):
        body["operator"] = _header_text(
            request.headers.get("x-operator") or request.headers.get("x-user-name"))
    return body


# ════════════════════════════════════════════════════════════════
# 导入文件 + 仪器匹配回执
# ════════════════════════════════════════════════════════════════

@router.post("/instrument/import")
@router.post("/instrument/import-file")
@router.post("/instrument/import-readings")
@router.post("/instrument/reading-import")
def import_instrument_file(request: Request, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    """导入监测仪离线读数文件；校验文件设备编号与现场选中仪器是否一致并开立回执。"""
    return svc.import_reading_file(_with_phone_context(request, payload))


@router.get("/instrument/imports")
def list_instrument_imports(
    device_id: int | None = Query(default=None),
    bottle: str | None = Query(default=None),
    matched: bool | None = Query(default=None),
) -> dict[str, Any]:
    items = svc.list_imports(device_id=device_id, bottle=bottle, matched=matched)
    return {"items": items, "total": len(items)}


@router.get("/instrument/imports/{import_id}")
def get_instrument_import(import_id: int) -> dict[str, Any]:
    record = svc.get_import(import_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"导入记录 {import_id} 不存在")
    receipt = svc.get_receipt(record.get("回执id")) if record.get("回执id") else None
    return {"import": record, "receipt": receipt}


@router.get("/instrument/receipts")
def list_instrument_receipts(
    device_id: int | None = Query(default=None),
    bottle: str | None = Query(default=None),
    status: str | None = Query(default=None),
) -> dict[str, Any]:
    items = svc.list_receipts(device_id=device_id, bottle=bottle, status=status)
    return {"items": items, "total": len(items)}


@router.get("/instrument/receipts/{receipt_id}")
def get_instrument_receipt(receipt_id: int) -> dict[str, Any]:
    receipt = svc.get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"仪器匹配回执 {receipt_id} 不存在")
    imp = svc.get_import(receipt.get("import_id")) if receipt.get("import_id") else None
    return {"receipt": receipt, "import": imp}


# ════════════════════════════════════════════════════════════════
# 逐瓶签收 / 确认入账 / 时间依据 / 单行修正
# ════════════════════════════════════════════════════════════════

def _sign_kwargs(payload: dict[str, Any], row_key: str | None = None) -> dict[str, Any]:
    return dict(
        row_key=row_key or payload.get("row_key") or payload.get("行键"),
        bottle_no=payload.get("bottle_no") or payload.get("bottle") or payload.get("瓶号"),
        operator=payload.get("operator") or payload.get("操作人") or payload.get("签收人"),
        role=payload.get("role") or payload.get("角色"),
        client=payload.get("client") or payload.get("phone") or payload.get("手机标识") or payload.get("渠道"),
        timezone=payload.get("timezone") or payload.get("时区"),
        offset=payload.get("offset") or payload.get("时区偏移"),
        source=payload.get("source") or payload.get("依据来源"),
        evidence_id=payload.get("evidence_id") or payload.get("时间依据id"),
    )


@router.post("/instrument/receipts/{receipt_id}/sign")
def sign_receipt_bottle(receipt_id: int, request: Request,
                        payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.sign_bottle(receipt_id, **_sign_kwargs(_with_phone_context(request, payload)))


@router.post("/instrument/receipts/{receipt_id}/items/{row_key}/sign")
def sign_receipt_row(receipt_id: int, row_key: str, request: Request,
                     payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.sign_bottle(receipt_id,
                           **_sign_kwargs(_with_phone_context(request, payload), row_key=row_key))


def _confirm_kwargs(payload: dict[str, Any], row_key: str | None = None) -> dict[str, Any]:
    return dict(
        row_key=row_key or payload.get("row_key") or payload.get("行键"),
        bottle_no=payload.get("bottle_no") or payload.get("bottle") or payload.get("瓶号"),
        operator=payload.get("operator") or payload.get("操作人") or payload.get("确认人"),
        role=payload.get("role") or payload.get("角色"),
        client=payload.get("client") or payload.get("phone") or payload.get("手机标识") or payload.get("渠道"),
        evidence_id=payload.get("evidence_id") or payload.get("时间依据id"),
        offset=payload.get("offset") or payload.get("时区偏移"),
        timezone=payload.get("timezone") or payload.get("时区"),
        source=payload.get("source") or payload.get("依据来源"),
        label_text=payload.get("label_text") or payload.get("凭证说明") or payload.get("credential"),
        credential=payload.get("credential") or payload.get("凭证"),
        calibration_id=payload.get("calibration_id") or payload.get("校准请求id"),
    )


@router.post("/instrument/receipts/{receipt_id}/confirm")
def confirm_receipt_bottle(receipt_id: int, request: Request,
                            payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.confirm_bottle(receipt_id, **_confirm_kwargs(_with_phone_context(request, payload)))


@router.post("/instrument/receipts/{receipt_id}/items/{row_key}/confirm")
def confirm_receipt_row(receipt_id: int, row_key: str, request: Request,
                        payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.confirm_bottle(receipt_id,
                              **_confirm_kwargs(_with_phone_context(request, payload), row_key=row_key))


def _evidence_kwargs(payload: dict[str, Any], row_key: str | None = None) -> dict[str, Any]:
    return dict(
        row_key=row_key or payload.get("row_key") or payload.get("行键"),
        bottle_no=payload.get("bottle_no") or payload.get("bottle") or payload.get("瓶号"),
        source=payload.get("source") or payload.get("来源") or payload.get("来源类型") or "现场瓶签",
        offset=payload.get("offset") or payload.get("时区偏移"),
        timezone=payload.get("timezone") or payload.get("时区"),
        operator=payload.get("operator") or payload.get("操作人") or payload.get("提交人"),
        role=payload.get("role") or payload.get("角色") or payload.get("提交角色"),
        client=payload.get("client") or payload.get("phone") or payload.get("手机标识") or payload.get("渠道"),
        credential=payload.get("credential") or payload.get("凭证说明") or payload.get("凭证"),
        description=payload.get("description") or payload.get("说明"),
        note=payload.get("note") or payload.get("备注"),
        calibration_id=payload.get("calibration_id") or payload.get("校准请求id"),
    )


@router.post("/instrument/receipts/{receipt_id}/evidence")
def add_receipt_evidence(receipt_id: int, request: Request,
                         payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.add_time_evidence(receipt_id, **_evidence_kwargs(_with_phone_context(request, payload)))


@router.post("/instrument/receipts/{receipt_id}/items/{row_key}/evidence")
def add_receipt_row_evidence(receipt_id: int, row_key: str, request: Request,
                             payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.add_time_evidence(
        receipt_id, **_evidence_kwargs(_with_phone_context(request, payload), row_key=row_key))


@router.post("/instrument/receipts/{receipt_id}/correct")
def correct_receipt_bottle(receipt_id: int, request: Request,
                           payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    body = _with_phone_context(request, payload)
    corrections = body.get("corrections") or body.get("修正") or body.get("changes") or {}
    return svc.correct_item(
        receipt_id,
        row_key=body.get("row_key") or body.get("行键"),
        bottle_no=body.get("bottle_no") or body.get("bottle") or body.get("瓶号"),
        corrections=corrections,
        operator=body.get("operator") or body.get("操作人"),
        reason=body.get("reason") or body.get("原因"),
    )


@router.post("/instrument/receipts/{receipt_id}/items/{row_key}/correct")
def correct_receipt_row(receipt_id: int, row_key: str, request: Request,
                        payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    body = _with_phone_context(request, payload)
    corrections = body.get("corrections") or body.get("修正") or body.get("changes") or {}
    return svc.correct_item(
        receipt_id, row_key=row_key,
        bottle_no=body.get("bottle_no") or body.get("瓶号"),
        corrections=corrections,
        operator=body.get("operator") or body.get("操作人"),
        reason=body.get("reason") or body.get("原因"),
    )


# ── 不绑定回执路径的便捷动作（回执 id 放在 body）──────────────────────────

@router.post("/instrument/sign")
def sign_bottle_shortcut(request: Request, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    body = _with_phone_context(request, payload)
    receipt_id = body.get("receipt_id") or body.get("回执id") or body.get("receiptId")
    if receipt_id is None:
        raise HTTPException(status_code=422, detail="缺少 receipt_id")
    return svc.sign_bottle(int(receipt_id), **_sign_kwargs(body))


@router.post("/instrument/confirm")
def confirm_bottle_shortcut(request: Request, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    body = _with_phone_context(request, payload)
    receipt_id = body.get("receipt_id") or body.get("回执id") or body.get("receiptId")
    if receipt_id is None:
        raise HTTPException(status_code=422, detail="缺少 receipt_id")
    return svc.confirm_bottle(int(receipt_id), **_confirm_kwargs(body))


@router.post("/instrument/evidence")
def add_evidence_shortcut(request: Request, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    body = _with_phone_context(request, payload)
    receipt_id = body.get("receipt_id") or body.get("回执id") or body.get("receiptId")
    return svc.add_time_evidence(int(receipt_id) if receipt_id is not None else None,
                                 **_evidence_kwargs(body))


@router.post("/instrument/correct")
def correct_bottle_shortcut(request: Request, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    body = _with_phone_context(request, payload)
    receipt_id = body.get("receipt_id") or body.get("回执id")
    if receipt_id is None:
        raise HTTPException(status_code=422, detail="缺少 receipt_id")
    corrections = body.get("corrections") or body.get("修正") or {}
    return svc.correct_item(int(receipt_id),
                            row_key=body.get("row_key") or body.get("行键"),
                            bottle_no=body.get("bottle_no") or body.get("瓶号"),
                            corrections=corrections,
                            operator=body.get("operator") or body.get("操作人"),
                            reason=body.get("reason") or body.get("原因"))


# ════════════════════════════════════════════════════════════════
# 设备校准请求（迟到的 UTC+7 校准）
# ════════════════════════════════════════════════════════════════

def _calibration_kwargs(payload: dict[str, Any], device_id: Any = None) -> dict[str, Any]:
    body = _body(payload)
    return dict(
        device_id=device_id or body.get("device_id") or body.get("设备id"),
        device_no=body.get("device_no") or body.get("设备编号") or body.get("deviceCode"),
        offset=body.get("offset") or body.get("时区偏移"),
        timezone=body.get("timezone") or body.get("时区") or body.get("校准时区"),
        operator=body.get("operator") or body.get("校准员") or body.get("提交人"),
        officer=body.get("officer") or body.get("校准员"),
        role=body.get("role") or "校准员",
        client=body.get("client") or body.get("phone") or body.get("手机标识"),
        request_no=body.get("request_no") or body.get("请求编号"),
        note=body.get("note") or body.get("说明"),
        receipt_id=body.get("receipt_id") or body.get("回执id"),
        bottle_no=body.get("bottle_no") or body.get("瓶号"),
    )


@router.post("/instrument/calibration-requests")
@router.post("/instrument/calibrations")
def arrive_calibration(request: Request, payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.arrive_calibration(**_calibration_kwargs(_with_phone_context(request, payload)))


@router.post("/device/{device_id}/calibration-requests")
def arrive_device_calibration(device_id: int, request: Request,
                              payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return svc.arrive_calibration(
        **_calibration_kwargs(_with_phone_context(request, payload), device_id=device_id))


@router.get("/instrument/calibration-requests")
def list_calibration_requests(device_id: int | None = Query(default=None)) -> dict[str, Any]:
    items = svc.list_calibrations(device_id=device_id)
    return {"items": items, "total": len(items)}


# ════════════════════════════════════════════════════════════════
# 追溯：采样记录 ↔ 设备 ↔ 原导入 ↔ 回执
# ════════════════════════════════════════════════════════════════

@router.get("/instrument/trace")
def trace_bottle_query(
    bottle: str = Query(..., description="瓶号，如 B16"),
    receipt_id: int | None = Query(default=None),
    sample_id: int | None = Query(default=None),
) -> dict[str, Any]:
    return svc.trace_bottle(bottle, receipt_id=receipt_id, sample_id=sample_id)


@router.get("/instrument/bottles/{bottle_no}/trace")
def trace_bottle_path(bottle_no: str,
                      receipt_id: int | None = Query(default=None),
                      sample_id: int | None = Query(default=None)) -> dict[str, Any]:
    return svc.trace_bottle(bottle_no, receipt_id=receipt_id, sample_id=sample_id)


@router.get("/instrument/samples/{sample_id}/device")
def sample_device_link(sample_id: int) -> dict[str, Any]:
    result = svc.get_sample_device(sample_id)
    if result["sample"] is None:
        raise HTTPException(status_code=404, detail=f"采样记录 {sample_id} 不存在")
    return result


@router.get("/cross/sample/{sample_id}/instrument")
def cross_sample_instrument(sample_id: int) -> dict[str, Any]:
    """查采样记录与监测设备的关联，并接回仪器导入与回执。"""
    result = svc.get_sample_device(sample_id)
    sample = result["sample"]
    if sample is None:
        raise HTTPException(status_code=404, detail=f"采样记录 {sample_id} 不存在")
    trace = None
    if sample.get("瓶号"):
        trace = svc.trace_bottle(sample["瓶号"], sample_id=sample_id)
    return {"sample": sample, "device_links": result["devices"], "refs": result["refs"], "trace": trace}


# ════════════════════════════════════════════════════════════════
# 时区配置（只作默认值；已入账快照不受影响）
# ════════════════════════════════════════════════════════════════

@router.get("/instrument/timezone-config")
def get_timezone_config() -> dict[str, Any]:
    return svc.get_timezone_config()


@router.put("/instrument/timezone-config")
def update_timezone_config(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    body = _body(payload)
    return svc.update_timezone_config(
        offset=body.get("offset") or body.get("时区偏移"),
        timezone=body.get("timezone") or body.get("时区"),
        operator=body.get("operator") or body.get("操作人"),
    )
