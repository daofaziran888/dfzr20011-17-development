"""水质采样领域服务：关联巡护路线，采样后可查询同路线物种观察。

监测仪离线读数文件导入、仪器匹配回执与逐瓶签收的领域逻辑集中在
``app.services.instrument_import.InstrumentImportService``；这里在
WaterSampleService 上提供同名委托，便于水质采样工作台与既有调用方
从采样服务直接进入导入链路。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


def _instrument_svc():
    # 延迟导入，避免服务注册表初始化阶段的循环导入
    from app.services.instrument_import import InstrumentImportService
    return InstrumentImportService()


class WaterSampleService(BaseModuleService):
    MODULE = "water_sample"
    ENTITY = "采样记录"
    OPERATION_TERM = "登记采样"
    ACTION_HOLD = None
    LIST_FIELDS = ["采样点", "pH值", "溶解氧", "浊度值", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["采样点", "pH值", "溶解氧"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"登记采样": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def create_with_route(self, values: dict[str, Any], route_id: int | None = None) -> tuple[dict[str, Any] | None, list[str]]:
        """创建采样记录并可选关联巡护路线。"""
        with store.edit(self.MODULE):
            entry, missing = self._create_entry(values)
            if entry and route_id:
                store.link_sample_to_route(entry["id"], route_id)
        return entry, missing

    def get_sample_photos(self, sample_id: int) -> list[dict[str, Any]]:
        """获取绑定到此采样记录的现场影像。"""
        return store.get_sample_photos(sample_id)

    # ── 监测仪离线读数导入 / 仪器匹配回执（委托 InstrumentImportService）──

    def import_instrument_file(self, payload: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """导入监测仪离线读数文件并生成仪器匹配回执。"""
        return _instrument_svc().import_reading_file(payload, *args, **kwargs)

    def import_reading_file(self, payload: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.import_instrument_file(payload, *args, **kwargs)

    def match_instrument_file(self, payload: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self.import_instrument_file(payload, *args, **kwargs)

    def sign_instrument_bottle(self, receipt_id: int, **kwargs: Any) -> dict[str, Any]:
        """据仪器匹配回执逐瓶签收，生成待核采样记录。"""
        return _instrument_svc().sign_bottle(receipt_id, **kwargs)

    def confirm_instrument_bottle(self, receipt_id: int, **kwargs: Any) -> dict[str, Any]:
        """补齐时间依据后确认瓶号正式入账。"""
        return _instrument_svc().confirm_bottle(receipt_id, **kwargs)

    def add_bottle_time_evidence(self, receipt_id: int | None = None, **kwargs: Any) -> dict[str, Any]:
        """为瓶号追加时间依据（现场瓶签或设备校准通道）。"""
        return _instrument_svc().add_time_evidence(receipt_id, **kwargs)

    def arrive_device_calibration(self, **kwargs: Any) -> dict[str, Any]:
        """登记迟到的设备校准请求（可携带 UTC+7 基准）。"""
        return _instrument_svc().arrive_calibration(**kwargs)

    def correct_import_row(self, receipt_id: int, **kwargs: Any) -> dict[str, Any]:
        """单独修正失败/待补证行后重送。"""
        return _instrument_svc().correct_item(receipt_id, **kwargs)

    def trace_bottle(self, bottle_no: str, **kwargs: Any) -> dict[str, Any]:
        """追溯瓶号的采样记录↔设备↔原导入↔回执责任链。"""
        return _instrument_svc().trace_bottle(bottle_no, **kwargs)
