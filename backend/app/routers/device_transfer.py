"""设备转点专用路由：MD-518 从 HP-69133 向 HP-69135 转点的领域动作。

通用 CRUD/动作仍走 resource 路由；这里只承载需要跨模块核验的业务动作，
所有读取统一经 DeviceOwnershipService 的设备归属核验条口径。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.services.device_handover import DeviceHandoverService
from app.services.device_ownership import (
    HANDOVER_FIELD_ORDER,
    device_ownership_service,
)
from app.services.hazard_transfer import HazardTransferService
from app.store import store

router = APIRouter(prefix="/api/device-transfer", tags=["设备转点"])

handover_service = DeviceHandoverService()
transfer_service = HazardTransferService()

# 演示场景固定编号，便于重复播种时幂等判断。
DEMO_DEVICE = "MD-518"
DEMO_FROM = "HP-69133"
DEMO_TO = "HP-69135"
DEMO_DATE = "2026-12-04"
DEMO_SECTION = "GS-07两点共同标定段"
DEMO_TRANSFER_NO = "ZY-69133-69135"
DEMO_ACCEPT_ORIGIN = "SL-69133-001"
DEMO_ACCEPT_NEW = "SL-69135-001"


# ── 请求体契约 ─────────────────────────────────────────────────
class TransferApplyPayload(BaseModel):
    转点单号: str
    设备编号: str
    原点编号: str
    新点编号: str
    共同标定段: str
    申请日期: str = ""
    经办人: str = ""
    备注说明: str = ""


class ClaimPayload(BaseModel):
    受理号: str
    设备编号: str
    申请点位: str
    业务类型: str = "设备领用"
    复验点位: str = ""
    复验日期: str = ""
    经办人: str = ""
    备注说明: str = ""


class RecheckPayload(BaseModel):
    受理号: str
    复验点位: str
    复验日期: str
    经办人: str
    复验性质: str = "独立复验"


class DeparturePayload(BaseModel):
    受理号: str
    经办人: str
    实际出发日期: str
    实际归属点位: str = ""


class CollaborativePayload(BaseModel):
    受理号: str
    经办人: str
    新点编号: str = ""


def _ordered_handover(row: dict[str, Any]) -> dict[str, Any]:
    """旧点查询与台账统一按办领单既有字段顺序返回。"""
    return {field: row.get(field, "") for field in HANDOVER_FIELD_ORDER if field in row}


def _result(entry: dict[str, Any] | None, message: str) -> dict[str, Any]:
    return {"ok": entry is not None, "message": message, "entry": entry}


# ── 共用读取：设备归属核验条与点位设备字段 ─────────────────────
@router.get("/ownership/{device_code}")
def ownership_slip(device_code: str) -> dict[str, Any]:
    """监测设备办领/出发/复验前核验：返回设备归属核验条。"""
    slip = device_ownership_service.ownership_slip(device_code)
    if not slip.get("ok"):
        raise HTTPException(status_code=404, detail=slip["message"])
    return slip


@router.get("/hazard/{hazard_point_id}/devices")
def hazard_devices(hazard_point_id: str) -> dict[str, Any]:
    """点位详情的设备字段：无归属变化时与关联链完全同口径、同字段顺序。"""
    hp = next(
        (row for row in store.rows("hazard_point")
         if row.get("隐患点编号") == hazard_point_id),
        None,
    )
    if hp is None:
        raise HTTPException(status_code=404, detail=f"隐患点 {hazard_point_id} 不存在")
    devices = device_ownership_service.devices_for_hazard(hazard_point_id)
    return {
        "隐患点编号": hazard_point_id,
        "total": len(devices),
        "items": devices,
    }


# ── 行政转点单 ─────────────────────────────────────────────────
@router.post("/transfer")
def apply_transfer(payload: TransferApplyPayload) -> dict[str, Any]:
    """登记行政转点单：登记后点位行政归属可先变，外业借用仍须核新复验。"""
    entry, missing = transfer_service.create_entry(payload.model_dump())
    if missing:
        return _result(None, f"转点登记失败，缺少或重复字段：{'、'.join(missing)}")
    return _result(entry, f"转点单{entry['转点单号']}已登记，状态：转点在途")


@router.post("/transfer/{entry_id}/effect")
def effect_transfer(entry_id: int) -> dict[str, Any]:
    """行政生效：设备档案行政归属先切到新点，办领与出发仍受复验核验约束。"""
    entry, message = transfer_service.run_action(entry_id, "行政生效")
    return _result(entry, message)


# ── 设备办领：申请/复验/出发/协作复验 ──────────────────────────
@router.post("/handover/apply")
def apply_handover(payload: ClaimPayload) -> dict[str, Any]:
    """办领申请。转点途中非行政归属点申请会留「未办成」单据并写明原因。"""
    entry, message = handover_service.apply_claim(
        accept_no=payload.受理号,
        device_code=payload.设备编号,
        apply_hazard=payload.申请点位,
        business_type=payload.业务类型,
        recheck_hazard=payload.复验点位,
        recheck_date=payload.复验日期,
        operator=payload.经办人,
        remark=payload.备注说明,
    )
    return _result(entry, message)


@router.post("/handover/recheck")
def recheck_handover(payload: RecheckPayload) -> dict[str, Any]:
    """登记一次设备复验（共同标定段复验或新点独立复验）。"""
    entry, message = handover_service.register_recheck(
        accept_no=payload.受理号,
        recheck_hazard=payload.复验点位,
        recheck_date=payload.复验日期,
        operator=payload.经办人,
        kind=payload.复验性质,
    )
    return _result(entry, message)


@router.post("/handover/depart")
def depart_handover(payload: DeparturePayload) -> dict[str, Any]:
    """登记实际出发：凭核验条办理，全设备只保留一条有效出发。"""
    entry, message = handover_service.register_departure(
        accept_no=payload.受理号,
        operator=payload.经办人,
        departure_date=payload.实际出发日期,
        actual_hazard=payload.实际归属点位,
    )
    return _result(entry, message)


@router.post("/handover/collaborative")
def collaborative_handover(payload: CollaborativePayload) -> dict[str, Any]:
    """行政生效后，用原受理号把共同段复验明确转为新点名义的协作复验。"""
    entry, message = handover_service.convert_to_collaborative(
        accept_no=payload.受理号,
        operator=payload.经办人,
        new_hazard=payload.新点编号,
    )
    return _result(entry, message)


# ── 当日台账：谁实际出发、另一笔为何仍能查或续办 ───────────────
@router.get("/daily-ledger")
def daily_ledger(date: str, device_code: str = "") -> dict[str, Any]:
    rows = store.rows("device_handover")
    if device_code:
        rows = [row for row in rows if row.get("设备编号") == device_code]
    departures = [
        _ordered_handover(row) for row in rows
        if row.get("实际出发日期") == date and row.get("办理状态") != "已作废"
    ]
    handovers = [_ordered_handover(row) for row in rows]
    notes: list[str] = []
    for row in rows:
        status = row.get("办理状态")
        if status == "未办成":
            notes.append(
                f"受理号{row.get('受理号')}仍可查：申请未办成（{row.get('未办成原因')}），"
                "原始单据保留在原点工作台，满足条件后可重新办领"
            )
        elif status == "协作复验":
            notes.append(
                f"受理号{row.get('受理号')}仍按原号可查可续办：已明确转为"
                f"{row.get('实际归属点位')}名义的协作复验，实际经办人{row.get('实际经办人')}"
            )
        elif status == "已出发":
            extra = "（由共同段复验按原号转为协作复验后出发）" if row.get("复验性质") == "协作复验" else ""
            notes.append(
                f"受理号{row.get('受理号')}为{row.get('设备编号')}当天唯一有效出发{extra}，"
                f"实际归属{row.get('实际归属点位')}，实际经办人{row.get('实际经办人')}"
            )
    return {
        "date": date,
        "device_code": device_code,
        "departures": departures,
        "handovers": handovers,
        "notes": notes,
    }


# ── 演示场景：幂等播种 MD-518 转点故事 ─────────────────────────
@router.post("/demo-scenario")
def seed_demo_scenario() -> dict[str, Any]:
    """幂等准备 MD-518（HP-69133 → HP-69135）转点演示数据。

    包含：两个隐患点、一台设备、一张在途转点单、
    原班共同标定段复验受理号与新点当天可用独立复验预约。
    """
    with store.edit_many(["hazard_point", "monitor_device",
                          "hazard_transfer", "device_handover"]):
        hp_rows = store.rows("hazard_point")
        if not any(row.get("隐患点编号") == DEMO_FROM for row in hp_rows):
            hp_rows.append({
                "id": max((int(r.get("id", 0)) for r in hp_rows), default=0) + 1,
                "status": "监测中", "pending": False, "abnormal": False,
                "隐患点编号": DEMO_FROM, "灾害类型": "滑坡",
                "地理位置": "四川省甘孜州康定市姑咱镇",
                "威胁对象": "居民18户62人", "风险等级": "高",
                "登记人": "原班监测员", "登记日期": "2026-10-12",
                "备注说明": "MD-518原行政归属点",
            })
        if not any(row.get("隐患点编号") == DEMO_TO for row in hp_rows):
            hp_rows.append({
                "id": max((int(r.get("id", 0)) for r in hp_rows), default=0) + 1,
                "status": "监测中", "pending": False, "abnormal": False,
                "隐患点编号": DEMO_TO, "灾害类型": "滑坡",
                "地理位置": "四川省甘孜州康定市鱼通镇",
                "威胁对象": "公路S211边坡", "风险等级": "高",
                "登记人": "新点监测员", "登记日期": "2026-10-12",
                "备注说明": "MD-518转点新行政归属点",
            })

        device_rows = store.rows("monitor_device")
        if store.find_device(DEMO_DEVICE) is None:
            device_rows.append({
                "id": max((int(r.get("id", 0)) for r in device_rows), default=0) + 1,
                "status": "正常运行", "pending": False, "abnormal": False,
                "设备编号": DEMO_DEVICE, "设备类型": "GNSS位移计",
                "安装位置": f"{DEMO_FROM}主剖面", "关联隐患点": DEMO_FROM,
                "精度指标": "±2mm", "校准日期": "2026-11-20",
                "数据频率": "每小时", "负责人": "原班监测员",
                "备注说明": "拟转点至HP-69135",
            })

        transfer_rows = store.rows("hazard_transfer")
        if not any(row.get("转点单号") == DEMO_TRANSFER_NO for row in transfer_rows):
            transfer_rows.append({
                "id": max((int(r.get("id", 0)) for r in transfer_rows), default=0) + 1,
                "status": "转点在途", "pending": True, "abnormal": False,
                "转点单号": DEMO_TRANSFER_NO, "设备编号": DEMO_DEVICE,
                "原点编号": DEMO_FROM, "新点编号": DEMO_TO,
                "共同标定段": DEMO_SECTION, "申请日期": DEMO_DATE,
                "生效日期": "", "办理状态": "转点在途",
                "经办人": "调度员", "备注说明": "点位行政归属可先变，外业借用须核新复验",
            })

        handover_rows = store.rows("device_handover")
        existing_codes = {row.get("受理号") for row in handover_rows}

        def _handover_id() -> int:
            return max((int(r.get("id", 0)) for r in handover_rows), default=0) + 1

        if DEMO_ACCEPT_ORIGIN not in existing_codes:
            handover_rows.append({
                "id": _handover_id(), "status": "已受理", "pending": True, "abnormal": False,
                "受理号": DEMO_ACCEPT_ORIGIN, "设备编号": DEMO_DEVICE,
                "申请点位": DEMO_FROM, "业务类型": "设备领用",
                "办理状态": "已受理", "复验点位": DEMO_SECTION,
                "复验日期": DEMO_DATE, "复验可用": True,
                "复验性质": "共同标定段复验", "实际经办人": "原班监测员",
                "实际归属点位": "", "实际出发日期": "", "未办成原因": "",
                "关联转点单": DEMO_TRANSFER_NO, "关联受理号": "",
                "备注说明": "原班已收到领取受理号，转点后先在共同标定段复验",
            })
        if DEMO_ACCEPT_NEW not in existing_codes:
            handover_rows.append({
                "id": _handover_id(), "status": "已申请", "pending": True, "abnormal": False,
                "受理号": DEMO_ACCEPT_NEW, "设备编号": DEMO_DEVICE,
                "申请点位": DEMO_TO, "业务类型": "复验预约",
                "办理状态": "已申请", "复验点位": DEMO_TO,
                "复验日期": DEMO_DATE, "复验可用": True,
                "复验性质": "独立复验", "实际经办人": "新点监测员",
                "实际归属点位": "", "实际出发日期": "", "未办成原因": "",
                "关联转点单": DEMO_TRANSFER_NO, "关联受理号": "",
                "备注说明": "新点预约了当天可用的一次独立复验，转点在途期间不确认新领用",
            })

    return {"ok": True, "message": f"演示场景已就绪：{DEMO_DEVICE} {DEMO_FROM} → {DEMO_TO}"}
