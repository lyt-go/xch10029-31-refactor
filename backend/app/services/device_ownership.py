"""设备归属共用读取：把隐患点关联链、隐患点汇总和办领流程里分散的
设备归属读法收拢成同一口径，输出「设备归属核验条」。

只读服务，不持有动作；既有接口的字段、行为和排序不在此处改变。
"""
from __future__ import annotations

from typing import Any

from app.store import store

# 点位详情/摘要里设备部分沿用监测设备模块的既有字段顺序。
DEVICE_FIELD_ORDER = [
    "id",
    "设备编号",
    "设备类型",
    "安装位置",
    "关联隐患点",
    "精度指标",
    "校准日期",
    "数据频率",
    "负责人",
    "备注说明",
    "status",
    "pending",
    "abnormal",
]

# 办领单字段顺序（旧点查询也按这个口径返回）。
HANDOVER_FIELD_ORDER = [
    "id",
    "受理号",
    "设备编号",
    "申请点位",
    "业务类型",
    "办理状态",
    "复验点位",
    "复验日期",
    "复验可用",
    "复验性质",
    "实际经办人",
    "实际归属点位",
    "实际出发日期",
    "未办成原因",
    "关联转点单",
    "关联受理号",
    "备注说明",
    "status",
    "pending",
    "abnormal",
]


def ordered_device_fields(device: dict[str, Any]) -> dict[str, Any]:
    """按既有字段顺序投影一台设备，未出现的字段不补、不删。"""
    return {field: device[field] for field in DEVICE_FIELD_ORDER if field in device}


class DeviceOwnershipService:
    """设备归属核验条的唯一读取口径。"""

    def devices_for_hazard(self, hazard_point_id: str) -> list[dict[str, Any]]:
        """隐患点关联链/点位详情使用的设备列表，保持存储顺序与原字段。"""
        return [
            ordered_device_fields(device)
            for device in store.devices_of_hazard(hazard_point_id)
        ]

    def count_for_hazard(self, hazard_point_id: str) -> int:
        """隐患点汇总里的「关联设备数」口径。"""
        return len(store.devices_of_hazard(hazard_point_id))

    def find_device(self, device_code: str) -> dict[str, Any] | None:
        return store.find_device(device_code)

    def _active_transfer(self, device_code: str) -> dict[str, Any] | None:
        """该设备当前在途（行政转点未生效或已生效未办结）的转点单。"""
        transfers = store.rows("hazard_transfer")
        return next(
            (
                row for row in transfers
                if row.get("设备编号") == device_code
                and row.get("办理状态") in ("转点在途", "行政已生效")
            ),
            None,
        )

    def valid_departure(self, device_code: str) -> dict[str, Any] | None:
        """设备当前唯一一条有效出发（已登记实际出发且未作废的办领单）。"""
        handovers = store.rows("device_handover")
        return next(
            (
                row for row in handovers
                if row.get("设备编号") == device_code
                and row.get("实际出发日期")
                and row.get("办理状态") != "已作废"
            ),
            None,
        )

    def ownership_slip(self, device_code: str) -> dict[str, Any]:
        """设备归属核验条：监测设备办领、出发、复验都凭此条核验。

        口径说明：
        - 行政归属以仪器档案的「关联隐患点」为准；
        - 转点在途时同时给出原点/新点和共同标定段；
        - 外业实际借用以已生效的实际归属点位与有效出发为准；
        - 历史合法领用记录原样保留，不被后来的邻点借用改写。
        """
        device = store.find_device(device_code)
        if device is None:
            return {"ok": False, "message": f"设备 {device_code} 无仪器档案，无法出具归属核验条"}

        transfer = self._active_transfer(device_code)
        administrative_hazard = device.get("关联隐患点", "")
        departure = self.valid_departure(device_code)

        handovers = [
            row for row in store.rows("device_handover")
            if row.get("设备编号") == device_code
        ]
        accepted = [row for row in handovers if row.get("办理状态") == "已受理"]
        available_rechecks = [
            {
                "受理号": row.get("受理号"),
                "复验点位": row.get("复验点位"),
                "复验日期": row.get("复验日期"),
                "复验性质": row.get("复验性质"),
                "复验可用": row.get("复验可用"),
            }
            for row in handovers
            # 已申请的复验预约同样是当天可用的一次复验。
            if row.get("复验可用") and row.get("办理状态") in (
                "已申请", "已受理", "复验完成", "协作复验"
            )
        ]

        slip = {
            "ok": True,
            "设备编号": device_code,
            "设备类型": device.get("设备类型", ""),
            "行政归属点位": administrative_hazard,
            "实际归属点位": departure.get("实际归属点位") if departure else administrative_hazard,
            "设备状态": device.get("status", ""),
            "转点在途": bool(transfer),
            "原点编号": transfer.get("原点编号") if transfer else administrative_hazard,
            "新点编号": transfer.get("新点编号") if transfer else "",
            "共同标定段": transfer.get("共同标定段") if transfer else "",
            "转点办理状态": transfer.get("办理状态") if transfer else "无在途转点",
            "已受理办领": [
                {
                    "受理号": row.get("受理号"),
                    "申请点位": row.get("申请点位"),
                    "业务类型": row.get("业务类型"),
                    "复验点位": row.get("复验点位"),
                    "复验日期": row.get("复验日期"),
                }
                for row in accepted
            ],
            "可用复验": available_rechecks,
            "有效出发": (
                {
                    "受理号": departure.get("受理号"),
                    "实际归属点位": departure.get("实际归属点位"),
                    "实际出发日期": departure.get("实际出发日期"),
                    "实际经办人": departure.get("实际经办人"),
                }
                if departure else None
            ),
        }
        return slip


device_ownership_service = DeviceOwnershipService()
