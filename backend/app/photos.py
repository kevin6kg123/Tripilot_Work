"""Add photo guides to a trip in place. Images come only from providers."""
import hashlib
import html
import json
import re
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import httpx

from . import llm, store
from .tools import amap

CACHE = store.CACHE_DIR / 'photos'
UA = 'TripilotBot/1.0 (travel planner prototype)'
COMMONS = 'https://commons.wikimedia.org'
PHOTO_VERSION = 2
SPOT_KEYWORDS = '观景台|观景平台|桥|广场|码头|塔|牌坊|步道|长廊'


def cache_path(key: str, suffix: str) -> Path:
    return CACHE / (hashlib.sha256(key.encode()).hexdigest() + suffix)


def save_cache(path: Path, data: bytes):
    tmp = path.with_suffix('.' + uuid4().hex)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(data)
        tmp.replace(path)
    except OSError:
        tmp.unlink(missing_ok=True)


def _cached(key, fetch):
    path = cache_path(key, '.json')
    try:
        rows = json.loads(path.read_bytes())
        if isinstance(rows, list):
            return rows
    except (OSError, ValueError):
        pass
    try:
        rows = fetch()
    except (amap.AmapError, httpx.HTTPError, ValueError, TypeError, AttributeError, KeyError):
        return []
    if rows:
        save_cache(path, json.dumps(rows, ensure_ascii=False).encode())
    return rows


def _amap_image(url, aid):
    url = re.sub('^http:', 'https:', url)
    return dict(url=url, thumb=url, source='高德 POI 图片', license='高德 POI 图片，仅作展示',
                author='', page_url='https://www.amap.com/place/' + quote(aid, safe='') if aid else url)


def _detail(aid):
    client = amap.get_client()
    if not client.ready:
        return []
    data = client.call('amap.photo_detail', '/v5/place/detail',
                       {'id': aid, 'show_fields': 'photos'}, f'POI={aid}')
    return [_amap_image(pic['url'], aid) for poi in data.get('pois', [])
            for pic in poi.get('photos') or [] if isinstance(pic, dict) and pic.get('url')]


def _metadata(meta, field):
    raw = (meta.get(field) or {}).get('value') or ''
    return html.unescape(re.sub('<[^>]*>', '', raw)).strip()


def _commons(client, query):
    response = client.get(COMMONS + '/w/api.php', headers={'User-Agent': UA}, params={
        'action': 'query', 'format': 'json', 'generator': 'search', 'gsrnamespace': 6,
        'gsrsearch': query, 'gsrlimit': 12, 'prop': 'imageinfo',
        'iiprop': 'url|extmetadata', 'iiurlwidth': 800})
    response.raise_for_status()
    pages = response.json().get('query', {}).get('pages', {})
    rows = []
    for page in sorted(pages.values(), key=lambda p: p.get('index', 0)):
        for info in page.get('imageinfo') or []:
            meta = info.get('extmetadata') or {}
            license_name = _metadata(meta, 'LicenseShortName') or _metadata(meta, 'License')
            url = info.get('url', '')
            if not re.fullmatch(r'CC[ -]?BY(?:[ -]SA)?(?:[ -]\d+(?:\.\d+)?)?|CC0(?: 1.0)?|Public domain|PD', license_name, re.I):
                continue
            if not re.search(r'\.(jpe?g|png|webp)$', url, re.I):
                continue
            rows.append(dict(url=url, thumb=info.get('thumburl') or url, source='Wikimedia Commons',
                             license=license_name, author=_metadata(meta, 'Artist'),
                             page_url=info.get('descriptionurl') or COMMONS + '/wiki/' + quote(page['title'])))
    return rows


def _gallery(client, place, english):
    aid = place.get('amap_id') or ''
    local = list(_cached('amap:' + aid, lambda: _detail(aid))) if aid else []
    cover = place.get('image') or {}
    if cover.get('url') and '高德' in (cover.get('source') or ''):
        local.append(_amap_image(cover['url'], aid))
    terms = [place['name'], english or place.get('name_en')]
    query = ' OR '.join('"' + term.replace('"', '') + '"' for term in terms if term)
    wiki = _cached('commons:' + query, lambda: _commons(client, query))
    unique = {}
    for row in local[:4] + wiki + local[4:]:
        unique.setdefault(row['url'], row)
    return list(unique.values())[:6]


