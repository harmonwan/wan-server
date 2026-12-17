"""singbox_builder 配置处理单测（标准库 unittest，无需额外依赖）。"""
import copy
import os
import sys
import unittest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, PROJECT_ROOT)

from server.utils.singbox_builder import (
    fix_tun_http_proxy_port,
    move_sniff_rules_to_front,
    process,
    remove_certificate,
    remove_geoip_cn,
    replace_geosite_cn_url,
)
from server.utils.constants import GEOSITE_CN_RULESET_URL, DIRECT_RULESET_URL

RULESET_URL = "https://example.com/Global_All.json"


def make_config():
    """构造一份贴近真实订阅源的最小配置。"""
    return {
        "log": {"disabled": False},
        "certificate": {"store": "system", "certificate": ["FAKE_CERT"]},
        "dns": {
            "servers": [
                {"tag": "google_dns", "type": "https", "server": "8.8.8.8", "detour": "direct"},
                {"tag": "ali_dns", "type": "https", "server": "223.6.6.6"},
                {"tag": "fakeip", "type": "fakeip", "inet4_range": "198.18.0.0/15"},
            ],
            "rules": [
                {"rule_set": "geosite-cn", "server": "ali_dns"},
            ],
            "final": "ali_dns",
        },
        "inbounds": [
            {
                "tag": "tun-in",
                "type": "tun",
                "platform": {
                    "http_proxy": {
                        "enabled": True,
                        "server": "127.0.0.1",
                        "server_port": 7891,
                    }
                },
            },
            {
                "tag": "mixed-in",
                "type": "mixed",
                "listen": "127.0.0.1",
                "listen_port": 7890,
            },
        ],
        "outbounds": [
            {"type": "selector", "tag": "🚀 节点选择", "outbounds": ["direct"]},
            {"type": "direct", "tag": "direct"},
        ],
        "experimental": {
            "clash_api": {"default_mode": "智能首选"},
        },
        "route": {
            "final": "direct",
            "default_domain_resolver": {"server": "ali_dns"},
            "rule_set": [
                {"type": "remote", "tag": "geoip-cn", "format": "binary",
                 "url": "https://example.com/geoip-cn.srs"},
                {"type": "remote", "tag": "geosite-cn", "format": "binary",
                 "url": "https://example.com/geosite-cn.srs"},
                {"type": "remote", "tag": "Global", "format": "source",
                 "url": RULESET_URL},
            ],
            "rules": [
                {"rule_set": "Global", "outbound": "🚀 节点选择"},
                {"inbound": ["tun-in", "mixed-in"], "action": "sniff"},
                {"rule_set": ["geoip-cn", "geosite-cn"], "outbound": "direct"},
                {"type": "logical", "mode": "or",
                 "rules": [{"protocol": "dns"}, {"port": 53}],
                 "action": "hijack-dns"},
                {"clash_mode": "全球直连", "outbound": "direct"},
                {"clash_mode": "全局代理", "outbound": "🚀 节点选择"},
            ],
        },
    }


