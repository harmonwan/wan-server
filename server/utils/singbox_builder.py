"""
sing-box 配置处理器

包含：
  - 节点国家标签注入（DNS → IP 定位 → 域名推断）
  - inbound 端口标准化与 tun HTTP 代理端口对齐
  - 顶层 certificate 清理（无 TLS 入站时冗余）
  - geoip-cn 规则集清理（final=direct 下冗余）
  - geosite-cn 规则集 URL 替换为自维护地址
  - Global 代理规则集 + Direct 直连规则集（A 级实测可直连域名，优先级最高）
  - 路由规则添加与 sniff 前置
  - DNS server detour 修复
  - 综合处理入口
"""
import re
import concurrent.futures
from typing import Dict, List, Optional

from .constants import (
    MAX_WORKERS,
    LOCAL_DIRECT_DOMAINS,
    SPECIAL_DOMAIN_SUFFIXES, SPECIAL_EXACT_DOMAINS,
)
from .dns_resolver import resolve
from .geo_locator import get_ip_country, infer_from_server


# ============================================================
# 节点标签注入
# ============================================================

def _resolve_country(
    server: str,
    tag: str,
) -> Optional[tuple]:
    """DNS 解析 + IP 地理位置查询 + 域名推断"""
    ip = resolve(server, log_warning=False)
    if not ip:
        return None

    country = get_ip_country(ip)

    if not country:
        country = infer_from_server(server, tag)

    if not country:
        return None, ip
    return f"{tag}-{country}", ip


def add_country_tags(config: dict) -> None:
    """
    为节点添加国家代码后缀（如 "🇯🇵日本 1" → "🇯🇵日本 1-JP"）

    失败完全跳过，不影响主流程
    """
    outbounds = config.get('outbounds', [])
    if not outbounds:
        return

    nodes = [
        (i, ob.get('server'), ob.get('tag'))
        for i, ob in enumerate(outbounds)
        if ob.get('type') in ('hysteria2', 'tuic', 'vless')
        and ob.get('server') and ob.get('tag')
    ]
    if not nodes:
        return

    tag_map: Dict[str, str] = {}
    dns_resolved = 0
    country_tagged = 0
    max_workers = min(MAX_WORKERS, len(nodes))

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_node = {
            executor.submit(_resolve_country, srv, tag): (idx, tag)
            for idx, srv, tag in nodes
        }
        for future in concurrent.futures.as_completed(future_to_node):
            idx, old_tag = future_to_node[future]
            try:
                new_tag, ip = future.result()
                if ip:
                    dns_resolved += 1
                if new_tag and new_tag != old_tag:
                    outbounds[idx]['tag'] = new_tag
                    tag_map[old_tag] = new_tag
                    country_tagged += 1
            except Exception:
                pass

    # 更新 selector/urltest 中的节点引用
    for item in outbounds:
        if item.get('type') in ('selector', 'urltest'):
            old_ob = item.get('outbounds', [])
            new_ob = [tag_map.get(t, t) for t in old_ob]
            if new_ob != old_ob:
                item['outbounds'] = new_ob

    from logger import get_logger
    logger = get_logger('NAS_PROXY')
    total = len(nodes)
    logger.info(f"节点 DNS 解析: {dns_resolved}/{total} 个可用")
    logger.info(f"节点国家标签: {country_tagged}/{total} 个已添加")


# ============================================================
# 端口与 inbound 规范化
# ============================================================

def normalize_inbound_ports(config: dict, fixed_port: int = 7890) -> dict:
    """统一 inbound listen_port 为固定值，避免不同机场端口不一致"""
    for inbound in config.get('inbounds', []):
        if not isinstance(inbound, dict):
            continue
        if 'listen_port' in inbound:
            inbound['listen_port'] = fixed_port
        if inbound.get('type') in ('mixed', 'socks', 'http'):
            inbound['listen'] = '127.0.0.1'
    return config


def ensure_proxy_inbound(config: dict) -> dict:
    """
    确保配置中有 mixed/socks inbound
    """
    inbounds = config.get('inbounds', [])

    has_mixed = any(
        isinstance(ib, dict) and ib.get('type') == 'mixed'
        for ib in inbounds
    )

    # 已有 mixed 时移除多余 socks（避免端口冲突）
    if has_mixed:
        inbounds[:] = [
            ib for ib in inbounds
            if not (isinstance(ib, dict) and ib.get('type') == 'socks')
        ]
        return config

    # 没有 mixed 但有 socks → 移除 socks
    has_socks = any(
        isinstance(ib, dict) and ib.get('type') == 'socks'
        for ib in inbounds
    )
    if has_socks:
        inbounds[:] = [
            ib for ib in inbounds
            if not (isinstance(ib, dict) and ib.get('type') == 'socks')
        ]

    # 没有 mixed 也没有 socks → 添加默认 mixed inbound
    inbounds.append({
        'type': 'mixed',
        'tag': 'mixed-in',
        'listen': '127.0.0.1',
        'listen_port': 7890,
    })
    return config


