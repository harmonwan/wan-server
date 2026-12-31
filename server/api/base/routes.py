"""
API路由管理器
统一管理和组织所有API路由
"""

from fastapi import APIRouter
from ..common.common_api import router as common_router
from ..iptv.iptv_api import router as iptv_router
from ..tvbox.tvbox_api import router as tvbox_router
from ..proxy.proxy_api import router as proxy_router

# 所有业务路由统一在此前缀下
api_router = APIRouter() 
api_router.include_router(common_router)
api_router.include_router(iptv_router)
api_router.include_router(tvbox_router)
api_router.include_router(proxy_router)