class SingboxBuilderTest(unittest.TestCase):

    def setUp(self):
        self.config = make_config()

    def test_remove_certificate(self):
        remove_certificate(self.config)
        self.assertNotIn('certificate', self.config)
        self.assertIn('dns', self.config)

    def test_fix_tun_http_proxy_port_default(self):
        fix_tun_http_proxy_port(self.config, fixed_port=7890)
        proxy = self.config['inbounds'][0]['platform']['http_proxy']
        self.assertEqual(proxy['server_port'], 7890)
        self.assertEqual(proxy['server'], '127.0.0.1')
        self.assertTrue(proxy['enabled'])

    def test_fix_tun_http_proxy_port_custom(self):
        fix_tun_http_proxy_port(self.config, fixed_port=9090)
        self.assertEqual(
            self.config['inbounds'][0]['platform']['http_proxy']['server_port'],
            9090,
        )

    def test_remove_geoip_cn(self):
        remove_geoip_cn(self.config)
        tags = [rs.get('tag') for rs in self.config['route']['rule_set']]
        self.assertNotIn('geoip-cn', tags)
        self.assertIn('geosite-cn', tags)
        self.assertIn('Global', tags)

        rules = self.config['route']['rules']
        self.assertTrue(any(r.get('rule_set') == 'Global' for r in rules))
        self.assertTrue(any(r.get('rule_set') == ['geosite-cn'] for r in rules))
        self.assertFalse(any('geoip-cn' in (r.get('rule_set') or [])
                             for r in rules if isinstance(r.get('rule_set'), list)))

        # DNS 侧 geosite-cn 必须保留，geoip-cn 未被引用
        self.assertEqual(
            self.config['dns']['rules'],
            [{'rule_set': 'geosite-cn', 'server': 'ali_dns'}],
        )

    def test_remove_geoip_cn_drops_single_ref_rules(self):
        cfg = make_config()
        cfg['route']['rules'].append({'rule_set': ['geoip-cn'], 'outbound': 'direct'})
        cfg['dns']['rules'].append({'rule_set': ['geoip-cn'], 'server': 'ali_dns'})
        remove_geoip_cn(cfg)
        self.assertFalse(any(r.get('rule_set') == ['geoip-cn']
                             for r in cfg['route']['rules']))
        self.assertFalse(any(r.get('rule_set') == ['geoip-cn']
                             for r in cfg['dns']['rules']))

    def test_replace_geosite_cn_url(self):
        replace_geosite_cn_url(self.config)
        rs = next(r for r in self.config['route']['rule_set']
                  if r.get('tag') == 'geosite-cn')
        self.assertEqual(rs['url'], GEOSITE_CN_RULESET_URL)
        # format 保持 binary（官方 .srs 二进制规则集）
        self.assertEqual(rs['format'], 'binary')
        self.assertEqual(rs['type'], 'remote')

    def test_replace_geosite_cn_url_preserves_other_rulesets(self):
        before = copy.deepcopy(self.config['route']['rule_set'])
        replace_geosite_cn_url(self.config)
        # geoip-cn 的 URL 不应被改动
        rs_geoip = next(r for r in self.config['route']['rule_set']
                        if r.get('tag') == 'geoip-cn')
        rs_geoip_before = next(r for r in before if r.get('tag') == 'geoip-cn')
        self.assertEqual(rs_geoip['url'], rs_geoip_before['url'])

    def test_replace_geosite_cn_url_idempotent(self):
        replace_geosite_cn_url(self.config)
        first = copy.deepcopy(self.config['route']['rule_set'])
        replace_geosite_cn_url(self.config)
        self.assertEqual(self.config['route']['rule_set'], first)

    def test_replace_geosite_cn_url_no_ruleset(self):
        cfg = {"route": {"rules": []}}
        replace_geosite_cn_url(cfg)  # 不应抛异常
        self.assertEqual(cfg, {"route": {"rules": []}})

    def test_move_sniff_rules_to_front(self):
        move_sniff_rules_to_front(self.config)
        rules = self.config['route']['rules']
        self.assertEqual(rules[0]['action'], 'sniff')
        self.assertEqual(sum(1 for r in rules if r.get('action') == 'sniff'), 1)
        self.assertEqual(len(rules), 6)

    def test_move_sniff_rules_to_front_idempotent(self):
        move_sniff_rules_to_front(self.config)
        once = copy.deepcopy(self.config['route']['rules'])
        move_sniff_rules_to_front(self.config)
        self.assertEqual(self.config['route']['rules'], once)

    def test_process_full_pipeline(self):
        result = process(copy.deepcopy(self.config), RULESET_URL, fixed_port=7890)

        # 2/3/4 + geoip-cn
        self.assertNotIn('certificate', result)
        self.assertEqual(
            result['inbounds'][0]['platform']['http_proxy']['server_port'], 7890
        )
        self.assertEqual(result['route']['rules'][0]['action'], 'sniff')
        self.assertNotIn(
            'geoip-cn',
            [rs.get('tag') for rs in result['route']['rule_set']],
        )
        # geosite-cn URL 指向自维护地址
        rs_cn = next(r for r in result['route']['rule_set']
                     if r.get('tag') == 'geosite-cn')
        self.assertEqual(rs_cn['url'], GEOSITE_CN_RULESET_URL)

        # 既有行为不变
        self.assertEqual(result['route']['final'], 'direct')
        self.assertTrue(any(r.get('rule_set') == 'Global'
                            for r in result['route']['rules']))
        # Direct 直连规则集：作为远程 source rule_set 加载，规则指向 direct
        rs_direct = next((rs for rs in result['route']['rule_set']
                          if rs.get('tag') == 'Direct'), None)
        self.assertIsNotNone(rs_direct)
        self.assertEqual(rs_direct['url'], DIRECT_RULESET_URL)
        self.assertEqual(rs_direct['format'], 'source')
        direct_rule_idx = next((i for i, r in enumerate(result['route']['rules'])
                                if r.get('rule_set') == 'Direct'
                                and r.get('outbound') == 'direct'), None)
        self.assertIsNotNone(direct_rule_idx)
        global_rule_idx = next(i for i, r in enumerate(result['route']['rules'])
                               if r.get('rule_set') == 'Global')
        # Direct 必须排在 Global 之前（优先级更高）
        self.assertLess(direct_rule_idx, global_rule_idx)
        self.assertTrue(any(r.get('action') == 'hijack-dns'
                            for r in result['route']['rules']))

        # 1 不改：clash_mode 中文值保持原样
        self.assertTrue(any(r.get('clash_mode') == '全球直连'
                            for r in result['route']['rules']))
        self.assertTrue(any(r.get('clash_mode') == '全局代理'
                            for r in result['route']['rules']))
        self.assertEqual(
            result['experimental']['clash_api']['default_mode'], '智能首选'
        )

    def test_process_is_idempotent(self):
        once = process(copy.deepcopy(self.config), RULESET_URL, fixed_port=7890)
        twice = process(copy.deepcopy(once), RULESET_URL, fixed_port=7890)
        self.assertEqual(once, twice)


if __name__ == '__main__':
    unittest.main(verbosity=2)