# ============================================================
# 配置精简与修复
# ============================================================

def fix_tun_http_proxy_port(config: dict, fixed_port: int = 7890) -> dict:
    """
    将 tun.platform.http_proxy.server_port 对齐到 mixed inbound 的监听端口。

    订阅源常把系统 HTTP 代理指向一个额外端口（如 7891），而实际只有
    mixed inbound 在监听 7890，导致走系统代理的应用连不上。
    """
    for inbound in config.get('inbounds', []):
        if not isinstance(inbound, dict) or inbound.get('type') != 'tun':
            continue
        platform = inbound.get('platform')
        if not isinstance(platform, dict):
            continue
        http_proxy = platform.get('http_proxy')
        if isinstance(http_proxy, dict):
            http_proxy['server'] = '127.0.0.1'
            http_proxy['server_port'] = fixed_port
    return config


def remove_certificate(config: dict) -> dict:
    """
    移除顶层 certificate。

    顶层 certificate 只用于服务端 TLS 握手（TLS 入站）。当前入站仅 tun /
    mixed，均未开启 TLS，该字段不会被使用，属于订阅源带来的冗余配置。
    """
    config.pop('certificate', None)
    return config


def remove_geoip_cn(config: dict) -> dict:
    """
    删除 geoip-cn 规则集及其所有引用。

    route.final 为 direct，未命中规则的流量本就直连，geoip-cn 只在末尾那条
    `[geoip-cn, geosite-cn] -> direct` 里出现，命中与否结果都是 direct，纯冗余。
    geosite-cn 仍被 dns.rules 引用（国内域名走国内 DNS），必须保留。

    防御性处理：若某条规则的 rule_set 仅含 geoip-cn，则删除整条规则；
    若含多个 tag，则只移除 geoip-cn 这一项。dns.rules 同样处理。
    """
    def _strip_refs(rules) -> list:
        if not isinstance(rules, list):
            return rules
        new_rules = []
        for rule in rules:
            if not isinstance(rule, dict):
                new_rules.append(rule)
                continue
            ref = rule.get('rule_set')
            if isinstance(ref, str) and ref == 'geoip-cn':
                continue
            if isinstance(ref, list) and 'geoip-cn' in ref:
                ref = [t for t in ref if t != 'geoip-cn']
                if not ref:
                    continue
                rule['rule_set'] = ref
            new_rules.append(rule)
        return new_rules

    route = config.get('route')
    if isinstance(route, dict):
        rule_sets = route.get('rule_set')
        if isinstance(rule_sets, list):
            route['rule_set'] = [
                rs for rs in rule_sets
                if not (isinstance(rs, dict) and rs.get('tag') == 'geoip-cn')
            ]
        route['rules'] = _strip_refs(route.get('rules'))

    dns = config.get('dns')
    if isinstance(dns, dict):
        dns['rules'] = _strip_refs(dns.get('rules'))

    return config


def replace_geosite_cn_url(config: dict, geosite_url: str) -> dict:
    """
    把 geosite-cn 规则集的 URL 替换为自维护地址。

    订阅源自带的 geosite-cn.srs 指向第三方 IP（不可靠），改为由
    singbox-rules 每日从官方 SagerNet/sing-geosite 采集、
    经加速源分发的地址。仅替换 URL，其他字段（type/format/http_client）
    保持不变；若配置中不存在 geosite-cn 规则集则不做任何改动。

    geosite_url: 加速模块拼好的完整 URL（含选中源）。
    """
    target_url = geosite_url
    route = config.get('route')
    if not isinstance(route, dict):
        return config
    rule_sets = route.get('rule_set')
    if not isinstance(rule_sets, list):
        return config
    for rs in rule_sets:
        if not isinstance(rs, dict):
            continue
        tag = rs.get('tag')
        tags = tag if isinstance(tag, list) else [tag]
        if 'geosite-cn' in tags and rs.get('url') != target_url:
            rs['url'] = target_url
    return config


