"""
Proxy Scheduler - 代理配置同步器（编排层）

职责：
  1. 编排 sing-box 配置下载与处理
  2. 管理调度循环

核心功能实现已抽取到 server/utils/：
  - http_downloader: HTTP/JSON 下载
  - dns_resolver: DNS 解析
  - node_probe: 节点协议感知探测（TCP/UDP）
  - geo_locator: IP 地理位置 + 国家代码推断
  - singbox_builder: sing-box 配置构建
  - constants: 常量与配置加载
"""
import os
import sys
import time
import json
import schedule

# 确保项目根目录在 sys.path（让 logger 模块可被 import）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from logger import get_logger

from server.utils.constants import (
    load_config, get_project_root,
    GLOBAL_RULESET_FILE, DIRECT_RULESET_FILE, GEOSITE_CN_RULESET_FILE,
)
from server.utils.http_downloader import fetch_json
from server.utils import github_accel
from server.utils.node_probe import probe_nodes
from server.utils.singbox_builder import (
    add_country_tags as singbox_add_country_tags,
    process as singbox_process,
)

logger = get_logger('NAS_PROXY')


# ============================================================
# Singbox 下载与处理
# ============================================================

# 订阅 User-Agent（"sing-box" 关键字用于让订阅后端返回 sing-box 格式配置）
SINGBOX_USER_AGENT = 'sing-box'


def download_singbox(
    output_dir: str,
    cfg_proxy: dict,
) -> bool:
    """
    下载 Singbox 配置

    Returns:
        成功返回 True，失败返回 False
    """
    logger.info("正在下载 Singbox 配置...")

    config = fetch_json(cfg_proxy['proxy_url'], SINGBOX_USER_AGENT)
    if config is None:
        logger.error("Singbox 下载失败")
        return False

    # 模块 A: URL 可用性检测（协议感知 + 短路返回）
    outbounds = config.get('outbounds', [])
    available, avail_cnt, total_cnt = probe_nodes(outbounds)
    if not available:
        logger.error("全部节点协议不可达，同步失败")
        return False
    logger.info(f"URL 可用性检测: {avail_cnt}/{total_cnt} 节点协议可达（短路）")

    # 模块 B: 添加国家标签（独立、失败不影响主流程）
    singbox_add_country_tags(config)

    # 模块 C-0: 规则集加速源（统一加速模块并发测速取最快，进程级缓存测一次三处共用）
    # 三类源(jsDelivr/gh-proxy)平铺成池，取最快的一个；三个规则集 URL 都用它拼。
    global_url = github_accel.ruleset_url(GLOBAL_RULESET_FILE)
    direct_url = github_accel.ruleset_url(DIRECT_RULESET_FILE)
    geosite_url = github_accel.ruleset_url(GEOSITE_CN_RULESET_FILE)
    logger.info(f"GitHub 加速源: {github_accel.status()}")

    # 模块 C: 处理配置（标准化 + 规则）
    fixed_port = cfg_proxy.get('fixed_listen_port', 7890)
    config = singbox_process(config, global_url, direct_url, geosite_url,
                             fixed_port=fixed_port)

    # 保存主配置（先写临时文件再原子替换，避免写一半留下损坏配置）
    os.makedirs(output_dir, exist_ok=True)
    file_path = os.path.join(output_dir, cfg_proxy['output_file'])
    tmp_path = file_path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(config, f, ensure_ascii=False, indent=4)
    os.replace(tmp_path, file_path)
    logger.info(f"Singbox 已同步到 {file_path}")
    return True


# ============================================================
# 同步入口
# ============================================================

def sync() -> bool:
    """
    同步代理配置

    流程：
      1. 加载配置
      2. 下载并处理 Singbox 配置
    """
    raw = load_config()
    cfg_proxy = raw['proxy']
    output_dir = os.path.join(get_project_root(), 'server', 'output', cfg_proxy['output_dir'])

    if download_singbox(output_dir, cfg_proxy):
        return True

    logger.error("Proxy 同步失败")
    return False


# ============================================================
# 调度入口
# ============================================================

def run():
    """运行调度器：立即执行一次 + 每天定时执行"""
    raw = load_config()
    cfg_proxy = raw['proxy']
    schedule_time = cfg_proxy['schedule_time']

    logger.info(f"Proxy 调度器启动，每日 {schedule_time} 自动同步")
    sync()
    schedule.every().day.at(schedule_time).do(sync)

    while True:
        schedule.run_pending()
        time.sleep(30)


if __name__ == "__main__":
    run()