def _kind(p):
    if p['category'] == 'food':
        return '餐厅'
    for key, pattern in [('江景', '江畔|江边|江景|滨江|珠江|码头|河畔|海滨|大桥'),
                         ('公园', '公园|园林|花园|湿地|山|森林|植物园'), ('街区', '街|路|巷|里弄|古镇|沙面')]:
        if re.search(pattern, p['name']):
            return key
    return '建筑'


_SCENES = {
    '建筑': ('正立面前的空地', '对齐立面中轴，保持竖线垂直', '建筑转角', '沿外墙斜拍出纵深', '抬头看屋顶'),
    '街区': ('人行道内侧', '顺着沿街店铺取景', '街角店铺旁', '用招牌框住人物上方', '慢走两步看向橱窗'),
    '公园': ('林荫小径旁', '逆光拍树叶边缘', '草坪边的步道', '隔着树叶取景', '伸手接住树影里的光'),
    '江景': ('滨水步道内侧', '横拍对岸天际线', '观景区后排', '以水面反光作背景', '抬手指向对岸'),
    '餐厅': ('餐桌靠窗侧', '顺着窗光拍菜品', '餐桌对面', '让餐盘占画面下三分之一', '举杯到下巴旁'),
}


def _template(kind, couple):
    a, first, b, second, action = _SCENES[kind]
    spots = [dict(name=a, desc=first), dict(name=b, desc=second)]
    poses = [dict(title=action, how=f'在{a}侧身朝左，{action}，摄影者距人物2米用50mm平拍。'),
             dict(title='回眸', how=f'在{b}侧背镜头，转头看镜头，摄影者在3米外用70mm抓拍。')]
    if couple:
        poses.append(dict(title='情侣对视', how=f'两人在{a}并肩牵手，侧脸看向彼此，摄影者正前方2米用35mm拍。'))
    return spots, poses


def _around(p):
    if p['category'] != 'sight' or p.get('lng') is None or p.get('lat') is None:
        return []
    client = amap.get_client()
    if not client.ready:
        return []
    try:
        center = float(p['lng']), float(p['lat'])
        rows = client.place_around(*center, keywords=SPOT_KEYWORDS, radius=600, page_size=6)
    except (amap.AmapError, httpx.HTTPError, ValueError, TypeError):
        return []

    ranked = []
    for poi in rows[:6]:
        name = (poi.get('name') or '').strip()
        xy = poi.get('lng'), poi.get('lat')
        if not name or None in xy or xy == center or (p.get('amap_id') and poi.get('amap_id') == p['amap_id']):
            continue
        distance = amap.haversine_m(*center, *xy)
        if not 0 < distance <= 600:
            continue
        # Prefer named viewpoints and POIs associated with the sight at similar distances.
        bonus = 150 if re.search(SPOT_KEYWORDS, name) else 0
        if '观景' in name or p['name'] in name:
            bonus += 150
        ranked.append((distance - bonus, name, xy))

    spots = []
    for _, name, xy in sorted(ranked):
        if any(s['name'] == name or s['lnglat'] == list(xy) for s in spots):
            continue
        spots.append(dict(name=name, lnglat=list(xy), source='amap_around', evidence='inferred'))
        if len(spots) == 3:
            break
    return spots


