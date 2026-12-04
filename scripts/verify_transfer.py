"""MD-518 转点故事端到端核验 + 既有读法回归（字段/行为/排序不变）。

用临时 SQLite 库，不碰运行库；python -I 运行，sys.path 手工注入 backend。
"""
import json
import os
import sys
import tempfile

BACKEND = "/workspace/backend"
sys.path.insert(0, BACKEND)

tmpdir = tempfile.mkdtemp(prefix="workbench_test_")
db_path = os.path.join(tmpdir, "test.sqlite3")
os.environ["WORKBENCH_DB"] = db_path

# 断言辅助
failures = []


def check(name, condition, detail=""):
    status = "PASS" if condition else "FAIL"
    print(f"[{status}] {name}" + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


# ── 0. 回归基线：改造前的读法结果（用种子库原始逻辑手工算）────────
from app.store import store  # noqa: E402
from app.services.device_ownership import (  # noqa: E402
    DEVICE_FIELD_ORDER,
    HANDOVER_FIELD_ORDER,
    device_ownership_service,
)
from app.routers import device_transfer as dt  # noqa: E402

# 关联链：HP-25001 的设备（既有口径 find_by_field monitor_device/关联隐患点）
chain_before_device_ids = [
    row["id"] for row in store.find_by_field("monitor_device", "关联隐患点", "HP-25001")
]
chain = store.cross_module_chain("HP-25001")
chain_after_ids = [row["id"] for row in chain["monitor_device"]]
check("回归-关联链设备同口径同顺序", chain_after_ids == chain_before_device_ids,
      f"{chain_after_ids} != {chain_before_device_ids}")

# 字段顺序：关联链返回的设备字段集合/顺序与改造前原样一致
raw_devices = {row["id"]: list(row.keys()) for row in store.rows("monitor_device")}
for dev in chain["monitor_device"]:
    check("回归-点位设备字段顺序不变", list(dev.keys()) == raw_devices[dev["id"]],
          f"{list(dev.keys())} != {raw_devices[dev['id']]}")
# 核验条投影自身字段顺序固定
from app.services.device_ownership import ordered_device_fields  # noqa: E402
sample = ordered_device_fields(store.rows("monitor_device")[0])
projected = [k for k in DEVICE_FIELD_ORDER if k in store.rows("monitor_device")[0]]
check("核验条-投影字段顺序固定", list(sample.keys()) == projected)

# 汇总：关联设备数与原内联算法一致
from app.routers.resource import hazard_points_summary  # noqa: E402
summary = hazard_points_summary()
all_devices_seed = store.rows("monitor_device")
for item in summary["items"]:
    expect = sum(1 for d in all_devices_seed if d.get("关联隐患点") == item["编号"])
    check(f"回归-汇总关联设备数 {item['编号']}", item["关联设备数"] == expect,
          f"{item['关联设备数']} != {expect}")
# 汇总字段顺序
expected_summary_fields = [
    "id", "编号", "灾害类型", "地理位置", "风险等级", "状态",
    "关联设备数", "位移数据数", "预警总次数", "活跃预警数", "当前搬迁状态", "最高预警等级",
]
check("回归-汇总字段顺序不变", list(summary["items"][0].keys()) == expected_summary_fields,
      str(list(summary["items"][0].keys())))

# 设备-位移-预警链路
from app.routers.resource import device_to_warning_chain  # noqa: E402
warn_chain = device_to_warning_chain()
check("回归-设备预警链路总数", warn_chain["total"] == 4)
hit = next(c for c in warn_chain["chains"] if c["device"] and c["device"]["设备编号"] == "MD-25002")
check("回归-链路设备定位同口径", hit["device"]["id"] == 2)

# 无归属变化时点位详情设备字段走同一读取
detail = dt.hazard_devices("HP-25001")
check("回归-点位详情设备与关联链同口径",
      [d["id"] for d in detail["items"]] == chain_after_ids)

# ── 1. 幂等播种演示场景 ────────────────────────────────────────
r1 = dt.seed_demo_scenario()
r2 = dt.seed_demo_scenario()
check("演示场景幂等播种", r1["ok"] and r2["ok"])
check("演示场景隐患点数量+2", len(store.rows("hazard_point")) == 7)
check("演示场景设备数量+1", len(store.rows("monitor_device")) == 6)

# ── 2. 核验条：在途状态 ────────────────────────────────────────
slip = dt.ownership_slip(dt.DEMO_DEVICE)
check("核验条-行政归属仍为原点", slip["行政归属点位"] == "HP-69133", slip["行政归属点位"])
check("核验条-转点在途标记", slip["转点在途"] is True)
check("核验条-原点新点标定段",
      slip["原点编号"] == "HP-69133" and slip["新点编号"] == "HP-69135"
      and slip["共同标定段"] == "GS-07两点共同标定段")
check("核验条-两笔复验可读", len(slip["可用复验"]) == 2, json.dumps(slip["可用复验"], ensure_ascii=False))
check("核验条-在途无有效出发", slip["有效出发"] is None)

# ── 3. 转点途中：新点确认领用必须被拒，原因可查 ─────────────────
res = dt.apply_handover(dt.ClaimPayload(
    受理号="SL-NEW-EARLY", 设备编号="MD-518", 申请点位="HP-69135",
    业务类型="设备领用", 经办人="新点监测员",
))
check("在途-新点领用被拒", res["ok"] and res["entry"]["办理状态"] == "未办成", res["message"])
check("在途-未办成原因写明", "行政归属仍为HP-69133" in res["entry"]["未办成原因"])
# 原点工作台能查到这笔及原因（device_handover 列表里存在且字段顺序固定）
rows = store.rows("device_handover")
rejected = next(r for r in rows if r["受理号"] == "SL-NEW-EARLY")
from app.services import service_for as _sf  # noqa: E402
proj_rows, _ = _sf("device_handover").list_entries(size=100)
proj_rejected = next(r for r in proj_rows if r["受理号"] == "SL-NEW-EARLY")
check("在途-旧点查询字段顺序固定", list(proj_rejected.keys()) == HANDOVER_FIELD_ORDER,
      str(list(proj_rejected.keys())))
check("在途-未办成原因随单留痕", bool(rejected["未办成原因"]))

# 两处不能同时确认：原点正常受理（共同标定段复验）已在播种数据中
origin = next(r for r in rows if r["受理号"] == dt.DEMO_ACCEPT_ORIGIN)
check("在途-原班受理号已受理", origin["办理状态"] == "已受理")
check("在途-原班复验为共同标定段", origin["复验性质"] == "共同标定段复验")

# 重复受理号
dup = dt.apply_handover(dt.ClaimPayload(
    受理号=dt.DEMO_ACCEPT_ORIGIN, 设备编号="MD-518", 申请点位="HP-69133",
))
check("在途-受理号唯一", not dup["ok"], dup["message"])

# 在途期间新点可登记当天复验预约（不是新领用，不受互斥限制）
appt = dt.apply_handover(dt.ClaimPayload(
    受理号="SL-69135-APPT", 设备编号="MD-518", 申请点位="HP-69135",
    业务类型="复验预约", 复验点位="HP-69135", 复验日期=dt.DEMO_DATE, 经办人="新点监测员",
))
check("在途-新点复验预约可登记", appt["ok"]
      and appt["entry"]["办理状态"] == "已申请"
      and appt["entry"]["复验可用"] is True, appt["message"])

# ── 4. 行政生效：点位行政归属先变，设备档案切换 ─────────────────
transfer_row = next(r for r in store.rows("hazard_transfer") if r["转点单号"] == dt.DEMO_TRANSFER_NO)
effect = dt.effect_transfer(transfer_row["id"])
check("生效-行政生效成功", effect["ok"], effect["message"])
device = store.find_device("MD-518")
check("生效-设备行政归属切新点", device["关联隐患点"] == "HP-69135", device["关联隐患点"])
slip2 = dt.ownership_slip("MD-518")
check("生效-核验条行政归属更新", slip2["行政归属点位"] == "HP-69135")
check("生效-核验条仍标在途(未办结)", slip2["转点在途"] is True and slip2["转点办理状态"] == "行政已生效")
# 重复生效拦截
again = dt.effect_transfer(transfer_row["id"])
check("生效-不能重复行政生效", not again["ok"], again["message"])

# 生效后新领用只归新点：新点预约已转受理，再提正式领用按同点重复互斥拒绝；
# 原点再申请则按行政归属拒绝。
new_claim = dt.apply_handover(dt.ClaimPayload(
    受理号="SL-69135-FORMAL", 设备编号="MD-518", 申请点位="HP-69135",
    业务类型="设备领用", 复验点位="HP-69135", 复验日期=dt.DEMO_DATE, 经办人="新点监测员",
))
check("生效后-新点重复领用被互斥", new_claim["ok"]
      and new_claim["entry"]["办理状态"] == "未办成"
      and "不能由两处同时确认新领用" in new_claim["entry"]["未办成原因"],
      new_claim["message"])
origin_claim = dt.apply_handover(dt.ClaimPayload(
    受理号="SL-69133-LATE", 设备编号="MD-518", 申请点位="HP-69133",
    业务类型="设备领用", 经办人="原班监测员",
))
check("生效后-原点再领用被拒", origin_claim["ok"]
      and origin_claim["entry"]["办理状态"] == "未办成"
      and "行政归属已调整为HP-69135" in origin_claim["entry"]["未办成原因"],
      origin_claim["message"])
# 新点预约单已随行政生效自动转受理
appointment = next(r for r in store.rows("device_handover") if r["受理号"] == dt.DEMO_ACCEPT_NEW)
check("生效后-新点复验预约转受理", appointment["办理状态"] == "已受理"
      and appointment["业务类型"] == "设备领用")
appt2 = next(r for r in store.rows("device_handover") if r["受理号"] == "SL-69135-APPT")
check("生效后-在线预约同步转受理", appt2["办理状态"] == "已受理"
      and appt2["业务类型"] == "设备领用")

# ── 5. 新点先独立复验，再原号转协作复验 ────────────────────────
# 新点预约单登记独立复验
ind = dt.recheck_handover(dt.RecheckPayload(
    受理号=dt.DEMO_ACCEPT_NEW, 复验点位="HP-69135",
    复验日期=dt.DEMO_DATE, 经办人="新点监测员", 复验性质="独立复验",
))
check("复验-新点独立复验完成", ind["ok"] and ind["entry"]["办理状态"] == "复验完成", ind["message"])

# 未做独立复验前转协作应失败（这里独立复验已做，先验证前置条件逻辑用另一台虚拟设备反向验证）
collab = dt.collaborative_handover(dt.CollaborativePayload(
    受理号=dt.DEMO_ACCEPT_ORIGIN, 经办人="新点监测员", 新点编号="HP-69135",
))
check("协作-原受理号转协作复验", collab["ok"] and collab["entry"]["办理状态"] == "协作复验",
      collab["message"])
check("协作-标明实际经办人", collab["entry"]["实际经办人"] == "新点监测员")
check("协作-标明新归属", collab["entry"]["实际归属点位"] == "HP-69135")
check("协作-保留原受理号", collab["entry"]["受理号"] == dt.DEMO_ACCEPT_ORIGIN)
check("协作-复验点位切新点", collab["entry"]["复验点位"] == "HP-69135")

# 反向：无在途转点的设备不能转协作
from app.services.device_handover import DeviceHandoverService  # noqa: E402
svc = DeviceHandoverService()
svc.apply_claim(accept_no="SL-SEED-1", device_code="MD-25001", apply_hazard="HP-25001",
                business_type="设备领用", recheck_hazard="HP-25001",
                recheck_date="2026-12-04", operator="陈工")
bad = svc.convert_to_collaborative(accept_no="SL-SEED-1", operator="陈工")
check("协作-无转点单拒绝转换", bad[0] is None, bad[1])

# ── 6. 实际出发：只有一条有效出发，外业借用核新复验 ─────────────
# 协作复验单先出发
dep1 = dt.depart_handover(dt.DeparturePayload(
    受理号=dt.DEMO_ACCEPT_ORIGIN, 经办人="新点监测员",
    实际出发日期=dt.DEMO_DATE, 实际归属点位="HP-69135",
))
check("出发-协作单登记出发", dep1["ok"] and dep1["entry"]["办理状态"] == "已出发", dep1["message"])

# 第二笔再出发必须被拦：用已完成独立复验的新点预约受理号尝试
dep2 = dt.depart_handover(dt.DeparturePayload(
    受理号=dt.DEMO_ACCEPT_NEW, 经办人="新点监测员", 实际出发日期=dt.DEMO_DATE,
))
check("出发-全设备唯一有效出发", not dep2["ok"] and "只保留一条有效出发" in dep2["message"],
      dep2["message"])

slip3 = dt.ownership_slip("MD-518")
check("核验条-唯一有效出发", slip3["有效出发"] is not None
      and slip3["有效出发"]["受理号"] == dt.DEMO_ACCEPT_ORIGIN
      and slip3["有效出发"]["实际归属点位"] == "HP-69135")

# 外业借用无复验不能出发：再造一台设备验证守卫（在事务内写入）
with store.edit_many(["monitor_device"]):
    store.rows("monitor_device").append({
        "id": 99, "status": "正常运行", "pending": False, "abnormal": False,
        "设备编号": "MD-900", "设备类型": "雨量计", "安装位置": "HP-69135沟口",
        "关联隐患点": "HP-69135", "精度指标": "±0.5mm", "校准日期": "2026-11-01",
        "数据频率": "每5分钟", "负责人": "新点监测员", "备注说明": "借用核验测试",
    })
no_recheck = svc.apply_claim(accept_no="SL-900-1", device_code="MD-900",
                             apply_hazard="HP-69135", business_type="外业借用")
check("借用-无复验可受理不可出发", no_recheck[0]["办理状态"] == "已受理"
      and no_recheck[0]["复验可用"] is False)
dep_bad = svc.register_departure(accept_no="SL-900-1", operator="新人",
                                 departure_date=dt.DEMO_DATE)
check("借用-无复验出发被核验条拦截", dep_bad[0] is None and "核验条未通过" in dep_bad[1],
      dep_bad[1])
# 补复验后放行，归属按申请点位
rc = svc.register_recheck(accept_no="SL-900-1", recheck_hazard="HP-69135",
                          recheck_date=dt.DEMO_DATE, operator="新人", kind="独立复验")
check("借用-补登记复验", rc[0] is not None and rc[0]["办理状态"] == "复验完成")
dep_ok = svc.register_departure(accept_no="SL-900-1", operator="新人",
                                departure_date=dt.DEMO_DATE)
check("借用-复验后按申请点位出发",
      dep_ok[0] is not None and dep_ok[0]["实际归属点位"] == "HP-69135", dep_ok[1])

# ── 7. 邻点后来借用不改写原合法领用的实际归属 ───────────────────
original_owner_rows = [r for r in store.rows("device_handover")
                       if r["受理号"] == "SL-SEED-1"]
check("历史-原合法领用记录保留", original_owner_rows[0]["申请点位"] == "HP-25001")
# 邻点对 MD-25001 的借用申请（无转点，行政归属未变）
nb = svc.apply_claim(accept_no="SL-NB-1", device_code="MD-25001",
                     apply_hazard="HP-25002", business_type="外业借用")
check("历史-邻点借用可受理", nb[0] is not None and nb[0]["办理状态"] == "已受理", nb[1])
check("历史-原领用实际归属未被改写",
      store.rows("device_handover")[0] is not None  # 记录仍在
      and original_owner_rows[0].get("实际归属点位", "") in ("", "HP-25001"))

# ── 8. 当日台账：谁出发、另一笔为何可查/续办 ───────────────────
ledger = dt.daily_ledger(date=dt.DEMO_DATE, device_code="MD-518")
check("台账-当天一笔有效出发", len(ledger["departures"]) == 1
      and ledger["departures"][0]["受理号"] == dt.DEMO_ACCEPT_ORIGIN,
      json.dumps(ledger["departures"], ensure_ascii=False))
check("台账-未办成单据仍可查",
      any(h["受理号"] == "SL-NEW-EARLY" and h["未办成原因"] for h in ledger["handovers"]))
check("台账-协作复验可续办说明", any("协作复验" in n for n in ledger["notes"]),
      json.dumps(ledger["notes"], ensure_ascii=False))
check("台账-出发单标注协作来源",
      any("由共同段复验按原号转为协作复验后出发" in n for n in ledger["notes"]),
      json.dumps(ledger["notes"], ensure_ascii=False))
ledger_ordered = ledger["handovers"][0]
keys = [k for k in HANDOVER_FIELD_ORDER if k in ledger_ordered]
check("台账-办领单字段顺序固定", list(ledger_ordered.keys()) == keys)

# ── 9. 通用资源路由对新模块可用（工作台列表）───────────────────
from app.services import service_for  # noqa: E402
ht = service_for("hazard_transfer")
dh = service_for("device_handover")
items, total = ht.list_entries()
check("工作台-转点单列表", total >= 1 and items[0]["转点单号"] == dt.DEMO_TRANSFER_NO)
items2, total2 = dh.list_entries(size=100)
check("工作台-办领单列表含未办成", total2 >= 4 and
      any(r["办理状态"] == "未办成" for r in items2))
# 工作台列表字段顺序固定
check("工作台-办领单字段顺序固定", list(items2[0].keys()) == HANDOVER_FIELD_ORDER,
      str(list(items2[0].keys())))

# 通用动作端点：作废办领同步办理状态；已出发单不能作废
entry_late = next(r for r in store.rows("device_handover") if r["受理号"] == "SL-69133-LATE")
out, msg = dh.run_action(entry_late["id"], "作废办领")
check("动作-作废办领", out is not None and out["办理状态"] == "已作废", msg)
entry_departed = next(r for r in store.rows("device_handover") if r["受理号"] == dt.DEMO_ACCEPT_ORIGIN)
out2, msg2 = dh.run_action(entry_departed["id"], "作废办领")
check("动作-有效出发不能作废", out2 is None and "不能作废" in msg2, msg2)
# 通用动作端点复验通过分派
from app.services.device_handover import DeviceHandoverService as _DHS  # noqa: E402
_dh2 = _DHS()
_dh2.apply_claim(accept_no="SL-GEN-1", device_code="MD-25002", apply_hazard="HP-25002",
                 business_type="设备领用", recheck_hazard="HP-25002",
                 recheck_date=dt.DEMO_DATE, operator="刘工")
_gen = next(r for r in store.rows("device_handover") if r["受理号"] == "SL-GEN-1")
_r = dh.run_action(_gen["id"], "复验通过")
check("动作-复验通过分派", _r[0] is not None and _r[0]["办理状态"] == "复验完成", _r[1])

# 通用动作：已申请 → 受理申请（业务状态与 status 同步）
applied_entry, missing = svc.create_entry({
    "受理号": "SL-GEN-2", "设备编号": "MD-25003", "申请点位": "HP-25003",
    "业务类型": "设备领用",
})
check("动作-通用登记无缺字段", not missing, str(missing))
check("动作-通用登记为已申请", applied_entry["办理状态"] == "已申请")
acc, acc_msg = dh.run_action(applied_entry["id"], "受理申请")
check("动作-受理申请同步双状态", acc is not None
      and acc["办理状态"] == "已受理" and acc["status"] == "已受理", acc_msg)
# 非已申请状态不能再受理
again_acc, _ = dh.run_action(acc["id"], "受理申请")
check("动作-重复受理被拒", again_acc is None)

# 行政转点办结归档（须先行政生效）
tid = next(r for r in store.rows("hazard_transfer") if r["转点单号"] == dt.DEMO_TRANSFER_NO)
done, done_msg = ht.run_action(tid["id"], "办结归档")
check("转点-办结归档", done is not None and done["办理状态"] == "转点办结"
      and done["status"] == "转点办结" and done["pending"] is False, done_msg)
# 办结后核验条不再标在途
slip_done = dt.ownership_slip("MD-518")
check("转点-办结后核验条无在途", slip_done["转点在途"] is False
      and slip_done["转点办理状态"] == "无在途转点")
# 已办结不能再办结
again_done, _ = ht.run_action(tid["id"], "办结归档")
check("转点-重复办结被拒", again_done is None)

print()
if failures:
    print(f"共 {len(failures)} 项失败：{failures}")
    sys.exit(1)
print("全部断言通过")
