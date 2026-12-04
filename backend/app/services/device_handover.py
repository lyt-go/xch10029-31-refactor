"""设备办领单领域服务：监测设备凭设备归属核验条办理领用、复验与实际出发。

覆盖 MD-518 从 HP-69133 转点 HP-69135 的规则：
- 同一设备在转点途中，原点与新点不能同时确认新领用；申请未办成要在原点工作台可查原因；
- 原班先在两点共同标定段做一次设备复验，新点另有一次当天可用的独立复验；
- 行政转点生效后，新点先独立复验，再用原受理号把共同段复验明确转为协作复验；
- 协作复验标明实际经办人与新归属，且全设备只保留一条有效出发；
- 邻点后来的借用记录不改写原来合法领用的实际归属。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.device_ownership import HANDOVER_FIELD_ORDER, device_ownership_service
from app.store import store

# 办领单业务类型与状态口径。
CLAIM = "设备领用"
BORROW = "外业借用"
RECHECK_KINDS = ("独立复验", "共同标定段复验", "协作复验")

STATUS_APPLIED = "已申请"
STATUS_ACCEPTED = "已受理"
STATUS_REJECTED = "未办成"
STATUS_RECHECKED = "复验完成"
STATUS_COLLAB = "协作复验"
STATUS_DEPARTED = "已出发"
STATUS_VOID = "已作废"


class DeviceHandoverService(BaseModuleService):
    MODULE = "device_handover"
    ENTITY = "设备办领单"
    OPERATION_TERM = "提交办领"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "受理号", "设备编号", "申请点位", "业务类型", "办理状态",
        "复验点位", "复验日期", "复验可用", "复验性质", "实际经办人",
        "实际归属点位", "实际出发日期", "未办成原因", "关联转点单", "关联受理号", "备注说明",
    ]
    REQUIRED_FIELDS = ["受理号", "设备编号", "申请点位", "业务类型"]
    STATUS_ORDER = [STATUS_APPLIED, STATUS_ACCEPTED, STATUS_REJECTED,
                    STATUS_RECHECKED, STATUS_COLLAB, STATUS_DEPARTED, STATUS_VOID]
    # 通用动作端点保留语义动作，领域守卫写在各方法里。
    ACTION_RULES = {
        "受理申请": STATUS_ACCEPTED,
        "复验通过": STATUS_RECHECKED,
        "登记出发": STATUS_DEPARTED,
        "转协作复验": STATUS_COLLAB,
        "作废办领": STATUS_VOID,
    }
    NEGATIVE_ACTIONS = ["作废办领"]
    ORDERED_FIELDS = HANDOVER_FIELD_ORDER

    # ── 内部工具 ────────────────────────────────────────────────
    def _find_by_code(self, code: str) -> dict[str, Any] | None:
        return next(
            (row for row in store.rows(self.MODULE) if row.get("受理号") == code),
            None,
        )

    def _active_transfer(self, device_code: str) -> dict[str, Any] | None:
        return next(
            (
                row for row in store.rows("hazard_transfer")
                if row.get("设备编号") == device_code
                and row.get("办理状态") in ("转点在途", "行政已生效")
            ),
            None,
        )

    def _valid_departure(self, device_code: str) -> dict[str, Any] | None:
        return device_ownership_service.valid_departure(device_code)

    def _new_id(self) -> int:
        rows = store.rows(self.MODULE)
        return max((int(row.get("id", 0)) for row in rows), default=0) + 1

    def _sync_state(self, entry: dict[str, Any]) -> None:
        entry["status"] = entry["办理状态"]
        entry["pending"] = entry["办理状态"] in (STATUS_APPLIED, STATUS_ACCEPTED)
        entry["abnormal"] = entry["办理状态"] in (STATUS_REJECTED, STATUS_VOID)

    # ── 登记：转点途中两处不能同时确认新领用 ─────────────────────
    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        code = str(values.get("受理号") or "").strip()
        if any(row.get("受理号") == code for row in rows):
            return None, ["受理号"]
        device_code = str(values.get("设备编号") or "").strip()
        device = store.find_device(device_code)
        if device is None:
            return None, ["设备编号"]

        entry: dict[str, Any] = {"id": self._new_id()}
        entry.update({field: values.get(field, "") for field in self.LIST_FIELDS})
        entry["办理状态"] = STATUS_APPLIED
        entry.setdefault("复验可用", False)
        entry.setdefault("实际出发日期", "")
        entry.setdefault("未办成原因", "")
        entry.setdefault("关联受理号", "")
        self._sync_state(entry)
        rows.append(entry)
        return entry, []

    def apply_claim(
        self,
        *,
        accept_no: str,
        device_code: str,
        apply_hazard: str,
        business_type: str,
        recheck_hazard: str = "",
        recheck_date: str = "",
        operator: str = "",
        remark: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """办领申请并直接给出受理结论；未办成时原因写在单据上，原点工作台可查。"""
        with store.edit_many([self.MODULE, "hazard_transfer", "monitor_device"]):
            if self._find_by_code(accept_no) is not None:
                return None, f"受理号 {accept_no} 已存在，不能重复办领"
            device = store.find_device(device_code)
            if device is None:
                return None, f"设备 {device_code} 无仪器档案，不能办领"
            transfer = self._active_transfer(device_code)

            entry: dict[str, Any] = {"id": self._new_id()}
            entry.update({field: "" for field in self.LIST_FIELDS})
            entry.update({
                "受理号": accept_no,
                "设备编号": device_code,
                "申请点位": apply_hazard,
                "业务类型": business_type,
                "复验点位": recheck_hazard,
                "复验日期": recheck_date,
                "实际经办人": operator,
                "关联转点单": transfer.get("转点单号", "") if transfer else "",
                "备注说明": remark,
            })

            # 复验预约不是新领用确认：转点在途也允许新点预约当天可用的复验，
            # 不触发两处互斥，行政生效后再由转点单自动转为正式受理。
            if business_type == "复验预约":
                entry["办理状态"] = STATUS_APPLIED
                entry["复验可用"] = bool(recheck_hazard and recheck_date)
                entry["复验性质"] = "独立复验"
                self._sync_state(entry)
                store.rows(self.MODULE).append(entry)
                return entry, (
                    f"受理号 {accept_no} 已登记{apply_hazard}当天可用的独立复验预约，"
                    "在途期间不确认新领用"
                )

            # 转点途中的互斥：行政归属未切到新点前，新点不能确认新领用；
            # 行政生效后原点也不能再确认新领用。
            if transfer:
                admin_hazard = device.get("关联隐患点", "")
                if apply_hazard != admin_hazard:
                    entry["办理状态"] = STATUS_REJECTED
                    if transfer.get("办理状态") == "转点在途":
                        reason = (
                            f"转点单{transfer['转点单号']}在途：行政归属仍为{admin_hazard}，"
                            f"{apply_hazard}须等行政生效并完成复验后才能确认新领用"
                        )
                    else:
                        reason = (
                            f"转点单{transfer['转点单号']}已行政生效：行政归属已调整为"
                            f"{admin_hazard}，{apply_hazard}不能再确认新领用"
                        )
                    entry["未办成原因"] = reason
                    entry["复验可用"] = False
                    self._sync_state(entry)
                    store.rows(self.MODULE).append(entry)
                    return entry, entry["未办成原因"]

            # 同一设备同一申请点位已有在途办领，不允许重复确认。
            # 复验预约不是新领用确认，不参与两处互斥判断。
            duplicate = next(
                (
                    row for row in store.rows(self.MODULE)
                    if row.get("设备编号") == device_code
                    and row.get("申请点位") == apply_hazard
                    and row.get("业务类型") != "复验预约"
                    and row.get("办理状态") in (STATUS_APPLIED, STATUS_ACCEPTED)
                ),
                None,
            )
            if duplicate is not None:
                entry["办理状态"] = STATUS_REJECTED
                entry["未办成原因"] = (
                    f"受理号{duplicate['受理号']}已在{apply_hazard}在途办领，"
                    "转点途中不能由两处同时确认新领用"
                )
                entry["复验可用"] = False
                self._sync_state(entry)
                store.rows(self.MODULE).append(entry)
                return entry, entry["未办成原因"]

            entry["办理状态"] = STATUS_ACCEPTED
            entry["复验可用"] = bool(recheck_hazard and recheck_date)
            entry["复验性质"] = "共同标定段复验" if (
                transfer and recheck_hazard == transfer.get("共同标定段")
            ) else ("独立复验" if recheck_hazard else "")
            self._sync_state(entry)
            store.rows(self.MODULE).append(entry)
            return entry, f"受理号 {accept_no} 已受理，可凭设备归属核验条办理复验与出发"

    # ── 复验登记：共同标定段 / 新点独立复验 ─────────────────────
    def register_recheck(
        self,
        *,
        accept_no: str,
        recheck_hazard: str,
        recheck_date: str,
        operator: str,
        kind: str = "独立复验",
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            entry = self._find_by_code(accept_no)
            if entry is None:
                return None, f"受理号 {accept_no} 不存在"
            if entry.get("办理状态") not in (STATUS_ACCEPTED,):
                return None, (
                    f"受理号 {accept_no} 当前为「{entry.get('办理状态')}」，"
                    "只有已受理办领可登记复验"
                )
            entry["复验点位"] = recheck_hazard
            entry["复验日期"] = recheck_date
            entry["复验性质"] = kind if kind in RECHECK_KINDS else "独立复验"
            entry["实际经办人"] = operator
            entry["复验可用"] = True
            entry["办理状态"] = STATUS_RECHECKED
            self._sync_state(entry)
            return entry, f"受理号 {accept_no} 的{entry['复验性质']}已登记，设备复验完成"

    # ── 实际出发：全设备只允许一条有效出发 ──────────────────────
    def register_departure(
        self,
        *,
        accept_no: str,
        operator: str,
        departure_date: str,
        actual_hazard: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many([self.MODULE, "hazard_transfer", "monitor_device"]):
            entry = self._find_by_code(accept_no)
            if entry is None:
                return None, f"受理号 {accept_no} 不存在"
            if entry.get("办理状态") not in (STATUS_ACCEPTED, STATUS_RECHECKED, STATUS_COLLAB):
                return None, (
                    f"受理号 {accept_no} 当前为「{entry.get('办理状态')}」，"
                    "须先完成复验才能实际出发"
                )
            device_code = entry["设备编号"]
            existing = self._valid_departure(device_code)
            if existing is not None and existing.get("受理号") != accept_no:
                return None, (
                    f"设备 {device_code} 已存在有效出发（受理号{existing['受理号']}，"
                    f"{existing.get('实际出发日期')}），全设备只保留一条有效出发"
                )
            # 监测设备凭设备归属核验条办理实际出发：没有关联复验不放行。
            if not entry.get("复验可用"):
                return None, (
                    f"受理号 {accept_no} 缺少关联设备复验，核验条未通过，"
                    "不能办理实际出发"
                )
            transfer = self._active_transfer(device_code)
            # 外业实际借用须核关联的新复验：转点生效后从新点出发必须带新点复验。
            if transfer and transfer.get("办理状态") == "行政已生效":
                if entry.get("申请点位") == transfer.get("新点编号") and not entry.get("复验可用"):
                    return None, (
                        f"行政转点已生效，{transfer.get('新点编号')}外业借用须先完成"
                        "关联的新点复验，核验条未通过不能出发"
                    )
                actual_hazard = actual_hazard or transfer.get("新点编号", "")
            else:
                actual_hazard = actual_hazard or entry.get("申请点位", "")

            entry["实际经办人"] = operator
            entry["实际出发日期"] = departure_date
            entry["实际归属点位"] = actual_hazard
            entry["办理状态"] = STATUS_DEPARTED
            self._sync_state(entry)
            return entry, (
                f"受理号 {accept_no} 已登记实际出发：{device_code} 实际归属 {actual_hazard}，"
                f"经办人 {operator}，出发日期 {departure_date}"
            )

    # ── 原受理号转协作复验：行政生效后以新点名义处理 ─────────────
    def convert_to_collaborative(
        self,
        *,
        accept_no: str,
        operator: str,
        new_hazard: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit_many([self.MODULE, "hazard_transfer", "monitor_device"]):
            entry = self._find_by_code(accept_no)
            if entry is None:
                return None, f"受理号 {accept_no} 不存在"
            transfer = self._active_transfer(entry["设备编号"])
            if transfer is None:
                return None, f"设备 {entry['设备编号']} 无在途转点单，不能转协作复验"
            if transfer.get("办理状态") != "行政已生效":
                return None, (
                    f"转点单{transfer['转点单号']}尚未行政生效，"
                    "须先让新点完成独立复验，再用原受理号转协作复验"
                )
            if entry.get("办理状态") not in (STATUS_ACCEPTED, STATUS_RECHECKED):
                return None, (
                    f"受理号 {accept_no} 当前为「{entry.get('办理状态')}」，"
                    "只有已受理/复验完成的共同段复验可转协作复验"
                )
            target_hazard = new_hazard or transfer.get("新点编号", "")
            # 前置条件：新点当天可用的独立复验已完成。
            independent = next(
                (
                    row for row in store.rows(self.MODULE)
                    if row.get("设备编号") == entry["设备编号"]
                    and row.get("申请点位") == target_hazard
                    and row.get("复验性质") == "独立复验"
                    and row.get("复验可用")
                    and row.get("办理状态") in (STATUS_RECHECKED, STATUS_DEPARTED, STATUS_COLLAB)
                ),
                None,
            )
            if independent is None:
                return None, (
                    f"新点 {target_hazard} 尚未完成当天可用的独立复验，"
                    f"受理号 {accept_no} 暂不能转为协作复验"
                )
            entry["复验性质"] = "协作复验"
            entry["复验点位"] = target_hazard
            entry["实际经办人"] = operator
            entry["实际归属点位"] = target_hazard
            entry["关联转点单"] = transfer.get("转点单号", "")
            entry["办理状态"] = STATUS_COLLAB
            entry["未办成原因"] = ""
            self._sync_state(entry)
            return entry, (
                f"受理号 {accept_no} 已按原号明确转为{target_hazard}名义的协作复验，"
                f"实际经办人 {operator}，新归属 {target_hazard}"
            )

    # ── 通用动作端点的分派 ──────────────────────────────────────
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        code = entry.get("受理号", "")
        if action == "复验通过":
            return self.register_recheck(
                accept_no=code,
                recheck_hazard=entry.get("复验点位") or entry.get("申请点位", ""),
                recheck_date=entry.get("复验日期", ""),
                operator=entry.get("实际经办人") or "待补录",
                kind=entry.get("复验性质") or "独立复验",
            )
        if action == "登记出发":
            return self.register_departure(
                accept_no=code,
                operator=entry.get("实际经办人") or "待补录",
                departure_date=entry.get("实际出发日期") or entry.get("复验日期", ""),
            )
        if action == "转协作复验":
            return self.convert_to_collaborative(
                accept_no=code,
                operator=entry.get("实际经办人") or "待补录",
            )
        if action == "作废办领":
            with store.edit(self.MODULE):
                target = self._find_by_code(code)
                if target is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                if target.get("办理状态") == "已出发":
                    return None, f"受理号 {code} 已登记有效出发，不能作废"
                target["办理状态"] = STATUS_VOID
                self._sync_state(target)
                return target, f"受理号 {code} 已作废"
        if action == "受理申请":
            with store.edit(self.MODULE):
                target = self._find_by_code(code)
                if target is None:
                    return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
                if target.get("办理状态") != STATUS_APPLIED:
                    return None, (
                        f"受理号 {code} 当前为「{target.get('办理状态')}」，"
                        "只有已申请办领可受理"
                    )
                target["办理状态"] = STATUS_ACCEPTED
                self._sync_state(target)
                return target, f"受理号 {code} 已受理"
        return super().run_action(entry_id, action)
