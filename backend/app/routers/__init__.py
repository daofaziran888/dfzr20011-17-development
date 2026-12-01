"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。

instrument 路由器必须排在 resource 之前：它声明了 /api/instrument/receipts
这类三段路径，若先注册通用路由，会被 /api/{module}/{entry_id} 当作
module=instrument、entry_id=receipts 匹配并在 int 校验处失败。
"""
from __future__ import annotations

from app.routers import instrument, resource

ROUTERS = [instrument, resource]
