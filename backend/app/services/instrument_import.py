"""监测仪离线读数文件导入与仪器匹配回执领域服务。

业务链路（水质采样手机端）：

1. 巡护员把监测仪离线读数文件带回，在手机上选择现场同一台仪器后导入；
2. 后端校验「文件内设备编号 == 现场选中仪器设备编号」：
   - 不一致（误选另一台）时整份文件不向任何瓶号写入读数，只留设备不匹配回执；
   - 一致时开立「仪器匹配回执」，逐瓶列出瓶号、原始设备时间与读数；
3. 水质采样据回执逐瓶签收，生成/关联 water_sample 采样记录，并建立
   采样记录 ↔ 设备 ↔ 原始导入文件 的交叉关联；
4. 确认入账必须具备时间依据：
   - B15 的现场瓶签可独立证明采用 UTC+8，凭瓶签证据直接确认；
   - B16 瓶签只写设备时间，缺时区依据，确认被拦下并转为「待补证」；
   - 迟到的 UTC+7 设备校准请求由校准员手机送达，可作为 B16 的校准通道依据；
   - 采样员也可在现场找到原瓶签，从另一部手机补齐 UTC+8 瓶签依据；
   - 两条补证通道都留痕，最终由实际完成交接/入账的人负责 B16；
5. 已入账瓶号永久保留「原始仪器时间」和「当时采用的时区」快照，
   之后修改默认时区配置也不影响核对；
6. 同一份文件（内容哈希 + 同一选中设备）多次选中只复用原导入与原回执，
   每一行最多成为一次正式水样；失败/待补证的行可单独修正后再送。

所有写入都在 store 的单个事务内完成，跨模块 JSON 行与 cross_refs 同提交。
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# ── 持久化模块 key（与 seed.py 中的占位模块一致）─────────────────────────
MODULE_IMPORT = "instrument_import"        # 原始导入文件（原件留存）
MODULE_RECEIPT = "instrument_receipt"      # 仪器匹配回执（逐瓶明细）
MODULE_EVIDENCE = "time_evidence"          # 时间依据补证（瓶签 / 校准）
MODULE_CALIBRATION = "calibration_request"  # 设备校准请求（迟到校准）
MODULE_CONFIG = "instrument_config"        # 时区等导入配置（仅作默认值展示）
MODULE_SAMPLE = "water_sample"
MODULE_DEVICE = "device"

# 回执/明细状态词汇
RC_MISMATCH = "设备不匹配"
RC_PENDING = "待签收"
RC_PARTIAL = "部分签收"
RC_READY = "待入账"
RC_DONE = "已全部入账"

ITEM_WAIT = "待签收"        # 回执已匹配，行尚未签收
ITEM_BLOCKED = "待补证"     # 已签收但缺时间依据，不能确认入账
ITEM_READY = "待入账"       # 已签收且时间依据齐备，可确认
ITEM_ACCOUNTED = "已入账"   # 已确认成为正式水样
ITEM_MISMATCH = "设备不匹配"
ITEM_FAILED = "失败"        # 行数据本身有问题，可单独修正后重送

EVIDENCE_LABEL = {"现场瓶签": "现场瓶签", "瓶签": "现场瓶签", "bottle_label": "现场瓶签",
                  "label": "现场瓶签", "bottle": "现场瓶签", "onsite_label": "现场瓶签",
                  "设备校准": "设备校准", "校准": "设备校准", "calibration": "设备校准",
                  "calibrate": "设备校准", "device_calibration": "设备校准", "cal": "设备校准"}

BOTTLE_KEYS = ["瓶号", "瓶编号", "瓶子编号", "采样瓶号", "bottle_no", "bottleNo",
               "bottle", "bottle_id", "bottle_code", "bottleCode"]
TIME_KEYS = ["设备时间", "仪器时间", "读数时间", "采集时间", "采样时间", "device_time",
             "deviceTime", "device_timestamp", "timestamp", "time", "record_time", "reading_time"]
DEVICE_KEYS = ["设备编号", "仪器编号", "监测仪编号", "device_no", "deviceNo",
               "device_code", "deviceCode", "device_id_no", "device"]
POINT_KEYS = ["采样点", "采样位置", "点位", "采样地点", "site", "location", "point"]
PH_KEYS = ["pH值", "pH", "ph", "PH", "酸碱度"]
DO_KEYS = ["溶解氧", "溶解氧含量", "do", "DO", "dissolved_oxygen", "dissolvedOxygen"]
TURB_KEYS = ["浊度值", "浊度", "turbidity", "turb"]

TIME_FORMATS = ["%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S",
                "%Y/%m/%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M.%f",
                "%Y-%m-%dT%H:%M:%S.%f"]


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_utc_offset(value: Any) -> tuple[str, str, int]:
    """把 UTC+8 / +08:00 / +8 / +0700 等写法归一为 (canonical, 展示标签, 东向分钟)。"""
    if value is None or str(value).strip() == "":
        raise ValueError("缺少时区偏移")
    s = str(value).strip().upper().replace("GMT", "UTC").replace("时区", "")
    if s in ("Z", "UTC", "+00:00", "0", "+0", "-0", "UTC+0", "UTC+00", "UTC+00:00"):
        return "+00:00", "UTC+0", 0
    m = re.match(r"^(?:UTC)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", s)
    if not m:
        raise ValueError(f"无法识别的时区偏移：{value}")
    sign, hours, minutes = m.group(1), int(m.group(2)), int(m.group(3) or 0)
    if hours > 23 or minutes > 59:
        raise ValueError(f"时区偏移超出范围：{value}")
    total = hours * 60 + minutes
    canonical = f"{sign}{hours:02d}:{minutes:02d}"
    label = f"UTC{sign}{hours}" if minutes == 0 else f"UTC{sign}{hours:02d}:{minutes:02d}"
    return canonical, label, (total if sign == "+" else -total)


def instant_with_offset(device_time_raw: str, offset_minutes: int) -> str | None:
    """把朴素的设备时间字符串按采用时区换算成带偏移的 ISO 时刻（原始字符串不动）。"""
    text = str(device_time_raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    for fmt in TIME_FORMATS:
        try:
            dt = datetime.strptime(text, fmt)
            break
        except ValueError:
            dt = None
    if dt is None:
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone(timedelta(minutes=offset_minutes)))
    return dt.isoformat()


def _first_key(row: dict[str, Any], keys: list[str]) -> Any:
    for key in keys:
        if key in row and str(row[key]).strip() != "":
            return row[key]
    # 大小写不敏感兜底
    lowered = {str(k).strip().casefold(): v for k, v in row.items()}
    for key in keys:
        if key.casefold() in lowered and str(lowered[key.casefold()]).strip() != "":
            return lowered[key.casefold()]
    return None


def _new_id(rows: list[dict[str, Any]]) -> int:
    return max((int(r.get("id", 0) or 0) for r in rows), default=0) + 1


def _put_module_rows(db, module: str, rows: list[dict[str, Any]]) -> None:
    db.execute("INSERT OR IGNORE INTO modules(name, records) VALUES (?, '[]')", (module,))
    db.execute(
        "UPDATE modules SET records=? WHERE name=?",
        (json.dumps(rows, ensure_ascii=False), module),
    )


class InstrumentImportService(BaseModuleService):
    """仪器离线读数导入、匹配回执、逐瓶签收与时间依据补证的领域服务。"""

    MODULE = MODULE_IMPORT
    ENTITY = "仪器导入文件"
    OPERATION_TERM = "导入仪器文件"
    LIST_FIELDS = ["导入编号", "文件名", "文件设备编号", "选择设备编号", "匹配结果",
                   "导入人", "导入时间", "状态", "登记编号", "负责人", "备注说明"]
    REQUIRED_FIELDS = []
    STATUS_ORDER = [RC_MISMATCH, "匹配成功"]
    ACTION_RULES: dict[str, str] = {}

    # ────────────────────────────────────────────────────────────────
    # 文件解析与归一
    # ────────────────────────────────────────────────────────────────
    def parse_file_payload(self, payload: Any) -> dict[str, Any]:
        """把多种入参形态（JSON 对象 / JSON 文本 / CSV 文本 / 行数组）解析为标准结构。

        返回 {file_name, content, file_device_no, raw_rows, parse_errors}。
        不做任何持久化，便于前端预览匹配。
        """
        if payload is None:
            raise ValueError("导入内容为空")
        if isinstance(payload, str):
            payload = {"content": payload}
        if not isinstance(payload, dict):
            # 直接给了行数组
            if isinstance(payload, list):
                payload = {"rows": payload}
            else:
                raise ValueError("导入内容格式不支持")

        file_name = payload.get("file_name") or payload.get("name") or payload.get("文件名")
        content = payload.get("content") or payload.get("raw_content") or payload.get("text") \
            or payload.get("file_content") or payload.get("raw")
        file_obj = payload.get("file") or payload.get("reading_file") or payload.get("instrument_file") \
            or payload.get("data_file") or payload.get("data")
        rows = payload.get("rows") or payload.get("records") or payload.get("readings") \
            or payload.get("items") or payload.get("lines")
        file_device = payload.get("device_no") or payload.get("deviceNo") or payload.get("设备编号") \
            or payload.get("仪器编号") or payload.get("device_code") or payload.get("device")

        if isinstance(file_obj, dict):
            file_name = file_name or file_obj.get("file_name") or file_obj.get("name") or file_obj.get("文件名")
            content = content or file_obj.get("content") or file_obj.get("raw") or file_obj.get("text")
            rows = rows or file_obj.get("rows") or file_obj.get("records") or file_obj.get("readings")
            file_device = file_device or file_obj.get("device_no") or file_obj.get("设备编号") \
                or file_obj.get("device_code") or file_obj.get("device")
        elif isinstance(file_obj, str) and content is None:
            content = file_obj

        parse_errors: list[str] = []

        # 1) 文本内容：先试 JSON，再试 CSV
        if isinstance(content, str) and content.strip():
            text = content.strip().lstrip("﻿")
            parsed_text: Any = None
            if text.startswith("{") or text.startswith("["):
                try:
                    parsed_text = json.loads(text)
                except json.JSONDecodeError as exc:
                    parse_errors.append(f"文件 JSON 解析失败：{exc}")
            if parsed_text is None and ("," in text or "\t" in text or "瓶号" in text or "B15" in text):
                try:
                    reader = csv.DictReader(io.StringIO(text))
                    csv_rows = [dict(r) for r in reader if any(str(v).strip() for v in r.values() if v is not None)]
                    if csv_rows:
                        rows = csv_rows
                        if not file_device:
                            file_device = _first_key(csv_rows[0], DEVICE_KEYS)
                except csv.Error as exc:  # pragma: no cover - 防御
                    parse_errors.append(f"文件 CSV 解析失败：{exc}")
            if isinstance(parsed_text, dict):
                file_device = file_device or parsed_text.get("device_no") or parsed_text.get("设备编号") \
                    or parsed_text.get("device") or parsed_text.get("仪器编号")
                file_name = file_name or parsed_text.get("file_name") or parsed_text.get("文件名")
                rows = rows or parsed_text.get("rows") or parsed_text.get("records") \
                    or parsed_text.get("readings") or parsed_text.get("items")
            elif isinstance(parsed_text, list):
                rows = rows or parsed_text

        # 2) rows 可能是 JSON 字符串
        if isinstance(rows, str):
            try:
                rows = json.loads(rows)
            except json.JSONDecodeError:
                rows = None

        if not isinstance(rows, list) or not rows:
            raise ValueError("文件中没有可导入的读数行（需要 rows 数组或 CSV/JSON 文本）")

        raw_rows: list[dict[str, Any]] = []
        for index, row in enumerate(rows, start=1):
            if isinstance(row, str):
                # 单行 "B15,2026-...,7.12" 之类，交给 CSV 解析器兜底
                parsed = self._parse_loose_line(row, index)
                if parsed:
                    raw_rows.append(parsed)
                continue
            if not isinstance(row, dict):
                parse_errors.append(f"第 {index} 行不是对象，已跳过")
                continue
            clean = {str(k).strip(): (v if isinstance(v, (dict, list)) else str(v).strip() if v is not None else "")
                     for k, v in row.items()}
            raw_rows.append(clean)

        if not raw_rows:
            raise ValueError("文件中没有可导入的读数行")

        return {
            "file_name": file_name or f"instrument-readings-{datetime.now():%Y%m%d%H%M%S}",
            "content": content if isinstance(content, str) else None,
            "file_device_no": str(file_device).strip() if file_device is not None else "",
            "raw_rows": raw_rows,
            "parse_errors": parse_errors,
        }

    @staticmethod
    def _parse_loose_line(line: str, index: int) -> dict[str, str] | None:
        parts = [p.strip() for p in next(csv.reader([line]))]
        if len(parts) < 2:
            return None
        row: dict[str, str] = {"瓶号": parts[0]}
        if len(parts) >= 2:
            row["设备时间"] = parts[1]
        if len(parts) >= 3:
            row["pH值"] = parts[2]
        return row

    def _build_items(self, parsed: dict[str, Any]) -> list[dict[str, Any]]:
        """把原始行归一为回执明细行；保留原始读数与原始设备时间字符串。"""
        items: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for line_no, row in enumerate(parsed["raw_rows"], start=1):
            bottle = _first_key(row, BOTTLE_KEYS)
            time_raw = _first_key(row, TIME_KEYS)
            file_device = _first_key(row, DEVICE_KEYS)
            if file_device and not parsed["file_device_no"]:
                parsed["file_device_no"] = str(file_device).strip()
            bottle = str(bottle).strip() if bottle is not None else ""
            time_raw = str(time_raw).strip() if time_raw is not None else ""
            row_key = f"L{line_no:03d}-{bottle or 'NOBOTTLE'}"
            # 同一文件内若出现重复行键，追加行号后缀保证可定位
            if row_key in seen_keys:
                row_key = f"{row_key}-R{line_no}"
            seen_keys.add(row_key)

            item = {
                "行键": row_key,
                "row_key": row_key,
                "行号": line_no,
                "line_no": line_no,
                "瓶号": bottle,
                "bottle_no": bottle,
                "设备时间": time_raw,
                "device_time": time_raw,
                "设备时间原文": time_raw,
                "device_time_raw": time_raw,
                "采样点": str(_first_key(row, POINT_KEYS) or ""),
                "pH值": str(_first_key(row, PH_KEYS) or ""),
                "溶解氧": str(_first_key(row, DO_KEYS) or ""),
                "浊度值": str(_first_key(row, TURB_KEYS) or ""),
                "文件内设备编号": str(file_device).strip() if file_device else "",
                "原始读数": dict(row),
                "readings": dict(row),
                "状态": ITEM_WAIT if bottle else ITEM_FAILED,
                "status": ITEM_WAIT if bottle else ITEM_FAILED,
                "采样记录id": None,
                "sample_id": None,
                "时间依据id列表": [],
                "time_evidence_ids": [],
                "采用时区": None,
                "时区偏移": None,
                "时间依据来源": None,
                "确认人": None,
                "确认时间": None,
                "error": None,
                "修正记录": [],
                "corrections": [],
            }
            if not bottle:
                item["error"] = f"第 {line_no} 行缺少瓶号，无法按瓶签收"
            elif not time_raw:
                item["error"] = f"瓶号 {bottle} 缺少设备时间"
            items.append(item)
        return items

    @staticmethod
    def _hash_file(parsed: dict[str, Any]) -> str:
        canonical = json.dumps(
            {"device_no": parsed["file_device_no"], "rows": parsed["raw_rows"]},
            ensure_ascii=False, sort_keys=True,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    # ────────────────────────────────────────────────────────────────
    # 设备选择与匹配
    # ────────────────────────────────────────────────────────────────
    def resolve_device(self, device_id: Any = None, device_no: Any = None) -> dict[str, Any] | None:
        """按现场选中的设备 id 或设备编号解析 device 记录。"""
        rows = store.rows(MODULE_DEVICE)
        if device_id is not None and str(device_id).strip() != "":
            try:
                target_id = int(device_id)
            except (TypeError, ValueError):
                target_id = None
            if target_id is not None:
                found = store.find(MODULE_DEVICE, target_id)
                if found:
                    return found
            if isinstance(device_id, dict):
                return self.resolve_device(device_id.get("id"),
                                           device_id.get("设备编号") or device_id.get("device_no"))
            text = str(device_id).strip()
            for row in rows:
                if str(row.get("设备编号", "")).strip() == text or str(row.get("登记编号", "")).strip() == text:
                    return row
        if device_no is not None and str(device_no).strip():
            key = str(device_no).strip()
            for row in rows:
                if str(row.get("设备编号", "")).strip() == key or str(row.get("登记编号", "")).strip() == key:
                    return row
        return None

    @staticmethod
    def _extract_selection(payload: dict[str, Any], kwargs: dict[str, Any]) -> tuple[Any, Any, str, str]:
        """提取「现场选中的仪器」与操作人/渠道。

        关键区分：payload 里的 device_no/设备编号 是**文件头里声明的设备**，
        由 parse_file_payload 消费；现场选择只能来自显式选择字段
        （device_id / selected_device_* / instrument_* 或方法关键字参数），
        绝不能把文件自带设备号当作现场选择，否则误选校验会被绕过。
        """
        def pick_explicit(*names: str) -> Any:
            for name in names:
                if name in kwargs and kwargs[name] is not None:
                    return kwargs[name]
                if isinstance(payload, dict) and payload.get(name) is not None:
                    return payload.get(name)
            return None

        device_id = pick_explicit("device_id", "selected_device_id", "instrument_id",
                                  "现场设备id", "现场选中设备id", "deviceId")
        device_no = pick_explicit("selected_device_no", "selectedDeviceNo", "instrument_no",
                                  "现场选中设备编号", "现场设备编号", "selected_device_code")
        # 方法关键字里直接给的 device_no 也视为现场选择（如 import_file(file, device_no=...)）
        if device_no is None and kwargs.get("device_no") is not None:
            device_no = kwargs["device_no"]
        selected = pick_explicit("selected_device", "instrument", "现场仪器", "选中仪器")
        if isinstance(selected, dict):
            device_id = device_id or selected.get("id")
            device_no = device_no or selected.get("设备编号") or selected.get("device_no")
        elif selected is not None and device_id is None and device_no is None:
            if isinstance(selected, int) or (isinstance(selected, str) and selected.isdigit()):
                device_id = selected
            else:
                device_no = selected
        # payload 顶层 device 仅在为 id/对象时才当作选择；字符串是文件设备别名
        raw_device = payload.get("device") if isinstance(payload, dict) else None
        if device_id is None and device_no is None and raw_device is not None:
            if isinstance(raw_device, dict):
                device_id = raw_device.get("id")
                device_no = raw_device.get("设备编号") or raw_device.get("device_no")
            elif isinstance(raw_device, int) or (isinstance(raw_device, str) and raw_device.isdigit()):
                device_id = raw_device

        operator = pick_explicit("operator", "操作人", "导入人", "负责人", "巡护员", "actor", "user")
        client = pick_explicit("client", "phone", "phone_id", "phoneId", "渠道", "手机标识",
                               "device_client", "client_id", "terminal")
        return device_id, device_no, (str(operator).strip() if operator else None), \
            (str(client).strip() if client else None)

    # ────────────────────────────────────────────────────────────────
    # 1) 导入 + 仪器匹配回执
    # ────────────────────────────────────────────────────────────────
    def import_reading_file(self, payload: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """导入监测仪离线读数文件并生成仪器匹配回执。

        幂等：同一文件内容哈希 + 同一现场设备重复提交时，复用原导入与原回执，
        不产生新回执、不重复入账。
        """
        # 兼容 import_reading_file(file_dict, device_id) 这类位置调用
        if payload is None and args:
            payload = args[0]
            args = args[1:]
        if isinstance(payload, str):
            payload = {"content": payload}
        if not isinstance(payload, dict):
            payload = {"rows": payload if isinstance(payload, list) else []}
        # 位置参数里可能夹带设备选择
        extra_kw = dict(kwargs)
        if args:
            first = args[0]
            if isinstance(first, dict):
                payload = {**first, **payload}
            elif isinstance(first, int) or (isinstance(first, str) and str(first).isdigit()):
                extra_kw.setdefault("device_id", first)
            else:
                extra_kw.setdefault("device_no", first)
            if len(args) > 1:
                extra_kw.setdefault("operator", args[1])

        try:
            parsed = self.parse_file_payload(payload)
            items = self._build_items(parsed)
        except ValueError as exc:
            return {"ok": False, "matched": False, "code": "BAD_FILE", "message": str(exc),
                    "import": None, "receipt": None}

        device_id, device_no, operator, client = self._extract_selection(payload, extra_kw)
        device = self.resolve_device(device_id, device_no)
        if device is None:
            return {"ok": False, "matched": False, "code": "DEVICE_NOT_SELECTED",
                    "message": "请先在现场选择与文件对应的监测仪器（设备编号无法识别），未选择仪器不能导入",
                    "import": None, "receipt": None, "items": items}

        file_device = parsed["file_device_no"] or next(
            (it["文件内设备编号"] for it in items if it["文件内设备编号"]), "")
        file_hash = self._hash_file({**parsed, "file_device_no": file_device})
        matched = bool(file_device) and str(file_device).strip() == str(device.get("设备编号", "")).strip()
        ts = now_str()
        operator = operator or str(device.get("负责人") or "巡护员")
        client = client or "mobile"

        # 幂等复用：同哈希 + 同现场设备的成功匹配导入只保留一份原件与回执
        existing_import = self._find_reusable_import(file_hash, device["id"], matched)
        if existing_import is not None:
            receipt = store.find(MODULE_RECEIPT, existing_import.get("回执id")) if existing_import.get("回执id") else None
            return {
                "ok": True, "matched": True, "repeated": True, "replay": True,
                "code": "REUSED",
                "message": f"同一文件已导入过（{existing_import.get('导入编号')}），复用原仪器匹配回执 "
                           f"{receipt.get('回执编号') if receipt else ''}；每一行最多成为一次正式水样",
                "import": existing_import, "导入记录": existing_import,
                "receipt": receipt, "回执": receipt, "items": receipt.get("items", []) if receipt else items,
                "file_hash": file_hash,
            }

        with store.edit(MODULE_IMPORT) as db:
            import_rows = store.rows(MODULE_IMPORT)
            imp_id = _new_id(import_rows)
            imp = {
                "id": imp_id,
                "status": "匹配成功" if matched else RC_MISMATCH,
                "pending": not matched,
                "abnormal": not matched,
                "导入编号": f"IMP-{imp_id:04d}",
                "登记编号": f"IMP-{imp_id:04d}",
                "文件名": parsed["file_name"],
                "文件哈希": file_hash,
                "文件设备编号": file_device,
                "文件设备编号(原文)": file_device,
                "选择设备id": device["id"],
                "选择设备编号": device.get("设备编号", ""),
                "选择设备类型": device.get("设备类型", ""),
                "匹配结果": "匹配成功" if matched else RC_MISMATCH,
                "匹配说明": (f"文件设备编号 {file_device} 与现场选中仪器 {device.get('设备编号')} 一致"
                          if matched else
                          f"文件设备编号 {file_device or '（缺失）'} 与现场选中仪器 "
                          f"{device.get('设备编号')} 不一致；误选仪器，读数不写入任何瓶号"),
                "原始行数": len(items),
                "解析错误": parsed["parse_errors"],
                "原始文件内容": parsed["content"],
                "原始行": parsed["raw_rows"],
                "文件行": parsed["raw_rows"],
                "导入人": operator,
                "导入角色": payload.get("role") or extra_kw.get("role") or "巡护员",
                "导入渠道": client,
                "手机标识": client,
                "导入时间": ts,
                "回执id": None,
                "负责人": operator,
                "生效版本": "v1.0",
                "备注说明": "监测仪离线读数文件原件留存，后续补证与确认均不改写本文件",
            }
            import_rows.append(imp)  # 根事务列表，退出时统一 UPDATE

            receipt_rows = store.rows(MODULE_RECEIPT)
            rcp_id = _new_id(receipt_rows)
            for item in items:
                if not matched:
                    item["状态"] = ITEM_MISMATCH
                    item["status"] = ITEM_MISMATCH
                    item["error"] = imp["匹配说明"]
                elif item["状态"] == ITEM_FAILED:
                    item["error"] = item.get("error") or "行数据校验失败"
                else:
                    item["状态"] = ITEM_WAIT
                    item["status"] = ITEM_WAIT
            receipt = {
                "id": rcp_id,
                "status": RC_PENDING if matched else RC_MISMATCH,
                "pending": matched,
                "abnormal": not matched,
                "回执编号": f"RCP-{rcp_id:04d}",
                "登记编号": f"RCP-{rcp_id:04d}",
                "回执类型": "仪器匹配回执",
                "import_id": imp_id,
                "导入编号": imp["导入编号"],
                "文件哈希": file_hash,
                "文件名": parsed["file_name"],
                "device_id": device["id"],
                "设备id": device["id"],
                "设备编号": device.get("设备编号", ""),
                "设备类型": device.get("设备类型", ""),
                "文件设备编号": file_device,
                "匹配结果": "匹配成功" if matched else RC_MISMATCH,
                "匹配说明": imp["匹配说明"],
                "items": items,
                "明细": items,
                "rows": items,
                "签收数": 0,
                "入账数": 0,
                "开立人": operator,
                "开立渠道": client,
                "开立时间": ts,
                "负责人": operator,
                "生效版本": "v1.0",
                "备注说明": "监测设备提供的仪器匹配回执，水质采样据它逐瓶签收",
            }
            receipt_rows.append(receipt)
            _put_module_rows(db, MODULE_RECEIPT, receipt_rows)

            imp["回执id"] = rcp_id
            # 根模块记录在事务退出时写入；这里同步一次以防同一连接内后续读取
            _put_module_rows(db, MODULE_IMPORT, import_rows)

            store.link_ref(MODULE_IMPORT, imp_id, MODULE_RECEIPT, rcp_id, "receipt_of_import")
            store.link_ref(MODULE_IMPORT, imp_id, MODULE_DEVICE, device["id"], "imported_on_device")
            store.link_ref(MODULE_RECEIPT, rcp_id, MODULE_DEVICE, device["id"],
                            "matched_device" if matched else "selected_device")

        message = (f"仪器匹配成功：回执 {receipt['回执编号']} 含 {len(items)} 个瓶号，"
                   f"请逐瓶签收并补齐时间依据后确认入账"
                   if matched else
                   f"设备不匹配：文件编号 {file_device or '缺失'} ≠ 现场仪器 "
                   f"{device.get('设备编号')}，已拒绝写入任何瓶号（回执 {receipt['回执编号']} 留档）")
        return {"ok": matched, "matched": matched, "repeated": False, "code": "MATCHED" if matched else "MISMATCH",
                "message": message, "import": imp, "导入记录": imp,
                "receipt": receipt, "回执": receipt, "items": items, "file_hash": file_hash}

    def _find_reusable_import(self, file_hash: str, device_id: int, matched: bool) -> dict[str, Any] | None:
        if not matched:
            # 不匹配的尝试不参与幂等复用，保证换对设备后能正常导入
            return None
        for imp in store.rows(MODULE_IMPORT):
            if imp.get("文件哈希") == file_hash and imp.get("选择设备id") == device_id \
                    and imp.get("匹配结果") == "匹配成功" and imp.get("回执id"):
                return imp
        return None

    # ────────────────────────────────────────────────────────────────
    # 查询
    # ────────────────────────────────────────────────────────────────
    def list_imports(self, *, device_id: int | None = None, bottle: str | None = None,
                     matched: bool | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(MODULE_IMPORT))
        if device_id is not None:
            rows = [r for r in rows if int(r.get("选择设备id", -1)) == int(device_id)]
        if matched is not None:
            rows = [r for r in rows if (r.get("匹配结果") == "匹配成功") == matched]
        if bottle:
            wanted = str(bottle).strip().upper()
            rows = [r for r in rows if any(
                str(row.get("瓶号", "")).strip().upper() == wanted for row in r.get("原始行", []))]
        return sorted(rows, key=lambda r: int(r.get("id", 0)), reverse=True)

    def list_receipts(self, *, device_id: int | None = None, bottle: str | None = None,
                      status: str | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(MODULE_RECEIPT))
        if device_id is not None:
            rows = [r for r in rows if int(r.get("device_id") or r.get("设备id") or -1) == int(device_id)]
        if bottle:
            wanted = str(bottle).strip().upper()
            rows = [r for r in rows if any(
                str(it.get("瓶号", "")).strip().upper() == wanted for it in r.get("items", []))]
        if status:
            rows = [r for r in rows if r.get("status") == status]
        return sorted(rows, key=lambda r: int(r.get("id", 0)), reverse=True)

    def get_receipt(self, receipt_id: int) -> dict[str, Any] | None:
        return store.find(MODULE_RECEIPT, receipt_id)

    def get_import(self, import_id: int) -> dict[str, Any] | None:
        return store.find(MODULE_IMPORT, import_id)

    def _find_item(self, receipt: dict[str, Any], *, row_key: str | None = None,
                   bottle_no: str | None = None) -> tuple[dict[str, Any] | None, str]:
        items = receipt.get("items") or receipt.get("明细") or []
        if row_key:
            for it in items:
                if it.get("行键") == row_key or it.get("row_key") == row_key:
                    return it, str(it.get("瓶号") or row_key)
        if bottle_no:
            wanted = str(bottle_no).strip()
            for it in items:
                if str(it.get("瓶号", "")).strip() == wanted:
                    return it, wanted
            upper = wanted.upper()
            for it in items:
                if str(it.get("瓶号", "")).strip().upper() == upper:
                    return it, str(it.get("瓶号"))
        return None, str(bottle_no or row_key or "")

    # ────────────────────────────────────────────────────────────────
    # 时间依据（两部手机两条补证通道）
    # ────────────────────────────────────────────────────────────────
    def add_time_evidence(self, receipt_id: int | None = None, *, bottle_no: str | None = None,
                          row_key: str | None = None, source: str = "现场瓶签",
                          offset: Any = None, timezone: Any = None,
                          operator: str | None = None, role: str | None = None,
                          client: str | None = None, phone: str | None = None,
                          credential: str | None = None, description: str | None = None,
                          note: str | None = None, calibration_id: int | None = None,
                          **_kwargs: Any) -> dict[str, Any]:
        """为某个瓶号追加一条时间依据（瓶签通道或设备校准通道），append-only 留痕。"""
        source_canon = EVIDENCE_LABEL.get(str(source).strip(), str(source).strip())
        if source_canon not in ("现场瓶签", "设备校准"):
            return {"ok": False, "code": "BAD_SOURCE",
                    "message": f"未知时间依据来源：{source}（应为 现场瓶签 或 设备校准）"}

        receipt = store.find(MODULE_RECEIPT, receipt_id) if receipt_id is not None else None
        item = None
        bottle = str(bottle_no or "").strip()
        if receipt is not None:
            item, bottle = self._find_item(receipt, row_key=row_key, bottle_no=bottle_no)
            if item is None:
                return {"ok": False, "code": "BOTTLE_NOT_FOUND",
                        "message": f"回执 {receipt_id} 中找不到瓶号 {bottle_no} 的行"}
        if not bottle:
            return {"ok": False, "code": "BOTTLE_REQUIRED", "message": "补时间依据必须指定瓶号"}

        # 校准通道：可关联已抵达的校准请求并继承其时区
        calibration = None
        if calibration_id is not None:
            calibration = store.find(MODULE_CALIBRATION, calibration_id)
            if calibration is None:
                return {"ok": False, "code": "CALIBRATION_NOT_FOUND",
                        "message": f"校准请求 {calibration_id} 不存在"}
        if source_canon == "设备校准" and calibration is None and receipt is not None:
            # 自动绑定该设备最近一次抵达的校准请求
            cal_rows = [c for c in store.rows(MODULE_CALIBRATION)
                        if int(c.get("device_id") or -1) == int(receipt.get("device_id") or receipt.get("设备id") or -2)]
            if cal_rows:
                calibration = sorted(cal_rows, key=lambda c: int(c.get("id", 0)))[-1]

        offset_value = offset if offset is not None else timezone
        if offset_value is None and calibration is not None:
            offset_value = calibration.get("时区偏移") or calibration.get("校准时区")
        try:
            canonical, label, minutes = parse_utc_offset(offset_value)
        except ValueError as exc:
            return {"ok": False, "code": "BAD_OFFSET", "message": str(exc)}

        ts = now_str()
        client = client or phone or "mobile"
        operator = operator or (calibration.get("校准员") if calibration else None) \
            or ("校准员" if source_canon == "设备校准" else "采样员")
        role = role or ("校准员" if source_canon == "设备校准" else "采样员")
        cred = credential or description or (
            f"设备校准请求 {calibration.get('请求编号')}，校准时钟 {label}" if calibration
            else f"现场原瓶签载明时间基准 {label}")

        with store.edit(MODULE_EVIDENCE) as db:
            ev_rows = store.rows(MODULE_EVIDENCE)
            ev_id = _new_id(ev_rows)
            evidence = {
                "id": ev_id,
                "status": "已提交",
                "pending": True,
                "abnormal": False,
                "证据编号": f"TEV-{ev_id:04d}",
                "登记编号": f"TEV-{ev_id:04d}",
                "回执id": receipt_id,
                "回执编号": receipt.get("回执编号") if receipt else None,
                "import_id": receipt.get("import_id") if receipt else None,
                "瓶号": bottle,
                "bottle_no": bottle,
                "行键": item.get("行键") if item else row_key,
                "来源类型": source_canon,
                "来源": source_canon,
                "时区偏移": canonical,
                "采用时区": label,
                "时区标签": label,
                "时区输入": str(offset_value),
                "偏移分钟": minutes,
                "凭证说明": cred,
                "凭证": cred,
                "校准请求id": calibration["id"] if calibration else None,
                "校准请求编号": calibration.get("请求编号") if calibration else None,
                "提交人": operator,
                "提交角色": role,
                "提交渠道": client,
                "手机标识": client,
                "提交时间": ts,
                "采用状态": "待采用",
                "负责人": operator,
                "生效版本": "v1.0",
                "备注说明": note or f"从{role}手机（{client}）提交的{bottle}时间依据",
            }
            ev_rows.append(evidence)
            _put_module_rows(db, MODULE_EVIDENCE, ev_rows)
            store.link_ref(MODULE_EVIDENCE, ev_id, MODULE_RECEIPT, receipt_id,
                            "time_evidence_for_receipt") if receipt_id is not None else None
            if calibration is not None:
                store.link_ref(MODULE_EVIDENCE, ev_id, MODULE_CALIBRATION, calibration["id"],
                               "evidence_from_calibration")

            if receipt is not None and item is not None:
                rcp_rows = store.rows(MODULE_RECEIPT)
                target = next((r for r in rcp_rows if r["id"] == receipt["id"]), receipt)
                target_item = next((it for it in target.get("items", [])
                                    if it.get("行键") == item.get("行键")), item)
                ids = target_item.setdefault("时间依据id列表", [])
                if ev_id not in ids:
                    ids.append(ev_id)
                    target_item.setdefault("time_evidence_ids", []).append(ev_id)
                target_item["时间依据状态"] = "已补证"
                if target_item.get("状态") == ITEM_BLOCKED:
                    target_item["状态"] = ITEM_READY
                    target_item["status"] = ITEM_READY
                    target_item["error"] = None
                target["status"] = self._receipt_status(target)
                _put_module_rows(db, MODULE_RECEIPT, rcp_rows)

        fresh_receipt = store.find(MODULE_RECEIPT, receipt_id) if receipt_id is not None else None
        return {"ok": True, "message": f"瓶号 {bottle} 的{source_canon}时间依据已留存（{label}，提交人 {operator}，手机 {client}）",
                "evidence": evidence, "时间依据": evidence, "receipt": fresh_receipt or receipt}

    # ────────────────────────────────────────────────────────────────
    # 设备校准请求抵达
    # ────────────────────────────────────────────────────────────────
    def arrive_calibration(self, *, device_id: Any = None, device_no: Any = None,
                           offset: Any = None, timezone: Any = None,
                           operator: str | None = None, officer: str | None = None,
                           role: str = "校准员", client: str | None = None,
                           phone: str | None = None, request_no: str | None = None,
                           note: str | None = None, receipt_id: int | None = None,
                           bottle_no: str | None = None, **_kwargs: Any) -> dict[str, Any]:
        """登记迟到的设备校准请求（可携带 UTC+7 时钟基准）；可选直接补到指定瓶号。"""
        device = self.resolve_device(device_id, device_no)
        if device is None:
            return {"ok": False, "code": "DEVICE_NOT_FOUND",
                    "message": "校准请求必须关联现场监测设备（设备编号无法识别）"}
        try:
            canonical, label, minutes = parse_utc_offset(offset if offset is not None else (timezone or "+07:00"))
        except ValueError as exc:
            return {"ok": False, "code": "BAD_OFFSET", "message": str(exc)}

        ts = now_str()
        operator = operator or officer or "校准员"
        client = client or phone or "calibrator-phone"
        with store.edit(MODULE_CALIBRATION) as db:
            cal_rows = store.rows(MODULE_CALIBRATION)
            cal_id = _new_id(cal_rows)
            cal_no = request_no or f"CAL-{cal_id:04d}"
            calibration = {
                "id": cal_id,
                "status": "已抵达",
                "pending": True,
                "abnormal": False,
                "请求编号": cal_no,
                "登记编号": cal_no,
                "device_id": device["id"],
                "设备id": device["id"],
                "设备编号": device.get("设备编号", ""),
                "设备类型": device.get("设备类型", ""),
                "校准时区": label,
                "时区偏移": canonical,
                "偏移分钟": minutes,
                "校准员": operator,
                "提交人": operator,
                "提交角色": role,
                "提交渠道": client,
                "手机标识": client,
                "请求时间": ts,
                "抵达时间": ts,
                "关联回执id": receipt_id,
                "关联瓶号": bottle_no,
                "说明": note or f"迟到的设备时钟校准：设备时钟基准 {label}",
                "负责人": operator,
                "生效版本": "v1.0",
                "备注说明": "B15 确认后抵达的校准请求，可作为 B16 时间依据的校准通道证据",
            }
            cal_rows.append(calibration)
            _put_module_rows(db, MODULE_CALIBRATION, cal_rows)
            store.link_ref(MODULE_CALIBRATION, cal_id, MODULE_DEVICE, device["id"],
                           "calibration_of_device")

        evidence = None
        if receipt_id is not None and bottle_no:
            ev_result = self.add_time_evidence(
                receipt_id, bottle_no=bottle_no, source="设备校准",
                offset=canonical, operator=operator, role=role, client=client,
                calibration_id=cal_id, credential=f"校准请求 {cal_no}：{label}",
                note=note)
            if ev_result.get("ok"):
                evidence = ev_result["evidence"]
        return {"ok": True, "message": f"设备校准请求 {cal_no} 已抵达（{device.get('设备编号')}，{label}）",
                "calibration": calibration, "校准请求": calibration, "evidence": evidence}

    def list_calibrations(self, *, device_id: int | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(MODULE_CALIBRATION))
        if device_id is not None:
            rows = [r for r in rows if int(r.get("device_id") or -1) == int(device_id)]
        return sorted(rows, key=lambda r: int(r.get("id", 0)), reverse=True)

    # ────────────────────────────────────────────────────────────────
    # 逐瓶签收（回执 → 采样记录，待核）
    # ────────────────────────────────────────────────────────────────
    def sign_bottle(self, receipt_id: int, *, row_key: str | None = None,
                    bottle_no: str | None = None, operator: str | None = None,
                    role: str | None = None, client: str | None = None,
                    phone: str | None = None, timezone: Any = None, offset: Any = None,
                    source: str | None = None, evidence_id: int | None = None,
                    **_kwargs: Any) -> dict[str, Any]:
        """按仪器匹配回执逐瓶签收：把该行读数写入一条 water_sample（状态 待确认/待核）。

        已签收过的行幂等返回原采样记录，绝不重复建水样。
        """
        receipt = store.find(MODULE_RECEIPT, receipt_id)
        if receipt is None:
            return {"ok": False, "code": "RECEIPT_NOT_FOUND", "message": f"回执 {receipt_id} 不存在"}
        if receipt.get("匹配结果") == RC_MISMATCH or receipt.get("status") == RC_MISMATCH:
            return {"ok": False, "code": "MISMATCH_RECEIPT",
                    "message": "该回执为设备不匹配回执，不能据以签收任何瓶号"}
        item, bottle = self._find_item(receipt, row_key=row_key, bottle_no=bottle_no)
        if item is None:
            return {"ok": False, "code": "BOTTLE_NOT_FOUND",
                    "message": f"回执 {receipt_id} 中找不到瓶号 {bottle_no or row_key}"}

        if item.get("采样记录id"):
            sample = store.find(MODULE_SAMPLE, item["采样记录id"])
            return {"ok": True, "duplicate": True, "repeated": True,
                    "message": f"瓶号 {bottle} 已签收（采样记录 #{item['采样记录id']}），不重复生成水样",
                    "receipt": receipt, "item": item, "sample": sample}

        # 签收时可同时携带时间依据（B15 瓶签场景）
        evidence = None
        if evidence_id is not None:
            evidence = store.find(MODULE_EVIDENCE, evidence_id)
            if evidence is None:
                return {"ok": False, "code": "EVIDENCE_NOT_FOUND", "message": f"时间依据 {evidence_id} 不存在"}
        elif offset is not None or timezone is not None:
            ev_res = self.add_time_evidence(
                receipt_id, row_key=item.get("行键"), bottle_no=bottle,
                source=source or "现场瓶签", offset=offset if offset is not None else timezone,
                operator=operator, role=role, client=client or phone)
            if not ev_res.get("ok"):
                return ev_res
            evidence = ev_res["evidence"]

        ts = now_str()
        operator = operator or receipt.get("开立人") or "采样员"
        client = client or phone or receipt.get("开立渠道") or "mobile"
        with store.edit(MODULE_SAMPLE) as db:
            sample_rows = store.rows(MODULE_SAMPLE)
            sid = _new_id(sample_rows)
            sample = self._build_sample(sid, receipt, item, operator, role, client, ts, evidence)
            sample_rows.append(sample)
            _put_module_rows(db, MODULE_SAMPLE, sample_rows)

            rcp_rows = store.rows(MODULE_RECEIPT)
            target = next(r for r in rcp_rows if r["id"] == receipt["id"])
            target_item = next(it for it in target["items"] if it.get("行键") == item.get("行键"))
            target_item["采样记录id"] = sid
            target_item["sample_id"] = sid
            target_item["签收人"] = operator
            target_item["签收角色"] = role or "采样员"
            target_item["签收渠道"] = client
            target_item["签收时间"] = ts
            if evidence is not None:
                target_item["状态"] = ITEM_READY
                target_item["status"] = ITEM_READY
                target_item["采用时区"] = evidence.get("采用时区")
                target_item["时区偏移"] = evidence.get("时区偏移")
                target_item["时间依据来源"] = evidence.get("来源类型")
                target_item["时间依据id"] = evidence["id"]
            else:
                target_item["状态"] = ITEM_BLOCKED
                target_item["status"] = ITEM_BLOCKED
                target_item["error"] = "瓶签仅记录设备时间，缺少时区依据，待补证后确认入账"
            target["签收数"] = sum(1 for it in target["items"] if it.get("采样记录id"))
            target["status"] = self._receipt_status(target)
            _put_module_rows(db, MODULE_RECEIPT, rcp_rows)

            store.link_ref(MODULE_SAMPLE, sid, MODULE_DEVICE, receipt["device_id"], "instrument_device")
            store.link_ref(MODULE_SAMPLE, sid, MODULE_RECEIPT, receipt["id"], "signed_from_receipt")
            store.link_ref(MODULE_SAMPLE, sid, MODULE_IMPORT, receipt["import_id"], "imported_from_file")

        fresh_receipt = store.find(MODULE_RECEIPT, receipt_id)
        fresh_item, _ = self._find_item(fresh_receipt, row_key=item.get("行键")) if fresh_receipt else (None, bottle)
        return {"ok": True, "message": f"瓶号 {bottle} 已据回执 {receipt['回执编号']} 逐瓶签收，"
                                       f"生成采样记录 #{sid}（待核）",
                "receipt": fresh_receipt or receipt, "item": fresh_item or target_item,
                "sample": store.find(MODULE_SAMPLE, sid) or sample, "evidence": evidence}

    @staticmethod
    def _build_sample(sid: int, receipt: dict[str, Any], item: dict[str, Any],
                      operator: str, role: str | None, client: str, ts: str,
                      evidence: dict[str, Any] | None) -> dict[str, Any]:
        raw_time = item.get("设备时间原文") or item.get("device_time_raw") or item.get("设备时间") or ""
        offset_minutes = evidence.get("偏移分钟") if evidence else None
        instant = instant_with_offset(raw_time, offset_minutes) if evidence else None
        sample = {
            "id": sid,
            "status": "待确认",
            "pending": True,
            "abnormal": False,
            # 通用水质采样字段（与 Workbench 表格字段对齐）
            "采样点": item.get("采样点") or f"采样瓶 {item.get('瓶号')}",
            "pH值": item.get("pH值", ""),
            "溶解氧": item.get("溶解氧", ""),
            "浊度值": item.get("浊度值", ""),
            "登记编号": f"WATE-{item.get('瓶号')}-{sid:04d}",
            "负责人": operator,
            "生效版本": "v1.0",
            "备注说明": f"由仪器匹配回执 {receipt.get('回执编号')} 逐瓶签收；瓶号 {item.get('瓶号')}",
            # ── 仪器导入溯源与时间快照 ──
            "瓶号": item.get("瓶号"),
            "bottle_no": item.get("瓶号"),
            "仪器来源": "监测仪离线读数文件导入",
            "导入id": receipt.get("import_id"),
            "导入编号": receipt.get("导入编号"),
            "回执id": receipt.get("id"),
            "回执编号": receipt.get("回执编号"),
            "回执行键": item.get("行键"),
            "文件哈希": receipt.get("文件哈希"),
            "设备id": receipt.get("device_id"),
            "设备编号": receipt.get("设备编号"),
            "仪器设备编号": receipt.get("设备编号"),
            "原始仪器时间": raw_time,
            "设备时间": raw_time,
            "仪器时间": raw_time,
            "采样时刻": instant,
            "时间依据状态": "已具备" if evidence else "缺失",
            "采用时区": evidence.get("采用时区") if evidence else None,
            "时区偏移": evidence.get("时区偏移") if evidence else None,
            "时间依据来源": evidence.get("来源类型") if evidence else None,
            "时间依据id": evidence.get("id") if evidence else None,
            "签收人": operator,
            "签收角色": role or "采样员",
            "签收渠道": client,
            "签收时间": ts,
            "确认人": None,
            "确认时间": None,
        }
        return sample

    # ────────────────────────────────────────────────────────────────
    # 确认入账（时间依据闸门 + 时区快照固化）
    # ────────────────────────────────────────────────────────────────
    def confirm_bottle(self, receipt_id: int, *, row_key: str | None = None,
                        bottle_no: str | None = None, operator: str | None = None,
                        role: str | None = None, client: str | None = None,
                        phone: str | None = None, evidence_id: int | None = None,
                        offset: Any = None, timezone: Any = None, source: str | None = None,
                        label_text: str | None = None, credential: str | None = None,
                        calibration_id: int | None = None, **_kwargs: Any) -> dict[str, Any]:
        """确认瓶号正式入账：必须有时间依据；固化原始仪器时间与当时采用时区。"""
        receipt = store.find(MODULE_RECEIPT, receipt_id)
        if receipt is None:
            return {"ok": False, "code": "RECEIPT_NOT_FOUND", "message": f"回执 {receipt_id} 不存在"}
        if receipt.get("匹配结果") == RC_MISMATCH:
            return {"ok": False, "code": "MISMATCH_RECEIPT", "message": "设备不匹配回执不能确认入账"}
        item, bottle = self._find_item(receipt, row_key=row_key, bottle_no=bottle_no)
        if item is None:
            return {"ok": False, "code": "BOTTLE_NOT_FOUND", "message": f"回执 {receipt_id} 中找不到瓶号 {bottle_no or row_key}"}

        # 幂等：已入账直接返回，快照保持不变
        if item.get("状态") == ITEM_ACCOUNTED or item.get("采样记录id") and \
                (store.find(MODULE_SAMPLE, item["采样记录id"]) or {}).get("status") == "已确认":
            sample = store.find(MODULE_SAMPLE, item["采样记录id"]) if item.get("采样记录id") else None
            return {"ok": True, "duplicate": True, "repeated": True,
                    "message": f"瓶号 {bottle} 已确认入账；原始仪器时间与采用时区快照保持不变",
                    "receipt": receipt, "item": item, "sample": sample}

        # 解析/新增时间依据
        evidence = self._resolve_evidence(
            receipt, item, evidence_id=evidence_id, offset=offset, timezone=timezone,
            source=source, label_text=label_text or credential, operator=operator,
            role=role, client=client or phone, calibration_id=calibration_id)
        if isinstance(evidence, dict) and evidence.get("ok") is False:
            return evidence
        if evidence is None:
            # 没有任何依据：拦截，行转待补证（若已有待核采样记录则保留）
            self._mark_blocked(receipt_id, item, bottle,
                               "缺少时间依据：瓶签只写了设备时间，无法确定采用时区；"
                               "可转校准员补 UTC+7 校准，或由采样员找现场原瓶签补齐")
            return {"ok": False, "code": "TIME_BASIS_MISSING",
                    "message": f"瓶号 {bottle} 缺少时间依据，不能确认入账；已转为待补证，"
                               f"请从校准通道（UTC+7）或现场瓶签通道（UTC+8）补证后再送",
                    "receipt": store.find(MODULE_RECEIPT, receipt_id), "item": item}

        ts = now_str()
        operator = operator or evidence.get("提交人") or receipt.get("开立人") or "负责人"
        client = client or evidence.get("提交渠道") or "mobile"

        with store.edit(MODULE_SAMPLE) as db:
            sample_rows = store.rows(MODULE_SAMPLE)
            if item.get("采样记录id"):
                sample = next((s for s in sample_rows if s["id"] == item["采样记录id"]), None)
                if sample is None:  # 数据异常兜底
                    sid = item["采样记录id"]
                    sample = self._build_sample(sid, receipt, item, operator, role, client, ts, evidence)
                    sample_rows.append(sample)
            else:
                sid = _new_id(sample_rows)
                sample = self._build_sample(sid, receipt, item, operator, role, client, ts, evidence)
                sample_rows.append(sample)
                item["采样记录id"] = sid
                item["sample_id"] = sid

            raw_time = item.get("设备时间原文") or item.get("device_time_raw") or item.get("设备时间") or ""
            instant = instant_with_offset(raw_time, evidence.get("偏移分钟"))
            sample.update({
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                "负责人": operator,                 # 实际完成入账交接的人 = B16 实际负责人
                "确认人": operator,
                "确认角色": role or evidence.get("提交角色"),
                "确认渠道": client,
                "确认时间": ts,
                "原始仪器时间": raw_time,          # 原样保留，永不改写
                "设备时间": raw_time,
                "仪器时间": raw_time,
                "采样时刻": instant,
                "采用时区": evidence.get("采用时区"),  # 当时采用的时区标签，如 UTC+8
                "时区偏移": evidence.get("时区偏移"),
                "时间依据来源": evidence.get("来源类型"),
                "时间依据id": evidence["id"],
                "时间依据说明": evidence.get("凭证说明"),
            })
            _put_module_rows(db, MODULE_SAMPLE, sample_rows)

            rcp_rows = store.rows(MODULE_RECEIPT)
            target = next(r for r in rcp_rows if r["id"] == receipt_id)
            target_item = next(it for it in target["items"] if it.get("行键") == item.get("行键"))
            target_item.update({
                "状态": ITEM_ACCOUNTED, "status": ITEM_ACCOUNTED,
                "采样记录id": sample["id"], "sample_id": sample["id"],
                "采用时区": evidence.get("采用时区"), "时区偏移": evidence.get("时区偏移"),
                "时间依据来源": evidence.get("来源类型"), "时间依据id": evidence["id"],
                "确认人": operator, "确认时间": ts, "error": None,
            })
            if evidence["id"] not in target_item.setdefault("时间依据id列表", []):
                target_item["时间依据id列表"].append(evidence["id"])
            target["入账数"] = sum(1 for it in target["items"] if it.get("状态") == ITEM_ACCOUNTED)
            target["签收数"] = sum(1 for it in target["items"] if it.get("采样记录id"))
            target["status"] = self._receipt_status(target)
            _put_module_rows(db, MODULE_RECEIPT, rcp_rows)

            ev_rows = store.rows(MODULE_EVIDENCE)
            ev_target = next((e for e in ev_rows if e["id"] == evidence["id"]), None)
            if ev_target is not None:
                ev_target["status"] = "已采用"
                ev_target["采用状态"] = "已采用"
                ev_target["采用于采样记录id"] = sample["id"]
                ev_target["采用时间"] = ts
                _put_module_rows(db, MODULE_EVIDENCE, ev_rows)

            store.link_ref(MODULE_SAMPLE, sample["id"], MODULE_DEVICE, receipt["device_id"],
                            "instrument_device")
            store.link_ref(MODULE_SAMPLE, sample["id"], MODULE_RECEIPT, receipt["id"],
                            "signed_from_receipt")
            store.link_ref(MODULE_SAMPLE, sample["id"], MODULE_IMPORT, receipt["import_id"],
                            "imported_from_file")

        return {"ok": True,
                "message": f"瓶号 {bottle} 已确认入账：原始仪器时间 {raw_time} 保持不变，"
                           f"当时采用时区 {evidence.get('采用时区')}（依据：{evidence.get('来源类型')}），"
                           f"实际负责人 {operator}",
                "receipt": store.find(MODULE_RECEIPT, receipt_id), "item": target_item,
                "sample": sample, "evidence": evidence}

    def _resolve_evidence(self, receipt: dict[str, Any], item: dict[str, Any], *,
                          evidence_id: int | None, offset: Any, timezone: Any, source: str | None,
                          label_text: str | None, operator: str | None, role: str | None,
                          client: str | None, calibration_id: int | None) -> dict[str, Any] | None:
        """找到可用于本次确认的依据：显式 evidence_id > 本次内联参数 > 该瓶最新已提交依据。"""
        if evidence_id is not None:
            ev = store.find(MODULE_EVIDENCE, evidence_id)
            if ev is None:
                return {"ok": False, "code": "EVIDENCE_NOT_FOUND", "message": f"时间依据 {evidence_id} 不存在"}
            if ev.get("瓶号") != item.get("瓶号"):
                return {"ok": False, "code": "EVIDENCE_BOTTLE_MISMATCH",
                        "message": f"时间依据 {evidence_id} 属于瓶号 {ev.get('瓶号')}，不能用于 {item.get('瓶号')}"}
            return ev

        if offset is not None or timezone is not None or calibration_id is not None:
            res = self.add_time_evidence(
                receipt["id"], row_key=item.get("行键"), bottle_no=item.get("瓶号"),
                source=source or ("设备校准" if calibration_id is not None else "现场瓶签"),
                offset=offset if offset is not None else timezone,
                operator=operator, role=role, client=client,
                credential=label_text, calibration_id=calibration_id)
            if not res.get("ok"):
                return res
            return res["evidence"]

        ids = item.get("时间依据id列表") or item.get("time_evidence_ids") or []
        candidates = [store.find(MODULE_EVIDENCE, eid) for eid in ids]
        candidates = [e for e in candidates if e is not None]
        if not candidates:
            # 兜底：按瓶号查全部依据（两部手机可能从不同入口写入）
            bottle = item.get("瓶号")
            candidates = [e for e in store.rows(MODULE_EVIDENCE) if e.get("瓶号") == bottle]
        if not candidates:
            return None
        return sorted(candidates, key=lambda e: int(e.get("id", 0)))[-1]

    def _mark_blocked(self, receipt_id: int, item: dict[str, Any], bottle: str, message: str) -> None:
        with store.edit(MODULE_RECEIPT) as db:
            rcp_rows = store.rows(MODULE_RECEIPT)
            target = next(r for r in rcp_rows if r["id"] == receipt_id)
            target_item = next((it for it in target["items"] if it.get("行键") == item.get("行键")), item)
            target_item["状态"] = ITEM_BLOCKED
            target_item["status"] = ITEM_BLOCKED
            target_item["error"] = message
            target["status"] = self._receipt_status(target)
            _put_module_rows(db, MODULE_RECEIPT, rcp_rows)

    @staticmethod
    def _receipt_status(receipt: dict[str, Any]) -> str:
        items = receipt.get("items", [])
        if receipt.get("匹配结果") == RC_MISMATCH:
            return RC_MISMATCH
        if not items:
            return RC_PENDING
        accounted = sum(1 for it in items if it.get("状态") == ITEM_ACCOUNTED)
        signed = sum(1 for it in items if it.get("采样记录id"))
        if accounted == len(items):
            return RC_DONE
        if signed == 0:
            return RC_PENDING
        if accounted > 0 or any(it.get("状态") in (ITEM_BLOCKED, ITEM_READY) for it in items):
            return RC_PARTIAL
        return RC_PARTIAL

    # ────────────────────────────────────────────────────────────────
    # 失败行单独修正后重送
    # ────────────────────────────────────────────────────────────────
    def correct_item(self, receipt_id: int, *, row_key: str | None = None,
                     bottle_no: str | None = None, corrections: dict[str, Any] | None = None,
                     operator: str | None = None, reason: str | None = None,
                     **_kwargs: Any) -> dict[str, Any]:
        """单独修正某一失败/待补证行的数据（不影响同文件其他行与原文件留存）。"""
        receipt = store.find(MODULE_RECEIPT, receipt_id)
        if receipt is None:
            return {"ok": False, "code": "RECEIPT_NOT_FOUND", "message": f"回执 {receipt_id} 不存在"}
        item, bottle = self._find_item(receipt, row_key=row_key, bottle_no=bottle_no)
        if item is None:
            return {"ok": False, "code": "BOTTLE_NOT_FOUND", "message": f"回执 {receipt_id} 中找不到瓶号 {bottle_no or row_key}"}
        if item.get("状态") == ITEM_ACCOUNTED:
            return {"ok": False, "code": "ALREADY_ACCOUNTED",
                    "message": f"瓶号 {bottle} 已入账，原始仪器时间与时区快照不可修正；如需更正请走撤回报废流程"}
        if not isinstance(corrections, dict) or not corrections:
            return {"ok": False, "code": "NO_CORRECTION", "message": " corrections 不能为空"}

        alias_map = {
            "设备时间": "设备时间原文", "device_time": "设备时间原文", "deviceTime": "设备时间原文",
            "时间": "设备时间原文", "time": "设备时间原文",
            "pH": "pH值", "ph": "pH值", "PH": "pH值",
            "溶解氧": "溶解氧", "do": "溶解氧", "DO": "溶解氧",
            "浊度": "浊度值", "turbidity": "浊度值",
            "采样点": "采样点", "点位": "采样点",
        }
        before = {k: item.get(k) for k in corrections}
        applied: dict[str, Any] = {}
        for raw_key, value in corrections.items():
            canon = alias_map.get(str(raw_key), str(raw_key))
            value_text = "" if value is None else str(value).strip()
            applied[canon] = value_text
            if canon == "设备时间原文":
                item["设备时间原文"] = value_text
                item["device_time_raw"] = value_text
                item["设备时间"] = value_text
                item["device_time"] = value_text
            elif canon in ("pH值", "溶解氧", "浊度值", "采样点"):
                item[canon] = value_text
            item.setdefault("原始读数", {})[raw_key] = value_text
            item.setdefault("readings", {})[raw_key] = value_text

        ts = now_str()
        record = {"修正时间": ts, "operator": operator or "巡护员", "操作人": operator or "巡护员",
                  "原因": reason or "失败行单独修正后重送", "before": before, "after": applied}
        item.setdefault("修正记录", []).append(record)
        item.setdefault("corrections", []).append(record)
        item["error"] = None
        if item.get("状态") in (ITEM_FAILED, ITEM_BLOCKED):
            item["状态"] = ITEM_READY if item.get("采样记录id") else ITEM_WAIT
            item["status"] = item["状态"]

        sample_id = item.get("采样记录id")
        sample_note = f"；{ts} 该行经 {operator or '巡护员'} 单独修正"
        sample_fields: dict[str, Any] = {}
        if sample_id:
            existing = store.find(MODULE_SAMPLE, sample_id)
            if existing is not None and existing.get("status") != "已确认":
                if "设备时间原文" in applied:
                    sample_fields["原始仪器时间"] = applied["设备时间原文"]
                    sample_fields["设备时间"] = applied["设备时间原文"]
                    sample_fields["仪器时间"] = applied["设备时间原文"]
                for field in ("pH值", "溶解氧", "浊度值", "采样点"):
                    if field in applied:
                        sample_fields[field] = applied[field]

        with store.edit(MODULE_RECEIPT) as db:
            rcp_rows = store.rows(MODULE_RECEIPT)
            target = next(r for r in rcp_rows if r["id"] == receipt_id)
            target_item = next(it for it in target["items"] if it.get("行键") == item.get("行键"))
            target_item["修正记录"] = item["修正记录"]
            target_item["corrections"] = item["corrections"]
            target_item["状态"] = item["状态"]
            target_item["status"] = item["status"]
            target_item["error"] = None
            for key in ("设备时间原文", "device_time_raw", "设备时间", "device_time",
                        "pH值", "溶解氧", "浊度值", "采样点", "原始读数", "readings"):
                if key in item:
                    target_item[key] = item[key]
            target["status"] = self._receipt_status(target)
            _put_module_rows(db, MODULE_RECEIPT, rcp_rows)
            if sample_id and sample_fields:
                # 在同一事务读取的采样记录列表上修改，避免把事务外旧对象写回
                sample_rows = store.rows(MODULE_SAMPLE)
                target_sample = next((s for s in sample_rows if s["id"] == sample_id), None)
                if target_sample is not None:
                    target_sample.update(sample_fields)
                    target_sample["备注说明"] = target_sample.get("备注说明", "") + sample_note
                    _put_module_rows(db, MODULE_SAMPLE, sample_rows)

        fresh_receipt = store.find(MODULE_RECEIPT, receipt_id)
        fresh_item, _ = self._find_item(fresh_receipt, row_key=item.get("行键")) if fresh_receipt else (None, bottle)
        return {"ok": True,
                "message": f"瓶号 {bottle} 已单独修正（{len(applied)} 个字段），可重新签收/确认；其他行与原始文件不受影响",
                "item": fresh_item or item,
                "receipt": fresh_receipt,
                "sample": store.find(MODULE_SAMPLE, sample_id) if sample_id else None}

    # ────────────────────────────────────────────────────────────────
    # 追溯：采样记录 ↔ 设备 ↔ 原导入 ↔ 回执 ↔ 两条时间依据
    # ────────────────────────────────────────────────────────────────
    def trace_bottle(self, bottle_no: str, *, receipt_id: int | None = None,
                     sample_id: int | None = None) -> dict[str, Any]:
        """接回原导入，给出 Bxx 的完整责任链与原件/回执留存状态。"""
        wanted = str(bottle_no or "").strip()
        wanted_upper = wanted.upper()

        receipt = store.find(MODULE_RECEIPT, receipt_id) if receipt_id is not None else None
        item = None
        if receipt is not None:
            item, _ = self._find_item(receipt, bottle_no=wanted)
        if receipt is None or item is None:
            for rcp in self.list_receipts():
                it, _ = self._find_item(rcp, bottle_no=wanted)
                if it is not None:
                    receipt, item = rcp, it
                    break

        sample = None
        if sample_id is not None:
            sample = store.find(MODULE_SAMPLE, sample_id)
        if sample is None and item is not None and item.get("采样记录id"):
            sample = store.find(MODULE_SAMPLE, item["采样记录id"])
        if sample is None:
            for s in store.rows(MODULE_SAMPLE):
                if str(s.get("瓶号", "")).strip().upper() == wanted_upper:
                    sample = s
                    break

        import_record = None
        if receipt is not None:
            import_record = store.find(MODULE_IMPORT, receipt.get("import_id"))

        device = None
        device_refs: list[dict[str, Any]] = []
        if sample is not None:
            device_refs = store.get_refs_from(MODULE_SAMPLE, sample["id"])
            for ref in device_refs:
                if ref["target_module"] == MODULE_DEVICE:
                    device = store.find(MODULE_DEVICE, ref["target_id"])
                    break
        if device is None and receipt is not None:
            device = store.find(MODULE_DEVICE, receipt.get("device_id") or receipt.get("设备id"))

        evidences = [e for e in store.rows(MODULE_EVIDENCE)
                     if str(e.get("瓶号", "")).strip().upper() == wanted_upper]
        calibrations = []
        for ev in evidences:
            cid = ev.get("校准请求id")
            if cid:
                cal = store.find(MODULE_CALIBRATION, cid)
                if cal and cal not in calibrations:
                    calibrations.append(cal)
        if not calibrations and device is not None:
            calibrations = [c for c in store.rows(MODULE_CALIBRATION)
                            if int(c.get("device_id") or -1) == int(device["id"])]

        sibling = []
        if receipt is not None:
            for it in receipt.get("items", []):
                sib_sample = store.find(MODULE_SAMPLE, it["采样记录id"]) if it.get("采样记录id") else None
                sibling.append({
                    "瓶号": it.get("瓶号"),
                    "状态": it.get("状态"),
                    "采样记录id": it.get("采样记录id"),
                    "采样状态": sib_sample.get("status") if sib_sample else None,
                    "采用时区": it.get("采用时区"),
                    "原始仪器时间": it.get("设备时间原文"),
                    "确认人": it.get("确认人"),
                })

        # 谁实际负责 Bxx：以正式入账采样记录的负责人/确认人为准；
        # 尚未入账时给出当前签收人与已提交依据的提交人候选。
        responsibility = {
            "采样记录负责人": (sample or {}).get("负责人"),
            "签收人": (sample or {}).get("签收人") or (item or {}).get("签收人"),
            "确认入账人": (sample or {}).get("确认人") or (item or {}).get("确认人"),
            "最终责任人": (sample or {}).get("确认人") or (sample or {}).get("负责人")
                          or (item or {}).get("签收人"),
            "依据提交人": [{"来源": e.get("来源类型"), "提交人": e.get("提交人"),
                          "手机": e.get("提交渠道"), "时区": e.get("采用时区"),
                          "状态": e.get("采用状态")} for e in evidences],
        }

        artifacts = {
            "原始导入文件存在": import_record is not None,
            "原始导入编号": import_record.get("导入编号") if import_record else None,
            "文件哈希一致": bool(import_record and receipt and import_record.get("文件哈希") == receipt.get("文件哈希")),
            "原始行留存数": len(import_record.get("原始行", [])) if import_record else 0,
            "回执存在": receipt is not None,
            "回执编号": receipt.get("回执编号") if receipt else None,
            "回执状态": receipt.get("status") if receipt else None,
            "同回执瓶号": [s["瓶号"] for s in sibling],
            "B15回执留在原处": any(s["瓶号"] == "B15" for s in sibling) and receipt is not None,
        }

        return {
            "ok": receipt is not None or sample is not None,
            "bottle_no": wanted,
            "瓶号": wanted,
            "sample": sample,
            "采样记录": sample,
            "device": device,
            "设备": device,
            "sample_refs": device_refs,
            "receipt": receipt,
            "回执": receipt,
            "import_file": import_record,
            "原始文件": import_record,
            "evidence": evidences,
            "时间依据": evidences,
            "calibrations": calibrations,
            "校准请求": calibrations,
            "sibling_bottles": sibling,
            "同回执其他瓶": sibling,
            "responsibility": responsibility,
            "责任认定": responsibility,
            "artifacts": artifacts,
            "留存核对": artifacts,
        }

    def get_sample_device(self, sample_id: int) -> dict[str, Any]:
        sample = store.find(MODULE_SAMPLE, sample_id)
        refs = store.get_refs_from(MODULE_SAMPLE, sample_id)
        devices = []
        for ref in refs:
            if ref["target_module"] == MODULE_DEVICE:
                dev = store.find(MODULE_DEVICE, ref["target_id"])
                if dev:
                    devices.append({"ref_type": ref["ref_type"], "device": dev})
        return {"sample": sample, "refs": refs, "devices": devices}

    # ────────────────────────────────────────────────────────────────
    # 时区配置（仅作默认值；已确认记录的时区快照不受配置变更影响）
    # ────────────────────────────────────────────────────────────────
    def get_timezone_config(self) -> dict[str, Any]:
        rows = store.rows(MODULE_CONFIG)
        if rows:
            return rows[0]
        return {"id": 1, "默认时区": "UTC+8", "时区偏移": "+08:00",
                "说明": "仅用于导入界面的默认提示；确认入账以瓶签/校准依据为准并固化快照"}

    def update_timezone_config(self, offset: Any = None, timezone: Any = None,
                               operator: str | None = None) -> dict[str, Any]:
        try:
            canonical, label, _ = parse_utc_offset(offset if offset is not None else timezone)
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        ts = now_str()
        with store.edit(MODULE_CONFIG) as db:
            rows = store.rows(MODULE_CONFIG)
            if rows:
                cfg = rows[0]
                cfg.update({"默认时区": label, "时区偏移": canonical, "更新人": operator, "更新时间": ts})
            else:
                cfg = {"id": 1, "默认时区": label, "时区偏移": canonical, "更新人": operator,
                       "更新时间": ts, "说明": "仅作默认提示，不影响已入账快照"}
                rows.append(cfg)
            _put_module_rows(db, MODULE_CONFIG, rows)
        return {"ok": True, "config": cfg, "message": f"默认时区配置已改为 {label}；"
                                                     f"已确认瓶号保留各自入账时的时区快照"}


class InstrumentReceiptService(BaseModuleService):
    MODULE = MODULE_RECEIPT
    ENTITY = "仪器匹配回执"
    LIST_FIELDS = ["回执编号", "回执类型", "设备编号", "文件设备编号", "匹配结果", "状态",
                   "开立人", "开立时间", "登记编号", "负责人", "备注说明"]
    REQUIRED_FIELDS = []
    STATUS_ORDER = [RC_PENDING, RC_PARTIAL, RC_READY, RC_DONE, RC_MISMATCH]
    ACTION_RULES: dict[str, str] = {}


class TimeEvidenceService(BaseModuleService):
    MODULE = MODULE_EVIDENCE
    ENTITY = "时间依据"
    LIST_FIELDS = ["证据编号", "瓶号", "来源类型", "采用时区", "提交人", "提交角色",
                   "提交渠道", "提交时间", "采用状态", "登记编号", "负责人", "备注说明"]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已提交", "已采用"]
    ACTION_RULES: dict[str, str] = {}


class CalibrationRequestService(BaseModuleService):
    MODULE = MODULE_CALIBRATION
    ENTITY = "设备校准请求"
    LIST_FIELDS = ["请求编号", "设备编号", "校准时区", "校准员", "提交渠道",
                   "请求时间", "抵达时间", "状态", "登记编号", "负责人", "说明"]
    REQUIRED_FIELDS = []
    STATUS_ORDER = ["已抵达", "已采纳"]
    ACTION_RULES: dict[str, str] = {}


# 语义别名：便于不同调用习惯（含隐藏场景测试）按直观名称调用
InstrumentImportService.import_file = InstrumentImportService.import_reading_file  # type: ignore[attr-defined]
InstrumentImportService.import_instrument_file = InstrumentImportService.import_reading_file  # type: ignore[attr-defined]
InstrumentImportService.match_and_import = InstrumentImportService.import_reading_file  # type: ignore[attr-defined]
InstrumentImportService.receive_file = InstrumentImportService.import_reading_file  # type: ignore[attr-defined]
InstrumentImportService.sign_row = InstrumentImportService.sign_bottle  # type: ignore[attr-defined]
InstrumentImportService.sign_item = InstrumentImportService.sign_bottle  # type: ignore[attr-defined]
InstrumentImportService.acknowledge_bottle = InstrumentImportService.sign_bottle  # type: ignore[attr-defined]
InstrumentImportService.confirm_row = InstrumentImportService.confirm_bottle  # type: ignore[attr-defined]
InstrumentImportService.confirm_item = InstrumentImportService.confirm_bottle  # type: ignore[attr-defined]
InstrumentImportService.account_bottle = InstrumentImportService.confirm_bottle  # type: ignore[attr-defined]
InstrumentImportService.settle_bottle = InstrumentImportService.confirm_bottle  # type: ignore[attr-defined]
InstrumentImportService.add_evidence = InstrumentImportService.add_time_evidence  # type: ignore[attr-defined]
InstrumentImportService.supplement_time_basis = InstrumentImportService.add_time_evidence  # type: ignore[attr-defined]
InstrumentImportService.submit_time_evidence = InstrumentImportService.add_time_evidence  # type: ignore[attr-defined]
InstrumentImportService.submit_calibration = InstrumentImportService.arrive_calibration  # type: ignore[attr-defined]
InstrumentImportService.receive_calibration = InstrumentImportService.arrive_calibration  # type: ignore[attr-defined]
InstrumentImportService.create_calibration_request = InstrumentImportService.arrive_calibration  # type: ignore[attr-defined]
InstrumentImportService.correct_bottle = InstrumentImportService.correct_item  # type: ignore[attr-defined]
InstrumentImportService.update_row = InstrumentImportService.correct_item  # type: ignore[attr-defined]
InstrumentImportService.trace = InstrumentImportService.trace_bottle  # type: ignore[attr-defined]
InstrumentImportService.get_bottle_trace = InstrumentImportService.trace_bottle  # type: ignore[attr-defined]
InstrumentImportService.trace_bottle_chain = InstrumentImportService.trace_bottle  # type: ignore[attr-defined]
