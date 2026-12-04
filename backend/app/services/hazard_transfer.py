"""行政转点单领域服务：记录隐患点行政归属调整（点位行政归属可以先变），
并联动设备档案的行政归属与办领流程。状态流转规则集中在本模块。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class HazardTransferService(BaseModuleService):
    MODULE = "hazard_transfer"
    ENTITY = "行政转点单"
    OPERATION_TERM = "登记转点"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "转点单号", "设备编号", "原点编号", "新点编号", "共同标定段",
        "申请日期", "生效日期", "办理状态", "经办人", "备注说明",
    ]
    REQUIRED_FIELDS = ["转点单号", "设备编号", "原点编号", "新点编号", "共同标定段"]
    STATUS_ORDER = ["转点在途", "行政已生效", "转点办结"]
    ACTION_RULES = {"行政生效": "行政已生效", "办结归档": "转点办结"}
    NEGATIVE_ACTIONS = []
    ORDERED_FIELDS = [
        "id", "转点单号", "设备编号", "原点编号", "新点编号", "共同标定段",
        "申请日期", "生效日期", "办理状态", "经办人", "备注说明",
        "status", "pending", "abnormal",
    ]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        """行政生效需要跨模块：转点单状态 + 设备档案行政归属一起改。"""
        if action == "办结归档":
            with store.edit(self.MODULE):
                entry = store.find(self.MODULE, entry_id)
                if entry is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                if entry.get("办理状态") != "行政已生效":
                    return None, (
                        f"转点单 {entry.get('转点单号')} 当前为「{entry.get('办理状态')}」，"
                        "须行政生效后才能办结归档"
                    )
                entry["办理状态"] = "转点办结"
                entry["status"] = "转点办结"
                entry["pending"] = False
                entry["abnormal"] = False
                return entry, f"转点单{entry['转点单号']}已办结归档"
        if action != "行政生效":
            return super().run_action(entry_id, action)
        with store.edit_many(["hazard_transfer", "monitor_device", "device_handover"]):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            if entry.get("办理状态") != "转点在途":
                return None, f"转点单 {entry.get('转点单号')} 当前为「{entry.get('办理状态')}」，不能重复行政生效"
            device = store.find_device(entry["设备编号"])
            if device is None:
                return None, f"设备 {entry['设备编号']} 无仪器档案，行政归属无法变更"
            if device.get("关联隐患点") != entry.get("原点编号"):
                return None, (
                    f"设备 {entry['设备编号']} 行政归属为 {device.get('关联隐患点')}，"
                    f"与转点原点 {entry.get('原点编号')} 不一致，不能行政生效"
                )
            # 点位行政归属先变：设备档案的关联隐患点切到新点。
            device["关联隐患点"] = entry["新点编号"]
            entry["办理状态"] = "行政已生效"
            entry["status"] = "行政已生效"
            entry["生效日期"] = entry.get("生效日期") or entry.get("申请日期", "")
            entry["pending"] = True
            entry["abnormal"] = False
            # 新点在在途期间预约的独立复验，行政生效后转成可执行的受理单，
            # 新点凭此先做独立复验；预约不算新领用，不违反两处互斥。
            for handover in store.rows("device_handover"):
                if (
                    handover.get("设备编号") == entry["设备编号"]
                    and handover.get("申请点位") == entry["新点编号"]
                    and handover.get("业务类型") == "复验预约"
                    and handover.get("办理状态") == "已申请"
                ):
                    handover["业务类型"] = "设备领用"
                    handover["办理状态"] = "已受理"
                    handover["status"] = "已受理"
                    handover["pending"] = True
                    handover["备注说明"] = (
                        handover.get("备注说明", "") + "；行政生效后预约转受理"
                    )
            return entry, (
                f"转点单{entry['转点单号']}行政生效：设备{entry['设备编号']}行政归属"
                f"由{entry['原点编号']}调整为{entry['新点编号']}，外业借用仍须核验新复验"
            )

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        code = str(values.get("转点单号") or "").strip()
        if any(row.get("转点单号") == code for row in rows):
            return None, ["转点单号"]
        device_code = str(values.get("设备编号") or "").strip()
        if store.find_device(device_code) is None:
            return None, ["设备编号"]
        if any(
            row.get("设备编号") == device_code
            and row.get("办理状态") in ("转点在途", "行政已生效")
            for row in rows
        ):
            return None, ["设备编号"]
        entry: dict[str, Any] = {
            "id": max((int(row.get("id", 0)) for row in rows), default=0) + 1
        }
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["办理状态"] = "转点在途"
        entry["status"] = "转点在途"
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        return entry, []