def move_sniff_rules_to_front(config: dict) -> dict:
    """
    将 action=sniff 的规则移到 route.rules 最前。

    sniff 不终止路由匹配，只嗅探出域名供后续规则使用；前置后能让基于域名的
    Global 规则集覆盖那些不走 DNS、直接以 IP 发起的连接。
    """
    route = config.get('route')
    if not isinstance(route, dict):
        return config
    rules = route.get('rules')
    if not isinstance(rules, list):
        return config

    sniff_rules = [
        r for r in rules
        if isinstance(r, dict) and r.get('action') == 'sniff'
    ]
    if not sniff_rules or rules[:len(sniff_rules)] == sniff_rules:
        return config

    route['rules'] = sniff_rules + [
        r for r in rules
        if not (isinstance(r, dict) and r.get('action') == 'sniff')
    ]
    return config


# ============================================================
# 路由规则
# ============================================================

def add_route_rules(config: dict, global_url: str, direct_url: str) -> dict:
    """
    添加自定义路由规则（Direct 直连规则集 + Global 代理规则集 + 特殊域名）

    - Direct：A 级实测可直连域名，命中后强制 direct，优先级最高
    - Global：需走代理的域名，指向第一个 selector 出口
    geoip-cn / geosite-cn 规则集由订阅源自带，不在此定义

    global_url / direct_url: 加速模块拼好的完整 URL（含选中源）。
    """
    route = config.get('route', {})

    route['final'] = "direct"

    # 找到第一个 selector outbound 作为代理出口
    proxy_outbound_tag = None
    for ob in config.get('outbounds', []):
        if isinstance(ob, dict) and ob.get('type') == 'selector' and ob.get('tag'):
            proxy_outbound_tag = ob.get('tag')
            break

    if not proxy_outbound_tag:
        return config

    # rule_set：Global（代理） + Direct（A 级实测可直连域名，强制直连）
    # 已存在时也要刷新 URL——测速选中的源每天可能不同，不能只靠首次追加。
    route.setdefault('rule_set', [])

    global_rs = None
    direct_rs = None
    for rs in route['rule_set']:
        if not isinstance(rs, dict):
            continue
        if rs.get("tag") == "Global":
            global_rs = rs
        elif rs.get("tag") == "Direct":
            direct_rs = rs

    if global_rs is None:
        route['rule_set'].append({
            "type": "remote", "tag": "Global", "format": "source",
            "url": global_url,
        })
    else:
        global_rs['url'] = global_url

    if direct_rs is None:
        route['rule_set'].append({
            "type": "remote", "tag": "Direct", "format": "source",
            "url": direct_url,
        })
    else:
        direct_rs['url'] = direct_url

    # route.rules
    route.setdefault('rules', [])
    has_global_rule = any(
        isinstance(r, dict) and r.get('rule_set') == 'Global'
        for r in route['rules']
    )
    has_direct_rule = any(
        isinstance(r, dict) and r.get('rule_set') == 'Direct'
        and r.get('outbound') == 'direct'
        for r in route['rules']
    )

    rules_to_add = []
    # 直连规则优先级最高：必须排在 Global 代理规则之前，
    # 否则 Global_All.json 命中的域名会先被甩到代理出口。
    if not has_direct_rule:
        rules_to_add.append({"rule_set": "Direct", "outbound": "direct"})
    if not has_global_rule:
        rules_to_add.append({"rule_set": "Global", "outbound": proxy_outbound_tag})

    # 收集现有域名避免重复
    existing_domain_suffix = set()
    existing_domain = set()
    for r in route['rules']:
        if not isinstance(r, dict):
            continue
        if isinstance(r.get('domain_suffix'), list):
            for d in r['domain_suffix']:
                clean_d = d.lstrip('.') if isinstance(d, str) and d.startswith('.') else d
                existing_domain_suffix.add(clean_d)
        if isinstance(r.get('domain'), list):
            existing_domain.update(r['domain'])

    new_special_suffix = [f".{d}" for d in SPECIAL_DOMAIN_SUFFIXES
                          if d not in existing_domain_suffix]
    new_special_exact = [d for d in SPECIAL_EXACT_DOMAINS
                         if d not in existing_domain]

    if new_special_suffix:
        rules_to_add.append({
            "domain_suffix": new_special_suffix,
            "outbound": proxy_outbound_tag,
        })
    if new_special_exact:
        rules_to_add.append({
            "domain": new_special_exact,
            "outbound": proxy_outbound_tag,
        })

    if rules_to_add:
        route['rules'] = rules_to_add + route['rules']

    config['route'] = route
    return config


# ============================================================
# 自有服务域名强制直连（本机开着代理也要能访问）
# ============================================================

