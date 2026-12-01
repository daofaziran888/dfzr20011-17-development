"""仪器离线读数导入 + 仪器匹配回执场景测试。

完整覆盖题述链路：
- 同一份仪器文件含 B15、B16；文件设备编号必须与现场选中仪器一致，误选另一台不写任何瓶号；
- B15 凭现场瓶签独立证明 UTC+8，值班员先确认第一瓶，快照保留原始仪器时间与时区；
- 同一份文件多次选中，每行最多成为一次正式水样；
- B16 瓶签只有设备时间，缺时间依据被拦下；迟到的 UTC+7 校准抵达后，
  校准员手机（校准通道）与采样员手机（现场原瓶签通道）分别补证；
- 失败/待补证行可单独修正后重送；
- 采样记录↔设备关联、接回原导入追溯，确认 B16 实际负责人，
  原始文件与 B15 回执留在原处，改配置不影响已入账快照。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def fresh_store(suffix: str):
    """创建独立测试 Store 单例（与 test_business 相同的隔离方式）。"""
    db_path = Path(tempfile.mktemp(suffix=f"_{suffix}.sqlite3"))
    db_path.unlink(missing_ok=True)
    os.environ["WORKBENCH_DB"] = str(db_path)
    import app.store as sm
    sm.store.path = db_path
    sm.store.__init__()
    return sm.store, db_path


def cleanup(db_path: Path) -> None:
    Path(db_path).unlink(missing_ok=True)


B15_ROW = {
    "瓶号": "B15", "设备时间": "2026-11-30 09:15:00",
    "pH值": "7.12", "溶解氧": "6.4mg/L", "浊度值": "11.2NTU",
    "采样点": "淠河上游水库出口",
}
B16_ROW = {
    "瓶号": "B16", "设备时间": "2026-11-30 09:22:00",
    "pH值": "6.95", "溶解氧": "5.8mg/L", "浊度值": "16.7NTU",
    "采样点": "淠河上游水库出口",
}


def make_file(*, device_no: str = "DEVI-AQ-001", rows=None, name: str = "监测仪离线读数_B15B16.json"):
    return {"file_name": name, "device_no": device_no,
            "rows": list(rows if rows is not None else [B15_ROW, B16_ROW])}


class TestDeviceMatchGate(unittest.TestCase):
    """误选另一台仪器时，数字不能写给任何瓶号。"""

    @classmethod
    def setUpClass(cls):
        cls.store, cls.db_path = fresh_store("instrument_mismatch")
        from app.services.instrument_import import InstrumentImportService
        cls.svc = InstrumentImportService()

    @classmethod
    def tearDownClass(cls):
        cleanup(cls.db_path)

    def test_01_wrong_device_writes_nothing(self):
        before_samples = len(self.store.rows("water_sample"))
        result = self.svc.import_reading_file(
            make_file(), device_id=2, operator="误选仪器的巡护员", client="phone-wrong")
        self.assertFalse(result["ok"])
        self.assertFalse(result["matched"])
        self.assertEqual(result["code"], "MISMATCH")
        receipt = result["receipt"]
        self.assertEqual(receipt["status"], "设备不匹配")
        self.assertTrue(all(it["状态"] == "设备不匹配" for it in receipt["items"]))
        # 没有任何新采样记录
        self.assertEqual(len(self.store.rows("water_sample")), before_samples)
        # B15/B16 的读数没有出现在任何水样上
        for sample in self.store.rows("water_sample"):
            self.assertNotEqual(str(sample.get("瓶号", "")), "B15")
            self.assertNotEqual(str(sample.get("瓶号", "")), "B16")
            self.assertNotEqual(str(sample.get("pH值", "")), "7.12")
            self.assertNotEqual(str(sample.get("pH值", "")), "6.95")
        # 不匹配回执本身留档可查
        self.assertIsNotNone(self.svc.get_receipt(receipt["id"]))

    def test_02_wrong_device_by_device_no_also_rejected(self):
        result = self.svc.import_reading_file(
            make_file(), device_no="DEVI-WL-002", operator="误选", client="phone-wrong2")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "MISMATCH")
        self.assertIn("设备不匹配", result["message"])
        self.assertIn("DEVI-WL-002", result["message"])
        self.assertEqual(len(self.store.rows("water_sample")), 5)  # 仅种子数据

    def test_03_unresolvable_selection_rejected(self):
        result = self.svc.import_reading_file(
            make_file(), device_id=999, operator="未选对仪器")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "DEVICE_NOT_SELECTED")
        self.assertEqual(len(self.store.rows("water_sample")), 5)

    def test_04_correct_device_then_matches(self):
        result = self.svc.import_reading_file(
            make_file(), device_id=1, operator="张巡护", client="phone-ranger")
        self.assertTrue(result["ok"], result.get("message"))
        self.assertEqual(result["code"], "MATCHED")
        self.assertEqual(result["receipt"]["设备编号"], "DEVI-AQ-001")
        self.assertEqual([it["瓶号"] for it in result["items"]], ["B15", "B16"])


class TestB15ConfirmedWithLabelTimezone(unittest.TestCase):
    """B15 现场瓶签独立证明 UTC+8；确认后保留原始仪器时间与采用时区；重复导入不重复入账。"""

    @classmethod
    def setUpClass(cls):
        cls.store, cls.db_path = fresh_store("instrument_b15")
        from app.services.instrument_import import InstrumentImportService
        cls.svc = InstrumentImportService()
        cls.imp = cls.svc.import_reading_file(
            make_file(), device_id=1, operator="张巡护", client="phone-ranger")
        cls.rid = cls.imp["receipt"]["id"]

    @classmethod
    def tearDownClass(cls):
        cleanup(cls.db_path)

    def test_01_receipt_has_per_bottle_rows_and_original_file(self):
        rcp = self.svc.get_receipt(self.rid)
        self.assertEqual(rcp["回执类型"], "仪器匹配回执")
        self.assertTrue(rcp["回执编号"].startswith("RCP-"))
        b15 = next(it for it in rcp["items"] if it["瓶号"] == "B15")
        self.assertEqual(b15["设备时间原文"], "2026-11-30 09:15:00")
        self.assertEqual(b15["pH值"], "7.12")
        imp = self.svc.get_import(rcp["import_id"])
        self.assertEqual(len(imp["原始行"]), 2)
        self.assertTrue(imp["文件哈希"])

    def test_02_b15_confirmed_with_bottle_label_utc8(self):
        result = self.svc.confirm_bottle(
            self.rid, bottle_no="B15", operator="韩值班", role="值班员",
            client="phone-duty-1", offset="+08:00", source="现场瓶签",
            credential="B15 现场瓶签写明北京时间 UTC+8")
        self.assertTrue(result["ok"], result.get("message"))
        sample = result["sample"]
        self.assertEqual(sample["status"], "已确认")
        self.assertEqual(sample["瓶号"], "B15")
        self.assertEqual(sample["原始仪器时间"], "2026-11-30 09:15:00")  # 原样保留
        self.assertEqual(sample["采用时区"], "UTC+8")
        self.assertEqual(sample["时区偏移"], "+08:00")
        self.assertEqual(sample["时间依据来源"], "现场瓶签")
        self.assertEqual(sample["负责人"], "韩值班")
        self.assertEqual(sample["设备编号"], "DEVI-AQ-001")
        self.assertIn("+08:00", sample["采样时刻"])
        # 采样记录与设备、回执、原导入都有关联
        refs = self.store.get_refs_from("water_sample", sample["id"])
        targets = {(r["target_module"], r["ref_type"]) for r in refs}
        self.assertIn(("device", "instrument_device"), targets)
        self.assertIn(("instrument_receipt", "signed_from_receipt"), targets)
        self.assertIn(("instrument_import", "imported_from_file"), targets)
        item = result["item"]
        self.assertEqual(item["状态"], "已入账")

    def test_03_reimport_same_file_reuses_receipt(self):
        again = self.svc.import_reading_file(
            make_file(), device_id=1, operator="张巡护", client="phone-ranger")
        self.assertTrue(again.get("repeated"))
        self.assertEqual(again["import"]["id"], self.imp["import"]["id"])
        self.assertEqual(again["receipt"]["id"], self.rid)

    def test_04_duplicate_confirm_creates_no_second_sample(self):
        again = self.svc.confirm_bottle(self.rid, bottle_no="B15", operator="韩值班")
        self.assertTrue(again.get("duplicate"))
        b15_samples = [s for s in self.store.rows("water_sample") if s.get("瓶号") == "B15"]
        self.assertEqual(len(b15_samples), 1)
        self.assertEqual(b15_samples[0]["采用时区"], "UTC+8")

    def test_05_config_change_does_not_rewrite_snapshot(self):
        cfg = self.svc.update_timezone_config(offset="+00:00", operator="管理员")
        self.assertTrue(cfg["ok"])
        b15 = next(s for s in self.store.rows("water_sample") if s.get("瓶号") == "B15")
        self.assertEqual(b15["采用时区"], "UTC+8")
        self.assertEqual(b15["原始仪器时间"], "2026-11-30 09:15:00")


class TestB16CalibrationChannelResponsible(unittest.TestCase):
    """B16 缺时间依据被拦 → UTC+7 校准抵达 → 校准员手机补证并实际负责 B16。"""

    @classmethod
    def setUpClass(cls):
        cls.store, cls.db_path = fresh_store("instrument_b16_cal")
        from app.services.instrument_import import InstrumentImportService
        cls.svc = InstrumentImportService()
        cls.imp = cls.svc.import_reading_file(
            make_file(), device_id=1, operator="张巡护", client="phone-ranger")
        cls.rid = cls.imp["receipt"]["id"]
        # 第一瓶 B15 先由值班员确认
        cls.b15 = cls.svc.confirm_bottle(
            cls.rid, bottle_no="B15", operator="韩值班", role="值班员",
            client="phone-duty-1", offset="UTC+8", source="现场瓶签",
            credential="B15 瓶签证明 UTC+8")

    @classmethod
    def tearDownClass(cls):
        cleanup(cls.db_path)

    def test_01_b16_sign_creates_pending_sample_without_basis(self):
        sign = self.svc.sign_bottle(
            self.rid, bottle_no="B16", operator="林采样", role="采样员", client="phone-sampler-1")
        self.assertTrue(sign["ok"])
        self.assertEqual(sign["sample"]["status"], "待确认")
        self.assertEqual(sign["sample"]["时间依据状态"], "缺失")
        self.assertEqual(sign["item"]["状态"], "待补证")
        type(self).b16_sample_id = sign["sample"]["id"]

    def test_02_confirm_b16_without_time_basis_blocked(self):
        result = self.svc.confirm_bottle(self.rid, bottle_no="B16", operator="林采样")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "TIME_BASIS_MISSING")
        sample = self.store.find("water_sample", type(self).b16_sample_id)
        self.assertEqual(sample["status"], "待确认")  # 没有被确认入账

    def test_03_late_utc7_calibration_arrives_after_b15(self):
        cal = self.svc.arrive_calibration(
            device_id=1, offset="UTC+7", operator="郑校准", role="校准员",
            client="phone-cal-1", request_no="CAL-LATE-07", note="值班员第一瓶确认后送来的迟到校准")
        self.assertTrue(cal["ok"], cal.get("message"))
        self.assertEqual(cal["calibration"]["校准时区"], "UTC+7")
        type(self).cal_id = cal["calibration"]["id"]
        refs = self.store.get_refs_from("calibration_request", type(self).cal_id)
        self.assertIn(("device", 1, "calibration_of_device"),
                      {(r["target_module"], r["target_id"], r["ref_type"]) for r in refs})

    def test_04_phone_calibrator_supplies_b16_basis_via_calibration(self):
        ev = self.svc.add_time_evidence(
            self.rid, bottle_no="B16", source="设备校准", offset="+07:00",
            operator="郑校准", client="phone-cal-1", calibration_id=type(self).cal_id,
            credential="迟到 UTC+7 校准单 CAL-LATE-07")
        self.assertTrue(ev["ok"], ev.get("message"))
        self.assertEqual(ev["evidence"]["采用时区"], "UTC+7")
        self.assertEqual(ev["evidence"]["提交渠道"], "phone-cal-1")
        type(self).cal_ev_id = ev["evidence"]["id"]

    def test_05_phone_sampler_also_supplies_label_basis(self):
        ev = self.svc.add_time_evidence(
            self.rid, bottle_no="B16", source="现场瓶签", offset="+08:00",
            operator="林采样", role="采样员", client="phone-sampler-2",
            credential="采样员在现场找到 B16 原瓶签，补齐北京时间依据")
        self.assertTrue(ev["ok"])
        self.assertEqual(ev["evidence"]["采用时区"], "UTC+8")
        type(self).label_ev_id = ev["evidence"]["id"]
        # 两条通道证据都在
        evs = [e for e in self.store.rows("time_evidence") if e["瓶号"] == "B16"]
        self.assertEqual(len(evs), 2)
        channels = {(e["来源类型"], e["提交人"], e["提交渠道"], e["采用时区"]) for e in evs}
        self.assertIn(("设备校准", "郑校准", "phone-cal-1", "UTC+7"), channels)
        self.assertIn(("现场瓶签", "林采样", "phone-sampler-2", "UTC+8"), channels)

    def test_06_b16_confirmed_by_calibrator_actually_responsible(self):
        result = self.svc.confirm_bottle(
            self.rid, bottle_no="B16", evidence_id=type(self).cal_ev_id,
            operator="郑校准", client="phone-cal-1")
        self.assertTrue(result["ok"], result.get("message"))
        sample = result["sample"]
        self.assertEqual(sample["status"], "已确认")
        self.assertEqual(sample["采用时区"], "UTC+7")
        self.assertEqual(sample["时区偏移"], "+07:00")
        self.assertEqual(sample["原始仪器时间"], "2026-11-30 09:22:00")
        self.assertEqual(sample["负责人"], "郑校准")  # 实际负责 B16 的人
        trace = self.svc.trace_bottle("B16")
        self.assertEqual(trace["responsibility"]["最终责任人"], "郑校准")
        self.assertEqual(trace["device"]["设备编号"], "DEVI-AQ-001")
        # 采样记录与设备关联可查
        link = self.svc.get_sample_device(sample["id"])
        self.assertTrue(any(d["device"]["设备编号"] == "DEVI-AQ-001" for d in link["devices"]))

    def test_07_original_file_and_b15_receipt_remain_untouched(self):
        trace = self.svc.trace_bottle("B16")
        arts = trace["artifacts"]
        self.assertTrue(arts["原始导入文件存在"])
        self.assertTrue(arts["文件哈希一致"])
        self.assertEqual(arts["原始行留存数"], 2)
        self.assertTrue(arts["B15回执留在原处"])
        # B15 快照与负责人未被 B16 补证流程改写
        b15 = next(s for s in self.store.rows("water_sample") if s.get("瓶号") == "B15")
        self.assertEqual(b15["status"], "已确认")
        self.assertEqual(b15["采用时区"], "UTC+8")
        self.assertEqual(b15["负责人"], "韩值班")
        # 原文件内容仍是最初两行
        imp = self.svc.get_import(self.imp["import"]["id"])
        self.assertEqual([r["瓶号"] for r in imp["原始行"]], ["B15", "B16"])


class TestB16LabelPathResponsible(unittest.TestCase):
    """另一部手机的采样员用现场原瓶签 UTC+8 补齐并完成 B16 交接。"""

    @classmethod
    def setUpClass(cls):
        cls.store, cls.db_path = fresh_store("instrument_b16_label")
        from app.services.instrument_import import InstrumentImportService
        cls.svc = InstrumentImportService()
        cls.imp = cls.svc.import_reading_file(
            make_file(), device_id=1, operator="张巡护")
        cls.rid = cls.imp["receipt"]["id"]
        cls.svc.confirm_bottle(cls.rid, bottle_no="B15", operator="韩值班",
                               offset="+08:00", source="现场瓶签")
        cls.svc.sign_bottle(cls.rid, bottle_no="B16", operator="林采样", client="phone-sampler-1")
        cal = cls.svc.arrive_calibration(device_id=1, offset="+07:00", operator="郑校准",
                                         client="phone-cal-1")
        cls.cal_ev = cls.svc.add_time_evidence(
            cls.rid, bottle_no="B16", source="设备校准", offset="+07:00",
            operator="郑校准", client="phone-cal-1", calibration_id=cal["calibration"]["id"])
        cls.label_ev = cls.svc.add_time_evidence(
            cls.rid, bottle_no="B16", source="现场瓶签", offset="+08:00",
            operator="林采样", client="phone-sampler-2",
            credential="现场原瓶签补齐 UTC+8")

    @classmethod
    def tearDownClass(cls):
        cleanup(cls.db_path)

    def test_01_sampler_confirms_with_label_evidence(self):
        result = self.svc.confirm_bottle(
            self.rid, bottle_no="B16", evidence_id=self.label_ev["evidence"]["id"],
            operator="林采样", client="phone-sampler-2")
        self.assertTrue(result["ok"], result.get("message"))
        self.assertEqual(result["sample"]["采用时区"], "UTC+8")
        self.assertEqual(result["sample"]["负责人"], "林采样")
        trace = self.svc.trace_bottle("B16")
        self.assertEqual(trace["responsibility"]["最终责任人"], "林采样")
        # 校准依据仍留痕但未被采用
        cal_ev = self.store.find("time_evidence", self.cal_ev["evidence"]["id"])
        self.assertEqual(cal_ev["采用状态"], "待采用")
        label_ev = self.store.find("time_evidence", self.label_ev["evidence"]["id"])
        self.assertEqual(label_ev["采用状态"], "已采用")
        # 每瓶只有一条正式水样
        self.assertEqual(len([s for s in self.store.rows("water_sample") if s.get("瓶号") == "B16"]), 1)


class TestFailedRowCorrectionAndCsv(unittest.TestCase):
    """失败/待补证行允许单独修正后再送；CSV 文件同样可导入。"""

    @classmethod
    def setUpClass(cls):
        cls.store, cls.db_path = fresh_store("instrument_correct")
        from app.services.instrument_import import InstrumentImportService
        cls.svc = InstrumentImportService()

    @classmethod
    def tearDownClass(cls):
        cleanup(cls.db_path)

    def test_01_csv_text_import(self):
        csv_text = (
            "瓶号,设备时间,pH值,溶解氧,浊度值,采样点,设备编号\n"
            "B20,2026-11-30 10:00:00,7.05,6.1mg/L,9.9NTU,龙子湖南岸,DEVI-AQ-001\n"
            "B21,2026-11-30 10:05:00,7.30,7.0mg/L,8.0NTU,龙子湖南岸,DEVI-AQ-001\n"
        )
        result = self.svc.import_reading_file(
            {"file_name": "b20b21.csv", "content": csv_text}, device_id=1, operator="张巡护")
        self.assertTrue(result["ok"], result.get("message"))
        self.assertEqual([it["瓶号"] for it in result["items"]], ["B20", "B21"])
        self.assertEqual(result["items"][0]["pH值"], "7.05")

    def test_02_blocked_row_corrected_individually_then_confirmed(self):
        file_rows = [
            B15_ROW,
            {**B16_ROW, "pH值": ""},  # 该行读数缺失/异常，先签收后待补证+修正
        ]
        imp = self.svc.import_reading_file(make_file(rows=file_rows), device_id=1, operator="张巡护")
        rid = imp["receipt"]["id"]
        self.svc.confirm_bottle(rid, bottle_no="B15", operator="韩值班",
                                offset="+08:00", source="现场瓶签")
        sign = self.svc.sign_bottle(rid, bottle_no="B16", operator="林采样")
        b16_sample_id = sign["sample"]["id"]
        # 修正 B16 单行（补 pH、校正设备时间写法）
        corr = self.svc.correct_item(
            rid, bottle_no="B16",
            corrections={"pH值": "6.95", "设备时间": "2026-11-30 09:22:00"},
            operator="林采样", reason="仪器导出缺 pH，现场复核后补录")
        self.assertTrue(corr["ok"], corr.get("message"))
        self.assertEqual(corr["item"]["pH值"], "6.95")
        self.assertEqual(len(corr["item"]["修正记录"]), 1)
        # 待核采样记录同步修正
        sample = self.store.find("water_sample", b16_sample_id)
        self.assertEqual(sample["pH值"], "6.95")
        # B15 行与原始文件不受影响
        rcp = self.svc.get_receipt(rid)
        b15_item = next(it for it in rcp["items"] if it["瓶号"] == "B15")
        self.assertEqual(b15_item["状态"], "已入账")
        self.assertEqual(b15_item["pH值"], "7.12")
        imp_rec = self.svc.get_import(rid and rcp["import_id"])
        b16_raw = next(r for r in imp_rec["原始行"] if r["瓶号"] == "B16")
        self.assertEqual(str(b16_raw.get("pH值", "")), "")  # 原始文件原样留存
        # 补依据后重送成功
        confirmed = self.svc.confirm_bottle(
            rid, bottle_no="B16", operator="林采样", offset="+08:00", source="现场瓶签",
            credential="B16 原瓶签 UTC+8")
        self.assertTrue(confirmed["ok"], confirmed.get("message"))
        self.assertEqual(confirmed["sample"]["status"], "已确认")
        self.assertEqual(confirmed["sample"]["pH值"], "6.95")

    def test_03_accounted_row_cannot_be_corrected(self):
        rcp = self.svc.list_receipts(bottle="B15")[0]
        result = self.svc.correct_item(
            rcp["id"], bottle_no="B15", corrections={"pH值": "9.99"}, operator="有人想改账")
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "ALREADY_ACCOUNTED")
        b15 = next(s for s in self.store.rows("water_sample") if s.get("瓶号") == "B15")
        self.assertEqual(b15["pH值"], "7.12")


class TestTraceChain(unittest.TestCase):
    """端到端追溯：采样记录与设备关联，接回原导入。"""

    @classmethod
    def setUpClass(cls):
        cls.store, cls.db_path = fresh_store("instrument_trace")
        from app.services.instrument_import import InstrumentImportService
        cls.svc = InstrumentImportService()
        imp = cls.svc.import_reading_file(make_file(), device_id=1, operator="张巡护",
                                          client="phone-ranger")
        cls.rid = imp["receipt"]["id"]
        cls.svc.confirm_bottle(cls.rid, bottle_no="B15", operator="韩值班",
                               offset="+08:00", source="现场瓶签")
        cls.svc.sign_bottle(cls.rid, bottle_no="B16", operator="林采样", client="phone-b")
        cls.svc.add_time_evidence(cls.rid, bottle_no="B16", source="现场瓶签",
                                  offset="+08:00", operator="林采样", client="phone-b2")
        cls.b16 = cls.svc.confirm_bottle(cls.rid, bottle_no="B16", operator="林采样",
                                          client="phone-b2")["sample"]

    @classmethod
    def tearDownClass(cls):
        cleanup(cls.db_path)

    def test_trace_contains_full_chain(self):
        trace = self.svc.trace_bottle("B16")
        self.assertIsNotNone(trace["sample"])
        self.assertEqual(trace["sample"]["id"], self.b16["id"])
        self.assertEqual(trace["device"]["设备编号"], "DEVI-AQ-001")
        self.assertEqual(trace["receipt"]["id"], self.rid)
        self.assertIsNotNone(trace["import_file"])
        self.assertEqual(trace["import_file"]["匹配结果"], "匹配成功")
        self.assertGreaterEqual(len(trace["evidence"]), 1)
        sibling = {s["瓶号"]: s for s in trace["sibling_bottles"]}
        self.assertEqual(sibling["B15"]["状态"], "已入账")
        self.assertEqual(sibling["B16"]["状态"], "已入账")
        self.assertEqual(trace["responsibility"]["最终责任人"], "林采样")


if __name__ == "__main__":
    unittest.main(verbosity=2)
