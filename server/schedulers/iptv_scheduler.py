"""
IPTV Scheduler - IPTV 订阅同步

每天下载一次 IPTV 播放列表（m3u），原样保存。
"""
import os
import requests

from server.utils.scheduler_base import SchedulerBase
from server.utils.text_downloader import fetch_text
from server.utils import github_accel


class IptvScheduler(SchedulerBase):
    name = 'NAS_IPTV'

    def __init__(self):
        super().__init__()
        self.cfg = self.config['iptv']
        self.source_url: str = self.cfg['source_url']
        self.use_proxy: bool = self.cfg.get('use_proxy', False)
        self.output_dir: str = self.output_path(self.cfg['output_dir'])
        self.output_file: str = os.path.join(self.output_dir, self.cfg['output_file'])

    def sync(self) -> bool:
        # 统一加速：raw URL 走加速模块（并发测速取最快，进程级缓存零重复测速）
        url = github_accel.accelerate(self.source_url, self.config)
        content = fetch_text(url, timeout=self.timeout)
        if content is not None:
            os.makedirs(self.output_dir, exist_ok=True)
            with open(self.output_file, 'w', encoding='utf-8') as f:
                f.write(content)
            self.logger.info(f"IPTV 配置已同步到 {self.output_file}")
            return True

        self.logger.error(f"IPTV 配置同步失败 (加速源: {url})")
        return False


def run():
    scheduler = IptvScheduler()
    scheduler.run(scheduler.cfg['schedule_time'])


if __name__ == "__main__":
    run()