def add_local_direct_domains(config: dict) -> dict:
    """
    为 LOCAL_DIRECT_DOMAINS 里的域名插入两条最高优先级规则：

    1) DNS：用真实 DNS 解析（跳过 fakeip），否则拿到假 IP 连不到本机；
    2) 路由：domain_suffix → direct，必须排在 Global 之前，
       否则会被甩到代理出口，境外节点访问不到本机 IPv6 服务。

    两条规则都做幂等：已存在则跳过，不重复插入。
    """
    suffixes = [f".{d}" for d in LOCAL_DIRECT_DOMAINS]
    if not suffixes:
        return config

    # --- 1) DNS 规则：真实 DNS 解析，插到最前（fakeip 之前）---
    dns = config.get('dns')
    if isinstance(dns, dict) and dns.get('servers'):
        # 选一个真实 DNS：排除 fakeip、排除走代理(detour 到 selector)的境外 DNS
        real_tag = None
        selector_tags = {
            ob.get('tag') for ob in config.get('outbounds', [])
            if isinstance(ob, dict) and ob.get('type') == 'selector' and ob.get('tag')
        }
        for srv in dns.get('servers', []):
            if not isinstance(srv, dict):
                continue
            if srv.get('type') == 'fakeip' or not srv.get('tag'):
                continue
            if srv.get('detour') in selector_tags:
                continue
            real_tag = srv.get('tag')
            break
        if real_tag:
            dns_rules = dns.setdefault('rules', [])
            has_dns = any(
                isinstance(r, dict) and r.get('server') == real_tag
                and any(x in r.get('domain_suffix', []) for x in suffixes)
                for r in dns_rules
            )
            if not has_dns:
                dns_rules.insert(0, {
                    "domain_suffix": suffixes,
                    "server": real_tag,
                })

    # --- 2) 路由规则：direct，插到最前（Global 之前）---
    route = config.get('route', {})
    rules = route.setdefault('rules', [])
    has_route = any(
        isinstance(r, dict) and r.get('outbound') == 'direct'
        and any(x in r.get('domain_suffix', []) for x in suffixes)
        for r in rules
    )
    if not has_route:
        rules.insert(0, {
            "domain_suffix": suffixes,
            "outbound": "direct",
        })

    config['dns'] = dns
    config['route'] = route
    return config


# ============================================================
# DNS 修复
# ============================================================

def fix_dns_server_detour(config: dict) -> dict:
    """
    修复 DNS server 的 detour 字段

    仅移除指向"空 direct outbound"的 detour（sing-box 1.14+ 禁止，
    且无实际意义）。指向 selector 的 detour 保留——存在
    route.default_domain_resolver 时不会产生 DNS 死锁
    （代理节点域名由 default_domain_resolver 解析，不经过 DNS server）。
    """
    dns = config.get('dns')
    if not isinstance(dns, dict):
        return config

    empty_direct_tags = {
        ob.get('tag') for ob in config.get('outbounds', [])
        if isinstance(ob, dict) and ob.get('type') == 'direct'
        and set(ob.keys()) <= {'type', 'tag'}
    }
    if not empty_direct_tags:
        return config

    for srv in dns.get('servers', []):
        if not isinstance(srv, dict):
            continue
        if srv.get('detour') in empty_direct_tags:
            del srv['detour']

    return config


def fix_route_outbound_refs(config: dict) -> dict:
    """
    修复路由规则中引用不存在 outbound 的条目

    订阅源的规则可能引用不带 emoji 前缀的 tag（如 "节点选择"），
    而实际 selector tag 是 "🚀 节点选择"，按去符号后的名字模糊匹配修正
    """
    route = config.get('route', {})
    valid_tags = {
        ob.get('tag') for ob in config.get('outbounds', [])
        if isinstance(ob, dict) and ob.get('tag')
    }

    def _norm(tag: str) -> str:
        return re.sub(r'[^\w\u4e00-\u9fff]', '', tag)

    norm_map = {_norm(t): t for t in valid_tags if t}

    for rule in route.get('rules', []):
        if not isinstance(rule, dict):
            continue
        outbound = rule.get('outbound')
        if outbound and outbound not in valid_tags:
            fixed = norm_map.get(_norm(outbound))
            if fixed:
                rule['outbound'] = fixed

    return config


