# -*- coding: utf-8 -*-
"""RFM 成型页 c1/121 口径统一验收：对管号 555（设计 8）与 777（设计 10）
分别走「准备口径 -> 生成 c1 -> 生成 121」，核对与流水线一致的体积与拓扑。

用法（服务已在 5890 运行）：
    D:\\python\\envs\\occ\\Scripts\\python.exe entity_out\\_rfm_caliber_verify\\run_verify.py
结果写同目录 results.json / verify.log。
"""
import json
import os
import sys
import time

import requests

BASE = 'http://127.0.0.1:5890'
OUT = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(OUT, 'verify.log')

EXPECT = {
    '555': {'part': '24TK_2052-2', 'c1': 134884.198, 'v121': 135036.326, 'default': '121'},
    '777': {'part': 'H0A3Z2-DT', 'c1': 1022812.140, 'v121': 1022784.342, 'default': 'c1'},
}


def log(msg):
    line = f'[{time.strftime("%H:%M:%S")}] {msg}'
    print(line, flush=True)
    with open(LOG_PATH, 'a', encoding='utf-8') as stream:
        stream.write(line + '\n')


def login():
    res = requests.post(BASE + '/api/auth/login',
                        json={'id': 'admin', 'password': 'Admin@2027'}, timeout=30)
    res.raise_for_status()
    data = res.json()
    token = data.get('token') or (data.get('data') or {}).get('token')
    if not token:
        raise SystemExit('登录失败：' + res.text[:300])
    return token


def post(token, path, payload, timeout=900):
    res = requests.post(BASE + path, json=payload,
                        headers={'X-Auth-Token': token}, timeout=timeout)
    try:
        data = res.json()
    except ValueError:
        data = {'raw': res.text[:500]}
    return res.status_code, data


def main():
    token = login()
    log('登录成功')
    results = {}
    for design_id, tube in ((8, '555'), (10, '777')):
        expect = EXPECT[tube]
        log(f'--- 设计 {design_id}（管号 {tube}）---')
        code, init = post(token, '/api/rfm/init-from-design',
                          {'design_id': design_id, 'operation': 'shaping'})
        if not init.get('success'):
            log(f'初始化失败 HTTP {code}: {init}')
            results[tube] = {'error': init}
            continue
        sid = init['session_id']
        log(f'init: source_part={init.get("source_part")} default={init.get("default_entity_route")} '
            f'reference={init.get("reference_part")}')

        entry = {'session': sid, 'source_part': init.get('source_part'),
                 'default_entity_route': init.get('default_entity_route'),
                 'reference_part': init.get('reference_part')}

        # 1) 准备 c1 / v1 口径（期望直接命中已有缓存）
        for caliber, path in (('c1', '/api/rfm/c1/prepare'), ('v1', '/api/rfm/v1/prepare')):
            code, prep = post(token, path, {'session_id': sid}, timeout=120)
            entry[f'prepare_{caliber}'] = {k: prep.get(k) for k in
                                           ('success', 'status', 'cached', 'end_treatment', 'message', 'progress')}
            log(f'prepare {caliber}: HTTP {code} status={prep.get("status")} cached={prep.get("cached")} '
                f'{prep.get("message")}')

        # 2) 成型页 c1
        started = time.time()
        code, gen = post(token, '/api/rfm/generate', {'session_id': sid, 'entity_route': 'c1'})
        entity = gen.get('entity') or {}
        entry['c1'] = {'http': code, 'success': gen.get('success'),
                       'route': entity.get('route'), 'caliber': entity.get('caliber'),
                       'applied': entity.get('applied'), 'volume': entity.get('volume_after'),
                       'faces': entity.get('faces'), 'solids': entity.get('solids'),
                       'parting_edges': entity.get('parting_edges'), 'valid': entity.get('valid'),
                       'source_part': entity.get('source_part'),
                       'sections_used': entity.get('sections_used'),
                       'seconds': round(time.time() - started, 1),
                       'error': gen.get('message') if not gen.get('success') else None}
        log(f'c1: HTTP {code} vol={entry["c1"]["volume"]} faces={entity.get("faces")} '
            f'solids={entity.get("solids")} valid={entity.get("valid")} '
            f'{entry["c1"]["seconds"]}s')

        # 3) 成型页 121
        started = time.time()
        code, gen = post(token, '/api/rfm/generate', {'session_id': sid, 'entity_route': '121'})
        entity = gen.get('entity') or {}
        entry['121'] = {'http': code, 'success': gen.get('success'),
                        'route': entity.get('route'), 'caliber': entity.get('caliber'),
                        'applied': entity.get('applied'), 'volume': entity.get('volume_after'),
                        'faces': entity.get('faces'), 'solids': entity.get('solids'),
                        'parting_edges': entity.get('parting_edges'), 'valid': entity.get('valid'),
                        'source_part': entity.get('source_part'),
                        'sections_used': entity.get('sections_used'),
                        'seconds': round(time.time() - started, 1),
                        'error': gen.get('message') if not gen.get('success') else None}
        log(f'121: HTTP {code} vol={entry["121"]["volume"]} faces={entity.get("faces")} '
            f'solids={entity.get("solids")} valid={entity.get("valid")} '
            f'{entry["121"]["seconds"]}s')

        # 4) 判定
        checks = {}
        checks['source_part'] = entry['source_part'] == expect['part']
        checks['default_route'] = entry['default_entity_route'] == expect['default']
        checks['c1_volume'] = (entry['c1']['volume'] is not None
                               and abs(entry['c1']['volume'] - expect['c1']) < 5)
        checks['v121_volume'] = (entry['121']['volume'] is not None
                                 and abs(entry['121']['volume'] - expect['v121']) < 5)
        checks['topology'] = all(
            entry[k]['faces'] == 4 and entry[k]['solids'] == 1
            and entry[k]['parting_edges'] == 2 and entry[k]['valid'] is True
            for k in ('c1', '121'))
        checks['caliber'] = entry['c1']['caliber'] == 'c1' and entry['121']['caliber'] == 'v1'
        entry['checks'] = checks
        entry['passed'] = all(checks.values())
        log('checks: ' + json.dumps(checks, ensure_ascii=False) +
            (' => PASS' if entry['passed'] else ' => FAIL'))
        results[tube] = entry

    summary = {'results': results,
               'passed': bool(results) and all(v.get('passed') for v in results.values())}
    with open(os.path.join(OUT, 'results.json'), 'w', encoding='utf-8') as stream:
        json.dump(summary, stream, ensure_ascii=False, indent=2)
    log('OVERALL ' + ('PASS' if summary['passed'] else 'FAIL'))
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    sys.exit(main())
