"""业务路由汇总：设备转点等专用路由先注册，通用资源路由兜底动态 /{module}。"""
from __future__ import annotations

from app.routers import device_transfer, resource

ROUTERS = [device_transfer, resource]
