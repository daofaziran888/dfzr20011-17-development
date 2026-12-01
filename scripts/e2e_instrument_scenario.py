#!/usr/bin/env python3
"""B15/B16 仪器导入与匹配回执全链路 HTTP 场景验证（仅用标准库）。

用法：
    # 先在 backend 目录启动服务（可用临时库）：
    WORKBENCH_DB=/tmp/e2e_instrument.sqlite3 .venv/bin/uvicorn app.main:app --port 8011
    python3 /workspace/scripts/e2e_instrument_scenario.py http://127.0.0.1:8011

脚本模拟：巡护员带回文件 → 误选另一台被拒 → 正确匹配开立回执 →
B15 凭瓶签 UTC+8 由值班员确认 → 重复导入幂等 → B16 缺依据被拦 →
UTC+7 校准抵达（手机1 校准员）→ 两部手机分别补 B16 时间依据 →
校准通道确认 B16 → 追溯责任链与原件/回执留存 → 改时区配置不动快照。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8011"
FAILURES: list[str] = []


def call(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        raise AssertionError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" — {detail}" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


FILE = {
    "file_name": "监测仪离线读数_B15B16_20261130.json",
    "device_no": "DEVI-AQ-001",
    "rows": [
        {"瓶号": "B15", "设备时间": "2026-11-30 09:15:00", "pH值": "7.12",
         "溶解氧": "6.4mg/L", "浊度值": "11.2NTU", "采样点": "淠河上游水库出口"},
        {"瓶号": "B16", "设备时间": "2026-11-30 09:22:00", "pH值": "6.95",
         "溶解氧": "5.8mg/L", "浊度值": "16.7NTU", "采样点": "淠河上游水库出口"},
    ],
}


def samples_by_bottle() -> dict[str, dict]:
    page = call("GET", "/api/water_sample?size=200")
    return {s.get("瓶号"): s for s in page["items"] if s.get("瓶号")}


def main() -> int:
    health = call("GET", "/api/health")
    check("健康检查", health.get("ok") is True, str(health))

    devices = call("GET", "/api/device?size=200")["items"]
    aq = next(d for d in devices if d["设备编号"] == "DEVI-AQ-001")
    wl = next(d for d in devices if d["设备编号"] == "DEVI-WL-002")
    check("种子仪器齐备", aq["id"] == 1 and wl["id"] == 2, f"aq={aq['id']} wl={wl['id']}")

    before = call("GET", "/api/water_sample?size=200")["total"]

    # 1) 误选另一台仪器：整份文件不得写入任何瓶号
    wrong = call("POST", "/api/instrument/import", {
        "device_id": wl["id"], "operator": "误选的巡护员", "client": "phone-wrong",
        "file_name": FILE["file_name"], "content": json.dumps(FILE, ensure_ascii=False)})
    check("误选设备返回不匹配", wrong["ok"] is False and wrong["code"] == "MISMATCH", wrong.get("message", ""))
    check("误选回执留档为设备不匹配", wrong["receipt"]["status"] == "设备不匹配")
    after_wrong = call("GET", "/api/water_sample?size=200")["total"]
    check("误选后水样总数不变", after_wrong == before, f"{before} -> {after_wrong}")
    check("误选未写出 B15/B16", not samples_by_bottle())

    # 2) 正确选择 DEVI-AQ-001 导入
    imp = call("POST", "/api/instrument/import", {
        "device_id": aq["id"], "operator": "张巡护", "client": "phone-ranger-01",
        "file_name": FILE["file_name"], "content": json.dumps(FILE, ensure_ascii=False)})
    check("正确设备匹配成功", imp["ok"] is True and imp["code"] == "MATCHED", imp.get("message", ""))
    rid = imp["receipt"]["id"]
    check("回执含 B15/B16 两行", [i["瓶号"] for i in imp["receipt"]["items"]] == ["B15", "B16"])
    check("原始文件哈希留存", bool(imp["file_hash"]))

    # 3) 同一份文件再次选中：复用原导入/回执
    again = call("POST", "/api/instrument/import", {
        "device_id": aq["id"], "operator": "张巡护", "client": "phone-ranger-01",
        "file_name": FILE["file_name"], "content": json.dumps(FILE, ensure_ascii=False)})
    check("重复导入幂等复用", again.get("repeated") is True and again["receipt"]["id"] == rid)

    # 4) B15：值班员凭现场瓶签 UTC+8 确认第一瓶
    b15 = call("POST", f"/api/instrument/receipts/{rid}/confirm", {
        "bottle_no": "B15", "operator": "韩值班", "role": "值班员", "client": "phone-duty-01",
        "offset": "+08:00", "source": "现场瓶签",
        "credential": "B15 现场瓶签独立证明采用 UTC+8"})
    check("B15 确认入账", b15["ok"] and b15["sample"]["status"] == "已确认", b15.get("message", ""))
    check("B15 保留原始仪器时间", b15["sample"]["原始仪器时间"] == "2026-11-30 09:15:00")
    check("B15 采用时区 UTC+8 快照", b15["sample"]["采用时区"] == "UTC+8" and b15["sample"]["时区偏移"] == "+08:00")
    check("B15 负责人=值班员", b15["sample"]["负责人"] == "韩值班")

    # 重复确认不产生第二条
    b15_dup = call("POST", f"/api/instrument/receipts/{rid}/confirm",
                    {"bottle_no": "B15", "operator": "韩值班"})
    check("B15 重复确认幂等", b15_dup.get("duplicate") is True)
    check("B15 正式水样仅一条",
          sum(1 for s in call("GET", "/api/water_sample?size=200")["items"] if s.get("瓶号") == "B15") == 1)

    # 5) B16 先签收（待核），无时间依据确认被拦
    s16 = call("POST", f"/api/instrument/receipts/{rid}/sign", {
        "bottle_no": "B16", "operator": "林采样", "role": "采样员", "client": "phone-sampler-1"})
    check("B16 逐瓶签收生成待核记录", s16["ok"] and s16["sample"]["status"] == "待确认")
    blocked = call("POST", f"/api/instrument/receipts/{rid}/confirm",
                    {"bottle_no": "B16", "operator": "林采样"})
    check("B16 缺时间依据被拦", blocked["ok"] is False and blocked["code"] == "TIME_BASIS_MISSING")

    # 6) B15 确认后，迟到的 UTC+7 校准请求抵达（校准员手机 1）
    cal = call("POST", "/api/instrument/calibration-requests", {
        "device_id": aq["id"], "offset": "UTC+7", "operator": "郑校准",
        "role": "校准员", "client": "phone-cal-01", "request_no": "CAL-LATE-07",
        "note": "值班员确认第一瓶后送来的迟到 UTC+7 校准"})
    check("UTC+7 校准请求抵达", cal["ok"] and cal["calibration"]["校准时区"] == "UTC+7", cal.get("message", ""))
    cal_id = cal["calibration"]["id"]

    # 7) 两部手机分别补 B16 时间依据
    ev_cal = call("POST", f"/api/instrument/receipts/{rid}/evidence", {
        "bottle_no": "B16", "source": "设备校准", "offset": "+07:00",
        "operator": "郑校准", "client": "phone-cal-01", "calibration_id": cal_id,
        "credential": "迟到校准 CAL-LATE-07（UTC+7）"})
    check("手机1 校准通道补证 UTC+7",
          ev_cal["ok"] and ev_cal["evidence"]["采用时区"] == "UTC+7"
          and ev_cal["evidence"]["提交渠道"] == "phone-cal-01")

    ev_label = call("POST", f"/api/instrument/receipts/{rid}/evidence", {
        "bottle_no": "B16", "source": "现场瓶签", "offset": "+08:00",
        "operator": "林采样", "role": "采样员", "client": "phone-sampler-2",
        "credential": "采样员在现场找到 B16 原瓶签，补齐 UTC+8 时间依据"})
    check("手机2 瓶签通道补证 UTC+8",
          ev_label["ok"] and ev_label["evidence"]["采用时区"] == "UTC+8"
          and ev_label["evidence"]["提交渠道"] == "phone-sampler-2")

    # 8) 校准员依法完成 B16 交接确认（校准通道依据）
    c16 = call("POST", f"/api/instrument/receipts/{rid}/confirm", {
        "bottle_no": "B16", "evidence_id": ev_cal["evidence"]["id"],
        "operator": "郑校准", "client": "phone-cal-01"})
    check("B16 经校准通道确认入账", c16["ok"] and c16["sample"]["status"] == "已确认", c16.get("message", ""))
    check("B16 采用 UTC+7 并保留原始设备时间",
          c16["sample"]["采用时区"] == "UTC+7"
          and c16["sample"]["原始仪器时间"] == "2026-11-30 09:22:00")
    check("B16 实际负责人=郑校准", c16["sample"]["负责人"] == "郑校准")

    # 9) 查采样记录与设备关联，接回原导入追溯
    trace = call("GET", "/api/instrument/bottles/B16/trace")
    check("追溯到设备 DEVI-AQ-001", trace["device"] and trace["device"]["设备编号"] == "DEVI-AQ-001")
    check("追溯接回原始导入", trace["import_file"] and trace["import_file"]["文件哈希"] == imp["file_hash"])
    check("责任认定最终责任人=郑校准", trace["responsibility"]["最终责任人"] == "郑校准",
          json.dumps(trace["responsibility"], ensure_ascii=False))
    arts = trace["artifacts"]
    check("原始文件留在原处且 2 行完整", arts["原始导入文件存在"] and arts["原始行留存数"] == 2)
    check("B15 回执留在原处", arts["B15回执留在原处"] and arts["同回执瓶号"] == ["B15", "B16"])
    check("两条补证证据均在", len(trace["时间依据"]) == 2)

    # 采样记录↔设备关联接口
    link = call("GET", f"/api/instrument/samples/{c16['sample']['id']}/device")
    check("采样记录设备关联可查",
          any(d["device"]["设备编号"] == "DEVI-AQ-001" for d in link["devices"]))

    # 10) 稍后改默认时区配置：已入账快照不变
    cfg = call("PUT", "/api/instrument/timezone-config", {"offset": "+00:00", "operator": "管理员"})
    check("时区配置可修改", cfg["ok"] and cfg["config"]["时区偏移"] == "+00:00")
    final_bottles = samples_by_bottle()
    check("改配置后 B15 仍为 UTC+8 快照", final_bottles["B15"]["采用时区"] == "UTC+8")
    check("改配置后 B16 仍为入账时 UTC+7 快照", final_bottles["B16"]["采用时区"] == "UTC+7")
    check("B15/B16 各只有一条正式水样",
          sum(1 for s in call("GET", "/api/water_sample?size=200")["items"]
              if s.get("瓶号") in ("B15", "B16")) == 2)

    print("\n════════ 场景结论 ════════")
    print(f"回执：{trace['回执']['回执编号']}（状态 {trace['回执']['status']}）")
    print(f"B15：{final_bottles['B15']['负责人']} 确认，原始时间 "
          f"{final_bottles['B15']['原始仪器时间']}，采用 {final_bottles['B15']['采用时区']}")
    print(f"B16：{final_bottles['B16']['负责人']} 确认，原始时间 "
          f"{final_bottles['B16']['原始仪器时间']}，采用 {final_bottles['B16']['采用时区']}")
    print("B16 补证通道：")
    for e in trace["时间依据"]:
        print(f"  - {e['来源类型']} {e['采用时区']} / {e['提交人']} / {e['提交渠道']} / {e['采用状态']}")
    print(f"原件留存：{arts['原始导入编号']}，哈希一致={arts['文件哈希一致']}，"
          f"B15 回执在原处={arts['B15回执留在原处']}")

    if FAILURES:
        print(f"\n{len(FAILURES)} 项检查失败：{FAILURES}")
        return 1
    print("\n全部 HTTP 场景检查通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