def _batch(places, couple, nearby):
    if not llm.llm_ready():
        return {}
    prompt = ('按输入地点ID返回JSON对象，格式 {"id":{"english":"英文名或拼音",'
              '"nearby":{"候选原名":"拍法"},"spots":[{"name":"机位","desc":"朝向及构图"}],"poses":[{"title":"动作","how":"具体做法"}]}}。'
              '输入依次是地点、类型、地址、候选名列表。nearby逐一按候选原名结合景点写拍法，例如站在X朝Y方向拍，并说明构图。spots另写纯文字机位。'
              '每处1-2个机位、2-4个不同姿势，每条how用中文写站位、朝向、动作、距离（米）和焦段（mm）。'
              + ('每处至少一条情侣合照，标题含情侣。' if couple else '')
              + json.dumps({k: [p['name'], _kind(p), p.get('address'), [s['name'] for s in nearby[k]]]
                            for k, p in places.items()}, ensure_ascii=False))
    try:
        result = llm.chat_json(prompt, tag='llm.photos', timeout=90)
    except (RuntimeError, OSError, ValueError, httpx.HTTPError):
        return {}
    return result if isinstance(result, dict) else {}


def _pairs(items, a, b):
    return [{a: row[a], b: row[b]} for row in (items if isinstance(items, list) else [])
            if isinstance(row, dict) and all(isinstance(row.get(k), str) and row[k].strip() for k in (a, b))]


def _guide(p, data, couple, nearby):
    default_spots, default_poses = _template(_kind(p), couple)
    spots = _pairs(data.get('spots'), 'name', 'desc')[:2] or default_spots
    for spot in spots:
        if not nearby and p.get('lng') is not None and p.get('lat') is not None:
            spot['lnglat'] = [p['lng'], p['lat']]
        spot['evidence'] = 'inferred'
    descriptions = data.get('nearby')
    for spot in nearby:
        name = spot['name']
        desc = descriptions.get(name) if isinstance(descriptions, dict) else None
        spot['desc'] = desc.strip() if isinstance(desc, str) and desc.strip() else (
            f'站在{name}朝{p["name"]}方向拍，尝试用前景突出主体。')
    spots = nearby + spots
    poses = [r for r in _pairs(data.get('poses'), 'title', 'how')
             if re.search(r'\d\s*米', r['how']) and re.search(r'\d\s*mm', r['how'], re.I)][:4]
    if len(poses) < 2:
        poses = default_poses
    if couple and not any('情侣' in r['title'] for r in poses):
        poses = poses[:3] + default_poses[-1:]
    platforms = [('小红书', 'https://www.xiaohongshu.com/search_result?keyword='),
                 ('抖音', 'https://www.douyin.com/search/'), ('高德', 'https://uri.amap.com/search?keyword=')]
    refs = [dict(platform=label, url=base + quote(p['name'] + ' ' + term, safe=''))
            for label, base in platforms for term in ('拍照姿势', '机位')]
    return {**(p.get('photo') or {}), 'version': PHOTO_VERSION, 'evidence': 'inferred',
            'spots': spots, 'poses': poses, 'refs': refs}


def eligible(p):
    # The lazy API checks completeness on this same photo dict immediately after eligibility.
    photo = p.get('photo')
    if p.get('category') == 'sight' and photo and photo.get('version') != PHOTO_VERSION:
        photo.pop('spots', None)
    return p.get('category') == 'sight' or (p.get('category') == 'food' and bool(
        p.get('image') or p.get('photo') or 'photography' in (p.get('tags') or [])
        or re.search('景观|江景|露台|花园|咖啡|茶楼|老字号|打卡|拍照', p['name'] + (p.get('intro') or ''))))


def enrich_photos(plan: dict, log=None) -> dict:
    store.load_env()
    places = {k: p for k, p in plan['places'].items() if eligible(p)}
    if not places:
        return plan
    couple = 'couple' in (plan.get('request', {}).get('preferences') or [])
    with store.tool_log_scope(log) if isinstance(log, list) else nullcontext():
        nearby = {k: _around(p) for k, p in places.items()}
        batch = _batch(places, couple, nearby)
        with httpx.Client(timeout=5) as client:
            for pid, place in places.items():
                data = batch[pid] if isinstance(batch.get(pid), dict) else {}
                english = data.get('english')
                gallery = _gallery(client, place, english if isinstance(english, str) else '')
                place['gallery'] = gallery or (place.get('gallery') or [])[:6]
                place['photo'] = _guide(place, data, couple, nearby[pid])
    return plan
