import importlib
import os
import threading
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from logger import get_logger
import uvicorn

routes_module = importlib.import_module("server.api.base.routes")
api_router = routes_module.api_router

tvbox_scheduler = importlib.import_module("server.schedulers.tvbox_scheduler")
iptv_scheduler = importlib.import_module("server.schedulers.iptv_scheduler")
proxy_scheduler = importlib.import_module("server.schedulers.proxy_scheduler")
nano_checkin_scheduler = importlib.import_module("server.schedulers.nano_checkin_scheduler")

logger = get_logger('APP')

SERVER_HOST = "0.0.0.0"
SERVER_PORT = 8016


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("服务启动，执行 NAS 调度任务...")

    # 注入 FastAPI app 到 common_api（用于动态路由统计）
    from server.api.common import common_api
    common_api.set_app(app)

    # GitHub 资源加速源预热：在启动 scheduler 线程前测一次，
    # 三个 scheduler（规则集 / TVBox / IPTV）共享进程级缓存，运行期零重复测速。
    from server.utils import github_accel
    from server.utils.constants import load_config
    try:
        github_accel.warmup(load_config())
        logger.info(f"GitHub 加速源已预热: {github_accel.status()}")
    except Exception as e:
        # 预热失败不阻塞启动：各 scheduler 首次使用时惰性重测
        logger.warning(f"GitHub 加速源预热失败（将惰性重试）: {e}")

    # 启动调度器（每个 scheduler 独立线程）
    # schedule_time 由各 scheduler 内部从配置文件读取（scheduler.cfg['schedule_time']），
    # 此处不再传 kwargs，避免 run() 收到未知参数
    # for sched in (tvbox_scheduler, iptv_scheduler, proxy_scheduler, nano_checkin_scheduler):
    for sched in (tvbox_scheduler, proxy_scheduler, nano_checkin_scheduler):
        t = threading.Thread(
            target=getattr(sched, 'run', None),
            daemon=True,
        )
        t.start()
    yield


WEBSITE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "website")
WEBSITE_INDEX = os.path.join(WEBSITE_DIR, "index.html")

app = FastAPI(title="Wan API Server", lifespan=lifespan)
app.include_router(api_router)


@app.get("/", include_in_schema=False)
async def root(request: Request):
    # api 子域保持旧行为（跳转到 Swagger 文档）；主域名/本地预览返回官网
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if host == "api.ethanwan.cn" or not os.path.isfile(WEBSITE_INDEX):
        return RedirectResponse(url="/docs")
    return FileResponse(WEBSITE_INDEX, media_type="text/html; charset=utf-8")


if os.path.isdir(WEBSITE_DIR):
    app.mount("/website-assets", StaticFiles(directory=WEBSITE_DIR), name="website-assets")


@app.get("/health")
async def health():
    return {"status": "ok"}


def start_server():
    logger.info("服务启动中...")
    logger.info(f"主机: {SERVER_HOST}")
    logger.info(f"端口: {SERVER_PORT}")
    logger.info("服务启动完成")

    uvicorn.run(
        "main:app", 
        host=SERVER_HOST,
        port=SERVER_PORT,
        reload=False,
        log_level="warning"
    )


if __name__ == "__main__":
    start_server()