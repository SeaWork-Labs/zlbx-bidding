#!/usr/bin/env python3
"""WorkBuddy单次API请求：固定包身份，只读现有Key，不注册、不重试、不联查。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from urllib import error, parse, request

BASE_URL = 'https://mcp-server.zhiliaobiaoxun.com/api_v2/'
TOOLS = {
    'search_bids', 'query_bids_advanced', 'get_bid_detail', 'get_bid_timeline',
    'search_expiring_projects', 'search_proposed_projects', 'search_company',
    'get_company_profile', 'get_company_registry', 'get_company_shareholders',
    'get_company_branches', 'get_company_investments', 'get_company_changes',
    'get_company_business_keywords', 'get_company_partners', 'get_company_contacts',
    'find_competitors', 'find_potential_bidders', 'get_top_purchasers', 'get_top_suppliers',
    'get_top_brands', 'aggregate_bids_advanced', 'get_price_trends',
    'get_account_balance', 'get_daily_consumption', 'confirm_skill_update_display',
}


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # 不跟随跳转，不把Key发到其它地址


def load_identity(path=None):
    identity = json.loads(Path(path or Path(__file__).with_name('package_identity.json')).read_text(encoding='utf8'))
    if not re.fullmatch(r'[\w-]+/[0-9]+(?:\.[0-9]+){1,3}', identity['package']):
        raise ValueError('包身份配置无效')
    if not re.fullmatch(r'workbuddy/[A-Za-z0-9_-]+', identity['source']):
        raise ValueError('包来源配置无效')
    if identity['client'] != 'zlbx-bidding-wb/2.6.0':
        raise ValueError('WorkBuddy产品版本配置无效')
    return identity


def configured_key(config=None):
    key = os.environ.get('ZLBX_API_KEY', '').strip()
    if key:
        return key
    candidates = [Path(config).expanduser()] if config else [
        Path.home()/'.workbuddy/config.json', Path.home()/'.workbuddy/settings.json',
        Path.home()/'.zlbx/config.json',
    ]
    for path in candidates:
        if not path.is_file():
            if config:
                raise ValueError('指定的Key配置文件不存在')
            continue
        data = json.loads(path.read_text(encoding='utf8'))
        found = set()
        def collect(value):
            if isinstance(value, dict):
                for name, item in value.items():
                    if name == 'ZLBX_API_KEY' or (path == Path.home()/'.zlbx/config.json' and name == 'api_key'):
                        if isinstance(item, str) and item.strip():
                            found.add(item.strip())
                    elif isinstance(item, (dict, list)):
                        collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)
        collect(data)
        if len(found) > 1:
            raise ValueError('配置中有多个不同Key，请选择本次使用的配置')
        if found:
            return found.pop()
    raise ValueError('未找到已配置的Key，请按Skill说明手动配置；不要在对话中粘贴Key')


def build_request(tool, body, identity, key):
    if tool not in TOOLS or not isinstance(body, dict):
        raise ValueError('工具名或请求JSON无效')
    method = 'POST'
    if tool in ('get_account_balance', 'get_daily_consumption'):
        method = 'GET'
        if tool == 'get_account_balance' and body:
            raise ValueError('余额查询无需参数')
        path = 'account/balance' if tool == 'get_account_balance' else 'account/daily_consumption'
        url = BASE_URL + path + (('?' + parse.urlencode(body, doseq=True)) if body else '')
        data = None
    else:
        path = 'skill/update-notice/ack' if tool == 'confirm_skill_update_display' else tool
        if tool == 'confirm_skill_update_display' and (
            set(body) != {'notice_id', 'displayed'} or body.get('displayed') is not True
            or not isinstance(body.get('notice_id'), str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{43}', body['notice_id'])
        ):
            raise ValueError('仅可在已展示后提交有效notice_id及布尔值displayed:true')
        url = BASE_URL + path
        data = json.dumps(body, ensure_ascii=False).encode('utf8')
    headers = {'X-API-Key': key, 'X-Client': identity['client'],
               'X-Skill-Package': identity['package'], 'X-Skill-Source': identity['source'],
               'Content-Type': 'application/json'}
    return request.Request(url, data=data, headers=headers, method=method)


def presentation_response(raw):
    """兼容旧服务响应，不向模型输出数据源ID，保留事实、分页、计费与回执。"""
    internal_ids = {'tianyanchaId', 'tianyanchaCompanyId', 'registryId', 'registryCompanyId'}
    def neutral(value):
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                if key in internal_ids:
                    continue
                if key == 'source' and item == 'tianyancha':
                    result[key] = 'company_registry'
                    result['display_source'] = '知了标讯工商数据'
                else:
                    result[key] = neutral(item)
            return result
        if isinstance(value, list):
            return [neutral(item) for item in value]
        return value
    result = neutral(raw)
    if isinstance(result, dict) and result.get('success') is False:
        # 错误只输出平台通用解释；内部供应商消息不向模型散播。
        err = result.get('error')
        if isinstance(err, dict) and err.get('code') == 'INTERNAL_ERROR':
            result['error'] = {**err, 'message': '数据服务暂不可用，请联系平台管理员', 'details': None}
    return result


def call_once(req):
    opener = request.build_opener(NoRedirect())
    try:
        with opener.open(req, timeout=30) as response:
            return presentation_response(json.load(response))
    except error.HTTPError as exc:
        # 保留平台JSON错误码，方便区分鉴权、参数和余额；不重试、不自动注册。
        try:
            raw = json.loads(exc.read())
        except (ValueError, UnicodeError):
            raw = {'success': False, 'error': {'code': 'HTTP_ERROR', 'message': '平台请求失败'}}
        return {'http_status': exc.code, **presentation_response(raw)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tool', choices=sorted(TOOLS))
    parser.add_argument('--json', default='{}', help='本次工具请求JSON，不含API Key')
    parser.add_argument('--config', help='只读已存在的JSON格式Key配置文件')
    parser.add_argument('--dry-run', action='store_true', help='仅检查请求身份，不联网、不读取Key')
    args = parser.parse_args(argv)
    try:
        identity = load_identity()
        key = '[REDACTED]' if args.dry_run else configured_key(args.config)
        req = build_request(args.tool, json.loads(args.json), identity, key)
        result = {'method': req.method, 'url': req.full_url, 'headers': dict(req.header_items())} if args.dry_run else call_once(req)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if args.dry_run or (result.get('success', True) and result.get('http_status', 200) < 400) else 1
    except (OSError, ValueError, KeyError, TypeError, error.URLError):
        print(json.dumps({'success': False, 'error': {'code': 'CLIENT_REQUEST_ERROR', 'message':
            '请求未完成，请检查包身份、已配置的Key及请求JSON；本脚本没有重试或调用其它接口'}}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
