import json
import os
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app import photos, photos_api


def test_guangzhou():
    path = Path(os.getenv('TRIP_GZ_JSON', r'D:\Tripilot_Work\tmp\trip_gz.json'))
    if not path.exists():
        pytest.skip('设置 TRIP_GZ_JSON 指向广州行程')
    plan = photos.enrich_photos(json.loads(path.read_text(encoding='utf-8-sig')))
    sights = [p for p in plan['places'].values() if p['category'] == 'sight']
    assert sights
    images = []
    for p in sights:
        gallery, guide = p['gallery'], p['photo']
        print(p['name'], 'gallery:', len(gallery), 'poses:', len(guide['poses']))
        assert len(gallery) <= 6 and 2 <= len(guide['poses']) <= 4
        assert 1 <= len(guide['spots']) <= 5 and guide['evidence'] == 'inferred'
        images.extend(gallery)
    licensed = sum(bool(i.get('license')) for i in images)
    print(f'许可或展示声明: {licensed}/{len(images)}', f'{licensed/len(images):.1%}' if images else 'N/A',
          'Commons:', sum(i['source'] == 'Wikimedia Commons' for i in images))
    assert licensed == len(images)
    assert all(i['page_url'] and i['thumb'] and 'author' in i for i in images)


def test_commons():
    def handler(req):
        assert req.headers['User-Agent'] == 'TripilotBot/1.0 (travel planner prototype)'
        assert 'Shamian' in req.url.params['gsrsearch'] and '沙面' in req.url.params['gsrsearch']
        pages = {str(n): {'imageinfo': [{'url': f'https://upload.wikimedia.org/{n}.jpg',
                 'descriptionurl': 'https://commons.wikimedia.org/wiki/File:A.jpg',
                 'extmetadata': {'Artist': {'value': '<b>A</b>'}, 'LicenseShortName': {'value': license}}}]}
                 for n, license in enumerate(['CC BY-SA 4.0', 'Public domain', 'Copyrighted', ''])}
        return httpx.Response(200, json={'query': {'pages': pages}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        rows = photos._commons(client, '沙面 OR Shamian')
    assert [r['author'] for r in rows] == ['A', 'A']


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(photos, 'CACHE', tmp_path)
    app = FastAPI()
    app.include_router(photos_api.router)
    return TestClient(app)


def test_lazy_guide(client, monkeypatch):
    p = {'category': 'sight', 'name': '江边/公园', 'photo': {'tips': '逆光'}}
    plan = {'request': {'preferences': ['couple']}, 'places': {'a': p, 'b': dict(p)}}
    saved = []
    monkeypatch.setattr(photos.store, 'get_trip', lambda tid: plan)
    monkeypatch.setattr(photos.store, 'save_trip', saved.append)
    monkeypatch.setattr(photos.llm, 'llm_ready', lambda: False)
    monkeypatch.setattr(photos, '_gallery', lambda *args: [])
    for _ in range(2):
        guide = client.get('/api/trips/t/photos/a').json()['photo']
        assert guide['tips'] == '逆光' and any('情侣' in r['title'] for r in guide['poses'])
        assert len(guide['refs']) == 6 and all('江边/公园 ' in unquote(r['url']) for r in guide['refs'])
    assert saved == [plan] and 'gallery' not in plan['places']['b']
    assert client.get('/api/trips/t/photos/missing').status_code == 404


def test_refresh_legacy_spots(client, monkeypatch):
    from types import SimpleNamespace

    p = dict(category='sight', name='沙面', lng=113, lat=23, gallery=[],
             photo=dict(poses=[{}], refs=[{}], spots=[{'lnglat': [113, 23]}], tips='逆光'))
    plan = {'places': {'a': p}}
    saved = []
    monkeypatch.setattr(photos.store, 'get_trip', lambda tid: plan)
    monkeypatch.setattr(photos.store, 'save_trip', saved.append)
    monkeypatch.setattr(photos, '_gallery', lambda *args: [])

    def around(lng, lat, **kwargs):
        assert (lng, lat) == (113, 23)
        assert kwargs == dict(keywords='观景台|观景平台|桥|广场|码头|塔|牌坊|步道|长廊', radius=600, page_size=6)
        return [dict(name=name, lng=x, lat=23) for name, x in [
            ('远桥', 113.005), ('小桥', 113.001), ('沙面观景台', 113.002),
            ('重复桥', 113.001), ('广场', 113.003), ('沙面', 113), ('忽略塔', 113.0001)]]

    def chat(prompt, **kwargs):
        assert '沙面观景台' in prompt and '远桥' not in prompt
        return {'a': {'nearby': {'沙面观景台': '朝沙面拍全景'},
                      'spots': [dict(name='街角', desc='侧拍', lnglat=[0, 0])]}}

    monkeypatch.setattr(photos.amap, 'get_client', lambda: SimpleNamespace(ready=True, place_around=around))
    monkeypatch.setattr(photos.llm, 'llm_ready', lambda: True)
    monkeypatch.setattr(photos.llm, 'chat_json', chat)
    for _ in range(2):
        guide = client.get('/api/trips/t/photos/a').json()['photo']
        assert guide['tips'] == '逆光'
        a, b, c, text = guide['spots']
        assert a == dict(name='沙面观景台', desc='朝沙面拍全景', lnglat=[113.002, 23],
                         source='amap_around', evidence='inferred')
        assert [b['name'], c['name']] == ['小桥', '广场']
        assert '小桥' in b['desc'] and '沙面' in b['desc']
        assert text == dict(name='街角', desc='侧拍', evidence='inferred')
    assert saved == [plan]


@pytest.mark.parametrize('failed', [False, True])
def test_no_nearby_fallback(monkeypatch, failed):
    from types import SimpleNamespace

    def around(*args, **kwargs):
        if failed:
            raise photos.amap.AmapError('offline')
        return []

    monkeypatch.setattr(photos.amap, 'get_client', lambda: SimpleNamespace(ready=True, place_around=around))
    monkeypatch.setattr(photos.llm, 'llm_ready', lambda: False)
    monkeypatch.setattr(photos, '_gallery', lambda *args: [])
    p = dict(category='sight', name='沙面', lng=113, lat=23)
    photos.enrich_photos({'places': {'a': p}})
    assert len(p['photo']['spots']) == 2
    assert all(s['lnglat'] == [113, 23] and 'source' not in s for s in p['photo']['spots'])


def test_proxy(client, monkeypatch):
    calls = []
    def stream(method, url, **kwargs):
        calls.append(url.host)
        assert kwargs['follow_redirects'] is False
        return nullcontext(httpx.Response(200, request=httpx.Request(method, url), content=b'GIF89a...'))
    monkeypatch.setattr(httpx, 'stream', stream)
    for host in ['fakeamap.com', 'amap.com.example.org', 'amap.com@localhost', 'localhost']:
        assert client.get('/api/img', params={'url': 'https://' + host}).status_code == 403
    for _ in range(2):
        assert client.get('/api/img', params={'url': 'https://upload.wikimedia.org/x'}).content == b'GIF89a...'
    assert calls == ['upload.wikimedia.org']
