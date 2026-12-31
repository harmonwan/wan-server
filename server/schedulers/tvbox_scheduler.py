"""
TVBox Scheduler - TVBox 订阅同步

每天下载一次 TVBox 单仓配置（config.json）与多仓订阅（config_multi.json），原样保存。
"""
import os
import json

from server.utils.scheduler_base import SchedulerBase
from server.utils.text_downloader import fetch_json_text
from server.utils import github_accel


class TvboxScheduler(SchedulerBase):
    name = 'NAS_TVBOX'

    def __init__(self):
        super().__init__()
        self.cfg = self.config['tvbox']
        self.source_url: str = self.cfg['source_url']
        self.multi_source_url: str = self.cfg.get('multi_source_url', '')
        self.use_proxy: bool = self.cfg.get('use_proxy', False)
        self.output_dir: str = self.output_path(self.cfg['output_dir'])
        self.output_file: str = os.path.join(self.output_dir, self.cfg['output_file'])
        self.multi_output_file: str = (
            os.path.join(self.output_dir, self.cfg['multi_output_file'])
            if self.cfg.get('multi_output_file') else ''
        )

    def _sync_multi(self):
        if not (self.multi_source_url and self.multi_output_file):
            return
        url = github_accel.accelerate(self.multi_source_url, self.config)
        data = fetch_json_text(url, timeout=self.timeout)
        if isinstance(data, dict) and isinstance(data.get('urls'), list) and data['urls']:
            os.makedirs(self.output_dir, exist_ok=True)
            with open(self.multi_output_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self.logger.info(
                f"TVBox 多仓订阅已同步到 {self.multi_output_file}"
                f"（{len(data['urls'])} 个源）"
            )
        else:
            self.logger.error(f"TVBox 多仓订阅同步失败 (加速源: {url})")

    def sync(self) -> bool:
        # 统一加速：raw URL 走加速模块（并发测速取最快，进程级缓存零重复测速）
        url = github_accel.accelerate(self.source_url, self.config)
        data = fetch_json_text(url, timeout=self.timeout)
        # 多仓订阅独立同步，失败不影响单仓状态
        self._sync_multi()
        if data is not None:
            os.makedirs(self.output_dir, exist_ok=True)
            with open(self.output_file, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            self.logger.info(f"TVBox 配置已同步到 {self.output_file}")
            return True

        self.logger.error(f"TVBox 配置同步失败 (加速源: {url})")
        return False


def run():
    scheduler = TvboxScheduler()
    scheduler.run(scheduler.cfg['schedule_time'])


if __name__ == "__main__":
    run()