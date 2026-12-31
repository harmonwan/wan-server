import os
import sys
import json
import requests
import re
import base64
import time as time_mod
from datetime import datetime
from urllib.parse import urljoin

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, PROJECT_ROOT)

from logger import get_logger

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'output')
OUTPUT_FILE = os.path.join(OUTPUT_DIR, 'config.json')
MULTI_OUTPUT_FILE = os.path.join(OUTPUT_DIR, 'config_multi.json')
INPUT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'input')
INPUT_FILE = os.path.join(INPUT_DIR, 'tvbox_urls.json')
HEADERS = {"User-Agent": "okhttp/3.12.12", "Accept": "application/json"}
JAR_HEADERS = {"User-Agent": "okhttp/3.12.12"}
REPLACE_KEYWORDS = ['csp_DouDouGuard', 'csp_Douban', 'csp_DouDou', 'csp_DoubanGuard']

logger = get_logger('TVBOX')
os.makedirs(OUTPUT_DIR, exist_ok=True)


def load_sources(section: str = 'single') -> dict | list:
    """读取 tvbox_urls.json；single 为分组->URL列表，multi 为 URL 列表。"""
    if not os.path.exists(INPUT_FILE):
        logger.error(f"配置文件不存在: {INPUT_FILE}")
        return {} if section == 'single' else []
    with open(INPUT_FILE, 'r', encoding='utf-8') as f:
        config = json.load(f)
    if not isinstance(config, dict):
        return {} if section == 'single' else []
    if 'single' in config or 'multi' in config:
        return config.get(section, {} if section == 'single' else [])
    # 兼容旧版扁平格式（顶层直接是分组->URL列表）
    return config if section == 'single' else []


def _extract_real_url(source_url: str) -> str:
    m = re.match(r'(https?://[^/]+/)(?:https?://.*)', source_url)
    if m:
        real = source_url[len(m.group(1)):]
        if real.startswith('http://') or real.startswith('https://'):
            return real
    return source_url


def _extract_jar_url(data: dict, source_url: str) -> str | None:
    spider = data.get('spider', '')
    if not spider or not spider.strip():
        return None
    jar_path = spider.split(';')[0].strip()
    if not jar_path:
        return None
    if jar_path.startswith('http://') or jar_path.startswith('https://'):
        return jar_path
    real_url = _extract_real_url(source_url)
    return urljoin(real_url, jar_path)


def _jar_reachable(url: str, timeout: int = 5) -> bool:
    for method in ('HEAD', 'GET'):
        try:
            resp = requests.request(method, url, headers=JAR_HEADERS,
                                    timeout=timeout, allow_redirects=True)
            if resp.ok:
                return True
        except Exception:
            continue
    return False


def _decode_response(body: bytes) -> str | None:
    text = body.decode('utf-8', errors='replace')
    try:
        if text.strip().startswith('{'):
            json.loads(text)
            return text
    except json.JSONDecodeError:
        pass
    m = re.search(r'[A-Za-z0-9]{8}\*\*', text)
    if not m:
        return None
    after = text[text.index(m.group()) + 10:]
    try:
        decoded = base64.b64decode(after)
        return decoded.decode('utf-8', errors='replace')
    except Exception:
        return None


def _fetch_raw(url: str, retries: int = 2) -> str | None:
    for attempt in range(1 + retries):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            body = resp.content
            decoded = _decode_response(body)
            if decoded:
                return decoded
            return body.decode('utf-8-sig')
        except Exception as e:
            if attempt < retries:
                delay = (attempt + 1) * 2
                logger.warning(f"获取失败 (重试 {attempt + 1}/{retries}): {url} - {e}")
                time_mod.sleep(delay)
            else:
                logger.warning(f"获取失败 (已重试 {retries} 次): {url} - {e}")
    return None


def _parse_json(content_str: str) -> dict | None:
    if not content_str.strip():
        return None
    try:
        return json.loads(content_str)
    except json.JSONDecodeError:
        pass
    try:
        cleaned = re.sub(r'/\*.*?\*/', '', content_str, flags=re.DOTALL)
        lines = cleaned.split('\n')
        cleaned = '\n'.join(line for line in lines if not line.lstrip().startswith('//'))
        cleaned = ' '.join(cleaned.split())
        return json.loads(cleaned)
    except Exception:
        return None