def fix_rule_set_detour(config: dict) -> dict:
    """
    移除指向"空 direct outbound"的 download_detour

    sing-box 1.14+ 禁止将空 direct outbound（仅 type+tag，无 dialer 配置）
    作为 detour 目标（运行时报 detour to an empty direct outbound makes no
    sense）。移除该字段后走默认 dialer，效果与 direct 一致。
    """
    empty_direct_tags = {
        ob.get('tag') for ob in config.get('outbounds', [])
        if isinstance(ob, dict) and ob.get('type') == 'direct'
        and set(ob.keys()) <= {'type', 'tag'}
    }
    if not empty_direct_tags:
        return config

    for rs in config.get('route', {}).get('rule_set', []):
        if isinstance(rs, dict) and rs.get('download_detour') in empty_direct_tags:
            del rs['download_detour']

    return config


def fix_empty_direct_outbound(config: dict) -> dict:
    """
    为空 direct outbound 补充 domain_resolver，使其可作为 detour 目标

    sing-box 1.14+ 禁止将空 direct outbound（仅 type+tag，无 dialer 配置）
    作为 detour 目标。订阅源的 http_clients（rule_set 下载通道）detour 到
    direct，而规则集镜像（geoip/geosite 自建源、gh-proxy 前缀）均要求
    直连访问，因此不改变 detour 指向，而是给 direct outbound 补充
    domain_resolver 使其"非空"（同时解决规则集域名的 DNS 引导问题）。
    """
    empty_direct = [
        ob for ob in config.get('outbounds', [])
        if isinstance(ob, dict) and ob.get('type') == 'direct'
        and set(ob.keys()) <= {'type', 'tag'}
    ]
    if not empty_direct:
        return config

    # 选择 DNS server 作为解析器（排除 fakeip，避免解析死循环）
    # 优先级：订阅指定的 default_domain_resolver > local 类型 > 第一个真实 server
    # （订阅的 google_dns 等境外 DNS 需走代理，直连不可达，不能选它）
    dns_servers = config.get('dns', {}).get('servers', []) if isinstance(config.get('dns'), dict) else []
    real_tags = [
        srv.get('tag') for srv in dns_servers
        if isinstance(srv, dict) and srv.get('tag') and srv.get('type') != 'fakeip'
    ]
    resolver_tag = None

    default_resolver = config.get('route', {}).get('default_domain_resolver', {})
    if isinstance(default_resolver, dict) and default_resolver.get('server') in real_tags:
        resolver_tag = default_resolver['server']
    if not resolver_tag:
        for srv in dns_servers:
            if isinstance(srv, dict) and srv.get('type') == 'local' and srv.get('tag'):
                resolver_tag = srv.get('tag')
                break
    if not resolver_tag and real_tags:
        resolver_tag = real_tags[0]
    if not resolver_tag:
        return config

    for ob in empty_direct:
        ob['domain_resolver'] = {'server': resolver_tag}

    return config


# ============================================================
# 综合处理入口
# ============================================================

def process(config: dict, global_url: str, direct_url: str, geosite_url: str,
            fixed_port: int = 7890) -> dict:
    """
    处理 sing-box 配置（标准化 + 添加规则 + DNS 修复）

    global_url / direct_url / geosite_url: 加速模块拼好的三个规则集完整 URL

    执行顺序：
      1. 标准化 inbound 端口
      2. 确保有 proxy inbound
      3. 对齐 tun HTTP 代理端口到 fixed_port
      4. 移除顶层 certificate（无 TLS 入站时用不到）
      5. 删除 geoip-cn 规则集及引用（final=direct 下冗余）
      6. 替换 geosite-cn 规则集 URL 为自维护地址
      7. 添加自定义路由规则（Direct 直连规则集置最前 + Global 代理 + 特殊域名）
      8. 自有服务域名强制直连（DNS 真实解析 + 路由 direct，须在 add_route_rules 之后
         才能压过 Global）
      9. 修复路由规则的 outbound 引用
      10. 修复 DNS server 的 detour
      11. 修复 rule_set 的 download_detour
      12. 修复空 direct outbound（补充 domain_resolver）
      13. 将 sniff 规则前置（须在最后，确保排在最前）
    """
    config = normalize_inbound_ports(config, fixed_port=fixed_port)
    config = ensure_proxy_inbound(config)
    config = fix_tun_http_proxy_port(config, fixed_port=fixed_port)
    config = remove_certificate(config)
    config = remove_geoip_cn(config)
    config = replace_geosite_cn_url(config, geosite_url)
    config = add_route_rules(config, global_url, direct_url)
    config = add_local_direct_domains(config)
    config = fix_route_outbound_refs(config)
    config = fix_dns_server_detour(config)
    config = fix_rule_set_detour(config)
    config = fix_empty_direct_outbound(config)
    config = move_sniff_rules_to_front(config)
    return config