def _clean_data(data: dict) -> dict | None:
    sites = data.get('sites', [])
    if not sites:
        return None

    if 'warningText' in data:
        del data['warningText']

    new_name = "🚀豆瓣┃热播"
    for site in sites:
        api_key = site.get('api', '')
        if api_key == "push_agent":
            sites.remove(site)
        else:
            for keyword in REPLACE_KEYWORDS:
                if keyword == api_key:
                    site['name'] = new_name
                    break

    return data


FALLBACK_DELAY = 3


def _process_source(name: str, urls: list[str]) -> dict | None:
    for idx, url in enumerate(urls):
        if idx > 0:
            logger.info(f"等待 {FALLBACK_DELAY}s 后尝试下一个 URL...")
            time_mod.sleep(FALLBACK_DELAY)

        logger.info(f"正在尝试 [{name}] {url}")
        raw = _fetch_raw(url)
        if raw is None:
            logger.warning(f"[{name}] 获取失败: {url}")
            continue

        data = _parse_json(raw)
        if data is None:
            logger.warning(f"[{name}] JSON 解析失败: {url}")
            continue

        jar_url = _extract_jar_url(data, url)
        if jar_url is not None:
            logger.info(f"[{name}] 检测 jar: {jar_url}")
            if not _jar_reachable(jar_url):
                logger.warning(f"[{name}] jar 不可达，尝试下一个 URL")
                continue
            logger.info(f"[{name}] jar 可用")

        data = _clean_data(data)
        if data is None:
            logger.warning(f"[{name}] 内容清洗失败（无 sites）: {url}")
            continue

        logger.info(f"[{name}] 处理成功")
        return data

    logger.warning(f"[{name}] 所有 URL 均失败，跳过")
    return None


def _validate_multi_data(data) -> dict | None:
    """校验多仓订阅：顶层 urls 为非空数组，且至少有一条合法 http(s) 地址。"""
    if not isinstance(data, dict):
        return None
    urls = data.get('urls')
    if not isinstance(urls, list) or not urls:
        return None
    valid = [
        item for item in urls
        if isinstance(item, dict)
        and isinstance(item.get('url'), str)
        and item['url'].strip().startswith(('http://', 'https://'))
    ]
    if not valid:
        return None
    result = dict(data)
    result['urls'] = valid
    return result


def aggregate_multi() -> bool:
    """从 tvbox_urls.json 的 multi 字段按主备顺序拉取多仓订阅，原样保存到 config_multi.json。"""
    logger.info(f"开始更新多仓订阅，时间: {datetime.now().isoformat()}")
    sources = load_sources('multi')
    multi_urls = [u.strip() for u in sources if isinstance(u, str) and u.strip()] if isinstance(sources, list) else []
    if not multi_urls:
        logger.error(f"未读取到任何多仓地址: {INPUT_FILE} (multi)")
        return False

    for idx, url in enumerate(multi_urls):
        if idx > 0:
            logger.info(f"等待 {FALLBACK_DELAY}s 后尝试下一个多仓地址...")
            time_mod.sleep(FALLBACK_DELAY)

        logger.info(f"正在尝试多仓地址 ({idx + 1}/{len(multi_urls)}): {url}")
        raw = _fetch_raw(url)
        if raw is None:
            logger.warning(f"多仓地址获取失败: {url}")
            continue

        data = _validate_multi_data(_parse_json(raw))
        if data is None:
            logger.warning(f"多仓内容校验失败（需要非空 urls 数组）: {url}")
            continue

        with open(MULTI_OUTPUT_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.info(
            f"多仓订阅更新完成，使用地址: {url}，输出: {MULTI_OUTPUT_FILE}"
            f"（{len(data['urls'])} 个源）"
        )
        return True

    logger.warning("多仓订阅所有地址均失败")
    return False


def aggregate():
    logger.info(f"开始更新配置，时间: {datetime.now().isoformat()}")

    sources = load_sources()
    if not sources:
        logger.error("未读取到任何源配置")

    source_names = list(sources.keys())
    for idx, name in enumerate(source_names):
        if idx > 0:
            logger.info(f"上一源失败，等待 {FALLBACK_DELAY}s 后尝试下一源 [{name}]...")
            time_mod.sleep(FALLBACK_DELAY)

        data = _process_source(name, sources[name])
        if data:
            with open(OUTPUT_FILE, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            logger.info(f"配置更新完成，使用源: [{name}]，输出: {OUTPUT_FILE}")
            break
    else:
        logger.warning("单仓所有源均失败")

    aggregate_multi()


if __name__ == "__main__":
    aggregate()
